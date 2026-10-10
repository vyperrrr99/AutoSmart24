"""Smoke tests for the production entrypoint `autosmart24.api.app`.

`api/app.py` builds a real SQLAlchemy engine at *module import time*, so it
cannot be imported like a normal module in the test suite -- doing so would
either require a live DATABASE_URL or blow up. We work around this by
pointing DATABASE_URL at an in-memory SQLite database before import and
importing the module fresh via importlib, popping it back out of
sys.modules afterwards so no other test in the suite (which may run in a
different order) observes a module that was built against this test's
environment variables.

These tests exist because api/app.py previously had zero coverage: it kept
passing a `RateLimitedClient` *instance* to `run_brand_sweep` for four tasks
after the function was changed to expect a zero-argument *client factory*
callable, which broke every production sweep with
`TypeError: 'RateLimitedClient' object is not callable`. The
test_client_factory_is_a_factory_not_an_instance test below is written
specifically to catch that regression again.
"""

from __future__ import annotations

import datetime as dt
import importlib
import sys

import httpx
import pytest
from sqlalchemy import select

from autosmart24.config import BrandConfig

MODULE_NAME = "autosmart24.api.app"


@pytest.fixture()
def imported_app_module(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    monkeypatch.setenv("SCRAPE_MAX_LISTING_AGE_YEARS", "5")

    # Force a fresh execution of the module body (which reads the env vars
    # above) rather than reusing a cached import from elsewhere.
    previous = sys.modules.pop(MODULE_NAME, None)
    module = importlib.import_module(MODULE_NAME)
    try:
        yield module
    finally:
        sys.modules.pop(MODULE_NAME, None)
        if previous is not None:
            sys.modules[MODULE_NAME] = previous


def test_app_module_imports_successfully(imported_app_module):
    assert imported_app_module.app is not None


def test_client_factory_is_a_factory_not_an_instance(imported_app_module):
    from autosmart24.scraping.http_client import RateLimitedClient

    factory = imported_app_module._client_factory
    assert callable(factory)

    # This is the precise regression that broke production: at HEAD before
    # this fix, `_client_factory` would have been a `RateLimitedClient`
    # instance (no `__call__` method), so calling it here would raise
    # `TypeError: 'RateLimitedClient' object is not callable` -- the same
    # error `run_brand_sweep` hit the moment a sweep started.
    client = factory()
    try:
        assert isinstance(client, RateLimitedClient)
    finally:
        client.close()

    # Each call must build an independent client, not return a shared
    # singleton -- that's the whole point of passing a factory instead of
    # an instance to run_brand_sweep.
    other = factory()
    try:
        assert other is not client
    finally:
        other.close()


def test_seeds_tracked_brands_from_mvp_brands_on_first_startup(imported_app_module):
    from autosmart24.db.models import TrackedBrand
    from autosmart24.db.session import init_db

    module = imported_app_module
    init_db(module.engine)
    session = module.session_factory()
    try:
        module._seed_tracked_brands_if_empty(session)
        rows = session.execute(select(TrackedBrand)).scalars().all()
        assert {row.slug for row in rows} == {"fiat", "volkswagen", "bmw", "audi", "mercedes-benz"}
        assert all(row.year_from_years == module.SEED_MAX_LISTING_AGE_YEARS for row in rows)

        module._seed_tracked_brands_if_empty(session)  # must be idempotent
        rows_again = session.execute(select(TrackedBrand)).scalars().all()
        assert len(rows_again) == 5
    finally:
        session.close()


def test_seed_is_skipped_when_tracked_brands_already_populated(imported_app_module):
    import datetime as dt

    from autosmart24.db.models import BrandCatalog, TrackedBrand
    from autosmart24.db.session import init_db

    module = imported_app_module
    init_db(module.engine)
    session = module.session_factory()
    try:
        now = dt.datetime.utcnow()
        session.add(BrandCatalog(make_id=999, display_name="Custom", slug="custom", synced_at=now))
        session.add(
            TrackedBrand(
                make_id=999, slug="custom", display_name="Custom", paused=False,
                year_from_years=None, schedule_day_of_week=None, schedule_hour=3, schedule_minute=0,
                created_at=now,
            )
        )
        session.commit()

        module._seed_tracked_brands_if_empty(session)

        rows = session.execute(select(TrackedBrand)).scalars().all()
        assert {row.slug for row in rows} == {"custom"}  # MVP_BRANDS was NOT seeded on top
    finally:
        session.close()


# --- _start_scheduler --------------------------------------------------
#
# The tests below drive the FastAPI startup hook directly. It seeds
# tracked_brands (a no-op here since we pre-populate the table ourselves),
# schedules one APScheduler job per row using that row's own
# day_of_week/hour/minute, applies each row's paused flag, and finally calls
# scheduler.start() -- which spawns a real background thread. Each test
# MUST shut that scheduler down in a finally block, or the thread leaks into
# later tests in the same process.


def _seed_two_brands_with_distinct_schedules(session):
    import datetime as dt

    from autosmart24.db.models import BrandCatalog, TrackedBrand

    now = dt.datetime.utcnow()
    session.add(BrandCatalog(make_id=101, display_name="Alpha", slug="alpha", synced_at=now))
    session.add(BrandCatalog(make_id=102, display_name="Beta", slug="beta", synced_at=now))
    session.add(
        TrackedBrand(
            make_id=101, slug="alpha", display_name="Alpha", paused=False,
            year_from_years=5, schedule_day_of_week=None, schedule_hour=3, schedule_minute=0,
            created_at=now,
        )
    )
    session.add(
        TrackedBrand(
            make_id=102, slug="beta", display_name="Beta", paused=False,
            year_from_years=5, schedule_day_of_week="mon", schedule_hour=7, schedule_minute=30,
            created_at=now,
        )
    )
    session.commit()


def _hour_of(job):
    return job.trigger.fields[job.trigger.FIELD_NAMES.index("hour")].expressions[0].first


def test_start_scheduler_schedules_one_job_per_tracked_row_with_its_own_schedule(imported_app_module):
    from autosmart24.db.session import init_db

    module = imported_app_module
    init_db(module.engine)
    session = module.session_factory()
    try:
        _seed_two_brands_with_distinct_schedules(session)
    finally:
        session.close()

    try:
        module._start_scheduler()

        alpha_job = module.scheduler.scheduler.get_job("alpha")
        beta_job = module.scheduler.scheduler.get_job("beta")
        assert alpha_job is not None
        assert beta_job is not None
        assert _hour_of(alpha_job) == 3
        assert _hour_of(beta_job) == 7
    finally:
        module.scheduler.shutdown()


def test_start_scheduler_restores_paused_state_from_tracked_brands(imported_app_module):
    import datetime as dt

    from autosmart24.db.models import BrandCatalog, TrackedBrand
    from autosmart24.db.session import init_db

    module = imported_app_module
    init_db(module.engine)
    session = module.session_factory()
    try:
        now = dt.datetime.utcnow()
        session.add(BrandCatalog(make_id=201, display_name="Paused Co", slug="paused-brand", synced_at=now))
        session.add(BrandCatalog(make_id=202, display_name="Active Co", slug="active-brand", synced_at=now))
        session.add(
            TrackedBrand(
                make_id=201, slug="paused-brand", display_name="Paused Co", paused=True,
                year_from_years=5, schedule_day_of_week=None, schedule_hour=3, schedule_minute=0,
                created_at=now,
            )
        )
        session.add(
            TrackedBrand(
                make_id=202, slug="active-brand", display_name="Active Co", paused=False,
                year_from_years=5, schedule_day_of_week=None, schedule_hour=4, schedule_minute=0,
                created_at=now,
            )
        )
        session.commit()
    finally:
        session.close()

    try:
        module._start_scheduler()

        assert module.scheduler.is_paused("paused-brand") is True
        assert module.scheduler.is_paused("active-brand") is False
    finally:
        module.scheduler.shutdown()


def test_start_scheduler_does_not_create_duplicate_jobs(imported_app_module):
    from autosmart24.db.session import init_db

    module = imported_app_module
    init_db(module.engine)
    session = module.session_factory()
    try:
        _seed_two_brands_with_distinct_schedules(session)
        from autosmart24.db.models import TrackedBrand
        row_count = len(session.execute(select(TrackedBrand)).scalars().all())
    finally:
        session.close()

    try:
        module._start_scheduler()

        assert len(module.scheduler.scheduler.get_jobs()) == row_count
    finally:
        module.scheduler.shutdown()


# --- queue_controller wiring in _run_fn --------------------------------


def test_run_fn_skips_work_when_the_queue_is_halted(monkeypatch, db_session):
    """A halted queue must cost zero HTTP requests: that is the whole point
    of halting after an IP block."""
    import autosmart24.api.app as app_module

    called = []
    monkeypatch.setattr(app_module, "run_brand_sweep", lambda *a, **k: called.append(1))
    monkeypatch.setattr(app_module, "session_factory", lambda: db_session)
    app_module.queue_controller.halt("blocco di prova")
    try:
        app_module._run_fn(BrandConfig(slug="fiat", make_id=28, display_name="Fiat"))
    finally:
        app_module.queue_controller.resume()

    assert called == []


def test_run_fn_halts_the_queue_when_a_sweep_reports_blocked(monkeypatch, db_session):
    import autosmart24.api.app as app_module
    from autosmart24.db.models import ScrapeRun

    def fake_sweep(session, client_factory, brand, **kwargs):
        return ScrapeRun(brand=brand.display_name, started_at=dt.datetime.utcnow(), status="blocked")

    monkeypatch.setattr(app_module, "run_brand_sweep", fake_sweep)
    monkeypatch.setattr(app_module, "session_factory", lambda: db_session)
    app_module.queue_controller.resume()

    app_module._run_fn(BrandConfig(slug="fiat", make_id=28, display_name="Fiat"))
    try:
        assert app_module.queue_controller.is_halted() is True
        assert "Fiat" in app_module.queue_controller.state().reason
    finally:
        app_module.queue_controller.resume()


# --- requeue on error/partial -------------------------------------------


class _FakeRun:
    def __init__(self, status: str):
        self.status = status


@pytest.fixture()
def requeue_probe(imported_app_module, monkeypatch):
    """Runs _run_fn against a stubbed sweep and records any job it schedules."""
    from autosmart24.db.session import init_db

    module = imported_app_module
    # _run_fn queries tracked_brands for the year filter before calling the
    # (stubbed) sweep; the fresh in-memory engine from imported_app_module
    # has no schema yet.
    init_db(module.engine)
    added: list[dict] = []
    # Recorded so "nothing was requeued" assertions below can be paired with
    # "and the sweep actually ran" -- otherwise they'd pass the same way if
    # _run_fn exited early (dirty run_guard, halted queue_controller) without
    # ever reaching the sweep, which is not the behaviour under test.
    sweep_calls: list[str] = []

    def fake_add_job(fn, **kwargs):
        added.append(kwargs)

    monkeypatch.setattr(module.scheduler.scheduler, "add_job", fake_add_job)
    # The guard is process-global; a leftover entry would make _run_fn return
    # early and every assertion below would pass for the wrong reason.
    module.run_guard.release("fiat")

    def run_with(status: str, is_retry: bool = False, raises: bool = False):
        added.clear()

        def fake_sweep(*a, **k):
            sweep_calls.append(status)
            if raises:
                # This is the shape production actually produces for a
                # failed sweep: run_brand_sweep's own last-resort handler
                # sets status="error" on the run row internally and then
                # re-raises -- it never RETURNS a run with status="error".
                # A stub that instead returns _FakeRun("error") exercises a
                # code path production cannot reach.
                raise RuntimeError(f"synthetic sweep failure: {status}")
            return _FakeRun(status)

        monkeypatch.setattr(module, "run_brand_sweep", fake_sweep)
        brand = BrandConfig(slug="fiat", display_name="Fiat", make_id=31)
        if raises:
            with pytest.raises(RuntimeError):
                module._run_fn(brand, is_retry=is_retry)
        else:
            module._run_fn(brand, is_retry=is_retry)
        return added

    run_with.sweep_calls = sweep_calls
    return run_with


def test_a_failed_sweep_is_requeued_once_at_the_back_of_the_queue(requeue_probe):
    """The executor has a single worker, so a date-triggered job lands behind
    everything already submitted -- hours later, by which time a transient
    network fault has resolved. Fiat proved it on 29/07: failed at 15:12,
    recovered at 18:30 with 1,267 sales detected.

    The stub raises rather than returning _FakeRun("error"): run_brand_sweep
    deliberately re-raises after recording status="error" internally, so an
    exception unwinding out of it -- not a returned "error" run -- is the
    only shape a failed sweep actually takes in production."""
    added = requeue_probe("error", raises=True)
    assert len(added) == 1
    assert added[0]["trigger"] == "date"
    assert added[0]["kwargs"] == {"is_retry": True}


def test_a_partial_sweep_is_requeued(requeue_probe):
    """partial means the run did not evaluate sales -- its main job undone."""
    assert len(requeue_probe("partial")) == 1


def test_a_retry_that_fails_again_is_not_requeued(requeue_probe):
    """Audi failed identically five times on the same listing. A deterministic
    fault does not resolve by repetition, and a second retry only burns time.
    Exercises the exception path (see the note on the test above), which is
    the shape a retried sweep that fails again actually takes."""
    assert requeue_probe("error", is_retry=True, raises=True) == []
    # Must be "the sweep ran and correctly declined to requeue," not
    # "_run_fn exited before the sweep" -- both look like added == [].
    assert requeue_probe.sweep_calls == ["error"]


def test_a_blocked_sweep_is_never_requeued(requeue_probe):
    """Pressing on after a block lengthens the block."""
    assert requeue_probe("blocked") == []
    assert requeue_probe.sweep_calls == ["blocked"]


def test_a_successful_sweep_is_not_requeued(requeue_probe):
    assert requeue_probe("success") == []
    assert requeue_probe.sweep_calls == ["success"]


# --- guasto di rete: la coda aspetta invece di consumarsi (09/10/2026) --------


@pytest.fixture()
def sonda_rete(imported_app_module, monkeypatch):
    """_run_fn con una corsa finta che fallisce per rete un certo numero di
    volte e poi riesce, e con l'attesa della rete sostituita."""
    from autosmart24.db.session import init_db

    module = imported_app_module
    init_db(module.engine)
    accodati: list[dict] = []
    monkeypatch.setattr(module.scheduler.scheduler, "add_job", lambda fn, **kw: accodati.append(kw))
    module.run_guard.release("fiat")
    stato = {"chiamate": 0, "attese": 0}

    def prepara(*, fallimenti, errore, rete_torna=True):
        stato.update(chiamate=0, attese=0)
        accodati.clear()

        def corsa_finta(*a, **k):
            stato["chiamate"] += 1
            if stato["chiamate"] <= fallimenti:
                raise errore
            return _FakeRun("success")

        def attesa_finta(*a, **k):
            stato["attese"] += 1
            return rete_torna

        monkeypatch.setattr(module, "run_brand_sweep", corsa_finta)
        monkeypatch.setattr(module, "attendi_rete", attesa_finta)
        return BrandConfig(slug="fiat", display_name="Fiat", make_id=28)

    prepara.stato = stato
    prepara.accodati = accodati
    prepara.module = module
    return prepara


def test_un_guasto_di_rete_aspetta_e_riprende_la_stessa_marca(sonda_rete):
    marca = sonda_rete(fallimenti=1, errore=httpx.ConnectError("Temporary failure in name resolution"))
    sonda_rete.module._run_fn(marca)

    assert sonda_rete.stato["attese"] == 1
    assert sonda_rete.stato["chiamate"] == 2, "la marca va ripresa, non persa"
    assert sonda_rete.accodati == [], "ripresa subito: niente rimessa in fondo alla coda"


def test_se_la_rete_non_torna_entro_il_tetto_si_comporta_come_prima(sonda_rete):
    marca = sonda_rete(fallimenti=99, errore=httpx.ConnectError("Temporary failure in name resolution"),
                       rete_torna=False)
    with pytest.raises(httpx.ConnectError):
        sonda_rete.module._run_fn(marca)

    assert sonda_rete.stato["chiamate"] == 1
    assert len(sonda_rete.accodati) == 1, "rimessa in fondo alla coda una volta, come oggi"


def test_un_errore_non_di_rete_non_aspetta(sonda_rete):
    marca = sonda_rete(fallimenti=1, errore=RuntimeError("difetto del codice"))
    with pytest.raises(RuntimeError):
        sonda_rete.module._run_fn(marca)

    assert sonda_rete.stato["attese"] == 0
    assert sonda_rete.stato["chiamate"] == 1


def test_una_rete_che_va_e_viene_non_tiene_ferma_la_coda_per_sempre(sonda_rete):
    marca = sonda_rete(fallimenti=99, errore=httpx.ConnectError("Temporary failure in name resolution"))
    with pytest.raises(httpx.ConnectError):
        sonda_rete.module._run_fn(marca)

    assert sonda_rete.stato["chiamate"] == sonda_rete.module.MAX_RIPRESE_DOPO_RETE + 1
