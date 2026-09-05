from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass
from typing import Callable, Iterable

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from autosmart24.db.models import SpoticarDealer, SpoticarListing, SpoticarPriceHistory
from autosmart24.scraping.http_client import BlockedError, RateLimitedClient
from autosmart24.spoticar.client import BASE_URL
from autosmart24.spoticar.dettaglio import SchedaDettaglio, estrai_dettaglio
from autosmart24.spoticar.lista import (
    SchedaLista, estrai_marche_dichiarate, estrai_schede, separa_marca_modello,
)
from autosmart24.spoticar.rete import (
    SITEMAP_CONCESSIONARI, concessionari_dalla_sitemap, estrai_concessionario,
    estrai_url_concessionari,
)

logger = logging.getLogger(__name__)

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

# Quanto attendere dopo UN blocco prima di riprovare, cosi' che un blocco
# isolato non si trasformi subito in una sequenza che fa scattare
# l'interruttore sopra.
#
# Misurato il 05/09/2026: un blocco osservato su spoticar.it non e'
# permanente, si libera da solo dopo un certo tempo (in un esperimento
# successivo allo stesso blocco, 24 richieste consecutive a URL distinti sono
# tutte tornate 200 dopo un'attesa). Quella prova pero' non ha misurato QUANTO
# tempo di pausa serva a liberare il blocco, solo che una pausa aiuta: i tre
# minuti qui sotto sono scelti per stare dentro "qualche minuto", non
# calibrati su un numero osservato. Se un giro futuro registra quanti minuti
# servono davvero, questo valore va aggiornato con quella misura, non con
# un'altra supposizione.
PAUSA_DOPO_BLOCCO_SECONDI = 180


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
# Alla prima esecuzione la coda contiene tutto lo stock (circa 16.200 auto):
# senza tetto il primo giro durerebbe un giorno intero. Con 2.000 a giro
# l'arretrato iniziale si smaltisce in circa otto notti, e da li' in poi la
# coda contiene solo gli arrivi nuovi e il tetto non morde piu'.
#
# Va tarato misurando la durata del primo giro, come si e' fatto per
# DETAIL_PAGES_PER_RUN su AutoScout24.
DETTAGLIO_PER_GIRO = 2000

# Ogni quante scritture si fa commit dentro una fase lunga.
#
# La fase di dettaglio legge fino a 2.000 pagine a 3-8 secondi l'una: da una
# a quattro ore e mezza. Con un solo commit alla fine, su Postgres quella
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
    `dealer_name`/`dealer_city`/`dealer_zip`, che SpoticarListing non ha
    come colonne e che quindi finiscono nel vuoto). Se il guardiano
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


def _marche_del_giro(client: RateLimitedClient) -> list[str]:
    """L'elenco delle marche dichiarate dalla ricerca globale, una volta a giro.

    Restituisce una lista vuota se la pagina non si e' potuta leggere O se il
    pannello e' troppo corto per essere credibile (vedi MARCHE_MINIME): un
    elenco mutilato fa piu' danno di un elenco assente, perche' passa i
    controlli e poi riscrive marca e modello di tutte le marche che gli
    mancano. E' il chiamante a decidere cosa farne, e la decisione non e'
    "proseguire come se niente fosse" -- vedi esegui_giro.
    """
    try:
        risposta = client.get(f"{BASE_URL}{PERCORSO_RICERCA}")
    except (BlockedError, httpx.HTTPStatusError, httpx.TransportError):
        logger.warning("Spoticar: pannello delle faccette non raggiungibile")
        return []
    marche = estrai_marche_dichiarate(risposta.text)
    if len(marche) < MARCHE_MINIME:
        logger.warning(
            "Spoticar: il pannello delle faccette dichiara %d marche, meno "
            "delle %d minime: trattato come illeggibile",
            len(marche), MARCHE_MINIME,
        )
        return []
    return marche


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
        # Nome, citta' e CAP arrivano gratis dal dataLayer di QUALUNQUE
        # scheda di dettaglio del concessionario (edealerName/City/
        # PostalCode): con il roster che ora nasce dalla sola sitemap (vedi
        # aggiorna_rete), un concessionario nuovo non ha piu' questi tre
        # campi finche' non arriva qui. Scritto PRIMA del controllo sul
        # dettaglio vuoto sotto: l'anagrafica del concessionario non dipende
        # da quanto la scheda dice sull'auto in se'.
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
    client: RateLimitedClient, url: str, ref: str,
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
    # Quanti concessionari attivi esistono in tutto, e quanti ne ha scelti
    # questo giro prima ancora di provare a contattarli (il tetto puo'
    # sceglierne meno del totale, vedi TETTO_CONCESSIONARI_PER_GIRO). La
    # differenza fra i due e' quanto resta per i giri successivi: deve finire
    # nella riga JSON di stato, altrimenti un giro parziale si legge come un
    # giro completo -- la stessa confusione ("recupero completo" nel log
    # mentre 2.356 auto restavano non arricchite) gia' costata cara lato
    # AutoScout24, qui raggiunta da un'altra porta.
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


def esegui_giro(
    session: Session,
    client: RateLimitedClient,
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
    marche = _marche_del_giro(client)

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
    esito.concessionari_rimanenti = max(
        0, esito.concessionari_totali_attivi - esito.concessionari_selezionati
    )

    for geo_code in concessionari:
        # Azzerato a ogni concessionario: se sopravvivesse al giro successivo,
        # gli annunci del concessionario precedente sembrerebbero "visti"
        # anche per quello nuovo, e candidati_spariti (che filtra per
        # geo_code) non ne risentirebbe -- ma e' comunque lo stato sbagliato
        # da portarsi dietro, ed e' piu' facile sbagliare un domani se resta
        # in giro.
        visti: set[str] = set()
        try:
            for pagina in range(1, PAGINE_MASSIME_PER_CONCESSIONARIO + 1):
                url = f"{BASE_URL}/trova-veicoli-usati/{geo_code}"
                if pagina > 1:
                    url = f"{url}?page={pagina}"
                risposta = client.get(url)
                breaker.registra_successo()
                esito.pagine += 1
                schede = estrai_schede(risposta.text)
                if not schede:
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
                if riga and conferma_sparizione(client, riga.url, ref, breaker=breaker):
                    marca_sparito(session, ref, ora=ora)
                    esito.spariti += 1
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
        except (BlockedError, httpx.HTTPStatusError, httpx.TransportError):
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


# Quante pagine di concessionario si leggono al massimo a giro per recuperare
# le coordinate (vedi sotto). Non e' una misura su Spoticar -- il blocco del
# 05/09/2026 impedisce di rimisurare adesso senza rischiare di riattivarlo --
# e' la cifra decisa con l'utente (docs/FOLLOW-UP.md, "Meno richieste"): con
# 690 concessionari nella rete (sitemap_35.xml, misurato il 04/09/2026, vedi
# rete.py) e mai piu' di venti richieste a giro, l'intera rete si rivede in
# circa 690/20 = 35 giri -- con sei giri al giorno, meno di sei giorni per il
# primo passaggio completo, e da li' in poi solo i concessionari nuovi
# restano davvero senza coordinate per un po'. Nessuna raffica, mai.
CONCESSIONARI_COORDINATE_PER_GIRO = 20


@dataclass
class RisultatoRete:
    nuovi: int = 0
    falliti: int = 0
    disattivati: int = 0
    # Quanti concessionari hanno ricevuto latitudine/longitudine dal rivolo
    # di questo giro (vedi CONCESSIONARI_COORDINATE_PER_GIRO). Separato da
    # `nuovi`: un concessionario puo' essere geolocalizzato in un giro
    # diverso da quello in cui e' comparso.
    coordinate_aggiornate: int = 0
    interrotto_da_blocchi: bool = False


def aggiorna_rete(
    session: Session,
    client: RateLimitedClient,
    *,
    ora: dt.datetime,
    commit_ogni: int = COMMIT_OGNI_RETE,
    tetto_coordinate: int = CONCESSIONARI_COORDINATE_PER_GIRO,
    breaker: InterruttoreBlocchi | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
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
    pagina. Nome, citta' e CAP arrivano gratis dal dataLayer di qualunque
    scheda di dettaglio di quel concessionario (vedi applica_dettaglio in
    questo stesso modulo); le uniche informazioni davvero perse sono le
    coordinate, recuperate qui sotto a rivolo (vedi `tetto_coordinate`) invece
    che con una richiesta per ognuno dei 690 -- e' esattamente li' che il
    round del 05/09/2026 e' caduto.

    L'interruttore (vedi `breaker`) copre solo il rivolo delle coordinate,
    non la lettura della sitemap (una sola richiesta, non un ciclo) ne' la
    creazione del roster (pura scrittura a database, nessuna rete).
    """
    if breaker is None:
        breaker = InterruttoreBlocchi()
    esito = RisultatoRete()

    try:
        url_rete = estrai_url_concessionari(client.get(SITEMAP_CONCESSIONARI).text)
    except (BlockedError, httpx.HTTPStatusError, httpx.TransportError):
        # Senza sitemap non si aggiorna la rete, ma il resto del giro (liste,
        # sparizioni, dettagli, accoppiamento) lavora sui concessionari gia'
        # a database e non ha motivo di saltare.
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

    # Il rivolo delle coordinate: fino a `tetto_coordinate` concessionari
    # ancora senza latitudine, i piu' vecchi (per prima comparsa) per primi,
    # cosi' che in un mese l'intera rete si riempia senza mai una raffica
    # (vedi il commento su CONCESSIONARI_COORDINATE_PER_GIRO).
    da_geolocalizzare = session.execute(
        select(SpoticarDealer.geo_code, SpoticarDealer.url)
        .where(SpoticarDealer.active.is_(True), SpoticarDealer.latitude.is_(None))
        .order_by(SpoticarDealer.first_seen_at.asc(), SpoticarDealer.geo_code.asc())
        .limit(tetto_coordinate)
    ).all()
    for geo, url in da_geolocalizzare:
        if not url:
            continue
        try:
            c = estrai_concessionario(client.get(url).text, url)
            breaker.registra_successo()
        except BlockedError:
            # Un blocco su un concessionario non deve costare gli altri, ma
            # non conta come `falliti`: quel contatore governa se disattivare
            # i concessionari spariti dalla sitemap qui sopra, e il rivolo
            # delle coordinate non ha niente a che fare con quella domanda.
            if breaker.registra_blocco():
                esito.interrotto_da_blocchi = True
                _segnala_apertura_interruttore(breaker, "sul rivolo delle coordinate")
                break
            sleep_fn(PAUSA_DOPO_BLOCCO_SECONDI)
            continue
        except (httpx.HTTPStatusError, httpx.TransportError):
            continue
        concessionario = session.get(SpoticarDealer, geo)
        if concessionario is None:
            continue
        concessionario.latitude = c.latitude
        concessionario.longitude = c.longitude
        # Gia' che si e' aperta la pagina, si riempiono anche nome/citta'/CAP
        # se ancora mancanti -- stessa regola "solo se privo" usata in
        # applica_dettaglio, per non sovrascrivere un dato gia' buono.
        if concessionario.name is None and c.name:
            concessionario.name = c.name
        if concessionario.city is None and c.city:
            concessionario.city = c.city
        if concessionario.zip_code is None and c.zip_code:
            concessionario.zip_code = c.zip_code
        esito.coordinate_aggiornate += 1
    session.commit()

    return esito
