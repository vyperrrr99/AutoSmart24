from __future__ import annotations

import datetime as dt
import logging
import os
import time

from sqlalchemy import select

from autosmart24.api.main import create_app
from autosmart24.config import BrandConfig, MVP_BRANDS
from autosmart24.db.models import BrandCatalog, ScrapeEvent, TrackedBrand
from autosmart24.db.session import make_engine, make_session_factory
from autosmart24.queue_control import QueueController
from autosmart24.rete import attendi_rete, e_errore_di_rete, rete_disponibile
from autosmart24.run_manager import run_brand_sweep
from autosmart24.scheduler import BrandRunGuard, BrandScheduler
from autosmart24.scraping.brand_catalog import fetch_brand_catalog
from autosmart24.scraping.http_client import make_client
from autosmart24.scraping.rate_control import BlockRateTracker

logger = logging.getLogger(__name__)

# APScheduler's own logging is off by default under uvicorn, which made a
# missed nightly trigger on 01/08 undiagnosable: no record of the job firing,
# being skipped, or erroring -- the absence of warnings proved nothing because
# no warnings could have appeared. Silence from the component that decides when
# the whole product runs is not something to find out about twice.
logging.getLogger("apscheduler").setLevel(logging.INFO)
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO)

MIN_DELAY_SECONDS = float(os.environ.get("SCRAPE_MIN_DELAY_SECONDS", "3"))
MAX_DELAY_SECONDS = float(os.environ.get("SCRAPE_MAX_DELAY_SECONDS", "8"))
CONCURRENCY = max(1, int(os.environ.get("SCRAPE_CONCURRENCY", "6")))
SESSION_REFRESH_REQUESTS = max(1, int(os.environ.get("SCRAPE_SESSION_REFRESH_REQUESTS", "30")))
# Used only to seed the initial per-brand year filter on first startup (see
# _seed_tracked_brands_if_empty) -- after that, each brand's own
# year_from_years column in tracked_brands is authoritative, editable from
# the dashboard.
SEED_MAX_LISTING_AGE_YEARS = int(os.environ.get("SCRAPE_MAX_LISTING_AGE_YEARS", "5"))

engine = make_engine()
session_factory = make_session_factory(engine)


def _on_backoff_change(multiplier: float) -> None:
    """Surface adaptive-backoff transitions on the dashboard, which is this
    project's only monitoring channel."""
    if multiplier > 1.0:
        message = f"Adaptive backoff engaged: request delays multiplied by {multiplier}"
    else:
        message = "Adaptive backoff released: request delays back to normal"
    logger.warning(message)
    session = session_factory()
    try:
        session.add(
            ScrapeEvent(
                run_id=None, brand=None, level="warning",
                message=message, url=None, created_at=dt.datetime.utcnow(),
            )
        )
        session.commit()
    except Exception:
        logger.exception("Failed to record backoff event")
        session.rollback()
    finally:
        session.close()


rate_controller = BlockRateTracker(on_backoff_change=_on_backoff_change)


def _client_factory():
    return make_client(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS, rate_controller=rate_controller)


scheduler = BrandScheduler()
run_guard = BrandRunGuard()
queue_controller = QueueController()


def _requeue_brand_sweep(brand: BrandConfig) -> None:
    # Back of the queue, not immediately: the executor has a single
    # worker, so a date-triggered job runs after everything already
    # submitted -- hours, by which time a transient network fault
    # has cleared. Once only: a deterministic fault fails identically
    # every time, as Audi demonstrated five times on one listing.
    # Nanosecond resolution, not replace_existing: two failures of
    # the same brand landing in the same wall-clock second (e.g.
    # a manual retry that fails fast) must each get their own
    # retry job, not silently collapse into one via a
    # ConflictingIdError-avoiding overwrite.
    scheduler.scheduler.add_job(
        _run_fn, args=[brand], kwargs={"is_retry": True}, trigger="date",
        id=f"retry-{brand.slug}-{time.time_ns()}",
    )


# Quante volte una marca si riprende dopo che la rete e' tornata. Una rete che
# va e viene non deve tenere ferma la coda all'infinito sulla stessa marca.
MAX_RIPRESE_DOPO_RETE = 3


def _evento_coda(brand: BrandConfig, level: str, message: str) -> None:
    session = session_factory()
    try:
        session.add(ScrapeEvent(
            run_id=None, brand=brand.display_name, level=level, message=message,
            url=None, created_at=dt.datetime.utcnow(),
        ))
        session.commit()
    finally:
        session.close()


def _run_fn(brand: BrandConfig, is_retry: bool = False) -> None:
    if queue_controller.is_halted():
        # Exit before opening a client: with the queue halted after a block,
        # every request we skip is one that would deepen the block.
        state = queue_controller.state()
        logger.warning("Skipping sweep for brand %s: queue halted (%s)", brand.slug, state.reason)
        session = session_factory()
        try:
            session.add(
                ScrapeEvent(
                    run_id=None, brand=brand.display_name, level="warning",
                    message=f"Run saltata: coda ferma ({state.reason})",
                    url=None, created_at=dt.datetime.utcnow(),
                )
            )
            session.commit()
        finally:
            session.close()
        return

    if not run_guard.try_acquire(brand.slug):
        logger.warning("Skipping sweep for brand %s: a sweep is already in progress", brand.slug)
        return
    try:
        session = session_factory()
        try:
            tracked = session.execute(
                select(TrackedBrand).where(TrackedBrand.slug == brand.slug)
            ).scalar_one_or_none()
            year_from = None
            if tracked is not None and tracked.year_from_years is not None:
                year_from = dt.date.today().year - tracked.year_from_years
            try:
                riprese = 0
                while True:
                    try:
                        run = run_brand_sweep(
                            session, _client_factory, brand,
                            concurrency=CONCURRENCY, year_from=year_from,
                            session_refresh_requests=SESSION_REFRESH_REQUESTS,
                        )
                        break
                    except Exception as exc:
                        # Un guasto di rete ferma la coda invece di
                        # consumarla: si aspetta che la rete torni e si
                        # riprende la stessa marca da capo. Vedi
                        # autosmart24/rete.py per il 09/10/2026. Qualunque
                        # altro errore, o una rete che non torna, prosegue
                        # verso il ritentativo in fondo alla coda qui sotto.
                        if riprese >= MAX_RIPRESE_DOPO_RETE or not e_errore_di_rete(exc):
                            raise
                        _evento_coda(brand, "warning", f"Rete assente ({exc}): la coda aspetta che torni")
                        if not attendi_rete(rete_disponibile, time.sleep):
                            _evento_coda(brand, "error", "Rete assente da oltre 3 ore: corsa chiusa")
                            raise
                        riprese += 1
                        session.rollback()
                        _evento_coda(brand, "info", "Rete tornata: riprendo la marca da capo")
            except Exception:
                # run_brand_sweep's own last-resort handler already records
                # status="error" on the run row and then deliberately
                # re-raises -- that raise is load-bearing (it is what
                # surfaces the failure in application logs; many tests
                # depend on it), so it is never caught here to swallow it.
                # But that also means run_brand_sweep NEVER returns a run
                # with status="error": the caller only ever sees that
                # outcome as an exception unwinding past this point. Without
                # this except, that exception would skip the requeue below
                # entirely, unwind straight out of _run_fn, and leave the
                # brand un-retried until its next scheduled cycle -- exactly
                # the gap that let a genuine failure go unretried.
                if not is_retry:
                    _requeue_brand_sweep(brand)
                    logger.warning(
                        "Sweep for %s raised; requeued once at the back of the queue", brand.slug,
                    )
                raise
            if run is not None and run.status == "blocked":
                queue_controller.halt(f"blocco rilevato su {brand.display_name}")
            elif run is not None and run.status in ("error", "partial") and not is_retry:
                _requeue_brand_sweep(brand)
                logger.warning(
                    "Sweep for %s ended %s; requeued once at the back of the queue",
                    brand.slug, run.status,
                )
        finally:
            session.close()
    finally:
        run_guard.release(brand.slug)


def _run_now_fn(brand: BrandConfig) -> None:
    scheduler.scheduler.add_job(_run_fn, args=[brand], trigger="date", id=f"manual-{brand.slug}-{int(time.time())}")


def _refresh_catalog_fn():
    client = _client_factory()
    try:
        return fetch_brand_catalog(client)
    finally:
        client.close()


app = create_app(
    session_factory=session_factory,
    scheduler=scheduler,
    run_now_fn=_run_now_fn,
    run_fn=_run_fn,
    refresh_catalog_fn=_refresh_catalog_fn,
    queue_controller=queue_controller,
)


def _seed_tracked_brands_if_empty(session) -> None:
    """Preserve today's 5-brand behavior on first startup after this feature
    ships. Daily-at-03:00 is not equivalent to the old SCRAPE_INTERVAL_DAYS=4
    -- interval-days and day/hour scheduling are different paradigms with no
    faithful conversion -- this is a disclosed, one-time default the user can
    change immediately from the dashboard."""
    already_seeded = session.execute(select(TrackedBrand.make_id)).first()
    if already_seeded is not None:
        return
    now = dt.datetime.utcnow()
    for brand in MVP_BRANDS:
        if session.get(BrandCatalog, brand.make_id) is None:
            session.add(
                BrandCatalog(make_id=brand.make_id, display_name=brand.display_name, slug=brand.slug, synced_at=now)
            )
        session.add(
            TrackedBrand(
                make_id=brand.make_id, slug=brand.slug, display_name=brand.display_name,
                paused=False, year_from_years=SEED_MAX_LISTING_AGE_YEARS,
                schedule_day_of_week=None, schedule_hour=3, schedule_minute=0, created_at=now,
            )
        )
    session.commit()


@app.on_event("startup")
def _start_scheduler():
    session = session_factory()
    try:
        _seed_tracked_brands_if_empty(session)
        rows = session.execute(select(TrackedBrand)).scalars().all()
        for row in rows:
            brand = BrandConfig(slug=row.slug, make_id=row.make_id, display_name=row.display_name)
            scheduler.schedule_brand(
                brand, run_fn=_run_fn,
                day_of_week=row.schedule_day_of_week, hour=row.schedule_hour, minute=row.schedule_minute,
            )
            if row.paused:
                scheduler.pause_brand(row.slug)
    finally:
        session.close()
    scheduler.start()


@app.on_event("shutdown")
def _stop_scheduler():
    scheduler.shutdown()
