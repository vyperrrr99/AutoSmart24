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
