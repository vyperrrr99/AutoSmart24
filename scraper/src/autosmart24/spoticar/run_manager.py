from __future__ import annotations

import datetime as dt
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import SpoticarListing, SpoticarPriceHistory
from autosmart24.spoticar.lista import SchedaLista, separa_marca_modello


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

        if riga is None:
            riga = SpoticarListing(
                ref=scheda.ref,
                first_seen_at=ora,
                detail_scraped=False,
            )
            session.add(riga)
            nuovi += 1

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
                if precedente is not None and precedente != scheda.price:
                    cambiati += 1

    return nuovi, cambiati
