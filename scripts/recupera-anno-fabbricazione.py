#!/usr/bin/env python3
"""Recupera anno di fabbricazione e mercato d'origine sulle auto ancora in
vendita lette prima che le colonne esistessero (migrazione 0018).

Stesso schema di arricchisci-dotazioni.py, di cui riusa le sicurezze: parte
solo a scansione ferma, si ferma alla scadenza del blocco, si ferma subito se
il sito blocca. SCRIVE SOLO production_year e original_market. Non tocca
detail_scraped, status, sold_at, last_seen_at: un 404 qui non e' una vendita.

Una passata sola, per id crescente, sulle auto viste prima di LETTE_PRIMA_DEL.
A differenza delle dotazioni, qui NULL e' anche la risposta normale: tre
annunci su quattro non dichiarano l'anno. Ripartire da capo a fine giro, come
fa l'altro lavoro, rileggerebbe per sempre le stesse pagine. Le auto nuove le
legge gia' il giro notturno, con il campo.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text

sys.path.insert(0, "/app/src")

from autosmart24.scraping.concurrency import run_worker_pool  # noqa: E402
from autosmart24.scraping.detail_queue import fetch_detail  # noqa: E402
from autosmart24.scraping.http_client import BlockedError, make_client  # noqa: E402

CURSORE = "/app/stato/anno-fabbricazione-cursore.json"
FUSO = ZoneInfo("Europe/Rome")
# Il giorno in cui la migrazione 0018 e' entrata in produzione: da li' in poi
# la lettura notturna scrive gia' le colonne.
LETTE_PRIMA_DEL = "2026-11-09"
# Come arricchisci-dotazioni.py, misurato il 10/08: ~41 auto al minuto a
# concorrenza 4, 1.850 in meno di 50 minuti.
CONCORRENZA = 4
BLOCCO = 1850
LOTTO_DB = 500
SCADENZA_MINUTI = 50

FILTRO = ("status='active' AND detail_scraped AND production_year IS NULL "
          "AND original_market IS NULL AND first_seen_at < :limite AND id > :c")


def _ora_locale() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).astimezone(FUSO)


def _leggi_cursore() -> str:
    try:
        with open(CURSORE) as f:
            return json.load(f).get("ultimo_id", "")
    except (FileNotFoundError, ValueError):
        return ""


def _scrivi_cursore(ultimo_id: str, fatte: int) -> None:
    try:
        with open(CURSORE, "w") as f:
            json.dump({"ultimo_id": ultimo_id,
                       "aggiornato": _ora_locale().strftime("%d/%m/%Y %H:%M"),
                       "auto_con_anno_nel_blocco": fatte}, f)
    except OSError as e:
        print(f"  ATTENZIONE: cursore NON salvato ({e}). Manca il mount di stato/?")


def scanner_libero(conn) -> tuple[bool, str]:
    riga = conn.execute(text(
        "SELECT brand FROM scrape_runs WHERE status='running' "
        "AND started_at >= now() - interval '12 hours' LIMIT 1")).fetchone()
    if riga:
        return False, f"scansione in corso ({riga[0]}) — non parto"
    return True, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocco", type=int, default=BLOCCO)
    ap.add_argument("--scadenza-minuti", type=int, default=SCADENZA_MINUTI)
    ap.add_argument("--concorrenza", type=int, default=CONCORRENZA)
    args = ap.parse_args()

    adesso = _ora_locale()
    scadenza = time.monotonic() + args.scadenza_minuti * 60
    cursore = _leggi_cursore()
    engine = create_engine(os.environ["DATABASE_URL"])
    par = {"c": cursore, "limite": LETTE_PRIMA_DEL}

    with engine.connect() as conn:
        ok, perche = scanner_libero(conn)
        if not ok:
            print(f"  {perche}")
            return 0
        restanti = conn.execute(text(f"SELECT count(*) FROM listings WHERE {FILTRO}"), par).scalar()
        righe = conn.execute(text(
            f"SELECT id, url FROM listings WHERE {FILTRO} ORDER BY id LIMIT :n"),
            {**par, "n": args.blocco}).fetchall()

    if not righe:
        print("  nessuna auto da trattare: il recupero e' completo")
        return 0

    print(f"=== blocco avviato {adesso:%d/%m %H:%M} · {len(righe)} auto "
          f"(ne restano {restanti}) ===", flush=True)

    def lavora(job, client):
        lid, url = job
        r = fetch_detail(client, url)
        # 404/410: non e' una vendita, lo decide il giro notturno.
        if r.sold or not r.data:
            return []
        return [(lid, r.data)]

    lette = con_anno = 0
    interrotto = bloccati = False
    lotto: list[tuple] = []

    def scarica(lotto):
        if not lotto:
            return
        with engine.connect() as conn:
            for lid, d in lotto:
                conn.execute(text(
                    "UPDATE listings SET production_year = :py, original_market = :om WHERE id = :id"),
                    {"py": d["production_year"], "om": d["original_market"], "id": lid})
            conn.commit()

    try:
        for lid, dati in run_worker_pool(
            jobs=[(r[0], r[1]) for r in righe],
            worker_fn=lavora,
            client_factory=lambda: make_client(3.0, 8.0),
            concurrency=args.concorrenza,
            session_refresh_requests=200,
        ):
            lette += 1
            if dati["production_year"] is not None or dati["original_market"] is not None:
                lotto.append((lid, dati))
                con_anno += 1
            if len(lotto) >= LOTTO_DB:
                scarica(lotto)
                lotto = []
            if time.monotonic() > scadenza:
                print("  scadenza raggiunta: chiudo il blocco qui")
                interrotto = True
                break
    except BlockedError as e:
        bloccati = True
        print(f"  BLOCCATI dal sito ({e}) — mi fermo subito")
    finally:
        scarica(lotto)

    # Il cursore avanza solo a blocco completo: i worker restituiscono fuori
    # ordine. Le auto rilette dopo uno stop anticipato senza anno sono il
    # costo, piccolo, di non saltarne nessuna.
    completo = not (interrotto or bloccati)
    if completo:
        _scrivi_cursore(max(r[0] for r in righe), con_anno)

    print(f"=== chiuso {_ora_locale():%H:%M} · lette {lette}/{len(righe)} · con anno o mercato "
          f"{con_anno} · blocco completo: {'si' if completo else 'no, il cursore resta fermo'} ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
