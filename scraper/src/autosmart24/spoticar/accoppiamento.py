from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import Listing, SpoticarListing, SpoticarMatch

_NON_ALFANUM = re.compile(r"[^a-z0-9]+")

# La passata larga accoppia su una chiave esatta, quindi la confidenza e' alta
# ma non massima: resta il caso di due auto identiche nello stesso stato.
CONFIDENZA_LARGA = 0.9


def normalizza(testo: str | None) -> str:
    """Minuscolo, senza accenti, senza punteggiatura, spazi compressi.

    Serve perche' i due siti scrivono lo stesso modello in modi diversi:
    "Citroën C3" contro "Citroen C3", "DS 3 Crossback" contro "DS3 Crossback".
    """
    if not testo:
        return ""
    piatto = unicodedata.normalize("NFKD", testo)
    piatto = "".join(c for c in piatto if not unicodedata.combining(c))
    return " ".join(_NON_ALFANUM.sub(" ", piatto.lower()).split())


def _chiave(brand, model, first_registration, mileage_km):
    if first_registration is None or mileage_km is None:
        return None
    return (
        normalizza(brand),
        normalizza(model),
        first_registration.year,
        first_registration.month,
        mileage_km,
    )


def passata_larga(session: Session, *, ora: dt.datetime) -> int:
    """Accoppia ignorando il venditore, su marca+modello+mese+km esatto.

    Dove la chiave individua piu' di un'auto da un lato o dall'altro il match
    resta *sospeso*: scegliere a caso produrrebbe un dato plausibile e falso,
    che e' peggio di un dato mancante.
    """
    per_chiave_as24: dict[tuple, list[str]] = defaultdict(list)
    for riga in session.execute(
        select(
            Listing.id, Listing.brand, Listing.model,
            Listing.first_registration, Listing.mileage_km,
        ).where(Listing.status == "active")
    ):
        k = _chiave(riga.brand, riga.model, riga.first_registration, riga.mileage_km)
        if k:
            per_chiave_as24[k].append(riga.id)

    per_chiave_sp: dict[tuple, list[str]] = defaultdict(list)
    for riga in session.execute(
        select(
            SpoticarListing.ref, SpoticarListing.brand, SpoticarListing.model,
            SpoticarListing.first_registration, SpoticarListing.mileage_km,
        ).where(SpoticarListing.status == "active")
    ):
        k = _chiave(riga.brand, riga.model, riga.first_registration, riga.mileage_km)
        if k:
            per_chiave_sp[k].append(riga.ref)

    esistenti = {
        (m.spoticar_ref, m.listing_id): m
        for m in session.execute(
            select(SpoticarMatch).where(SpoticarMatch.method == "larga")
        ).scalars()
    }

    nuovi = 0
    for k, ref_list in per_chiave_sp.items():
        id_list = per_chiave_as24.get(k, [])
        # Uno e uno soltanto da ciascun lato: altrimenti e' ambiguo.
        if len(ref_list) != 1 or len(id_list) != 1:
            continue
        ref, listing_id = ref_list[0], id_list[0]
        esistente = esistenti.get((ref, listing_id))
        if esistente is not None:
            esistente.last_confirmed_at = ora
            esistente.broken_at = None
            continue
        session.add(
            SpoticarMatch(
                spoticar_ref=ref, listing_id=listing_id,
                method="larga", confidence=CONFIDENZA_LARGA,
                first_matched_at=ora, last_confirmed_at=ora,
            )
        )
        nuovi += 1

    # La sessione e' costruita con autoflush=False (vedi db/session.py):
    # senza un flush esplicito i nuovi SpoticarMatch restano pending e una
    # query fatta subito dopo da chi chiama non li vedrebbe.
    session.flush()
    return nuovi
