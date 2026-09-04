from __future__ import annotations

import datetime as dt
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import SpoticarListing, SpoticarPriceHistory
from autosmart24.spoticar.dettaglio import SchedaDettaglio
from autosmart24.spoticar.lista import SchedaLista, separa_marca_modello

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


def _dettaglio_vuoto(dettaglio: SchedaDettaglio) -> bool:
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
        dettaglio.dealer_geo_code,
    )
    return not any(altri_campi)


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
) -> None:
    """Scrive una scheda di dettaglio gia' estratta sull'annuncio corrispondente.

    Se la pagina non ha restituito nulla di riconoscibile non si tocca
    `detail_scraped`: altrimenti l'annuncio uscirebbe dalla coda per sempre
    con i campi vuoti, ed e' esattamente cosi' che sul lato AutoScout24 2.356
    auto sono rimaste per sempre non arricchite mentre il log segnava
    "recupero completo" ogni giorno.
    """
    riga = session.get(SpoticarListing, ref)
    if riga is None:
        return

    riga.last_checked_at = ora

    if _dettaglio_vuoto(dettaglio):
        return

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
    if dettaglio.dealer_geo_code:
        riga.dealer_geo_code = dettaglio.dealer_geo_code
    riga.detail_scraped = True
