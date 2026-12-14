"""The same car, published once per seller identity, must count once.

Autohero exposes one catalogue through nine AutoScout seller ids: a single BMW
X1 at 63,415 km and 18,999 EUR appears nine times, once per id, never twice on
the same one. Of its 12,798 listings, 9,834 are excess copies -- so the seller
looks four times its real size, its price policy votes nine times in every
median, and selling one car looks like nine sales.

Deduplication only ever happens inside a registered network. A wrong merge
does not raise an error: it erases real stock from the statistics and leaves a
plausible number behind. Seven unrelated dealers are called "City Car".
"""
from __future__ import annotations

import datetime as dt

from autosmart24.db.models import Listing
from autosmart24.networks import (
    SellerNetworks,
    collapse_twins_sold_together,
    deduplicate_networks,
    misura_codici,
)


def _listing(session, listing_id, *, dealer, brand="BMW", model="X1", year=2020,
             fuel="Diesel", drive="4x4", km=63415, price=18999, status="active",
             seen=None, sold_at=None, color="Blue", cv=None, gearbox=None, rif=None):
    now = dt.datetime(2026, 8, 4, 6, 0)
    row = Listing(
        id=listing_id, brand=brand, model=model, fuel=fuel, drive_train=drive,
        first_registration=dt.date(year, 1, 1), mileage_km=km, price=price,
        url=f"https://x/{listing_id}", dealer_id=dealer, body_color=color,
        power_cv=cv, transmission=gearbox, cross_reference_id=rif,
        first_seen_at=seen or now, last_seen_at=now, last_checked_at=now,
        status=status, sold_at=sold_at, detail_scraped=True,
    )
    session.add(row)
    return row


NET = SellerNetworks(networks=[[1, 2, 3]])


def test_one_car_published_across_a_network_counts_once(db_session):
    older = dt.datetime(2026, 7, 1, 6, 0)
    _listing(db_session, "a", dealer=1, seen=older)
    _listing(db_session, "b", dealer=2)
    _listing(db_session, "c", dealer=3)
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "a").duplicate_of is None, "the original is the canonical"
    assert db_session.get(Listing, "b").duplicate_of == "a"
    assert db_session.get(Listing, "c").duplicate_of == "a"


def test_the_oldest_sighting_is_the_canonical(db_session):
    """Not an arbitrary pick: first_seen_at is when the car entered the market,
    which is the date every time-to-sell figure is measured from. A copy
    published later is a replica, not a new arrival."""
    _listing(db_session, "late", dealer=1, seen=dt.datetime(2026, 8, 1, 6, 0))
    _listing(db_session, "early", dealer=2, seen=dt.datetime(2026, 6, 1, 6, 0))
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "early").duplicate_of is None
    assert db_session.get(Listing, "late").duplicate_of == "early"


def test_sellers_outside_any_network_are_never_merged(db_session):
    """The City Car case: same name, seven provinces, seven businesses. Only a
    registered network deduplicates."""
    _listing(db_session, "x", dealer=90)
    _listing(db_session, "y", dealer=91)
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "x").duplicate_of is None
    assert db_session.get(Listing, "y").duplicate_of is None


def test_two_genuinely_different_cars_in_one_network_stay_separate(db_session):
    """A network really can hold two distinct cars. Only an identical
    fingerprint -- including price -- merges them."""
    _listing(db_session, "one", dealer=1, km=63415)
    _listing(db_session, "two", dealer=2, km=91000)
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "one").duplicate_of is None
    assert db_session.get(Listing, "two").duplicate_of is None


def test_a_price_difference_keeps_them_apart(db_session):
    """Price is part of the fingerprint. Briefly counting two is a smaller
    error than merging two real cars, which cannot be undone from the data."""
    _listing(db_session, "one", dealer=1, price=18999)
    _listing(db_session, "two", dealer=2, price=17500)
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "two").duplicate_of is None


def test_when_the_canonical_disappears_a_survivor_is_promoted(db_session):
    """Autohero rotating its own catalogue must not invent a sale.

    If the canonical vanished and the copies did not, the car is still for
    sale. Leaving the copies pointing at a sold row would make every internal
    rotation look like a sale -- the very fault this project spent a week
    closing, entering by another door.
    """
    gone = dt.datetime(2026, 8, 4, 5, 0)
    _listing(db_session, "was-canon", dealer=1, seen=dt.datetime(2026, 6, 1, 6, 0),
             status="sold", sold_at=gone)
    b = _listing(db_session, "alive", dealer=2, seen=dt.datetime(2026, 6, 5, 6, 0))
    b.duplicate_of = "was-canon"
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "alive").duplicate_of is None, "the survivor becomes canonical"


def test_a_republication_after_the_original_vanished_is_not_a_copy(db_session):
    """Segnalato il 07/11/2026: una BMW 320 a 12.420 km ripubblicata sullo
    stesso account il giorno dopo la sparizione. Il vecchio annuncio era ancora
    "active", non ancora segnato venduto, e il nuovo ne diventava la copia: la
    catena delle ripubblicazioni si spezzava lì."""
    old = _listing(db_session, "old", dealer=1, seen=dt.datetime(2026, 7, 1, 6, 0))
    old.last_seen_at = dt.datetime(2026, 8, 2, 20, 0)
    new = _listing(db_session, "new", dealer=1, seen=dt.datetime(2026, 8, 3, 21, 0))
    new.duplicate_of = "old"  # come lo aveva marcato la regola precedente
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "new").duplicate_of is None
    assert db_session.get(Listing, "old").duplicate_of is None


def test_a_copy_read_minutes_after_the_original_left_is_still_a_copy(db_session):
    """Nello stesso giro gli account si leggono a minuti di distanza: la copia
    sull'altro account puo' risultare comparsa dopo l'ultimo avvistamento
    dell'originale senza esserne la ripubblicazione."""
    canon = _listing(db_session, "canon", dealer=1, seen=dt.datetime(2026, 7, 1, 6, 0))
    canon.last_seen_at = dt.datetime(2026, 8, 3, 20, 0)
    _listing(db_session, "copy", dealer=2, seen=dt.datetime(2026, 8, 3, 20, 40))
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "copy").duplicate_of == "canon"


def test_a_late_copy_joins_the_group_while_another_copy_is_online(db_session):
    """L'originale e' sparito ma una sua copia no: l'auto e' ancora in vendita,
    e un terzo account che la pubblica ora ne e' un'altra copia."""
    canon = _listing(db_session, "canon", dealer=1, seen=dt.datetime(2026, 7, 1, 6, 0))
    canon.last_seen_at = dt.datetime(2026, 7, 10, 6, 0)
    _listing(db_session, "copy", dealer=2, seen=dt.datetime(2026, 7, 5, 6, 0))
    _listing(db_session, "late", dealer=3, seen=dt.datetime(2026, 8, 1, 6, 0))
    db_session.commit()

    deduplicate_networks(db_session, NET)

    assert db_session.get(Listing, "copy").duplicate_of == "canon"
    assert db_session.get(Listing, "late").duplicate_of == "canon"


def test_duplicates_are_not_counted_as_separate_sales(db_session):
    """Nine listings disappearing together are one car sold, not nine."""
    gone = dt.datetime(2026, 8, 4, 5, 0)
    _listing(db_session, "canon", dealer=1, seen=dt.datetime(2026, 6, 1, 6, 0),
             status="sold", sold_at=gone)
    for i, d in enumerate((2, 3)):
        row = _listing(db_session, f"copy-{i}", dealer=d, status="sold", sold_at=gone)
        row.duplicate_of = "canon"
    db_session.commit()

    from autosmart24.networks import collapse_duplicate_sales
    collapsed = collapse_duplicate_sales(db_session, since=dt.datetime(2026, 8, 4, 0, 0))

    assert collapsed == 2
    assert db_session.get(Listing, "canon").status == "sold"
    for i in range(2):
        row = db_session.get(Listing, f"copy-{i}")
        assert row.status == "removed"
        assert row.status_origin == "reti_vendite_duplicate"
        assert row.sold_at is None


def test_a_registry_entry_can_be_rejected(db_session):
    """False positives are recorded so the monthly review does not re-ask."""
    nets = SellerNetworks(networks=[[1, 2, 3]], rejected=[(1, 2)])
    assert nets.group_of(1) is not None
    assert nets.is_rejected(1, 2) is True
    assert nets.is_rejected(2, 1) is True, "order must not matter"
    assert nets.is_rejected(1, 3) is False


# --- the same car sold from two accounts in one round (BI report, 28/10/2026)

GONE = dt.datetime(2026, 8, 4, 5, 0)
SINCE = dt.datetime(2026, 8, 1)


def _sold(session, listing_id, *, dealer, seen, sold_at=GONE, **kw):
    return _listing(session, listing_id, dealer=dealer, seen=seen, status="sold", sold_at=sold_at, **kw)


def test_two_accounts_selling_one_car_in_one_round_make_one_sale(db_session):
    """Before deduplication started (05/08) nothing linked them, and a pair
    that never sat in a nightly pass together still is not linked."""
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20))
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25), price=18499,
          sold_at=GONE + dt.timedelta(hours=3))
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 1
    first, second = db_session.get(Listing, "first"), db_session.get(Listing, "second")
    assert first.status == "sold", "the oldest sighting keeps the sale"
    assert second.status == "removed"
    assert second.status_origin == "reti_gemelle_vendute_insieme"
    assert second.removal_reason == "duplicate_listing"
    assert second.sold_at is None
    assert second.duplicate_of == "first"
    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0


def test_a_second_account_may_take_its_copy_down_a_day_later(db_session):
    """User, 30/10/2026: another account of the network can drop its copy a
    day or two after the first."""
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20))
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25),
          sold_at=GONE + dt.timedelta(hours=47))
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 1


def test_twins_sold_more_than_two_days_apart_are_two_sales(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20))
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25),
          sold_at=GONE + dt.timedelta(hours=49))
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0


def test_sold_together_needs_the_same_engine_and_gearbox(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20), cv=150, gearbox="Automatico")
    _sold(db_session, "power", dealer=2, seen=dt.datetime(2026, 7, 25), cv=116, gearbox="Automatico",
          price=18499)
    _sold(db_session, "gearbox", dealer=3, seen=dt.datetime(2026, 7, 25), cv=150, gearbox="Manuale",
          price=18799)
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0


def test_sold_together_at_the_same_km_and_price_ignore_the_gearbox(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20), gearbox="Automatico")
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25), gearbox="Manuale")
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 1


def test_sold_together_with_codes_of_two_formats_are_not_told_apart(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20), rif="1000393068")
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25), rif="10756057")
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 1


def test_sold_together_with_two_stock_codes_are_two_cars(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20), rif="1000489590")
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25), rif="1000855906")
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0
    per_account = SellerNetworks(networks=[[1, 2, 3]], codici_per_account={0})
    assert collapse_twins_sold_together(db_session, per_account, since=SINCE) == 1


def test_sold_together_with_one_stock_code_ignore_a_corrected_engine(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20), cv=170, rif="1000443968")
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25), cv=204, rif="1000443968")
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 1


def _copy_pair(session, n, *, net_dealers=(1, 2), same_code=True):
    a, b = net_dealers
    _listing(session, f"orig{n}", dealer=a, km=50000 + n, rif=f"C{n}")
    copy = _listing(session, f"copy{n}", dealer=b, km=50000 + n, rif=f"C{n}" if same_code else f"D{n}")
    copy.duplicate_of = f"orig{n}"


def test_a_network_sharing_stock_codes_is_measured_as_such(db_session):
    nets = SellerNetworks(networks=[[1, 2, 3]])
    for n in range(5):
        _copy_pair(db_session, n)
    db_session.commit()

    assert misura_codici(db_session, nets) == set()
    assert nets.codice_confrontabile(1, 2)


def test_a_network_with_one_code_per_account_is_measured_as_such(db_session):
    nets = SellerNetworks(networks=[[1, 2, 3]])
    for n in range(5):
        _copy_pair(db_session, n, same_code=False)
    db_session.commit()

    assert misura_codici(db_session, nets) == {0}
    assert not nets.codice_confrontabile(1, 2)
    assert nets.codice_confrontabile(1, 1), "on one account the code always counts"


def test_too_few_copies_leave_the_code_in_force(db_session):
    nets = SellerNetworks(networks=[[1, 2, 3]])
    for n in range(4):
        _copy_pair(db_session, n, same_code=False)
    db_session.commit()

    assert misura_codici(db_session, nets) == set()
    assert nets.codice_confrontabile(1, 2)


def test_twins_never_on_sale_together_are_not_merged(db_session):
    first = _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 1))
    first.last_seen_at = dt.datetime(2026, 7, 10)
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25))
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0


def test_sold_together_needs_the_same_car(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20))
    _sold(db_session, "km", dealer=2, seen=dt.datetime(2026, 7, 25), km=63416)
    _sold(db_session, "colour", dealer=3, seen=dt.datetime(2026, 7, 25), color="Red")
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0


def test_sold_together_on_one_account_is_not_this_rule(db_session):
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20))
    _sold(db_session, "second", dealer=1, seen=dt.datetime(2026, 7, 25))
    _sold(db_session, "outside", dealer=9, seen=dt.datetime(2026, 7, 25))
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 0


def test_sold_together_without_a_colour_still_counts_once(db_session):
    """User decision 29/10/2026: a missing colour does not keep two listings
    apart when the mileage says they are one car."""
    _sold(db_session, "first", dealer=1, seen=dt.datetime(2026, 7, 20))
    _sold(db_session, "second", dealer=2, seen=dt.datetime(2026, 7, 25), color=None)
    db_session.commit()

    assert collapse_twins_sold_together(db_session, NET, since=SINCE) == 1
