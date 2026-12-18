#!/usr/bin/env python3
"""Sistema le auto rimaste scritte «Citroën» dopo il difetto della dieresi.

UNA TANTUM. Dal 30/10/2026 AutoScout scrive «Citroën»; fino alla correzione del
15/12 lo scraper salvava quella grafia e poi cercava le auto per «Citroen». Ogni
notte, ritrovando una di queste righe, la scartava come riuso di id («già
presente sotto la marca Citroën») SENZA aggiornare last_seen_at; e la conferma
di vendita, che cerca per marca seguita, non la vedeva mai sparire. Risultato:
auto sparite dal sito rimaste `active`, invisibili alla BI, con una data di
ultimo avvistamento falsa.

La notte del 16/12, col codice corretto, le auto ancora in vendita sono passate
da sole a «Citroen». Quelle rimaste «Citroën» sono sparite. Per ognuna:

  ultima presenza = il massimo fra last_seen_at e l'ultimo evento «già presente
                    sotto la marca Citroën» di un giro Citroen
  vendita         = la fine della ricerca del primo giro Citroen partito dopo
                    l'ultima presenza: la data che il codice le avrebbe dato
  origine         = correzione_citroen, nel registro dei cambi di stato

Poi, solo su queste righe, le regole notturne che guardano la notte della
vendita e che quindi non le vedrebbero mai (la data e' vecchia):
  - copie di rete (duplicate_of) -> removed, come collapse_duplicate_sales
  - ripubblicata / gemella ancora in vendita dallo stesso concessionario ->
    removed, come reclassify_removals
La chiusura di un concessionario (DEALER_CLOSURE) NON si applica: conta le
auto sparite nella stessa notte, e qui sette settimane di sparizioni
sembrerebbero una chiusura per ogni concessionario Citroen.

Le regole che ogni notte riguardano gli ultimi 6 mesi (gemelle vendute insieme,
ripubblicazioni tardive) le passano da sole nella riclassificazione della notte
dopo. La prova a vuoto le esegue comunque, per mostrare cosa faranno.

Rete di sicurezza: un'auto qui data per venduta che fosse ancora online, appena
la ricerca la ritrova torna `active` (ricerca_ritorno), come ogni vendita smentita.

  docker compose run --rm --no-deps -v "$PWD/scripts:/scripts" \\
    -v "$PWD/config:/app/config" app python /scripts/correggi-citroen.py
  (aggiungere --applica per scrivere; senza, tutto si annulla alla fine)
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections import Counter, defaultdict

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

sys.path.insert(0, "/app/src")

from autosmart24 import stato  # noqa: E402
from autosmart24.db.models import Listing, ScrapeRun  # noqa: E402
from autosmart24.networks import SellerNetworks, collapse_twins_sold_together  # noqa: E402
from autosmart24.removal import (  # noqa: E402
    RICONTROLLO_GIORNI, RemovalReason, _fingerprint, reclassify_late_republications,
)
from autosmart24.stato import cambia_stato  # noqa: E402

ORIGINE = "correzione_citroen"
ORIGINE_SENZA_SCHEDA = "correzione_citroen_senza_scheda"
GRAFIA_SBAGLIATA = "Citroën"
GRAFIA_GIUSTA = "Citroen"
DIFETTO_DAL = dt.datetime(2026, 10, 29)


def ultime_presenze(session: Session) -> dict[str, dt.datetime]:
    righe = session.execute(text("""
        SELECT substring(message from '[0-9a-f-]{36}') AS id, max(created_at)
          FROM scrape_events
         WHERE created_at > :dal AND brand = :giusta
           AND message LIKE '%già presente sotto la marca ' || :sbagliata || '%'
         GROUP BY 1"""), {"dal": DIFETTO_DAL, "giusta": GRAFIA_GIUSTA, "sbagliata": GRAFIA_SBAGLIATA})
    return {r[0]: r[1] for r in righe}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--applica", action="store_true", help="scrive; senza, prova a vuoto")
    args = ap.parse_args()

    engine = create_engine(os.environ["DATABASE_URL"])
    with Session(engine) as session:
        session.execute(text("SET LOCAL lock_timeout = '10s'"))

        righe = session.execute(
            select(Listing).where(Listing.brand == GRAFIA_SBAGLIATA)).scalars().all()
        print(f"righe «{GRAFIA_SBAGLIATA}»: {len(righe)}  "
              f"(stati: {dict(Counter(r.status for r in righe))})")
        if not righe:
            return 0

        giri = session.execute(
            select(ScrapeRun).where(ScrapeRun.brand == GRAFIA_GIUSTA,
                                    ScrapeRun.search_finished_at.is_not(None),
                                    ScrapeRun.started_at > DIFETTO_DAL)
            .order_by(ScrapeRun.started_at)).scalars().all()
        eventi = ultime_presenze(session)

        presenze: dict[str, dt.datetime] = {}
        da_eventi = 0
        for row in righe:
            ev = eventi.get(row.id)
            presenze[row.id] = max(row.last_seen_at, ev) if ev else row.last_seen_at
            if ev and ev > row.last_seen_at:
                da_eventi += 1

        # Senza scheda non c'e' dealer_id, e le regole notturne non hanno con
        # cosa confrontare (vedi RemovalReason.REDIRECT_UNVERIFIED). Il
        # controllo sostitutivo, deciso dall'utente il 18/12: la stessa auto
        # (modello, immatricolazione, alimentazione, km) dallo stesso venditore
        # (nome e citta') ancora in vendita, o pubblicata dopo l'ultima
        # presenza, dice che questa non e' una vendita. «Ancora in vendita»
        # vuol dire vista davvero: le altre righe «Citroën» sono `active` solo
        # per il difetto.
        nomi = {r.seller_company_name for r in righe
                if r.dealer_id is None and r.seller_company_name}
        altre: dict[tuple, list] = defaultdict(list)
        if nomi:
            for o in session.execute(select(
                    Listing.id, Listing.brand, Listing.status, Listing.first_seen_at,
                    Listing.seller_company_name, Listing.city, Listing.model,
                    Listing.first_registration, Listing.fuel, Listing.mileage_km,
            ).where(Listing.brand.in_((GRAFIA_GIUSTA, GRAFIA_SBAGLIATA)),
                    Listing.seller_company_name.in_(nomi))):
                altre[(o.seller_company_name, o.city, o.model, o.first_registration,
                       o.fuel, o.mileage_km)].append(o)

        def stessa_auto_altrove(row: Listing, presenza: dt.datetime):
            chiave = (row.seller_company_name, row.city, row.model, row.first_registration,
                      row.fuel, row.mileage_km)
            for o in altre.get(chiave, []):
                if o.id == row.id:
                    continue
                if o.first_seen_at > presenza - dt.timedelta(days=1):
                    return o.id, RemovalReason.REPUBLISHED
                if o.status == "active" and o.brand == GRAFIA_GIUSTA:
                    return o.id, RemovalReason.TWIN_ON_SALE
            return None

        nostre: dict[str, Listing] = {}
        solo_rinominate = 0
        senza_scheda: Counter = Counter()
        for row in righe:
            presenza = presenze[row.id]
            giro = next((g for g in giri if g.started_at > presenza), None)
            row.brand = GRAFIA_GIUSTA
            row.last_seen_at = presenza
            if giro is None or row.status != "active":
                # Vista nell'ultimo giro: e' ancora in vendita, cambia solo la grafia.
                solo_rinominate += 1
                continue
            if row.dealer_id is not None:
                cambia_stato(row, "sold", ORIGINE)
                row.sold_at = giro.search_finished_at
                nostre[row.id] = row
                continue
            trovata = stessa_auto_altrove(row, presenza) if row.seller_company_name else None
            if trovata:
                cambia_stato(row, "removed", ORIGINE_SENZA_SCHEDA)
                row.removal_reason = trovata[1]
                if trovata[1] == RemovalReason.REPUBLISHED:
                    row.republished_as = trovata[0]
                senza_scheda[f"removed ({trovata[1]})"] += 1
            else:
                cambia_stato(row, "sold", ORIGINE_SENZA_SCHEDA)
                row.sold_at = giro.search_finished_at
                senza_scheda["sold (non verificabile)" if row.seller_company_name
                             else "sold (senza nome venditore)"] += 1
            nostre[row.id] = row
        session.flush()
        print(f"ultima presenza corretta dagli eventi di riuso: {da_eventi}")
        print(f"solo rinominate (ancora in vendita): {solo_rinominate}")
        print(f"con scheda, date per vendute: {sum(1 for r in nostre.values() if r.dealer_id is not None)}")
        print(f"senza scheda: {dict(senza_scheda)}")

        # Copie di rete: la vendita resta al solo annuncio canonico.
        copie = 0
        for row in nostre.values():
            if row.status == "sold" and row.duplicate_of is not None:
                cambia_stato(row, "removed", stato.RETI_VENDITE_DUPLICATE)
                row.removal_reason = "duplicate_listing"
                row.sold_at = None
                copie += 1
        print(f"copie di rete -> removed: {copie}")

        # Ripubblicata o gemella ancora in vendita dallo stesso concessionario.
        vendute = [r for r in nostre.values() if r.status == "sold" and r.dealer_id is not None]
        dealer = {r.dealer_id for r in vendute}
        vive = session.execute(select(Listing).where(
            Listing.status == "active", Listing.dealer_id.in_(dealer))).scalars().all() if dealer else []
        per_impronta: dict[tuple, list[Listing]] = defaultdict(list)
        per_riferimento: dict[tuple, list[Listing]] = defaultdict(list)
        for v in vive:
            per_impronta[_fingerprint(v)].append(v)
            if v.cross_reference_id:
                per_riferimento[(v.dealer_id, v.cross_reference_id)].append(v)
        regole: Counter = Counter()
        for row in vendute:
            motivo = None
            if row.cross_reference_id:
                for c in per_riferimento.get((row.dealer_id, row.cross_reference_id), []):
                    if _fingerprint(c) == _fingerprint(row):
                        motivo = RemovalReason.REPUBLISHED
                        row.republished_as = c.id
                        break
            if motivo is None and per_impronta.get(_fingerprint(row)):
                motivo = RemovalReason.TWIN_ON_SALE
            if motivo is None:
                continue
            cambia_stato(row, "removed", stato.RICLASSIFICAZIONE_SPARIZIONI)
            row.sold_at = None
            row.removal_reason = motivo
            regole[motivo] += 1
        session.flush()
        print(f"ripubblicate / gemelle in vendita -> removed: {dict(regole)}  "
              f"(senza dealer_id, regole non applicabili: "
              f"{sum(1 for r in nostre.values() if r.dealer_id is None)})")

        # Le regole notturne sui 6 mesi (gemelle vendute insieme, ripubblicazioni
        # tardive) le passa la riclassificazione di stanotte, con la sua origine.
        # Nella prova girano qui, solo per vedere cosa faranno.
        if not args.applica:
            prima = {i: r.status for i, r in nostre.items()}
            nets = SellerNetworks.load()
            adesso = dt.datetime.utcnow()
            gemelle = collapse_twins_sold_together(
                session, nets, since=adesso - dt.timedelta(days=RICONTROLLO_GIORNI))
            tardive = reclassify_late_republications(session, now=adesso, reti=nets)
            session.flush()
            for r in nostre.values():
                session.refresh(r)
            cambiate_nostre = sum(1 for i, r in nostre.items() if r.status != prima[i])
            print(f"regole dei 6 mesi (stanotte): gemelle {gemelle}, ripubblicazioni tardive "
                  f"{tardive}; di cui sulle nostre righe {cambiate_nostre}, sulle altre marche "
                  f"{gemelle + tardive - cambiate_nostre} (il lavoro normale della notte)")

        print("\nesito per settimana della vendita (data calcolata):")
        per_sett: dict[dt.date, Counter] = defaultdict(Counter)
        for r in nostre.values():
            # La settimana della data calcolata, anche per chi l'ha persa.
            giro = next(g for g in giri if g.started_at > r.last_seen_at)
            sett = (giro.search_finished_at - dt.timedelta(days=giro.search_finished_at.weekday())).date()
            per_sett[sett][r.status] += 1
        stati = ("sold", "removed", "quarantine")
        print(f"  {'settimana':10} " + " ".join(f"{s:>10}" for s in stati))
        for sett in sorted(per_sett):
            print(f"  {sett:%d/%m/%Y} " + " ".join(f"{per_sett[sett][s]:>10}" for s in stati))
        tot = Counter(r.status for r in nostre.values())
        print(f"  {'TOTALE':10} " + " ".join(f"{tot[s]:>10}" for s in stati))

        print("\nrighe scritte da questa correzione nel registro dei cambi di stato:")
        for origine, prima_s, dopo_s, n in session.execute(text("""
                SELECT origin, status_before, status_after, count(*) FROM listing_status_history
                 WHERE xmin = pg_current_xact_id()::xid GROUP BY 1,2,3 ORDER BY 1,2,3""")):
            print(f"  {origine:42} {prima_s or '-':>10} -> {dopo_s or '-':10} {n:>6}")

        if not args.applica:
            session.rollback()
            print("\nprova a vuoto: nessuna modifica scritta")
            return 0
        session.commit()
        print("\napplicata")
    return 0


if __name__ == "__main__":
    sys.exit(main())
