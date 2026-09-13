from __future__ import annotations

import datetime as dt
import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, Iterable

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from autosmart24.db.models import SpoticarDealer, SpoticarListing, SpoticarPriceHistory
from autosmart24.scraping.http_client import BlockedError, RateLimitedClient
from autosmart24.spoticar.client import BASE_URL, ClientConRicambio
from autosmart24.spoticar.dettaglio import SchedaDettaglio, estrai_dettaglio
from autosmart24.spoticar.lista import (
    estrai_conteggio,
    SchedaLista, estrai_marche_dichiarate, estrai_schede, separa_marca_modello,
)
from autosmart24.spoticar.rete import (
    SITEMAP_CONCESSIONARI, concessionari_dalla_sitemap, estrai_url_concessionari,
)

logger = logging.getLogger(__name__)

# Cosa il giro Spoticar passa davvero a queste funzioni.
#
# In produzione e' SEMPRE un ClientConRicambio (scripts/spoticar-giro.py): il
# giro non usa mai un RateLimitedClient nudo, perche' senza il ricambio della
# sessione la stessa identita' HTTP resterebbe in uso dall'inizio alla fine.
# Le annotazioni dicevano `RateLimitedClient` e basta -- descrivevano un
# oggetto che il percorso di produzione non passa mai, mentre chi legge il
# tipo si aspetta che sia quello vero. I test passano invece il client nudo,
# che ha lo stesso `get(url, follow_redirects=...)`: entrambi sono veri, e
# l'unione lo dice invece di nasconderlo.
ClientSpoticar = RateLimitedClient | ClientConRicambio

# Quanti blocchi (403/429) consecutivi bastano a dichiarare una fase del giro
# sistematicamente bloccata e a fermarla, invece di continuare a macinare
# richieste che falliranno comunque.
#
# Il round del 05/09/2026 ha incontrato un blocco presto nel ciclo dei
# concessionari e ha continuato per altri 685, tutti falliti, a 5-7 secondi
# l'uno: 66 minuti spesi a macinare invece di fermarsi in pochi secondi. E'
# l'incidente per cui questo interruttore esiste.
#
# 5 e' un punto di partenza dichiarato, NON una misura: nessun esperimento ha
# stabilito quanti blocchi di fila servano a distinguere un blocco sistemico
# da una sfortuna isolata su Akamai, e ripetere altre prove sul sito adesso
# rischierebbe di riattivare lo stesso blocco appena subito. Va tarato quando
# si avranno dati veri raccolti da questo stesso interruttore nei prossimi
# giri (quante volte scatta, dopo quanti blocchi).
BLOCCHI_CONSECUTIVI_MASSIMI = 5

# Quanto attendere dopo UN blocco prima di riprovare.
#
# Zero, e non e' una svista.
#
# La versione precedente attendeva tre minuti, con un commento che ammetteva
# di non aver misurato se servissero: l'esperimento di allora (24 richieste
# riuscite dopo un'attesa) non separava "ha aiutato il tempo" da "ha aiutato
# il client nuovo", perche' erano cambiati entrambi.
#
# Misurato il 05/09/2026, separando le due cose. Un client fa 16 richieste e
# alla 17a prende 403; un client NUOVO, creato subito dopo nello stesso
# processo e senza alcuna attesa, ne fa altre 6 tutte a 200. Il blocco e'
# quindi legato alla sessione, e il ricambio del client lo scioglie
# all'istante: l'attesa non serviva a nulla.
#
# Costava moltissimo. Il giro delle 16:22 ha letto UN concessionario e poi si
# e' fermato venti minuti, pagando tre minuti a ogni recupero che ne costava
# zero.
#
# Non serve nemmeno una pausa simbolica: il client attende comunque 8-12
# secondi prima di ogni richiesta, e se un giorno il ricambio smettesse di
# funzionare (un blocco vero sull'indirizzo, non sulla sessione)
# l'interruttore se ne accorge dopo cinque blocchi consecutivi, cioe' meno di
# un minuto.
PAUSA_DOPO_BLOCCO_SECONDI = 0


class InterruttoreBlocchi:
    """Conta i blocchi (403/429) consecutivi su una fase del giro e segnala
    quando aprire il circuito.

    Un esito diverso da un blocco (un successo, o un errore che non e' un
    blocco) riazzera il conteggio: non e' un fallimento isolato a far
    scattare l'interruttore, solo una sequenza ININTERROTTA lunga almeno
    `soglia`. Una volta scattato resta scattato per tutta la vita
    dell'oggetto -- il chiamante decide cosa farne (fermare la fase,
    loggare), non questa classe, e non deve "guarire" da solo a meta' round
    solo perche' una richiesta successiva e' passata.
    """

    def __init__(self, soglia: int = BLOCCHI_CONSECUTIVI_MASSIMI):
        self.soglia = soglia
        self.consecutivi = 0
        self.scattato = False

    def registra_successo(self) -> None:
        self.consecutivi = 0

    def registra_blocco(self) -> bool:
        """Ritorna True esattamente alla chiamata che fa scattare
        l'interruttore (la transizione), non a ogni chiamata successiva."""
        self.consecutivi += 1
        appena_scattato = self.consecutivi >= self.soglia and not self.scattato
        if self.consecutivi >= self.soglia:
            self.scattato = True
        return appena_scattato


def _segnala_apertura_interruttore(breaker: "InterruttoreBlocchi", dove: str) -> None:
    logger.warning(
        "Spoticar: interruttore aperto dopo %d blocchi (403/429) consecutivi "
        "%s: fase interrotta per non continuare a macinare richieste che "
        "falliranno comunque",
        breaker.soglia, dove,
    )


# Oltre questo numero di pagine per concessionario qualcosa non torna: il piu'
# grande della rete ne ha poche decine. Serve a non restare in un ciclo se il
# sito ripete la stessa pagina invece di finire.
SCHEDE_PER_PAGINA = 12  # misurato: 12 schede per pagina di lista
PAGINE_MASSIME_PER_CONCESSIONARIO = 60

# Quanti concessionari (non pagine) visita al massimo il ciclo delle liste in
# un giro.
#
# La rete ha 690 concessionari (sitemap_35.xml, misurato il 04/09/2026, vedi
# rete.py) e un giro completo sono circa 1.350 pagine di lista: in un colpo
# solo, da quattro ore in su. Deciso con l'utente di spalmarlo su sei riprese
# nell'arco della giornata invece di una raffica (docs/FOLLOW-UP.md,
# "Spalmare"): 690 / 6 = 115 concessionari a giro coprono l'intera rete in
# esattamente sei giri, ne' di piu' ne' di meno. Il round-robin (vedi
# `last_listed_at` sul modello SpoticarDealer, e l'ordinamento sotto) fa si'
# che le sei riprese di una giornata tocchino concessionari diversi invece di
# ripetere sempre gli stessi primi 115 in ordine di codice geografico.
TETTO_CONCESSIONARI_PER_GIRO = 115

# Quante schede di dettaglio si leggono al massimo in un giro.
#
# Il conto, con i numeri di questo modulo e di client.py:
#
#   - sei giri al giorno = una finestra di 4 ore per giro, e si punta a
#     starci dentro con largo margine: un giro di ~1,5 ore;
#   - il ritmo e' 8-12 secondi a richiesta (make_spoticar_client), media 10;
#   - 1,5 ore = 5.400 secondi = circa 540 richieste in tutto;
#   - di queste ne sono gia' impegnate ~232: 1 sitemap, 1 pannello delle
#     faccette e circa 230 pagine di lista (115 concessionari, vedi
#     TETTO_CONCESSIONARI_PER_GIRO, a due pagine l'uno -- una con i risultati
#     e una vuota che chiude il ciclo; i 690 della rete fanno ~1.350 pagine
#     in tutto, cioe' ~2 a testa);
#   - restano circa 300 richieste per la coda di dettaglio, meno le conferme
#     di sparizione, che sono poche e sporadiche.
#
# Quindi 300, non 2.000. Il 2.000 di prima era stato scelto quando il ritmo
# era 3-8 secondi e il giro era uno al giorno: a 8-12 secondi sono ~5,6 ore, e
# sei giri cosi' vorrebbero 33 ore di lavoro in una giornata di 24 -- i giri
# si accavallerebbero, e due processi che raccolgono dallo stesso IP sono il
# modo piu' rapido per tornare bloccati. (Il lucchetto in
# scripts/spoticar-giro.sh impedisce comunque la sovrapposizione, ma un
# lucchetto che scatta ogni giorno vuol dire che meta' dei giri non parte.)
#
# Con 300 a giro e sei giri, l'arretrato iniziale (circa 16.200 auto) si
# smaltisce in 16.200 / 1.800 = circa nove giorni; da li' in poi la coda
# contiene solo gli arrivi nuovi e il tetto non morde piu'.
#
# Va ritarato misurando la durata dei primi giri veri, come si e' fatto per
# DETAIL_PAGES_PER_RUN su AutoScout24: i 10 secondi a richiesta sono la media
# nominale del ritmo, non un tempo di giro osservato.
DETTAGLIO_PER_GIRO = 300

# Ogni quante scritture si fa commit dentro una fase lunga.
#
# La fase di dettaglio legge fino a 300 pagine a 8-12 secondi l'una: da 40
# minuti a un'ora. Con un solo commit alla fine, su Postgres quella
# transazione resta aperta per tutto il tempo e blocca l'orizzonte xmin
# dell'INTERO database -- comprese le `listings`, che lo scraper AutoScout24
# riscrive tutta la notte: l'autovacuum non puo' piu' recuperare le versioni
# morte e la tabella cresce. E un'interruzione a meta' butterebbe via tutte
# le schede lette fino a quel punto.
COMMIT_OGNI = 50

# La ricerca globale: e' da qui che si legge il pannello delle faccette.
PERCORSO_RICERCA = "/trova-veicoli-usati"

# Sotto questa soglia il pannello delle faccette si considera illeggibile.
#
# Misurato sul fixture globale reale del 04/09/2026: 49 marche dichiarate
# (contro 320 modelli e 5 generazioni). Un 200 che ne porti molte meno non e'
# un pannello piu' piccolo, e' un pannello rotto o parziale -- e accettarlo
# sarebbe peggio di non averlo: aggiorna_annunci riscriverebbe con il titolo
# intero marca e modello di ogni annuncio delle marche mancanti, cioe' la
# stessa distruzione dell'archivio che il controllo sul pannello vuoto esiste
# per impedire, raggiunta da un'altra porta. 30 lascia margine a una rete che
# si restringe di parecchio senza accettare un elenco mutilato.
MARCHE_MINIME = 30


def _dettaglio_vuoto(dettaglio: SchedaDettaglio, *, geo_scrivibile: bool) -> bool:
    """Vero se la pagina non ha restituito nulla di riconoscibile.

    Guarda solo i campi che `applica_dettaglio` scrive davvero (non `ref`,
    che e' solo un riscontro di quale annuncio si e' letto; non
    `dealer_name`/`dealer_city`/`dealer_zip`/`dealer_latitude`/
    `dealer_longitude`, che SpoticarListing non ha come colonne -- vanno
    sull'anagrafica del concessionario, scritta prima e a parte). Se il guardiano
    accettasse come prova un campo che il percorso di scrittura scarta, una
    pagina che restituisce solo l'identita' del concessionario chiuderebbe
    la coda lasciando ogni campo veicolo vuoto per sempre -- lo stesso buco
    per cui questo modulo esiste, solo piu' stretto. Non si perde copertura
    vera scartandoli: i quattro campi del concessionario vengono dallo
    stesso blocco dataLayer in dettaglio.py, quindi se dealer_name e'
    presente lo e' anche dealer_geo_code, che invece si scrive
    (vedi sotto) e resta nel controllo.

    `geo_scrivibile` esiste perche' dealer_geo_code si scrive solo se il
    codice esiste gia' in spoticar_dealers (chiave esterna). Un codice
    sconosciuto e' quindi un campo che il percorso di scrittura scarta, e
    accettarlo come prova riaprirebbe esattamente il buco descritto sopra,
    solo piu' stretto ancora: una scheda il cui unico campo riconoscibile
    fosse il codice di un punto vendita non ancora in rete verrebbe
    dichiarata buona, non scriverebbe nulla, e uscirebbe dalla coda per
    sempre con ogni campo veicolo vuoto. Il guardiano e il percorso di
    scrittura devono guardare gli stessi campi, sempre.

    co2_emissions_g_km e' trattato a parte perche' 0 e' un valore legittimo
    per le elettriche: un controllo che si limitasse a `any(...)` sui
    valori tratterebbe quello zero come "assente" e scarterebbe una scheda
    che in realta' contiene un dato vero.
    """
    if dettaglio.co2_emissions_g_km is not None:
        return False
    altri_campi = (
        dettaglio.plate,
        dettaglio.vin_partial,
        dettaglio.registration_date,
        dettaglio.body_color,
        dettaglio.origin,
        dettaglio.equipment,
        dettaglio.dealer_geo_code if geo_scrivibile else None,
    )
    return not any(altri_campi)


def _marche_del_giro(
    client: ClientSpoticar, breaker: InterruttoreBlocchi
) -> tuple[list[str], int | None]:
    """L'elenco delle marche dichiarate dalla ricerca globale, una volta a giro.

    Restituisce una lista vuota se la pagina non si e' potuta leggere O se il
    pannello e' troppo corto per essere credibile (vedi MARCHE_MINIME): un
    elenco mutilato fa piu' danno di un elenco assente, perche' passa i
    controlli e poi riscrive marca e modello di tutte le marche che gli
    mancano. E' il chiamante a decidere cosa farne, e la decisione non e'
    "proseguire come se niente fosse" -- vedi esegui_giro.

    `breaker` non e' facoltativo: questa e' la PRIMA richiesta del giro dopo
    la sitemap, ed e' quella con cui si scopre che il sito ci sta rifiutando.
    Prima assorbiva il BlockedError in una lista vuota senza toccare
    l'interruttore: la lista vuota faceva saltare la fase delle liste, il
    giro cadeva sulla coda di dettaglio con un contatore ancora a zero, e su
    un sito sistematicamente bloccato lo stesso blocco veniva riscoperto da
    capo fase per fase -- fino a tre volte, una dozzina di minuti l'una.
    """
    try:
        risposta = client.get(f"{BASE_URL}{PERCORSO_RICERCA}")
    except BlockedError:
        logger.warning("Spoticar: pannello delle faccette bloccato (403/429)")
        if breaker.registra_blocco():
            _segnala_apertura_interruttore(breaker, "sul pannello delle faccette")
        return [], None
    except (httpx.HTTPStatusError, httpx.TransportError):
        # Un 500 o un timeout non e' un blocco: l'interruttore resta dov'era,
        # com'e' gia' per gli altri due cicli di questa funzione.
        logger.warning("Spoticar: pannello delle faccette non raggiungibile")
        return [], None
    breaker.registra_successo()
    marche = estrai_marche_dichiarate(risposta.text)
    if len(marche) < MARCHE_MINIME:
        logger.warning(
            "Spoticar: il pannello delle faccette dichiara %d marche, meno "
            "delle %d minime: trattato come illeggibile",
            len(marche), MARCHE_MINIME,
        )
        return [], None
    return marche, estrai_conteggio(risposta.text)


def _url_assoluto(url: str) -> str:
    """L'unica convenzione del modulo per passare da un URL di scheda a uno
    assoluto. Le schede sono memorizzate con il percorso relativo, ma nulla
    nel modello lo garantisce: concatenare alla cieca un URL gia' assoluto
    produrrebbe "https://www.spoticar.ithttps://...". Prima c'erano due
    convenzioni diverse nello stesso file, una per ramo."""
    return url if url.startswith("http") else f"{BASE_URL}{url}"


def _concessionario_noto(session: Session, geo_code: str) -> bool:
    return session.get(SpoticarDealer, geo_code) is not None


def _ultimo_prezzo_registrato(session: Session, ref: str) -> int | None:
    return session.execute(
        select(SpoticarPriceHistory.price)
        .where(SpoticarPriceHistory.ref == ref)
        .order_by(SpoticarPriceHistory.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def aggiorna_annunci(
    session: Session,
    schede: list[SchedaLista],
    geo_code: str,
    marche: Iterable[str],
    *,
    ora: dt.datetime,
) -> tuple[int, int]:
    """Inserisce o aggiorna gli annunci di un concessionario.

    Restituisce (nuovi, prezzi_cambiati).
    """
    marche = list(marche)
    nuovi = cambiati = 0

    for scheda in schede:
        brand, model = separa_marca_modello(scheda.titolo, marche)
        if not model:
            # Nessuna marca dell'elenco fa da prefisso a questo titolo: resta
            # tutto dentro `brand` e il modello e' vuoto. Non si indovina uno
            # split sul primo spazio ("Alfa Romeo Giulia" darebbe "Alfa"),
            # perche' una marca sbagliata produce accoppiamenti sbagliati e un
            # accoppiamento mancante e' molto meno grave di uno inventato.
            # Ma non deve succedere in silenzio: una marca nuova sul sito
            # uscirebbe dal confronto senza che nessuno se ne accorga, che e'
            # esattamente il modo in cui un buco diventa permanente.
            logger.warning(
                "Spoticar: titolo non separabile in marca e modello (marca "
                "assente dalle faccette?): %r",
                scheda.titolo,
            )
        riga = session.get(SpoticarListing, scheda.ref)
        e_nuovo = riga is None

        if e_nuovo:
            riga = SpoticarListing(ref=scheda.ref, first_seen_at=ora, detail_scraped=False)

        riga.vo_id = scheda.vo_id
        riga.url = scheda.url
        riga.dealer_geo_code = geo_code
        riga.brand = brand or None
        riga.model = model or None
        riga.version = scheda.versione
        riga.first_registration = scheda.first_registration
        riga.mileage_km = scheda.mileage_km
        riga.fuel = scheda.fuel
        riga.gearbox = scheda.gearbox
        riga.last_seen_at = ora
        riga.last_checked_at = ora
        # Un annuncio che ricompare non e' piu' sparito. Puo' succedere: una
        # scheda tolta e rimessa, o un giro che l'aveva mancata.
        riga.status = "active"
        riga.disappeared_at = None

        if e_nuovo:
            # I campi NOT NULL (url compreso) vanno assegnati prima di questo
            # add()+flush(): un insert con url ancora a None fallirebbe subito
            # sul vincolo NOT NULL, quindi la riga si aggiunge alla sessione
            # solo a oggetto completo.
            session.add(riga)
            # autoflush e' disattivato per questa sessione (db/session.py:46),
            # quindi senza questo flush la riga appena aggiunta resta
            # invisibile sia a session.get sia a una SELECT grezza. Non e' un
            # dettaglio accademico: aggiorna_annunci si chiama una volta per
            # pagina e il chiamante fa commit una volta per concessionario, a
            # fine giro. Se lo stesso annuncio compare su due pagine dello
            # stesso giro, la seconda chiamata ritroverebbe riga=None e
            # tenterebbe un secondo INSERT con la stessa chiave primaria: al
            # commit va in IntegrityError e l'intero giro del concessionario
            # si pianta.
            session.flush()
            nuovi += 1

        if scheda.price is not None:
            precedente = riga.price
            riga.price = scheda.price
            # Il confronto e' con l'ultima riga *a database*, non con il valore
            # in memoria: e' l'unico modo di non riscrivere lo stesso prezzo
            # se due percorsi diversi lo registrano nello stesso giro.
            ultimo = _ultimo_prezzo_registrato(session, scheda.ref)
            if ultimo != scheda.price:
                session.add(
                    SpoticarPriceHistory(
                        ref=scheda.ref, price=scheda.price, recorded_at=ora
                    )
                )
                # Stesso motivo del flush sopra: senza questo,
                # _ultimo_prezzo_registrato di una chiamata successiva nello
                # stesso giro non vede la riga di storico appena aggiunta (la
                # sua SELECT grezza non passa dall'identity map), continua a
                # leggere l'ultimo prezzo committato e riscrive una riga
                # identica -- il difetto delle righe doppie di price_history
                # che questo modulo esiste per evitare, qui riprodotto fra due
                # pagine dello stesso concessionario invece che fra due
                # percorsi di codice.
                session.flush()
                if precedente is not None and precedente != scheda.price:
                    cambiati += 1

    return nuovi, cambiati


def annunci_da_arricchire(
    session: Session, *, tetto: int = DETTAGLIO_PER_GIRO
) -> list[str]:
    """Le referenze in coda per la scheda di dettaglio, fino al tetto del giro.

    Ordinate per prima comparsa cosi' lo smaltimento dell'arretrato iniziale
    procede in ordine e non lascia indietro sempre le stesse code.
    """
    return list(
        session.execute(
            select(SpoticarListing.ref)
            .where(
                SpoticarListing.status == "active",
                SpoticarListing.detail_scraped.is_(False),
            )
            .order_by(SpoticarListing.first_seen_at, SpoticarListing.ref)
            .limit(tetto)
        ).scalars()
    )


def applica_dettaglio(
    session: Session,
    ref: str,
    dettaglio: SchedaDettaglio,
    *,
    ora: dt.datetime,
) -> bool:
    """Scrive una scheda di dettaglio gia' estratta sull'annuncio corrispondente.

    Restituisce True solo se l'annuncio e' stato davvero arricchito, cioe' se
    `detail_scraped` e' passato a vero. Serve a chi conta: sommare le pagine
    *lette* invece degli annunci *arricchiti* gonfia il numero proprio nei
    giri in cui il sito risponde male, cioe' quando quel numero conta di piu'.

    Se la pagina non ha restituito nulla di riconoscibile non si tocca
    `detail_scraped`: altrimenti l'annuncio uscirebbe dalla coda per sempre
    con i campi vuoti, ed e' esattamente cosi' che sul lato AutoScout24 2.356
    auto sono rimaste per sempre non arricchite mentre il log segnava
    "recupero completo" ogni giorno.
    """
    riga = session.get(SpoticarListing, ref)
    if riga is None:
        return False

    riga.last_checked_at = ora

    # Si decide PRIMA del guardiano se il codice del concessionario e'
    # scrivibile: e' il guardiano a doversi adeguare al percorso di
    # scrittura, non il contrario.
    geo_scrivibile = bool(dettaglio.dealer_geo_code) and _concessionario_noto(
        session, dettaglio.dealer_geo_code
    )
    if dettaglio.dealer_geo_code and not geo_scrivibile:
        # Non e' un guasto: la scheda puo' nominare un punto vendita comparso
        # dopo l'ultimo giro della rete. Ma va detto, perche' se capita a
        # tappeto vuol dire che il giro della rete non sta aggiornando nulla.
        logger.warning(
            "Spoticar: annuncio %s rimanda al concessionario %s, che non e' "
            "in spoticar_dealers: codice non scritto",
            ref, dettaglio.dealer_geo_code,
        )

    if geo_scrivibile:
        # Nome, citta', CAP E COORDINATE arrivano gratis dai due blocchi JSON
        # di QUALUNQUE scheda di dettaglio del concessionario
        # (edealerName/City/PostalCode nel dataLayer, field_pdv_coord_x/_y
        # nelle impostazioni Drupal): con il roster che ora nasce dalla sola
        # sitemap (vedi aggiorna_rete), un concessionario nuovo non ha
        # nessuno di questi campi finche' non arriva qui. Scritto PRIMA del
        # controllo sul dettaglio vuoto sotto: l'anagrafica del
        # concessionario non dipende da quanto la scheda dice sull'auto in
        # se'.
        #
        # Le coordinate stavano in questo stesso blocco JSON da sempre: fino
        # al 05/09/2026 il giro apriva una pagina di concessionario apposta
        # per prenderle, a rivolo, credendo fossero l'unica cosa che si
        # perdeva rinunciando a quelle pagine. Non era vero -- lo dice il
        # fixture di questo stesso progetto -- e quel rivolo era l'ultima
        # classe di richieste per-concessionario rimasta.
        #
        # Solo se il concessionario ne e' ancora privo: un dettaglio
        # successivo non deve sovrascrivere un'anagrafica gia' nota con una
        # variante diversa dello stesso concessionario (es. maiuscole/minuscole
        # diverse fra due schede).
        concessionario = session.get(SpoticarDealer, dettaglio.dealer_geo_code)
        if concessionario is not None:
            if concessionario.name is None and dettaglio.dealer_name:
                concessionario.name = dettaglio.dealer_name
            if concessionario.city is None and dettaglio.dealer_city:
                concessionario.city = dettaglio.dealer_city
            if concessionario.zip_code is None and dettaglio.dealer_zip:
                concessionario.zip_code = dettaglio.dealer_zip
            # Latitudine e longitudine si scrivono insieme o non si scrivono:
            # una coppia a meta' e' un punto sbagliato sulla mappa, non un
            # dato parziale. E solo se il valore c'e' davvero -- il rivolo che
            # questo codice sostituisce assegnava `latitude` incondizionatamente
            # e contava il concessionario come geolocalizzato anche quando il
            # valore era None: un concessionario illeggibile teneva per sempre
            # la testa della coda mentre il giro riferiva di averlo sistemato.
            if (
                concessionario.latitude is None
                and dettaglio.dealer_latitude is not None
                and dettaglio.dealer_longitude is not None
            ):
                concessionario.latitude = dettaglio.dealer_latitude
                concessionario.longitude = dettaglio.dealer_longitude

    if _dettaglio_vuoto(dettaglio, geo_scrivibile=geo_scrivibile):
        return False

    riga.plate = dettaglio.plate or riga.plate
    riga.vin_partial = dettaglio.vin_partial or riga.vin_partial
    riga.registration_date = dettaglio.registration_date or riga.registration_date
    riga.body_color = dettaglio.body_color or riga.body_color
    # `or` non va bene qui: 0 g/km e' il valore reale delle elettriche e con
    # `or` sparirebbe dietro al valore precedente (spesso None).
    if dettaglio.co2_emissions_g_km is not None:
        riga.co2_emissions_g_km = dettaglio.co2_emissions_g_km
    riga.origin = dettaglio.origin or riga.origin
    if dettaglio.equipment:
        riga.equipment = dettaglio.equipment
    if geo_scrivibile:
        # Solo se il codice esiste davvero in spoticar_dealers. Su Postgres la
        # chiave esterna rifiuterebbe un codice sconosciuto e si porterebbe
        # dietro l'intero batch di dettagli; su SQLite le FK non sono
        # applicate, quindi nessun test potrebbe accorgersene -- il controllo
        # deve stare qui, non nello schema.
        riga.dealer_geo_code = dettaglio.dealer_geo_code
    riga.detail_scraped = True
    return True


def candidati_spariti(
    session: Session, geo_code: str, ref_visti: set[str]
) -> list[str]:
    """Gli annunci attivi di quel concessionario che il giro non ha visto.

    Sono *candidati*, non spariti: l'assenza da una lista non e' una prova.
    Su AutoScout24 questa distinzione e' costata 139 falsi positivi in un
    giorno solo, tutti annunci ancora vivi sul sito.
    """
    filtri = [
        SpoticarListing.dealer_geo_code == geo_code,
        SpoticarListing.status == "active",
    ]
    # Il filtro si aggiunge solo se c'e' qualcosa da escludere: `not_in` su un
    # insieme vuoto e' valido ma inutile, e passare `True` a `where()` non e'
    # accettato da SQLAlchemy 2.0.
    if ref_visti:
        filtri.append(SpoticarListing.ref.not_in(ref_visti))
    return list(session.execute(select(SpoticarListing.ref).where(*filtri)).scalars())


def conferma_sparizione(
    client: ClientSpoticar, url: str, ref: str,
    *, breaker: InterruttoreBlocchi | None = None,
) -> bool:
    """Rilegge la scheda e dice se e' davvero sparita.

    Misurato sul sito vero il 04/09/2026: spoticar.it non risponde MAI 404
    per un annuncio sparito. Quattro richieste dirette (una scheda viva,
    una con una referenza inesistente, una con lo slug sbagliato ma una
    referenza vera, una con una referenza malformata) hanno dato 200 sulla
    scheda viva e 307 verso https://www.spoticar.it/trova-veicoli-usati
    -- la ricerca generica -- su tutte e tre le altre. Il ramo redirect e'
    quindi quello che scatta davvero in produzione; il ramo 404/410 resta
    per un eventuale cambio futuro del sito e non costa nulla da tenere,
    ma oggi non si attiva mai. Toglierlo come "codice morto" spegnerebbe
    la funzione in silenzio se il sito tornasse a rispondere in modo
    standard.

    Un redirect conferma la sparizione solo se la destinazione non porta
    piu' la nostra referenza: se la porta ancora, il sito ha soltanto
    spostato la stessa auto a un nuovo indirizzo, non l'ha tolta. Questo
    e' diverso dal caso AutoScout24 dei 373 falsi venduti: li' il codice
    *seguiva* il redirect (scaricando una pagina da diecimila risultati
    migliaia di volte, causa dei blocchi) e la conclusione era "venduto",
    un fatto commerciale senza prova. Qui non si segue nulla
    (`follow_redirects=False`) e si scrive solo "sparito", che a
    differenza di "venduto" non pretende di sapere perche'.

    `breaker`, se passato, riceve l'esito di QUESTA richiesta. Serve perche'
    questa funzione assorbe da sola il BlockedError (vedi sotto): senza
    questo aggancio esplicito, un blocco durante il controllo delle
    sparizioni non arriverebbe mai all'interruttore condiviso dal resto del
    giro (esegui_giro), perche' l'eccezione non risale fin li'.
    """
    try:
        risposta = client.get(_url_assoluto(url), follow_redirects=False)
    except httpx.HTTPStatusError as exc:
        # Il sito ha risposto con uno status definito (non un blocco, non un
        # redirect): e' un successo dal punto di vista dell'interruttore,
        # anche quando quello status e' un 404.
        if breaker is not None:
            breaker.registra_successo()
        return exc.response.status_code in (404, 410)
    except BlockedError:
        # Un blocco non e' una sparizione: non si e' potuto guardare, non
        # vuol dire che non c'e' piu'. Si lascia l'annuncio attivo e si
        # ritenta al giro successivo.
        if breaker is not None:
            breaker.registra_blocco()
        return False
    except httpx.TransportError:
        # Un timeout o una connessione caduta non e' un blocco: non si
        # registra ne' come successo ne' come blocco, si lascia
        # l'interruttore dov'era. httpx.TransportError e' quello che il
        # client rilancia quando ha finito i tentativi, non e' parente di
        # HTTPStatusError e va intercettato a parte. Senza questo ramo un solo
        # timeout mentre si controlla una sparizione risaliva fuori da
        # esegui_giro e fermava il giro intero -- ogni concessionario
        # successivo mai visitato, la coda di dettaglio mai raggiunta.
        return False

    if breaker is not None:
        breaker.registra_successo()
    if risposta.is_redirect:
        destinazione = str(risposta.headers.get("location", ""))
        return ref not in destinazione
    # Un 2xx: la scheda c'e' ancora.
    return False


def marca_sparito(session: Session, ref: str, *, ora: dt.datetime) -> None:
    riga = session.get(SpoticarListing, ref)
    if riga is None:
        return
    riga.status = "disappeared"
    riga.disappeared_at = ora
    riga.last_checked_at = ora


@dataclass
class RisultatoGiro:
    concessionari: int = 0
    # Quanti concessionari attivi esistono in tutto, quanti ne ha scelti
    # questo giro prima ancora di provare a contattarli (il tetto puo'
    # sceglierne meno del totale, vedi TETTO_CONCESSIONARI_PER_GIRO) e quanti
    # ne restano per i giri successivi.
    #
    # `rimanenti` NON e' `totali - selezionati`: si calcola a fine ciclo su
    # quelli davvero completati, perche' un giro interrotto lascia indietro
    # anche una parte dei selezionati. Deve finire nella riga JSON di stato,
    # altrimenti un giro parziale si legge come un giro completo -- la stessa
    # confusione ("recupero completo" nel log mentre 2.356 auto restavano non
    # arricchite) gia' costata cara lato AutoScout24, qui raggiunta da
    # un'altra porta.
    # Concessionari la cui pagina non risultava filtrata: intestata a loro ma
    # con il catalogo nazionale dentro. Vanno contati, non nascosti: se un
    # giorno diventassero molti vorrebbe dire che il sito ha cambiato il
    # significato di quell'indirizzo, e la copertura crollerebbe in silenzio.
    senza_filtro: int = 0
    concessionari_totali_attivi: int = 0
    concessionari_selezionati: int = 0
    concessionari_rimanenti: int = 0
    pagine: int = 0
    nuovi: int = 0
    prezzi_cambiati: int = 0
    spariti: int = 0
    arricchiti: int = 0
    bloccati: int = 0
    falliti: int = 0
    # Vero se l'interruttore (vedi InterruttoreBlocchi) ha fermato il giro
    # prima della fine per blocchi consecutivi. Deve arrivare fino alla riga
    # JSON di stato: e' proprio quello che l'incidente del 05/09/2026 -- 66
    # minuti a macinare 685 fallimenti senza che nulla lo segnalasse finche'
    # non finiva da solo -- ha reso necessario rendere visibile.
    interrotto_da_blocchi: bool = False


def tetto_da_ambiente(nome: str, default: int) -> int:
    """Legge un tetto dall'ambiente trattando la stringa vuota come assente.

    Esiste perche' `-e NOME=` non lascia la variabile non impostata: la
    imposta VUOTA. Il 13/09/2026 la riga di cron valorizzava solo
    SPOTICAR_TETTO_DETTAGLIO, l'altra arrivava come stringa vuota, e
    `int(os.environ.get(nome, default))` sollevava ValueError -- quattro giri
    falliti di fila e sei giorni di dati Spoticar fermi senza che nulla lo
    dicesse.

    E' la terza volta che questo progetto incontra la stessa trappola: la
    prima fu SCRAPE_PROXY in http_client.py, dove una stringa vuota passata a
    httpx non e' "nessun proxy" ma un proxy senza indirizzo. Averla in una
    funzione con un test significa non incontrarla una quarta volta.

    Lo zero passa: "0" e' una stringa non vuota.
    """
    return int(os.environ.get(nome) or default)


def esegui_giro(
    session: Session,
    client: ClientSpoticar,
    *,
    ora: dt.datetime,
    tetto_dettaglio: int = DETTAGLIO_PER_GIRO,
    tetto_concessionari: int = TETTO_CONCESSIONARI_PER_GIRO,
    breaker: InterruttoreBlocchi | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> RisultatoGiro:
    """Un giro completo: liste, sparizioni, coda di dettaglio.

    L'ordine e' voluto: le liste popolano/aggiornano gli annunci, la ricerca
    degli spariti per concessionario legge lo stato appena scritto per quel
    giro, e la coda di dettaglio (che pesca da tutta la tabella, non da un
    concessionario) chiude il giro perche' non dipende da un ordine fra
    concessionari.

    `breaker` conta i blocchi (403/429) consecutivi su TUTT'E TRE i cicli di
    questa funzione (liste, sparizioni, dettaglio): sono fasi diverse per
    isolamento dei fallimenti, ma per l'interruttore sono un'unica fase di
    rete, la stessa che l'incidente del 05/09/2026 ha macinato per 66 minuti.
    Quando scatta, il giro si ferma pulito: il concessionario in corso viene
    committato (cio' che ha gia' scritto resta), nessun concessionario
    successivo viene contattato, e la coda di dettaglio non parte. Le fasi
    che seguono nello script (l'accoppiamento) sono pura SQL e non dipendono
    da questa funzione, quindi continuano comunque.
    """
    if breaker is None:
        breaker = InterruttoreBlocchi()
    esito = RisultatoGiro()

    # Il pannello delle faccette si legge UNA volta per giro dalla ricerca
    # globale, e non si accumula dalle pagine dei concessionari. Misurato sui
    # fixture reali: la ricerca globale dichiara 49 marche, la pagina di un
    # concessionario 17. Prendendolo dal primo concessionario che risponde,
    # ogni marca che quel concessionario non tiene in stock resterebbe senza
    # separazione per tutti e 690 -- `brand` diventa il titolo intero e
    # `model` resta vuoto, e quell'auto non si accoppia su nessuna delle due
    # passate.
    marche, totale_sito = _marche_del_giro(client, breaker)
    if breaker.scattato:
        # Il pannello ha appena fatto scattare l'interruttore (magari
        # sommandosi a un blocco sulla sitemap, che condivide lo stesso
        # oggetto): il giro e' finito prima di cominciare, e va detto nel
        # risultato invece di lasciare `interrotto_da_blocchi` a falso solo
        # perche' nessun ciclo ha girato.
        esito.interrotto_da_blocchi = True

    esito.concessionari_totali_attivi = session.execute(
        select(func.count())
        .select_from(SpoticarDealer)
        .where(SpoticarDealer.active.is_(True))
    ).scalar_one()

    concessionari = list(
        session.execute(
            select(SpoticarDealer.geo_code)
            .where(SpoticarDealer.active.is_(True))
            # I concessionari mai visitati dal ciclo delle liste
            # (last_listed_at NULL) vengono prima di tutti; a parita' di
            # questo, i meno visitati di recente. E' cosi' che un tetto per
            # giro (vedi TETTO_CONCESSIONARI_PER_GIRO) fa ruotare
            # naturalmente su tutta la rete invece di fermarsi sempre agli
            # stessi concessionari -- senza un cursore a file, che in questo
            # stesso progetto ha gia' causato un incidente vero (2.356 auto
            # saltate in silenzio): ordinare per un timestamp a database non
            # puo' sviluppare lo stesso guasto, un file si'.
            .order_by(SpoticarDealer.last_listed_at.asc().nullsfirst(), SpoticarDealer.geo_code)
            .limit(tetto_concessionari)
        ).scalars()
    )
    if not marche:
        # Senza elenco delle marche il giro delle liste non e' soltanto
        # incompleto: aggiorna_annunci riscriverebbe `brand` e `model` di ogni
        # annuncio che incontra, quindi DISTRUGGEREBBE la separazione gia'
        # corretta di tutto l'archivio. Si salta la fase delle liste (e con
        # essa le sparizioni, che dipendono da cosa il giro ha visto) e si
        # prosegue con la coda di dettaglio, che dalle marche non dipende.
        logger.error(
            "Spoticar: pannello delle faccette non disponibile, "
            "fase delle liste saltata per non riscrivere marca e modello"
        )
        esito.falliti += 1
        concessionari = []

    esito.concessionari_selezionati = len(concessionari)

    for geo_code in concessionari:
        # Azzerato a ogni concessionario: se sopravvivesse al giro successivo,
        # gli annunci del concessionario precedente sembrerebbero "visti"
        # anche per quello nuovo, e candidati_spariti (che filtra per
        # geo_code) non ne risentirebbe -- ma e' comunque lo stato sbagliato
        # da portarsi dietro, ed e' piu' facile sbagliare un domani se resta
        # in giro.
        visti: set[str] = set()
        try:
            # Quante pagine leggere. NON si puo' aspettare una pagina vuota:
            # misurato il 05/09/2026, una pagina oltre l'ultima non torna
            # vuota, torna di nuovo l'ultima disponibile. Su un concessionario
            # con 5 auto, `?page=2`, `?page=3` e perfino `?page=30` rendono
            # sempre le stesse 5 schede -- quindi `if not schede: break` non
            # scatta mai e il ciclo macina fino al tetto, dieci minuti per
            # concessionario, rileggendo sempre le stesse auto. E' esattamente
            # cio' che ha fatto il giro delle 17:00.
            #
            # Si usa il conteggio che la pagina dichiara, e come rete di
            # sicurezza si esce appena una pagina non porta nemmeno una
            # referenza nuova: se un giorno il conteggio sparisse o mentisse,
            # il secondo controllo regge lo stesso.
            pagine_da_leggere = PAGINE_MASSIME_PER_CONCESSIONARIO
            for pagina in range(1, PAGINE_MASSIME_PER_CONCESSIONARIO + 1):
                if pagina > pagine_da_leggere:
                    break
                url = f"{BASE_URL}/trova-veicoli-usati/{geo_code}"
                if pagina > 1:
                    url = f"{url}?page={pagina}"
                risposta = client.get(url)
                breaker.registra_successo()
                esito.pagine += 1
                if pagina == 1:
                    dichiarate = estrai_conteggio(risposta.text)
                    # Alcuni concessionari -- verosimilmente quelli senza
                    # stock proprio -- rendono una pagina intestata a loro che
                    # elenca pero' il catalogo nazionale. Misurato il
                    # 05/09/2026: DS STORE AREZZO (0000060183) dichiara 16.462
                    # auto, DS STORE BRESCIA (0000051310) ne dichiara 5. Senza
                    # questa guardia leggevamo 60 pagine (il tetto) e
                    # attribuivamo 712 auto altrui a quel venditore: un errore
                    # di dato, non solo di tempo.
                    #
                    # Il confronto e' con il totale del sito e non con una
                    # soglia inventata: il concessionario piu' grande della
                    # rete ne ha 66, cioe' lo 0,4% del totale, quindi
                    # qualunque pagina che ne dichiari meta' non e' filtrata.
                    if (
                        dichiarate is not None
                        and totale_sito is not None
                        and dichiarate >= totale_sito // 2
                    ):
                        logger.warning(
                            "Spoticar: il concessionario %s dichiara %d auto "
                            "su %d del sito: pagina non filtrata, saltato",
                            geo_code, dichiarate, totale_sito,
                        )
                        esito.senza_filtro += 1
                        schede = []
                        break
                    if dichiarate is not None:
                        pagine_da_leggere = min(
                            PAGINE_MASSIME_PER_CONCESSIONARIO,
                            max(1, -(-dichiarate // SCHEDE_PER_PAGINA)),
                        )
                schede = estrai_schede(risposta.text)
                if not schede:
                    break
                if pagina > 1 and all(s.ref in visti for s in schede):
                    # Nessuna referenza nuova: il sito ci ha ridato una pagina
                    # gia' letta invece di finire. Riscriverle non cambierebbe
                    # nulla ma costerebbe una richiesta per ogni pagina fino
                    # al tetto.
                    break
                nuovi, cambiati = aggiorna_annunci(
                    session, schede, geo_code, marche, ora=ora
                )
                esito.nuovi += nuovi
                esito.prezzi_cambiati += cambiati
                visti.update(s.ref for s in schede)
        except BlockedError:
            # Un blocco su un concessionario non deve costare gli altri: si
            # registra e si prosegue. Gli annunci non visti restano attivi,
            # perche' non averli letti non e' una prova che siano spariti --
            # per questo si esce prima di arrivare a candidati_spariti qui
            # sotto, che per questo concessionario non viene proprio chiamato.
            logger.warning("Spoticar: bloccati sul concessionario %s", geo_code)
            esito.bloccati += 1
            session.rollback()
            if breaker.registra_blocco():
                # La transizione che apre l'interruttore: nessuna pausa, ci
                # si ferma e basta. Un'attesa qui allungherebbe solo la
                # chiusura di un giro gia' deciso.
                esito.interrotto_da_blocchi = True
                _segnala_apertura_interruttore(breaker, "sulle pagine di lista dei concessionari")
                break
            # Sotto soglia: un blocco isolato non deve cascare subito
            # nell'interruttore. Si attende (vedi PAUSA_DOPO_BLOCCO_SECONDI)
            # e si riprova con il concessionario successivo.
            sleep_fn(PAUSA_DOPO_BLOCCO_SECONDI)
            continue
        except (httpx.HTTPStatusError, httpx.TransportError):
            # client.get() alza BlockedError solo su 403/429 (vedi
            # http_client.py, BLOCK_STATUS_CODES): qualunque altro status
            # diverso da 2xx (un 500, per esempio) alza invece
            # httpx.HTTPStatusError, e un timeout o una connessione caduta
            # alzano httpx.TransportError -- un fratello, non una
            # sottoclasse, di HTTPStatusError, quindi va intercettato a
            # parte. Senza questo ramo, uno solo di questi errori su UN
            # concessionario risalirebbe fuori da esegui_giro e fermerebbe
            # l'intero giro: ogni concessionario successivo mai visitato,
            # la coda di dettaglio mai raggiunta -- esattamente il guasto
            # che sul lato AutoScout24 e' costato sei scansioni di marca in
            # due giorni, una da 28.394 annunci.
            #
            # Contatore separato da `bloccati`: un blocco (403/429, il sito
            # ci ha riconosciuti) e un errore del server (500, un timeout)
            # sono eventi diversi, e l'operatore che legge l'esito del giro
            # deve poter distinguere quale dei due sta succedendo invece di
            # vederli confusi in un solo numero.
            logger.warning("Spoticar: errore sul concessionario %s", geo_code)
            esito.falliti += 1
            session.rollback()
            continue

        esito.concessionari += 1
        # Segna quando le pagine di lista di QUESTO concessionario sono state
        # lette per l'ultima volta: e' cio' su cui si ordina la selezione qui
        # sopra, il meccanismo che fa ruotare il tetto per giro su tutta la
        # rete. Impostato solo qui, non nel ramo bloccato/fallito sopra: un
        # concessionario non raggiunto deve restare in cima alla coda (poco
        # o mai visitato) cosi' che il giro successivo lo ritenti presto,
        # invece di aspettare un giro intero di round-robin.
        riga_concessionario = session.get(SpoticarDealer, geo_code)
        if riga_concessionario is not None:
            riga_concessionario.last_listed_at = ora
        # Il terzo ciclo della funzione, isolato come gli altri due. Oggi
        # conferma_sparizione assorbe da sola blocchi, errori di stato e
        # errori di trasporto, quindi qui non dovrebbe risalire nulla: ma se
        # un domani smettesse di farlo, senza questa rete un solo timeout
        # mentre si controlla una sparizione costerebbe di nuovo ogni
        # concessionario successivo e l'intera coda di dettaglio. Non guardare
        # non e' una prova di assenza: gli annunci di questo concessionario
        # restano attivi e si riprovano al giro dopo.
        try:
            for ref in candidati_spariti(session, geo_code, visti):
                riga = session.get(SpoticarListing, ref)
                # conferma_sparizione assorbe da sola il BlockedError e lo
                # registra sull'interruttore: l'unico modo di sapere qui che
                # c'e' stato un blocco e' guardare se il conteggio dei
                # consecutivi e' cresciuto. Senza questo, `bloccati` restava a
                # zero anche in un giro fermato dai blocchi -- e la riga di
                # registro diceva "giro_interrotto_da_blocchi: true,
                # bloccati: 0", cioe' toglieva all'operatore proprio la serie
                # storica su cui si distingue un blocco del sito da un errore
                # del server (vedi l'intestazione di scripts/spoticar-giro.sh).
                consecutivi_prima = breaker.consecutivi
                if riga and conferma_sparizione(client, riga.url, ref, breaker=breaker):
                    marca_sparito(session, ref, ora=ora)
                    esito.spariti += 1
                if breaker.consecutivi > consecutivi_prima:
                    esito.bloccati += 1
                if breaker.scattato:
                    # conferma_sparizione assorbe da sola il BlockedError
                    # (vedi il suo commento): l'unico modo di sapere qui che
                    # ha appena registrato un blocco e' guardare lo stato
                    # dell'interruttore dopo la chiamata, non un'eccezione.
                    break
                if breaker.consecutivi > 0:
                    # L'ultima conferma controllata e' stata un blocco (non
                    # ancora abbastanza per far scattare l'interruttore): si
                    # attende prima del prossimo candidato, stessa logica del
                    # ciclo di lista sopra.
                    sleep_fn(PAUSA_DOPO_BLOCCO_SECONDI)
        except BlockedError:
            # Non dovrebbe arrivare qui (conferma_sparizione lo assorbe), ma
            # se ci arriva e' un blocco e va contato come tale: `bloccati` e
            # `falliti` esistono per non confondere il sito che ci riconosce
            # con il server che sbaglia.
            logger.warning(
                "Spoticar: blocco durante il controllo delle sparizioni del "
                "concessionario %s", geo_code,
            )
            esito.bloccati += 1
            session.rollback()
            continue
        except (httpx.HTTPStatusError, httpx.TransportError):
            logger.warning(
                "Spoticar: errore durante il controllo delle sparizioni del "
                "concessionario %s", geo_code,
            )
            esito.falliti += 1
            session.rollback()
            continue
        session.commit()
        if breaker.scattato:
            # Cio' che questo concessionario ha scritto resta (commit appena
            # fatto): e' solo il resto del giro -- gli altri concessionari,
            # la coda di dettaglio -- che non deve piu' partire.
            esito.interrotto_da_blocchi = True
            _segnala_apertura_interruttore(breaker, "durante il controllo delle sparizioni")
            break

    # Calcolato DOPO il ciclo, non prima: un giro interrotto a meta' (per
    # l'interruttore, o perche' i concessionari sono stati bloccati uno a uno)
    # lascia indietro anche parte dei selezionati, non solo i non selezionati.
    # Calcolandolo prima, un giro che ne aveva scelti 115 e ne ha finiti 40
    # riferiva 575 rimanenti quando ne restavano 650 -- un giro parziale che
    # si legge come un giro completo, la stessa confusione ("recupero
    # completo" nel log mentre 2.356 auto restavano non arricchite) gia'
    # costata cara lato AutoScout24. Si sottraggono i concessionari DAVVERO
    # completati (`esito.concessionari`), che sono gli unici a cui e' stato
    # scritto `last_listed_at` e quindi gli unici che il giro successivo non
    # ritentera' per primi.
    esito.concessionari_rimanenti = max(
        0, esito.concessionari_totali_attivi - esito.concessionari
    )

    if breaker.scattato:
        logger.warning("Spoticar: coda di dettaglio saltata, interruttore gia' aperto")
    else:
        da_arricchire = annunci_da_arricchire(session, tetto=tetto_dettaglio)
        for letti, ref in enumerate(da_arricchire, 1):
            riga = session.get(SpoticarListing, ref)
            if riga is None:
                continue
            try:
                risposta = client.get(_url_assoluto(riga.url))
                breaker.registra_successo()
            except BlockedError:
                # Contato qui come nei due cicli sopra: un giro fermato sulla
                # coda di dettaglio deve dire quanti blocchi ha incassato, non
                # solo che si e' fermato.
                esito.bloccati += 1
                if breaker.registra_blocco():
                    esito.interrotto_da_blocchi = True
                    _segnala_apertura_interruttore(breaker, "sulla coda di dettaglio")
                    break
                sleep_fn(PAUSA_DOPO_BLOCCO_SECONDI)
                continue
            except (httpx.HTTPStatusError, httpx.TransportError):
                continue
            if applica_dettaglio(session, ref, estrai_dettaglio(risposta.text), ora=ora):
                # Contati solo gli annunci davvero arricchiti, non le pagine
                # lette: una scheda scartata come vuota lascia `detail_scraped`
                # a falso e resta in coda, quindi contarla farebbe sembrare
                # smaltito un arretrato che non si e' mosso.
                esito.arricchiti += 1
            # Commit periodico: vedi COMMIT_OGNI. Il costo di una transazione
            # aperta per ore non lo paga solo questo giro, lo paga tutto il
            # database.
            if letti % COMMIT_OGNI == 0:
                session.commit()
    session.commit()

    return esito


# Ogni quanti concessionari nuovi si fa commit dentro il ciclo della rete. Al
# primo giro il ciclo fa 690 richieste, da 40 a 90 minuti: con un solo commit
# alla fine, un errore al concessionario 689 butterebbe via gli altri 688 e il
# giro dopo li rifarebbe tutti da capo. Costante separata da COMMIT_OGNI (la
# fase di dettaglio, che ha un budget di tempo diverso, fino a qualche ora e
# mezza): le due fasi non devono condividere un numero per il solo fatto di
# chiamarsi allo stesso modo.
COMMIT_OGNI_RETE = 50


@dataclass
class RisultatoRete:
    nuovi: int = 0
    falliti: int = 0
    disattivati: int = 0
    interrotto_da_blocchi: bool = False


def aggiorna_rete(
    session: Session,
    client: ClientSpoticar,
    *,
    ora: dt.datetime,
    commit_ogni: int = COMMIT_OGNI_RETE,
    breaker: InterruttoreBlocchi | None = None,
) -> RisultatoRete:
    """Legge la sitemap dei concessionari e aggiorna spoticar_dealers.

    Spostato qui da scripts/spoticar-giro.py, dove viveva come codice di
    modulo eseguito all'import: non richiamabile da un test, quindi non
    testabile. L'incidente del 05/09/2026 -- un blocco presto in QUESTO
    ciclo, poi altri 685 concessionari tentati e falliti uno per uno per 66
    minuti -- e' successo esattamente qui, e senza una funzione richiamabile
    non si poteva scrivere una prova che fallisse prima della correzione.

    Dal 05/09/2026 il roster nasce dalla SOLA sitemap: un concessionario
    nuovo si inserisce con solo geo_code, url e le date, senza aprire la sua
    pagina. Tutta la sua anagrafica -- nome, citta', CAP e anche le
    coordinate -- arriva gratis dai due blocchi JSON di qualunque scheda di
    dettaglio di quel concessionario (vedi applica_dettaglio in questo stesso
    modulo). NIENTE si perde rinunciando alle pagine dei concessionari.

    Fino al 05/09/2026 questa funzione teneva anche un "rivolo" di venti
    pagine di concessionario a giro per le coordinate, credute l'unica cosa
    persa. Erano invece nello stesso blocco Drupal della scheda di dettaglio
    da cui si legge gia' voRefbase (fixture del progetto,
    tests/fixtures/spoticar/dettaglio.html): il rivolo e' stato tolto, e con
    lui l'ULTIMA classe di richieste per-concessionario del giro. Questa
    funzione fa ora esattamente UNA richiesta HTTP, la sitemap.

    L'interruttore (vedi `breaker`) riceve l'esito di quella richiesta: e'
    condiviso con il resto del giro (vedi scripts/spoticar-giro.py), quindi
    un blocco qui conta gia' verso la soglia invece di lasciare che la fase
    successiva riscopra da capo un sito che ci ha appena respinti.
    """
    if breaker is None:
        breaker = InterruttoreBlocchi()
    esito = RisultatoRete()

    try:
        url_rete = estrai_url_concessionari(client.get(SITEMAP_CONCESSIONARI).text)
        breaker.registra_successo()
    except BlockedError:
        # Senza sitemap non si aggiorna la rete, ma il resto del giro (liste,
        # sparizioni, dettagli, accoppiamento) lavora sui concessionari gia'
        # a database e non ha motivo di saltare.
        url_rete = []
        esito.falliti += 1
        if breaker.registra_blocco():
            esito.interrotto_da_blocchi = True
            _segnala_apertura_interruttore(breaker, "sulla sitemap dei concessionari")
    except (httpx.HTTPStatusError, httpx.TransportError):
        # Un 500 o un timeout non e' un blocco: non tocca l'interruttore.
        url_rete = []
        esito.falliti += 1

    # Un URL il cui codice geografico non si estrae conta come fallimento:
    # senza contarlo, un elenco letto a meta' passerebbe per completo e la
    # disattivazione qui sotto spegnerebbe in silenzio i concessionari non
    # riconosciuti.
    coppie_rete, illeggibili = concessionari_dalla_sitemap(url_rete)
    esito.falliti += illeggibili

    geo_visti: set[str] = set()
    for i, (geo, url) in enumerate(coppie_rete, 1):
        geo_visti.add(geo)
        riga = session.get(SpoticarDealer, geo)
        if riga is not None:
            riga.last_seen_at = ora
            riga.active = True
        else:
            # Nessuna richiesta HTTP: l'unico dato certo a questo punto e'
            # il codice geografico e l'URL che la sitemap dichiara. Il resto
            # arriva da altrove (vedi la docstring sopra).
            session.add(
                SpoticarDealer(
                    geo_code=geo, url=url,
                    first_seen_at=ora, last_seen_at=ora, active=True,
                )
            )
            esito.nuovi += 1
        if i % commit_ogni == 0:
            session.commit()
    session.commit()

    # I concessionari spariti dalla sitemap si disattivano, ma SOLO se il
    # giro della rete e' andato a buon fine per intero (sitemap letta, zero
    # fallimenti): su un elenco parziale si disattiverebbero in silenzio
    # punti vendita vivi, che poi smetterebbero di essere visitati e i cui
    # annunci resterebbero congelati per sempre.
    if url_rete and esito.falliti == 0:
        for riga in session.query(SpoticarDealer).filter(SpoticarDealer.active.is_(True)):
            if riga.geo_code not in geo_visti:
                riga.active = False
                esito.disattivati += 1
        session.commit()

    return esito
