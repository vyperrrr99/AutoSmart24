"""Counts a car once when several seller identities publish it.

Autohero exposes one catalogue through nine AutoScout seller ids. A single BMW
X1 at 63,415 km and 18,999 EUR appears nine times, once per id and never twice
on the same one; of its 12,798 listings, 9,834 are excess copies. Left alone
the seller looks four times its real size, its pricing votes nine times in
every median, and selling one car reads as nine sales.

Deduplication happens ONLY inside a network listed in
`config/reti-venditori.yaml`. That file is curated rather than derived because
a wrong merge raises no error: it erases real stock from the statistics and
leaves a plausible number in its place. Seven unrelated dealers trade as
"City Car" in seven provinces, and any rule keyed on the name would have
merged them.

The registry is proposed by the monthly detector and decided by a human. It
also records the pairs that were examined and rejected, so a false positive is
not reconsidered every month.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import Listing
from autosmart24 import stato
from autosmart24.stato import cambia_stato
from autosmart24.identita import codici_discordi, gemelli_esatti, stessa_meccanica

DEFAULT_REGISTRY = Path("/app/config/reti-venditori.yaml")


@dataclass
class SellerNetworks:
    networks: list[list[int]] = field(default_factory=list)
    rejected: list[tuple[int, int]] = field(default_factory=list)
    # Le reti (per posizione in `networks`) che danno a ogni account un codice
    # di magazzino suo, come Autohero. Le altre usano lo stesso codice su tutti
    # gli account -- vedi misura_codici.
    codici_per_account: set[int] = field(default_factory=set)
    _index: dict[int, int] = field(init=False, default_factory=dict)
    _rejected: set[tuple[int, int]] = field(init=False, default_factory=set)

    def __post_init__(self) -> None:
        for n, members in enumerate(self.networks):
            for dealer_id in members:
                self._index[int(dealer_id)] = n
        for a, b in self.rejected:
            self._rejected.add((int(a), int(b)))
            self._rejected.add((int(b), int(a)))

    @classmethod
    def load(cls, path: Path | str = DEFAULT_REGISTRY) -> "SellerNetworks":
        import yaml

        p = Path(path)
        if not p.exists():
            # An absent registry means "no networks known", not a crash: the
            # scraper must keep running without it.
            return cls()
        data = yaml.safe_load(p.read_text()) or {}
        return cls(
            networks=[list(entry["id"]) for entry in (data.get("reti") or [])],
            rejected=[tuple(pair) for pair in (data.get("scartate") or [])],
        )

    def group_of(self, dealer_id: int | None) -> int | None:
        return self._index.get(dealer_id) if dealer_id is not None else None

    def is_rejected(self, a: int, b: int) -> bool:
        return (int(a), int(b)) in self._rejected

    def codice_confrontabile(self, a: int | None, b: int | None) -> bool:
        """Se due codici di magazzino diversi su questi due account vogliono
        dire due auto diverse."""
        if a == b:
            return True
        rete = self.group_of(a)
        return rete is not None and rete == self.group_of(b) and rete not in self.codici_per_account


# Sotto queste copie misurate una rete resta fra quelle che condividono il
# codice: nel dubbio il codice diverso tiene distinte due auto, cioe' lascia la
# vendita.
MIN_COPIE_PER_MISURA = 5


def misura_codici(session: Session, networks: SellerNetworks) -> set[int]:
    """Trova le reti che danno un codice di magazzino per account; le scrive in
    networks.codici_per_account e le restituisce.

    Misurato il 30/10/2026 sulle copie che deduplicate_networks collega (stessi
    km e stesso prezzo su due account): Autohero non ha un codice uguale su
    10.358 copie, Sva, Secondlife, brumbrum e quasi tutte le altre reti lo hanno
    uguale nel 95-100% dei casi. Per queste un codice diverso e' un'auto
    diversa anche fra account diversi; averlo ignorato ha tolto vendite vere.
    Si misura ogni notte invece di scriverlo nel registro, perche' una rete
    nuova arriva ogni mese.
    """
    if not networks.networks:
        return set()
    known = [d for group in networks.networks for d in group]
    copia = Listing.__table__.alias("copia")
    originale = Listing.__table__.alias("originale")
    righe = session.execute(
        select(copia.c.id, copia.c.dealer_id, copia.c.cross_reference_id,
               originale.c.id, originale.c.cross_reference_id)
        .join(originale, originale.c.id == copia.c.duplicate_of)
        .where(
            copia.c.status == "active",
            copia.c.dealer_id.in_(known),
            copia.c.dealer_id != originale.c.dealer_id,
            copia.c.cross_reference_id.is_not(None),
            originale.c.cross_reference_id.is_not(None),
        )
    ).all()
    uguali: dict[int, int] = defaultdict(int)
    totali: dict[int, int] = defaultdict(int)
    for id_copia, dealer_id, codice, id_originale, codice_originale in righe:
        # Un riferimento uguale all'id dell'annuncio non e' un codice.
        if codice == id_copia or codice_originale == id_originale:
            continue
        rete = networks.group_of(dealer_id)
        totali[rete] += 1
        uguali[rete] += codice == codice_originale
    per_account = {
        rete for rete, n in totali.items()
        if n >= MIN_COPIE_PER_MISURA and uguali[rete] < n / 2
    }
    networks.codici_per_account = per_account
    return per_account


def _fingerprint(row: Listing) -> tuple:
    """Price is included deliberately.

    Two copies whose prices briefly diverge are counted twice for a day, which
    is a smaller error than merging two genuinely different cars -- that one
    cannot be detected afterwards, because the merged row looks ordinary.
    """
    return (
        row.brand,
        row.model,
        row.first_registration.year if row.first_registration else None,
        row.fuel,
        row.drive_train,
        row.mileage_km,
        row.price,
    )


# Misurato il 07/11/2026: 115 annunci marcati come copia erano comparsi piu' di
# 12 ore dopo che l'originale e tutte le sue copie erano spariti, 90 sullo
# stesso account. Due concessionari ripubblicano le stesse auto ogni due
# settimane, e ogni ripubblicazione diventava una copia del primo annuncio: la
# catena si spezzava, e l'auto risultava venduta due volte o con i giorni
# contati dall'ultimo annuncio. Dodici ore come ANCORA_IN_VENDITA: nello stesso
# giro gli account di una rete si leggono a minuti di distanza.
STACCO_RIPUBBLICAZIONE = dt.timedelta(hours=12)


def deduplicate_networks(session: Session, networks: SellerNetworks) -> int:
    """Point every copy at one canonical listing. Returns copies marked.

    Only listings still on sale take part. A canonical that has disappeared is
    replaced by a surviving copy rather than keeping the group attached to a
    sold row -- otherwise a seller rotating its own catalogue would read as a
    sale every time.
    """
    if not networks.networks:
        return 0

    known = [d for group in networks.networks for d in group]
    rows = session.execute(
        select(Listing).where(
            Listing.status == "active",
            Listing.dealer_id.in_(known),
            Listing.mileage_km.is_not(None),
        )
    ).scalars().all()

    groups: dict[tuple, list[Listing]] = defaultdict(list)
    for row in rows:
        net = networks.group_of(row.dealer_id)
        if net is None:
            continue
        groups[(net, _fingerprint(row))].append(row)

    marked = 0
    for members in groups.values():
        # Oldest sighting wins: first_seen_at is when the car entered the
        # market, and every time-to-sell figure is measured from it. A copy
        # published later is a replica, not a new arrival.
        members.sort(key=lambda r: (r.first_seen_at, r.id))
        canonical, fine = None, None
        for row in members:
            # Una copia e' online insieme al suo originale. Un annuncio comparso
            # dopo che tutto il gruppo era sparito e' una ripubblicazione: il
            # vecchio resta "active" finche' non viene segnato venduto, e
            # intanto lo si vedeva qui -- vedi STACCO_RIPUBBLICAZIONE.
            if canonical is None or row.first_seen_at > fine + STACCO_RIPUBBLICAZIONE:
                canonical, fine = row, row.last_seen_at
                if row.duplicate_of is not None:
                    row.duplicate_of = None
                continue
            fine = max(fine, row.last_seen_at)
            if row.duplicate_of != canonical.id:
                row.duplicate_of = canonical.id
                marked += 1
    return marked


# Two copies are "sold together" when both disappear within two days. Twelve
# hours until 30/10/2026: the user pointed out that a second account of the
# network may take its copy down a day or two after the first.
SOLD_TOGETHER = dt.timedelta(hours=48)


def _codice(row: Listing) -> str | None:
    rif = row.cross_reference_id
    return rif if rif and rif != row.id else None


def _stessa_auto(networks: SellerNetworks, a: Listing, b: Listing) -> bool:
    """Codice di magazzino, poi km e prezzo, poi potenza e cambio: come
    _trova_successori."""
    ca, cb = _codice(a), _codice(b)
    if ca and cb and networks.codice_confrontabile(a.dealer_id, b.dealer_id):
        if codici_discordi(ca, cb, a.mileage_km, a.price, b.mileage_km, b.price):
            return False
        if ca == cb:
            return True
    if gemelli_esatti(a.mileage_km, a.price, b.mileage_km, b.price):
        return True
    return stessa_meccanica(b.fuel, a.power_cv, a.transmission, b.power_cv, b.transmission)


def collapse_twins_sold_together(session: Session, networks: SellerNetworks, since: dt.datetime) -> int:
    """When two accounts of a network sell one car in the same round, keep one
    sale. Returns the number of copies demoted.

    deduplicate_networks only links copies that sit in a nightly pass
    together, and before 05/08/2026 it did not run at all. Measured on
    28/10/2026: 8,620 pairs of identical cars on two accounts of one network,
    on sale at the same time and both counted as sold -- 7,196 of them in July
    and August. Price is not compared, unlike the nightly pass: two copies
    whose prices drifted apart are still one car once they vanish together.
    The oldest sighting keeps the sale, as the canonical does.
    """
    if not networks.networks:
        return 0
    known = [d for group in networks.networks for d in group]
    rows = session.execute(
        select(Listing).where(
            Listing.status == "sold",
            Listing.sold_at.is_not(None),
            Listing.sold_at >= since,
            Listing.duplicate_of.is_(None),
            Listing.dealer_id.in_(known),
            Listing.mileage_km > 0,
        )
    ).scalars().all()

    # A missing colour does not keep them apart (user decision, 29/10/2026):
    # the identical mileage already says they are one car.
    groups: dict[tuple, list[Listing]] = defaultdict(list)
    for row in rows:
        groups[(
            networks.group_of(row.dealer_id), row.brand, row.model, row.first_registration,
            row.fuel, row.mileage_km,
        )].append(row)

    demoted = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda r: (r.first_seen_at, r.id))
        kept: list[Listing] = []
        for row in members:
            canonical = next((
                c for c in kept
                if c.dealer_id != row.dealer_id
                and (c.body_color is None or row.body_color is None or c.body_color == row.body_color)
                and c.first_seen_at <= row.last_seen_at and row.first_seen_at <= c.last_seen_at
                and abs(c.sold_at - row.sold_at) < SOLD_TOGETHER
                and _stessa_auto(networks, c, row)
            ), None)
            if canonical is None:
                kept.append(row)
                continue
            row.duplicate_of = canonical.id
            cambia_stato(row, "removed", stato.RETI_GEMELLE)
            row.removal_reason = "duplicate_listing"
            row.sold_at = None
            demoted += 1
    session.flush()
    return demoted


def resolve_canonical(session: Session, listing_id: str, points_to: str | None) -> str | None:
    """Where a listing coming back on sale should point.

    Off sale, a copy keeps the duplicate_of it had then, and meanwhile its
    canonical may have become a copy itself. Back on sale it would point at a
    copy until the nightly pass, so the chain is followed to its end. A chain
    that leads back to the listing makes it the canonical.
    """
    seen = {listing_id}
    while points_to is not None:
        if points_to in seen:
            return None
        seen.add(points_to)
        target = session.get(Listing, points_to)
        if target is None or target.duplicate_of is None:
            return points_to
        points_to = target.duplicate_of
    return None


def collapse_duplicate_sales(session: Session, since: dt.datetime) -> int:
    """When copies of one car disappear together, keep one sale. Returns the
    number of copies demoted.

    Without this, Autohero selling a single car would add nine sales to the
    figure the BI is built on.
    """
    copies = session.execute(
        select(Listing).where(
            Listing.status == "sold",
            Listing.sold_at.is_not(None),
            Listing.sold_at >= since,
            Listing.duplicate_of.is_not(None),
        )
    ).scalars().all()

    for row in copies:
        cambia_stato(row, "removed", stato.RETI_VENDITE_DUPLICATE)
        row.removal_reason = "duplicate_listing"
        # The sale belongs to the canonical listing alone.
        row.sold_at = None
    return len(copies)
