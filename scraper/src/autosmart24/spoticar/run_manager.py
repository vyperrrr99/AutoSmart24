from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Iterable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import SpoticarDealer, SpoticarListing, SpoticarPriceHistory
from autosmart24.scraping.http_client import BlockedError, RateLimitedClient
from autosmart24.spoticar.client import BASE_URL
from autosmart24.spoticar.dettaglio import SchedaDettaglio, estrai_dettaglio
from autosmart24.spoticar.lista import (
    SchedaLista, estrai_marche_dichiarate, estrai_schede, separa_marca_modello,
)

logger = logging.getLogger(__name__)

# Oltre questo numero di pagine per concessionario qualcosa non torna: il piu'
# grande della rete ne ha poche decine. Serve a non restare in un ciclo se il
# sito ripete la stessa pagina invece di finire.
PAGINE_MASSIME_PER_CONCESSIONARIO = 60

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


def conferma_sparizione(client: RateLimitedClient, url: str, ref: str) -> bool:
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
    """
    try:
        risposta = client.get(_url_assoluto(url), follow_redirects=False)
    except httpx.HTTPStatusError as exc:
        return exc.response.status_code in (404, 410)
    except (BlockedError, httpx.TransportError):
        # Un blocco non e' una sparizione: non si e' potuto guardare, non
        # vuol dire che non c'e' piu'. Si lascia l'annuncio attivo e si
        # ritenta al giro successivo. Vale identico per un timeout o una
        # connessione caduta: httpx.TransportError e' quello che il client
        # rilancia quando ha finito i tentativi, non e' parente di
        # HTTPStatusError e va intercettato a parte. Senza questo ramo un solo
        # timeout mentre si controlla una sparizione risaliva fuori da
        # esegui_giro e fermava il giro intero -- ogni concessionario
        # successivo mai visitato, la coda di dettaglio mai raggiunta.
        return False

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
    pagine: int = 0
    nuovi: int = 0
    prezzi_cambiati: int = 0
    spariti: int = 0
    arricchiti: int = 0
    bloccati: int = 0
    falliti: int = 0


def esegui_giro(
    session: Session,
    client: RateLimitedClient,
    *,
    ora: dt.datetime,
    tetto_dettaglio: int = DETTAGLIO_PER_GIRO,
) -> RisultatoGiro:
    """Un giro completo: liste, sparizioni, coda di dettaglio.

    L'ordine e' voluto: le liste popolano/aggiornano gli annunci, la ricerca
    degli spariti per concessionario legge lo stato appena scritto per quel
    giro, e la coda di dettaglio (che pesca da tutta la tabella, non da un
    concessionario) chiude il giro perche' non dipende da un ordine fra
    concessionari.
    """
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

    concessionari = list(
        session.execute(
            select(SpoticarDealer.geo_code).where(SpoticarDealer.active.is_(True))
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
                if riga and conferma_sparizione(client, riga.url, ref):
                    marca_sparito(session, ref, ora=ora)
                    esito.spariti += 1
        except (BlockedError, httpx.HTTPStatusError, httpx.TransportError):
            logger.warning(
                "Spoticar: errore durante il controllo delle sparizioni del "
                "concessionario %s", geo_code,
            )
            esito.falliti += 1
            session.rollback()
            continue
        session.commit()

    da_arricchire = annunci_da_arricchire(session, tetto=tetto_dettaglio)
    for letti, ref in enumerate(da_arricchire, 1):
        riga = session.get(SpoticarListing, ref)
        if riga is None:
            continue
        try:
            risposta = client.get(_url_assoluto(riga.url))
        except (BlockedError, httpx.HTTPStatusError, httpx.TransportError):
            continue
        if applica_dettaglio(session, ref, estrai_dettaglio(risposta.text), ora=ora):
            # Contati solo gli annunci davvero arricchiti, non le pagine
            # lette: una scheda scartata come vuota lascia `detail_scraped` a
            # falso e resta in coda, quindi contarla farebbe sembrare smaltito
            # un arretrato che non si e' mosso.
            esito.arricchiti += 1
        # Commit periodico: vedi COMMIT_OGNI. Il costo di una transazione
        # aperta per ore non lo paga solo questo giro, lo paga tutto il
        # database.
        if letti % COMMIT_OGNI == 0:
            session.commit()
    session.commit()

    return esito
