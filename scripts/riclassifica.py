#!/usr/bin/env python3
"""Re-examines the sales the last round declared, and records what it changed.

Runs after a full round rather than inside a brand sweep: the closure rule
needs a dealer's whole stock, and a dealer sells across brands swept hours
apart.

`--dry-run` reports without writing, which is how the thresholds were checked
against live data before this was first let loose on the database.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

sys.path.insert(0, "/app/src")

from autosmart24.db.models import ScrapeEvent, ScrapeRun, TrackedBrand  # noqa: E402
from autosmart24.networks import (  # noqa: E402
    SellerNetworks, collapse_duplicate_sales, collapse_twins_sold_together, deduplicate_networks,
    misura_codici,
)
from autosmart24.removal import (  # noqa: E402
    RICONTROLLO_GIORNI, reclassify_late_republications, reclassify_removals, resolve_quarantine,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--hours", type=float, default=None,
                    help="window to re-examine; defaults to the last round's start")
    ap.add_argument("--since", default=None,
                    help="UTC start of the window (ISO, e.g. 2026-09-24T10:40:00);"
                         " riclassifica-notturna.sh passes the previous reclassification")
    ap.add_argument("--ripubblicazioni-dal", default=None,
                    help="UTC (ISO): riesamina per ripubblicazioni tardive le vendite da questa"
                         " data invece che degli ultimi 6 mesi -- per il recupero dello storico")
    args = ap.parse_args()

    engine = create_engine(os.environ["DATABASE_URL"])
    with Session(engine) as session:
        if args.since is not None:
            since = dt.datetime.fromisoformat(args.since)
        elif args.hours is not None:
            since = dt.datetime.utcnow() - dt.timedelta(hours=args.hours)
        else:
            # The round's own start: one run per tracked brand. The count is
            # read, not written down -- it was a literal 26 until 25/09/2026,
            # and when the brands became 38 on 11/09 the first twelve of every
            # round (Fiat, Audi, BMW, Ford...) fell outside the window and
            # their sales were never re-examined for two weeks.
            n = session.execute(
                select(func.count()).select_from(TrackedBrand).where(TrackedBrand.paused.is_(False))
            ).scalar_one()
            since = session.execute(
                select(ScrapeRun.started_at).order_by(ScrapeRun.started_at.desc()).limit(max(n, 1))
            ).scalars().all()
            since = min(since) if since else dt.datetime.utcnow() - dt.timedelta(hours=12)

        print(f"riesamino le vendite dichiarate dopo {since:%d/%m %H:%M} UTC", flush=True)
        # Resolved before this round's holds are added, so the two never mix:
        # what is confirmed here has been absent for the full window, not for
        # the few minutes since reclassification put it there.
        confirmed = resolve_quarantine(session, now=dt.datetime.utcnow())

        # Deduplicate before judging sales. A network's nine copies of one car
        # disappear together, and each would otherwise be counted as its own
        # sale in the figure the BI is built on.
        nets = SellerNetworks.load()
        marked = deduplicate_networks(session, nets)
        # Dopo il collegamento delle copie, su cui si misura: quali reti danno
        # un codice di magazzino per account.
        per_account = misura_codici(session, nets)
        collapsed = collapse_duplicate_sales(session, since=since)
        # Prima della regola delle ripubblicazioni, che di una copia venduta
        # insieme non fa un successore. Sugli ultimi 6 mesi come quella.
        collapsed += collapse_twins_sold_together(
            session, nets, since=dt.datetime.utcnow() - dt.timedelta(days=RICONTROLLO_GIORNI))
        changed = reclassify_removals(session, since=since)
        # Le ripubblicazioni arrivate dopo la notte della vendita, che
        # reclassify_removals non vede: ogni vendita resta osservata 60 giorni,
        # e ogni notte si ricontrollano gli ultimi 6 mesi.
        tardive = reclassify_late_republications(
            session, now=dt.datetime.utcnow(),
            since=dt.datetime.fromisoformat(args.ripubblicazioni_dal) if args.ripubblicazioni_dal else None,
            reti=nets,
        )
        if tardive:
            changed["republished_late"] += tardive

        total = sum(changed.values())
        for reason, n in changed.most_common():
            print(f"  {reason:16} {n:>6}", flush=True)
        print(f"  {'TOTALE':16} {total:>6}", flush=True)
        print(f"  quarantene scadute confermate come vendite: {confirmed}", flush=True)
        print(f"  reti: {len(nets.networks)} · copie marcate {marked} · vendite duplicate tolte {collapsed}"
              f" · reti con un codice per account {len(per_account)}", flush=True)

        if args.dry_run:
            session.rollback()
            print("dry-run: nessuna modifica scritta", flush=True)
            return 0

        if total:
            # On the dashboard, which is this project's only monitoring
            # channel. A step that quietly removes a fifth of the sales figure
            # has to announce itself.
            session.add(ScrapeEvent(
                run_id=None, brand=None, level="info",
                message=("Riclassificate " + str(total) + " sparizioni non attribuibili a vendita: "
                         + ", ".join(f"{k} {v}" for k, v in changed.most_common())),
                url=None, created_at=dt.datetime.utcnow(),
            ))
        session.commit()
        print("scritto", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
