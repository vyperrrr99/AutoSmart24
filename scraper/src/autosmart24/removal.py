"""Separates disappearances that are sales from disappearances that are not.

A listing vanishing from the search results is the only evidence this project
has that a car sold. It is weak evidence, and three things imitate it:

* the dealer had the same car listed twice and dropped one copy;
* the dealer republished the ad under a new AutoScout id;
* the dealer shut for August and pulled the whole forecourt.

Measured on a week of live data: 5,366 of 26,536 disappearances -- one in five
-- had an identical car still on sale at the same dealer, and a single night
showed 50 dealers losing 100% of their stock at once.

Time-to-sell is the metric the BI is built on, so each of these left as a sale
is not noise around a true value: it is an invented event that drags the median
down. The rules here are therefore deliberately conservative. Every one of them
only ever REMOVES rows from the sold set, so being too eager destroys the
metric just as surely as leaving the false sales in -- which is why each rule
needs corroboration rather than a single suggestive signal.

Runs after a full round, not inside a brand sweep: the closure rule needs a
dealer's whole stock, and a dealer sells across brands that are swept hours
apart.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

from sqlalchemy import or_, select, update
from autosmart24 import stato
from autosmart24.stato import cambia_stato
from sqlalchemy.orm import Session

from autosmart24.db.models import Listing
from autosmart24.identita import codici_discordi, gemelli_esatti, stessa_meccanica
from autosmart24.networks import SellerNetworks

# A dealer must lose BOTH a meaningful number of cars AND most of its stock.
# Either alone is ordinary: a big dealer can sell eight cars in a good week,
# and a dealer with three cars can sell two.
CLOSURE_MIN_CARS = 5
CLOSURE_MIN_SHARE = 0.5


class RemovalReason:
    TWIN_ON_SALE = "twin_on_sale"
    REPUBLISHED = "republished"
    DEALER_CLOSURE = "dealer_closure"
    QUARANTINE_EXPIRED = "quarantine_expired"
    # A detail page that redirects to the model's list page instead of
    # answering 404/410 -- see scraping.detail_queue. Confirmed sold by
    # looks_removed, but never enriched (no dealer_id), so twin_on_sale and
    # republished had no fingerprint to check it against: it passed
    # reclassification unverified, not because it was verified.
    #
    # 374 such rows, all Fiat, all dated 23/08/2026 -- the day Fiat's backlog
    # of listings undiscovered for weeks finally got processed. A weaker
    # proxy check (seller name + city instead of dealer_id, no drive_train)
    # found a twin still on sale for only 12.4% of the checkable ones and
    # 87.1% with no match at all, consistent with real sales -- but "mostly
    # look real" is not verified, and the metric this project exists to
    # protect does not get the benefit of the doubt.
    REDIRECT_UNVERIFIED = "redirect_unverified"
    # Lo stesso concessionario ha ripubblicato la stessa auto nei 60 giorni
    # dopo la vendita -- vedi reclassify_late_republications.
    REPUBLISHED_LATE = "republished_late"


# How long a wholesale disappearance is held before absence is accepted as
# evidence of sale.
QUARANTINE_DAYS = 30

# Thirty days is enough all year except in summer. An Italian dealer who shuts
# on the first of August is still shut on the thirtieth day, and calling their
# stock sold would invent a month of sales that never happened. In August 2026
# quarantine collected nearly 6,000 listings, so this is not a hypothetical.
#
# Dates rather than a longer window: the wait needs to end when the market
# reopens, not a fixed span later. Derived from the year the car vanished, so
# the rule repeats every year instead of being true only for 2026.
CHIUSURA_ESTIVA = ((7, 15), (8, 31))
RIPRESA_AUTUNNALE = (9, 15)


def risolvibile_dal(sold_at: dt.datetime, days: int = QUARANTINE_DAYS) -> dt.datetime:
    """Quando l'assenza di questo annuncio puo' valere come vendita.

    La ripresa e' un pavimento, non un sostituto: chi sparisce il 25 agosto
    aspetta comunque i suoi trenta giorni, che scadono dopo. Prendere sempre
    la data di ripresa accorcerebbe l'attesa invece di allungarla.
    """
    normale = sold_at + dt.timedelta(days=days)
    (mese_da, giorno_da), (mese_a, giorno_a) = CHIUSURA_ESTIVA
    inizio = dt.datetime(sold_at.year, mese_da, giorno_da)
    fine = dt.datetime(sold_at.year, mese_a, giorno_a, 23, 59, 59)
    if inizio <= sold_at <= fine:
        return max(normale, dt.datetime(sold_at.year, *RIPRESA_AUTUNNALE))
    return normale


def _fingerprint(row: Listing) -> tuple:
    """What identifies a car well enough to compare two listings.

    Mileage carries most of the weight: two different cars rarely share an
    exact six-figure reading, which is why the duplicate rate falls from 2.5%
    below 20,000 km to 0.55% above 60,000.
    """
    return (
        row.dealer_id,
        row.brand,
        row.model,
        row.first_registration.year if row.first_registration else None,
        row.fuel,
        row.drive_train,
        row.mileage_km,
    )


def reclassify_removals(session: Session, since: dt.datetime) -> Counter:
    """Re-examine sales declared since `since`; return the counts changed.

    Only this round's disappearances are considered. Older sales are settled,
    and re-judging them nightly would let a car listed months later
    retroactively undo a sale that really happened.
    """
    candidates = session.execute(
        select(Listing).where(
            Listing.status == "sold",
            Listing.sold_at.is_not(None),
            Listing.sold_at >= since,
            Listing.dealer_id.is_not(None),
        )
    ).scalars().all()
    if not candidates:
        return Counter()

    dealer_ids = {row.dealer_id for row in candidates}
    alive = session.execute(
        select(Listing).where(
            Listing.status == "active",
            Listing.dealer_id.in_(dealer_ids),
        )
    ).scalars().all()

    alive_by_fingerprint: dict[tuple, list[Listing]] = defaultdict(list)
    alive_by_reference: dict[tuple, list[Listing]] = defaultdict(list)
    alive_per_dealer: Counter = Counter()
    for row in alive:
        alive_by_fingerprint[_fingerprint(row)].append(row)
        alive_per_dealer[row.dealer_id] += 1
        if row.cross_reference_id:
            alive_by_reference[(row.dealer_id, row.cross_reference_id)].append(row)

    gone_per_dealer: Counter = Counter()
    for row in candidates:
        gone_per_dealer[row.dealer_id] += 1

    # A dealer whose whole stock went at once. Computed before the per-listing
    # rules so a closure is attributed as such even where a twin also survives.
    closed_dealers = set()
    for dealer_id, gone in gone_per_dealer.items():
        total = gone + alive_per_dealer.get(dealer_id, 0)
        if gone >= CLOSURE_MIN_CARS and total and gone / total >= CLOSURE_MIN_SHARE:
            closed_dealers.add(dealer_id)

    changed: Counter = Counter()
    for row in candidates:
        reason = None

        # Ordered from the most specific explanation to the least. All three
        # lead to the same treatment, so the order only decides which reason is
        # recorded -- but that label is what a later reader uses to judge
        # whether the rule was right, so the sharpest one wins.
        if row.dealer_id in closed_dealers:
            reason = RemovalReason.DEALER_CLOSURE
        elif row.cross_reference_id:
            # Both signals or neither. Dealers recycle a stock reference onto
            # the next car, and they mistype mileage; requiring the reference
            # AND the fingerprint means one error is not enough to fabricate
            # a link between unrelated cars.
            for candidate in alive_by_reference.get((row.dealer_id, row.cross_reference_id), []):
                if _fingerprint(candidate) == _fingerprint(row):
                    reason = RemovalReason.REPUBLISHED
                    row.republished_as = candidate.id
                    break

        if reason is None and alive_by_fingerprint.get(_fingerprint(row)):
            # No identity is claimed here: the dealer is still selling a car
            # indistinguishable from this one, so nothing can be inferred to
            # have sold.
            reason = RemovalReason.TWIN_ON_SALE

        if reason is None:
            continue

        if reason == RemovalReason.DEALER_CLOSURE:
            # The only rule of the three that infers rather than observes, and
            # it can be wrong the other way: a disorganised dealer may leave
            # sold cars online and clear them out monthly, making a wholesale
            # disappearance a batch of real sales recorded late. So it is held,
            # not decided -- and sold_at is KEPT, because it records when the
            # car left the market. Resolving later with the confirmation date
            # would add a month to every quarantined car's time-to-sell.
            cambia_stato(row, "quarantine", stato.RICLASSIFICAZIONE_SPARIZIONI)
        else:
            cambia_stato(row, "removed", stato.RICLASSIFICAZIONE_SPARIZIONI)
            # These two are observations, not inferences: the car is visibly
            # still on sale. The sale date goes with the sale, and leaving it
            # set would let any query filtering on the date alone keep counting
            # this as one.
            row.sold_at = None
        row.removal_reason = reason
        changed[reason] += 1

    return changed


def strip_unverifiable_redirect_sales(session: Session) -> int:
    """Pulls out sales whose only evidence was a redirect on a listing that was
    never enriched. Returns how many.

    twin_on_sale and republished need dealer_id to compare a disappeared
    listing against the dealer's other stock. A listing that vanished before
    ever being enriched has no dealer_id and never will: its page is gone.
    Such a row passes reclassification with no reason recorded, not because
    it was checked and cleared, but because there was nothing to check it
    against.

    Deliberately a one-time sweep over the backlog this project's own defect
    created, not a rule that runs every morning: once enrichment catches up, a
    disappearance on an already-enriched listing keeps the dealer_id it got
    while it was live, and twin_on_sale/republished judge it with the real
    fingerprint automatically. Recurrence is watched for separately -- see
    scripts/controllo-redirect-mensile.py -- rather than silently reclassified
    here every run.
    """
    rows = session.execute(
        select(Listing).where(
            Listing.status == "sold",
            Listing.redirect_to.is_not(None),
            Listing.dealer_id.is_(None),
        )
    ).scalars().all()
    for row in rows:
        cambia_stato(row, "removed", stato.RICLASSIFICAZIONE_REDIRECT)
        row.removal_reason = RemovalReason.REDIRECT_UNVERIFIED
        row.sold_at = None
    return len(rows)


def resolve_quarantine(session: Session, now: dt.datetime, days: int = QUARANTINE_DAYS) -> int:
    """Turn long-unseen quarantined listings into sales. Returns how many.

    Absence sustained for a month is the best evidence available that a car
    really left the market: a dealer on holiday is back, and an ad paused for
    editing has returned. What has not come back, sold.

    `sold_at` is untouched, so the sale is dated when the car vanished rather
    than when we accepted it.

    Summer disappearances wait longer -- see risolvibile_dal.
    """
    cutoff = now - dt.timedelta(days=days)
    rows = session.execute(
        select(Listing).where(
            Listing.status == "quarantine",
            Listing.sold_at.is_not(None),
            Listing.sold_at < cutoff,
        )
    ).scalars().all()
    # Il filtro SQL e' solo un prefiltro veloce: la finestra estiva sposta la
    # scadenza in avanti, mai indietro, quindi chi non ha superato i giorni
    # normali non puo' comunque essere pronto.
    rows = [r for r in rows if risolvibile_dal(r.sold_at, days) <= now]
    for row in rows:
        cambia_stato(row, "sold", stato.RICLASSIFICAZIONE_QUARANTENA)
        # Distinct from a directly observed sale: this one rests on a month of
        # absence, and a later reader should be able to tell the two apart.
        row.removal_reason = RemovalReason.QUARANTINE_EXPIRED
    return len(rows)


# Criterio deciso dall'utente l'11/10/2026, sulla segnalazione della BI del
# 28/09 e sulla misura del 05/10 (docs/analisi/2026-10-05-ripubblicazioni-
# quale-criterio.md): stesso concessionario, marca, modello, immatricolazione,
# alimentazione e COLORE, km entro +-2%. Il codice di magazzino del
# concessionario conferma quando coincide e smentisce quando e' presente su
# entrambi gli annunci ma diverso.
#
# Il colore e il codice sono la correzione del primo criterio (10/10), che con
# i soli km "vicini" ha tolto 1.504 vendite: dove il codice c'era su entrambi,
# nel 55% dei casi era diverso -- auto gemelle dello stesso concessionario,
# come gli stock di ex noleggio, non ripubblicazioni.
#
# La finestra parte due giorni PRIMA della vendita perche' la sparizione la
# vediamo solo al passaggio successivo, mentre l'annuncio nuovo puo' essere
# comparso nel frattempo.
# 60 giorni deciso dall'utente il 16/10/2026. La misura sulle vendite del
# 25/07-17/08: oltre i 30 giorni ricompare ancora l'8% delle ripubblicazioni
# trovate entro 60 (802 fra 31 e 45 giorni, 331 fra 46 e 60). La fascia 46-60
# ha un ritmo basso e costante (~22 al giorno) piu' simile alle coincidenze che
# alle ripubblicazioni: e' una scelta a favore di non perderne, e il campione
# era agosto, gonfiato dalle chiusure estive. Da rimisurare a dicembre sulle
# vendite di settembre-ottobre.
FINESTRA_RIPUBBLICAZIONE_GIORNI = 60
# Ogni notte si ricontrollano le vendite degli ultimi 6 mesi, non solo quelle
# con la finestra ancora aperta: costa pochi secondi, e una ripubblicazione
# persa una notte viene ripresa la successiva.
RICONTROLLO_GIORNI = 183
ANTICIPO_RIPUBBLICAZIONE_GIORNI = 2
TOLLERANZA_KM_RIPUBBLICAZIONE = 0.02
# Decisione dell'utente del 29/10/2026: senza colore su uno dei due annunci la
# stessa auto si riconosce dai km, entro l'1%. Misurata quel giorno: 3.599
# vendite in piu' a km identici (controprova 5), 3.890 entro l'1% (controprova
# ~105). Il colore manca sul 9% degli annunci dei concessionari e sul 57% dei
# privati. Sotto i 1.000 km non raccogliamo auto, quindi il caso delle auto a
# km zero, tutte uguali, non si pone.
TOLLERANZA_KM_SENZA_COLORE = 0.01

# Dentro una rete registrata (config/reti-venditori.yaml) gli account sono un
# venditore solo: Autohero sposta la stessa auto da un account all'altro nello
# stesso giro, e la tiene su due account insieme. Segnalato dalla BI il 28/10:
# misurate quel giorno, 4.758 vendite delle reti avevano un successore su un
# altro account (controprova ~116) e 1.759 un gemello gia' in vendita altrove
# che restava online dopo la sparizione (controprova ~70).
#
# Il codice di magazzino conta anche fra account diversi, tranne nelle reti che
# ne danno uno per account come Autohero (SellerNetworks.codice_confrontabile).
# Fino al 30/10 contava solo sullo stesso dealer_id: Sva, Secondlife e quasi
# tutte le altre reti usano lo stesso codice su ogni account, e ignorarlo ha
# tolto vendite vere.
#
# "Ancora in vendita" vuol dire rivisto in un giro successivo: nello stesso
# giro gli account si leggono a minuti di distanza, e una copia sparita
# insieme sembrerebbe sopravvissuta.
ANCORA_IN_VENDITA = dt.timedelta(hours=12)


def _codice_magazzino(riferimento: str | None, listing_id: str) -> str | None:
    """Il codice che il concessionario da' all'auto nel suo gestionale. Un
    riferimento uguale all'id dell'annuncio (0,1% dei casi) non lo e'."""
    if not riferimento or riferimento == listing_id:
        return None
    return riferimento


def _trova_successori(
    session: Session, vendite, reti: SellerNetworks | None = None,
) -> dict[str, tuple[str, str]]:
    """Per ogni vendita, l'annuncio che e' la stessa auto e continua a venderla.

    `vendite` porta per ciascuna: id, dealer_id, brand, model,
    first_registration, fuel, body_color, cross_reference_id, mileage_km,
    power_cv, transmission, price, first_seen_at e `quando`, il momento della sparizione. Restituisce
    {id della vendita: (id del successore, motivo)}. E' l'unico posto in cui
    vive il criterio: la regola notturna e il riempimento di republished_as lo
    condividono.

    Con `reti`, gli account di una stessa rete contano come un venditore solo,
    e un gemello su un altro account ancora in vendita dopo la sparizione
    toglie la vendita anche se era comparso prima (TWIN_ON_SALE).
    """
    if not vendite:
        return {}
    reti = reti or SellerNetworks()
    finestra = dt.timedelta(days=FINESTRA_RIPUBBLICAZIONE_GIORNI)
    anticipo = dt.timedelta(days=ANTICIPO_RIPUBBLICAZIONE_GIORNI)

    def venditore(dealer_id: int) -> tuple:
        rete = reti.group_of(dealer_id)
        return ("rete", rete) if rete is not None else ("dealer", dealer_id)

    dealer_ids = {v.dealer_id for v in vendite}
    gruppi = {reti.group_of(d) for d in dealer_ids} - {None}
    dealer_ids |= {d for g in gruppi for d in reti.networks[g]}

    # Il bacino: tutto cio' che quei venditori hanno avuto in vendita da poco
    # prima della sparizione piu' vecchia, qualunque sia il suo stato oggi --
    # una ripubblicazione poi venduta a sua volta resta la prova che la prima
    # non lo era.
    dal = min(v.quando for v in vendite) - anticipo
    per_chiave: dict[tuple, list[tuple]] = defaultdict(list)
    for r in session.execute(
        select(
            Listing.id, Listing.dealer_id, Listing.brand, Listing.model,
            Listing.first_registration, Listing.fuel, Listing.body_color,
            Listing.cross_reference_id, Listing.mileage_km, Listing.first_seen_at,
            Listing.last_seen_at, Listing.duplicate_of, Listing.power_cv, Listing.transmission,
            Listing.price,
        ).where(
            Listing.dealer_id.in_(dealer_ids),
            or_(Listing.first_seen_at >= dal, Listing.last_seen_at >= dal),
            Listing.mileage_km.is_not(None),
        )
    ):
        chiave = (venditore(r.dealer_id), r.brand, r.model, r.first_registration, r.fuel)
        per_chiave[chiave].append((
            r.id, r.dealer_id, r.mileage_km, r.first_seen_at, r.last_seen_at,
            _codice_magazzino(r.cross_reference_id, r.id), r.duplicate_of, r.body_color,
            r.power_cv, r.transmission, r.price,
        ))
    # Il successore e' il primo comparso: l'anello seguente della catena.
    for candidati in per_chiave.values():
        candidati.sort(key=lambda c: c[3])

    successori: dict[str, tuple[str, str]] = {}
    for v in vendite:
        chiave = (venditore(v.dealer_id), v.brand, v.model, v.first_registration, v.fuel)
        codice = _codice_magazzino(v.cross_reference_id, v.id)
        for (rid, dealer_id, km, visto, ultimo, codice_nuovo, copia_di, colore,
             cv, cambio, prezzo) in per_chiave.get(chiave, ()):
            # Una copia della vendita stessa non la continua: e' sparita con
            # lei (collapse_twins_sold_together), e prenderla per successore
            # toglierebbe anche l'unica vendita rimasta.
            if rid == v.id or copia_di == v.id:
                continue
            if v.body_color and colore:
                if colore != v.body_color:
                    continue
                tolleranza = TOLLERANZA_KM_RIPUBBLICAZIONE
            else:
                tolleranza = TOLLERANZA_KM_SENZA_COLORE
            if abs(km - v.mileage_km) > v.mileage_km * tolleranza:
                continue
            stesso_account = dealer_id == v.dealer_id
            stesso_codice = False
            if codice and codice_nuovo and reti.codice_confrontabile(v.dealer_id, dealer_id):
                # Due codici di magazzino diversi: il concessionario stesso le
                # tiene come due auto distinte.
                if codici_discordi(codice, codice_nuovo, v.mileage_km, v.price, km, prezzo):
                    continue
                stesso_codice = codice == codice_nuovo
            # Con lo stesso codice, o con km e prezzo identici, una potenza o un
            # cambio diversi sono un dato sbagliato su un annuncio, non un'altra
            # auto: una GLC 220 d ripubblicata come 250 d, stessi km, prezzo e
            # codice.
            if (not stesso_codice and not gemelli_esatti(v.mileage_km, v.price, km, prezzo)
                    and not stessa_meccanica(v.fuel, v.power_cv, v.transmission, cv, cambio)):
                continue
            if visto > v.first_seen_at and v.quando - anticipo < visto <= v.quando + finestra:
                successori[v.id] = (rid, RemovalReason.REPUBLISHED_LATE)
                break
            if not stesso_account and visto <= v.quando - anticipo and ultimo > v.quando + ANCORA_IN_VENDITA:
                successori[v.id] = (rid, RemovalReason.TWIN_ON_SALE)
                break
    return _senza_cicli(session, successori, vendite)


def _senza_cicli(session: Session, successori: dict, vendite) -> dict:
    """Scarta i successori che chiuderebbero un ciclo di ripubblicazioni.

    Segnalato dalla BI il 31/10 e l'01/11/2026: con le reti come venditore
    solo, una Autohero a 136.327 km su sei account, vista il 05 e il 06/08,
    era diventata A -> B -> C, con C copia di A. Chi legge le ripubblicazioni
    sostituisce una copia con il suo originale, quindi vede A -> B -> A, e il
    silver si ferma. Il successore si segue cosi', attraverso gli originali e
    i collegamenti gia' scritti; se torna alla vendita, la vendita resta.
    """
    if not successori:
        return successori
    copia_di = dict(session.execute(
        select(Listing.id, Listing.duplicate_of).where(Listing.duplicate_of.is_not(None))
    ).all())
    segue = dict(session.execute(
        select(Listing.id, Listing.republished_as).where(Listing.republished_as.is_not(None))
    ).all())
    # Le vendite che si stanno riesaminando non hanno ancora un successore.
    for v in vendite:
        segue.pop(v.id, None)

    def originale(x: str) -> str:
        visti = set()
        while x in copia_di and x not in visti:
            visti.add(x)
            x = copia_di[x]
        return x

    tenuti: dict[str, tuple[str, str]] = {}
    for v in sorted(vendite, key=lambda v: (v.quando, v.id)):
        if v.id not in successori:
            continue
        sid = successori[v.id][0]
        x, visti = originale(sid), set()
        while x != v.id and x in segue and x not in visti:
            visti.add(x)
            x = originale(segue[x])
        if x == v.id:
            continue
        segue[v.id] = sid
        tenuti[v.id] = successori[v.id]
    return tenuti


_COLONNE_VENDITA = (
    Listing.id, Listing.dealer_id, Listing.brand, Listing.model,
    Listing.first_registration, Listing.fuel, Listing.body_color,
    Listing.cross_reference_id, Listing.mileage_km, Listing.first_seen_at,
    Listing.power_cv, Listing.transmission, Listing.price,
)


def reclassify_late_republications(
    session: Session, now: dt.datetime, since: dt.datetime | None = None,
    dry_run: bool = False, reti: SellerNetworks | None = None,
) -> int:
    """Toglie dalle vendite quelle che il concessionario ha ripubblicato dopo.

    reclassify_removals guarda solo gli annunci attivi la notte della vendita:
    una ripubblicazione che arriva il giorno dopo non la vede mai, e lascia una
    vendita inventata con un tempo di vendita di pochi giorni. Qui ogni vendita
    resta sotto osservazione per FINESTRA_RIPUBBLICAZIONE_GIORNI giorni.

    `since` (default: now - RICONTROLLO_GIORNI) delimita le vendite da
    guardare: la notte gli ultimi 6 mesi, il recupero dello storico una data
    piu' lontana. Con `reti` la stessa auto su un altro account della rete
    vale come sullo stesso concessionario -- vedi ANCORA_IN_VENDITA.
    Restituisce quante vendite ha tolto; per ognuna scrive in republished_as
    l'annuncio che la continua.
    """
    if since is None:
        since = now - dt.timedelta(days=RICONTROLLO_GIORNI)
    vendite = session.execute(
        select(*_COLONNE_VENDITA, Listing.sold_at.label("quando")).where(
            Listing.status.in_(("sold", "quarantine")),
            Listing.sold_at.is_not(None),
            Listing.sold_at >= since,
            Listing.dealer_id.is_not(None),
            Listing.duplicate_of.is_(None),
            Listing.mileage_km.is_not(None),
        )
    ).all()
    successori = _trova_successori(session, vendite, reti)
    if dry_run or not successori:
        return len(successori)
    session.execute(update(Listing), [
        {"id": vid, "status": "removed", "sold_at": None,
         "status_origin": stato.RICLASSIFICAZIONE_RIPUBBLICAZIONI,
         "removal_reason": motivo, "republished_as": sid}
        for vid, (sid, motivo) in successori.items()
    ])
    session.flush()
    return len(successori)


def fill_republished_as(session: Session, dry_run: bool = False) -> int:
    """Scrive il successore sulle vendite tolte come republished_late prima che
    la colonna esistesse (dall'11/10/2026). Il loro sold_at e' gia' stato
    cancellato, quindi il momento della sparizione e' l'ultimo avvistamento:
    lo spostamento e' di qualche ora, contro una finestra di settimane."""
    vendite = session.execute(
        select(*_COLONNE_VENDITA, Listing.last_seen_at.label("quando")).where(
            Listing.removal_reason == RemovalReason.REPUBLISHED_LATE,
            Listing.republished_as.is_(None),
            Listing.dealer_id.is_not(None),
            Listing.mileage_km.is_not(None),
        )
    ).all()
    successori = _trova_successori(session, vendite)
    if dry_run or not successori:
        return len(successori)
    session.execute(update(Listing), [
        {"id": vid, "republished_as": sid} for vid, (sid, _) in successori.items()
    ])
    session.flush()
    return len(successori)


def fill_republished_as_nightly(session: Session, dry_run: bool = False) -> int:
    """Scrive il successore sulle vendite tolte come republished dalla regola
    notturna prima che la colonna esistesse (richiesta BI 26/10/2026).

    Stesso criterio di reclassify_removals: concessionario, codice di
    magazzino e impronta. Quella notte il successore era attivo; oggi puo'
    essere in qualunque stato, quindi si cerca fra tutti, ma solo fra gli
    annunci comparsi dopo quello tolto. Il primo comparso continua la catena.
    """
    colonne = (
        Listing.id, Listing.dealer_id, Listing.cross_reference_id, Listing.brand,
        Listing.model, Listing.first_registration, Listing.fuel, Listing.drive_train,
        Listing.mileage_km, Listing.first_seen_at,
    )
    vendite = session.execute(
        select(*colonne).where(
            Listing.removal_reason == RemovalReason.REPUBLISHED,
            Listing.republished_as.is_(None),
            Listing.dealer_id.is_not(None),
            Listing.cross_reference_id.is_not(None),
        )
    ).all()
    if not vendite:
        return 0

    per_codice: dict[tuple, list] = defaultdict(list)
    for riga in session.execute(
        select(*colonne)
        .where(
            Listing.dealer_id.in_({v.dealer_id for v in vendite}),
            Listing.cross_reference_id.is_not(None),
        )
        .order_by(Listing.first_seen_at, Listing.id)
    ):
        per_codice[(riga.dealer_id, riga.cross_reference_id)].append(riga)

    successori = {}
    for v in vendite:
        for c in per_codice[(v.dealer_id, v.cross_reference_id)]:
            if c.first_seen_at > v.first_seen_at and _fingerprint(c) == _fingerprint(v):
                successori[v.id] = c.id
                break
    if dry_run or not successori:
        return len(successori)
    session.execute(update(Listing), [
        {"id": vid, "republished_as": sid} for vid, sid in successori.items()
    ])
    session.flush()
    return len(successori)
