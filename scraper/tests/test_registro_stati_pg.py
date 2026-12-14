"""Il registro dei cambi di stato, contro un PostgreSQL vero.

Il trigger della migrazione 0019 non esiste in SQLite, dove gira il resto della
suite. Questi test partono solo con AUTOSMART24_TEST_PG_URL puntato a un
database usa e getta gia' migrato (`alembic upgrade head`), MAI quello di
produzione: svuotano le tabelle.
"""
import datetime as dt
import os

import pytest
from sqlalchemy import create_engine, text, update
from sqlalchemy.orm import Session

from autosmart24 import stato
from autosmart24.db.models import Listing
from autosmart24.stato import cambia_stato

URL = os.environ.get("AUTOSMART24_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not URL, reason="serve AUTOSMART24_TEST_PG_URL (database usa e getta)")

ORA = dt.datetime(2026, 12, 15, 10, 0)


@pytest.fixture()
def session():
    engine = create_engine(URL)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE listings, listing_status_history CASCADE"))
    with Session(engine) as s:
        yield s
    engine.dispose()


def _annuncio(listing_id: str, **campi) -> Listing:
    return Listing(
        id=listing_id, brand="Citroen", price=10000, url=f"https://x/{listing_id}",
        first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA, detail_scraped=False,
        **campi,
    )


def _registro(session, listing_id):
    return session.execute(text(
        "SELECT status_before, status_after, origin FROM listing_status_history "
        "WHERE listing_id = :i ORDER BY id"), {"i": listing_id}).all()


def _origine_in_tabella(session, listing_id):
    return session.execute(text("SELECT status_origin FROM listings WHERE id = :i"),
                           {"i": listing_id}).scalar()


def test_la_nascita_si_registra_con_la_sua_origine(session):
    session.add(_annuncio("a", status="active", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    assert _registro(session, "a") == [(None, "active", "ricerca_nuovo")]
    assert _origine_in_tabella(session, "a") is None


def test_una_nascita_senza_origine_risulta_non_dichiarata(session):
    session.add(_annuncio("b", status="active"))
    session.commit()
    assert _registro(session, "b") == [(None, "active", "non_dichiarata")]


def test_un_cambio_di_stato_si_registra_con_prima_dopo_e_origine(session):
    session.add(_annuncio("c", status="active", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    row = session.get(Listing, "c")
    cambia_stato(row, "sold", stato.CONFERMA_VENDITA)
    session.commit()
    assert _registro(session, "c")[-1] == ("active", "sold", "conferma_vendita")
    assert _origine_in_tabella(session, "c") is None


def test_un_aggiornamento_che_non_tocca_lo_stato_non_si_registra(session):
    session.add(_annuncio("d", status="active", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    row = session.get(Listing, "d")
    row.price = 9000
    row.last_seen_at = ORA + dt.timedelta(days=1)
    session.commit()
    assert len(_registro(session, "d")) == 1


def test_la_stessa_origine_due_volte_nella_stessa_sessione_resta_dichiarata(session):
    """Dopo il primo flush il trigger ha azzerato la colonna nel database, ma
    l'ORM ha ancora il vecchio valore in memoria: senza flag_modified il
    secondo cambio partirebbe senza origine."""
    session.add(_annuncio("e", status="active", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    row = session.get(Listing, "e")
    cambia_stato(row, "quarantine", stato.RICLASSIFICAZIONE_SPARIZIONI)
    session.flush()
    cambia_stato(row, "removed", stato.RICLASSIFICAZIONE_SPARIZIONI)
    session.commit()
    assert _registro(session, "e")[1:] == [
        ("active", "quarantine", "riclassificazione_sparizioni"),
        ("quarantine", "removed", "riclassificazione_sparizioni"),
    ]


def test_il_cambio_in_blocco_della_riclassificazione_si_registra(session):
    session.add(_annuncio("f", status="sold", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    session.execute(update(Listing), [
        {"id": "f", "status": "removed", "status_origin": stato.RICLASSIFICAZIONE_RIPUBBLICAZIONI},
    ])
    session.commit()
    assert _registro(session, "f")[-1] == ("sold", "removed", "riclassificazione_ripubblicazioni_tardive")


def test_l_sql_scritto_a_mano_si_registra_come_non_dichiarato(session):
    session.add(_annuncio("g", status="sold", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    session.execute(text("UPDATE listings SET status = 'active' WHERE id = 'g'"))
    session.commit()
    assert _registro(session, "g")[-1] == ("sold", "active", "non_dichiarata")


def test_un_ritorno_in_vendita_senza_cambio_di_stato_non_si_registra(session):
    """Il ritorno dalla ricerca dichiara l'origine anche su un annuncio gia'
    attivo (le righe «Citroën» rinominate): niente riga, e niente origine
    rimasta appesa per il prossimo cambio."""
    session.add(_annuncio("h", status="active", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    row = session.get(Listing, "h")
    cambia_stato(row, "active", stato.RICERCA_RITORNO)
    session.commit()
    assert len(_registro(session, "h")) == 1
    assert _origine_in_tabella(session, "h") is None


def test_la_cancellazione_si_registra_e_la_storia_resta(session):
    session.add(_annuncio("i", status="sold", status_origin=stato.RICERCA_NUOVO))
    session.commit()
    session.execute(text("SELECT set_config('autosmart24.origine', 'pota_fuori_periodo', true)"))
    session.execute(text("DELETE FROM listings WHERE id = 'i'"))
    session.commit()
    assert _registro(session, "i") == [
        (None, "sold", "ricerca_nuovo"),
        ("sold", None, "pota_fuori_periodo"),
    ]


def test_con_la_sessione_di_produzione_l_origine_non_resta_appesa_fra_due_commit(session):
    """In produzione expire_on_commit=False: dopo il commit l'oggetto tiene in
    memoria l'origine che il trigger ha gia' azzerato nel database."""
    from autosmart24.db.session import make_session_factory

    prod = make_session_factory(session.get_bind())()
    try:
        prod.add(_annuncio("l", status="active", status_origin=stato.RICERCA_NUOVO))
        prod.commit()
        row = prod.get(Listing, "l")
        cambia_stato(row, "sold", stato.CONFERMA_VENDITA)
        prod.commit()
        cambia_stato(row, "active", stato.RICERCA_RITORNO)
        prod.commit()
        cambia_stato(row, "sold", stato.CONFERMA_VENDITA)
        prod.commit()
    finally:
        prod.close()
    assert [o for _, _, o in _registro(session, "l")] == [
        "ricerca_nuovo", "conferma_vendita", "ricerca_ritorno", "conferma_vendita",
    ]


def test_un_giro_vero_dichiara_ogni_cambio(session):
    """Nascita, ritorno in vendita e vendita confermata da run_brand_sweep,
    contro i trigger veri e con la sessione di produzione."""
    from autosmart24.config import BrandConfig
    from autosmart24.db.session import make_session_factory
    from autosmart24.run_manager import run_brand_sweep
    from autosmart24.scraping.detail_queue import DetailResult
    from tests.test_run_manager import _client, _fake_snippet, _noop_fetch_detail

    fiat = BrandConfig(slug="fiat", make_id=28, display_name="Fiat")
    prima = dt.datetime.utcnow() - dt.timedelta(days=3)
    for listing_id, st in (("tornato", "sold"), ("sparito", "active")):
        session.add(Listing(
            id=listing_id, brand="Fiat", price=10000,
            url=f"https://www.autoscout24.it/annunci/{listing_id}",
            first_seen_at=prima, last_seen_at=prima, last_checked_at=prima,
            status=st, sold_at=prima if st == "sold" else None, detail_scraped=True,
            status_origin=stato.RICERCA_NUOVO,
        ))
    session.commit()

    def fake_crawl(client, brand_slug, make_id, **kwargs):
        report = kwargs.get("report")
        if report is not None:
            report.finished = True
        yield _fake_snippet("nuovo", 12000)
        yield _fake_snippet("tornato", 9500)

    def fake_fetch_detail(client, url):
        if url.endswith("/sparito"):
            return DetailResult(sold=True)
        return _noop_fetch_detail(client, url)

    prod = make_session_factory(session.get_bind())()
    try:
        run_brand_sweep(prod, _client, fiat, crawl_fn=fake_crawl,
                        fetch_detail_fn=fake_fetch_detail, concurrency=1)
    finally:
        prod.close()

    righe = session.execute(text(
        "SELECT listing_id, status_before, status_after, origin FROM listing_status_history "
        "WHERE origin <> 'ricerca_nuovo' OR listing_id = 'nuovo' ORDER BY id")).all()
    assert ("nuovo", None, "active", "ricerca_nuovo") in righe
    assert ("tornato", "sold", "active", "ricerca_ritorno") in righe
    assert ("sparito", "active", "sold", "conferma_vendita") in righe
    assert not [r for r in righe if r.origin == "non_dichiarata"]
