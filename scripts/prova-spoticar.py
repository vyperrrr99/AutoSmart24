"""Una richiesta vera a spoticar.it, per sapere se il client funziona davvero.

Esiste perche' i test non possono rispondere a questa domanda. Il 05/09/2026 la
suite contava 419 test verdi mentre il client prendeva 403 su ogni richiesta:
le fixture erano state scaricate con curl (che parla HTTP/2 di default) e ogni
test usava mock che non toccano la rete. Akamai rifiuta l'HTTP/1.1 anche con
gli header perfetti -- misurato dallo stesso IP: curl --http2 risponde 200,
curl --http1.1 risponde 403.

Da lanciare prima di ogni giro e dopo ogni ricostruzione dell'immagine:

    sudo -n docker compose run --rm --no-deps app python /scripts/prova-spoticar.py

Esce 0 se il sito risponde, 1 altrimenti: utilizzabile come guardia in uno script.
"""
from __future__ import annotations

import sys

sys.path.insert(0, "/app/src")

from autosmart24.scraping.http_client import BlockedError  # noqa: E402
from autosmart24.spoticar.client import BASE_URL, make_spoticar_client  # noqa: E402
from autosmart24.spoticar.lista import estrai_marche_dichiarate  # noqa: E402

client = make_spoticar_client(min_delay_seconds=0, max_delay_seconds=1)
try:
    risposta = client.get(f"{BASE_URL}/trova-veicoli-usati")
except BlockedError as exc:
    print(f"BLOCCATO: {exc.status_code} su {exc.url}")
    print("Prima ipotesi da verificare: il client sta parlando HTTP/1.1.")
    print("Controllare che h2 sia installato e che make_spoticar_client passi http2=True.")
    raise SystemExit(1)
except Exception as exc:  # rete, TLS, DNS
    print(f"NON RAGGIUNGIBILE: {type(exc).__name__}: {exc}")
    raise SystemExit(1)

marche = estrai_marche_dichiarate(risposta.text)
print(f"OK  {risposta.status_code}  {risposta.http_version}  {len(risposta.text)} byte")
print(f"    {len(marche)} marche dichiarate dal pannello")
if risposta.http_version != "HTTP/2":
    print("    ATTENZIONE: non e' HTTP/2, il prossimo giro verra' rifiutato")
    raise SystemExit(1)
raise SystemExit(0)
