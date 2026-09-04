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
    """Minuscolo, senza accenti, senza punteggiatura, spazi ridotti a uno solo.

    La garanzia e' solo questa: "Citroën" e "CITROEN" diventano la stessa
    stringa. La funzione non inserisce ne' toglie separatori, quindi non
    unifica una grafia spaziata da una attaccata: "DS 3" e "DS3" restano
    diversi apposta -- vedi il commento sotto.
    """
    if not testo:
        return ""
    piatto = unicodedata.normalize("NFKD", testo)
    piatto = "".join(c for c in piatto if not unicodedata.combining(c))
    return " ".join(_NON_ALFANUM.sub(" ", piatto.lower()).split())


# Misurato sui dati reali, non ipotizzato: i marchi Stellantis (Fiat,
# Peugeot, Citroen, Jeep, Opel -- circa 10.500 delle 16.198 auto Spoticar)
# nominano i modelli allo stesso modo sui due siti, percio' la passata larga
# funziona per il grosso del parco senza bisogno di altro. I marchi con
# tassonomie divergenti non passeranno mai da qui, e allargare la regex non
# li salverebbe: AutoScout24 chiama una Mercedes "200"/"220"/"250" dove
# Spoticar scrive "classe-a"/"cla"/"glb"/"glc", e DS e' incoerente perfino al
# suo interno ("ds-3", "ds7", "ds-ndeg4"). Nessuna normalizzazione di
# punteggiatura o spazi collega "220" a "classe-a". Recuperare questi casi e'
# compito della passata stretta dentro un concessionario gia' mappato, non
# di questa funzione.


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

    # Indicizzato su tutti i method, non solo "larga": la passata stretta
    # (task 10) puo' aver gia' accoppiato la stessa coppia con una tolleranza
    # sul km. Filtrare qui su method=="larga" farebbe nascere una seconda riga
    # per la stessa coppia non appena i due km tornassero in accordo esatto --
    # SpoticarMatch non ha un vincolo di unicita' su (spoticar_ref,
    # listing_id) che lo impedirebbe a livello di database.
    esistenti = {
        (m.spoticar_ref, m.listing_id): m
        for m in session.execute(select(SpoticarMatch)).scalars()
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
            if esistente.method == "stretta":
                # Una chiave esatta e' un'evidenza piu' forte di una
                # tolleranza sul km: la coppia sale di metodo invece di
                # restare marcata come stretta, e non genera una riga in piu'.
                esistente.method = "larga"
                esistente.confidence = CONFIDENZA_LARGA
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
