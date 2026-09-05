from __future__ import annotations

import time
from typing import Callable

from autosmart24.scraping.http_client import RateLimitedClient, make_client
from autosmart24.scraping.rate_control import BlockRateTracker

BASE_URL = "https://www.spoticar.it"

# Akamai su spoticar.it non guarda lo user-agent da solo, ne' il fingerprint
# TLS, ne' esegue JavaScript: guarda se l'insieme degli header e' quello
# completo di un browser. Misurato il 04/09/2026 -- togliendone uno qualsiasi
# si torna a 403 su ogni pagina, robots.txt compreso; rimettendolo passa.
#
# Non toccare questo dizionario "per pulizia": ogni voce e' stata pagata con
# una prova. Se un giorno il sito ricomincia a rispondere 403, la prima cosa
# da fare e' confrontare questi header con quelli di un browser vero, non
# ipotizzare un blocco per volume.
SPOTICAR_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
    "sec-ch-ua": '"Chromium";v="126", "Not)A;Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


def make_spoticar_client(
    min_delay_seconds: float = 3.0,
    max_delay_seconds: float = 8.0,
    rate_controller: BlockRateTracker | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    retries: int = 2,
) -> RateLimitedClient:
    client = make_client(
        min_delay_seconds=min_delay_seconds,
        max_delay_seconds=max_delay_seconds,
        rate_controller=rate_controller,
        sleep_fn=sleep_fn,
        retries=retries,
        extra_headers=SPOTICAR_HEADERS,
        # Obbligatorio, non opzionale: in HTTP/1.1 Akamai risponde 403 a
        # qualunque richiesta, header perfetti compresi.
        http2=True,
    )
    # make_client sceglie uno user-agent a caso fra quelli di AutoScout24;
    # SPOTICAR_HEADERS lo sovrascrive, ma il campo dell'oggetto resterebbe
    # incoerente con cio' che viene davvero inviato.
    client.user_agent = SPOTICAR_HEADERS["User-Agent"]
    return client
