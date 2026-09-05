from __future__ import annotations

import logging
import time
from typing import Callable

import httpx

from autosmart24.scraping.http_client import RateLimitedClient, make_client
from autosmart24.scraping.rate_control import BlockRateTracker

logger = logging.getLogger(__name__)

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
    # Il robots.txt di spoticar.it dichiara "Crawl-delay: 10" ai crawler che
    # nomina (misurato il 05/09/2026, docs/FOLLOW-UP.md: "Ritmo dichiarato
    # dal sito"). 3-8 secondi (l'intervallo ereditato da AutoScout24, che non
    # ha questo vincolo) sta sotto quella richiesta quasi sempre; 8-12
    # secondi ci sta sempre sopra, centrata sul valore dichiarato invece che
    # a ridosso di esso. E' la misura piu' difendibile fra quelle possibili
    # e costa solo tempo di orologio, non complessita'.
    min_delay_seconds: float = 8.0,
    max_delay_seconds: float = 12.0,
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


# Ogni quante richieste si ricostruisce da zero il client HTTP durante il
# giro Spoticar.
#
# Lato AutoScout24 questo si chiama SCRAPE_SESSION_REFRESH_REQUESTS
# (api/app.py) e vale 30 di default; run_manager.py lo passa a
# run_worker_pool (scraping/concurrency.py), che chiude e ricrea il client di
# ogni worker thread una volta raggiunto quel numero. Il giro Spoticar usava
# finora UN SOLO client per l'intero giro -- fino a 690 pagine di
# concessionari piu' liste, dettagli e controlli di sparizione, potenzialmente
# qualche migliaio di richieste sulla stessa sessione HTTP/2.
#
# Il numero qui sotto e' preso identico al default AutoScout24 come punto di
# partenza onesto: non e' una misura fatta su Spoticar, che il blocco del
# 05/09/2026 impedisce di rimisurare adesso senza rischiare di riattivarlo.
SESSION_REFRESH_REQUESTS = 30


class ClientConRicambio:
    """Un client che si ricostruisce da zero ogni `refresh_ogni` richieste.

    Lato AutoScout24 questo lo fa run_worker_pool (scraping/concurrency.py):
    un pool di worker thread che, prima di ogni richiesta, chiude e ricrea il
    client se ha gia' fatto abbastanza richieste con quello attuale. Il giro
    Spoticar non ha un pool -- fa tutte le richieste in sequenza in un solo
    processo (sitemap, poi i concessionari, poi liste, dettagli e controlli
    di sparizione) -- quindi qui il ricambio e' un contatore semplice invece
    della logica di quel pool, ma il principio e' lo stesso: non tenere la
    stessa sessione HTTP aperta per l'intero giro.

    Il contatore avanza per OGNI tentativo, riuscito o no: un client appena
    bloccato e' un client che vale comunque la pena ricambiare, la stessa
    scelta fatta in run_worker_pool per un job fallito.
    """

    def __init__(
        self,
        client_factory: Callable[[], RateLimitedClient],
        *,
        refresh_ogni: int = SESSION_REFRESH_REQUESTS,
    ):
        self._client_factory = client_factory
        self._refresh_ogni = max(1, refresh_ogni)
        self._client = client_factory()
        self._richieste = 0
        # Stato di navigazione della sessione corrente: vedi get() sotto.
        # Vive qui (non in RateLimitedClient) perche' e' questa classe a
        # possedere il concetto di "sessione" -- e' lei che decide quando un
        # client va ricostruito da zero.
        self._prima_richiesta = True
        self._url_precedente: str | None = None

    def get(self, url: str, follow_redirects: bool | None = None) -> httpx.Response:
        headers = None
        if not self._prima_richiesta:
            # SPOTICAR_HEADERS manda gia' "Sec-Fetch-Site: none" e nessun
            # Referer, che e' cio' che un browser manda alla primissima
            # richiesta di una navigazione (arrivo da fuori, o URL digitato).
            # Muovendosi da una pagina all'altra dello stesso sito manda
            # invece "same-origin" e un Referer verso la pagina di
            # provenienza: ripetere "none" per migliaia di richieste di fila,
            # come faceva questo client prima, e' un segnale che nessun
            # browser vero produce. Misura e decisione del 05/09/2026
            # (docs/FOLLOW-UP.md, "Header coerenti").
            headers = {"Sec-Fetch-Site": "same-origin", "Referer": self._url_precedente}
        try:
            return self._client.get(url, follow_redirects=follow_redirects, headers=headers)
        finally:
            # Nel finally, non dopo il return: un'eccezione (BlockedError
            # compreso) non deve saltare il conteggio ne' l'aggiornamento
            # dello stato di navigazione sotto, altrimenti un client appena
            # bloccato resterebbe in uso invece di essere ricambiato, e la
            # richiesta successiva ripeterebbe "none" come se questa non
            # fosse mai partita.
            self._prima_richiesta = False
            self._url_precedente = url
            self._richieste += 1
            if self._richieste >= self._refresh_ogni:
                self._client.close()
                self._client = self._client_factory()
                self._richieste = 0
                # Un client ricostruito e' una sessione nuova agli occhi di
                # Akamai: la prima richiesta della sessione nuova deve
                # tornare a "none", coerente con un visitatore che non ha
                # ancora navigato da nessuna parte.
                self._prima_richiesta = True
                self._url_precedente = None

    def close(self) -> None:
        self._client.close()


def _logga_cambio_backoff(moltiplicatore: float) -> None:
    """Rende visibile sul log il backoff adattivo. Spoticar non ha una
    dashboard che legga eventi di scraping come AutoScout24 (ScrapeEvent):
    il log di questo processo, catturato da spoticar-giro.sh, e' l'unico
    canale di osservazione che questo giro ha."""
    if moltiplicatore > 1.0:
        logger.warning(
            "Spoticar: backoff adattivo attivato, i ritardi sono moltiplicati per %s",
            moltiplicatore,
        )
    else:
        logger.warning("Spoticar: backoff adattivo disattivato, ritardi tornati normali")


def crea_client_factory(
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[Callable[[], RateLimitedClient], BlockRateTracker]:
    """Il client_factory usato dal giro Spoticar, con il rallentamento
    adattivo gia' agganciato.

    Il parametro `rate_controller` esiste in make_spoticar_client (e in
    RateLimitedClient) fin dalla nascita del client Spoticar, ma senza
    un'istanza di BlockRateTracker da passargli non faceva nulla: lo script
    chiamava make_spoticar_client() senza altri argomenti. Lato AutoScout24
    questo aggancio esiste in api/app.py (rate_controller = BlockRateTracker(
    on_backoff_change=...)); qui non esisteva affatto.

    Un solo BlockRateTracker e' condiviso da tutti i client che la factory
    costruisce (anche dopo un ricambio di ClientConRicambio): il tasso di
    blocco osservato descrive il sito, non l'oggetto client in uso in quel
    momento, e ricominciare a contare da zero a ogni ricambio negherebbe
    l'adattamento che questa funzione esiste per introdurre.
    """
    rate_controller = BlockRateTracker(on_backoff_change=_logga_cambio_backoff)

    def _factory() -> RateLimitedClient:
        return make_spoticar_client(rate_controller=rate_controller, sleep_fn=sleep_fn)

    return _factory, rate_controller
