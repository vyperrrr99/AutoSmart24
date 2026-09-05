from __future__ import annotations

import logging
import time
from typing import Callable

import httpx

from autosmart24.scraping.http_client import BlockedError, RateLimitedClient, make_client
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
    # secondi e' centrato sul valore dichiarato -- ci sta sotto circa meta'
    # delle volte e sopra l'altra meta', con una media di 10.
    #
    # La frase precedente diceva "ci sta sempre sopra": era falsa meta' delle
    # volte. Corretta la frase invece di alzare l'intervallo a 10-14 perche'
    # il ritmo non e' il meccanismo misurato: il blocco del 05/09/2026 e'
    # arrivato dopo 7 richieste (docs/FOLLOW-UP.md), cioe' dopo meno di un
    # minuto e mezzo a qualunque passo ragionevole, e un processo nuovo
    # ripartiva subito -- e' la sessione che viene riconosciuta, non la
    # frequenza. Alzare il passo del 20% costerebbe un quinto del tempo di
    # ogni giro senza alcuna misura a sostegno; se un giro futuro mostra che
    # il passo conta, allora si alza con quel dato in mano.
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
# Il numero NON e' piu' il default AutoScout24 (30). Su Spoticar quel valore
# era quattro volte oltre il punto in cui il sito ci ha bloccati: la misura
# del 05/09/2026 (docs/FOLLOW-UP.md, "Spoticar dietro Akamai") dice che 7
# richieste passano e poi arriva 403, quindi un ricambio ogni 30 non sarebbe
# quasi mai arrivato prima del blocco -- il meccanismo esisteva ma non poteva
# scattare.
#
# 5 sta sotto quelle 7 richieste con un margine di due, cosi' che una sessione
# venga ritirata PRIMA di raggiungere l'esposizione che nella misura e'
# bastata a farci riconoscere. Non e' una soglia ottimizzata: e' un punto di
# partenza derivato da quell'unica misura del 05/09/2026, da ritarare quando
# i prossimi giri diranno quante richieste regge davvero una sessione. Il
# costo e' basso: una connessione nuova ogni 5 richieste, cioe' ogni ~50
# secondi al ritmo di questo client.
SESSION_REFRESH_REQUESTS = 5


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

    E un BlockedError forza il ricambio SUBITO, senza aspettare la soglia:
    e' l'unico adattamento che la misura del 05/09/2026 sostiene davvero.
    Quel giorno un processo nuovo, dallo stesso IP e subito dopo un blocco,
    ha ripreso a ricevere 200 (docs/FOLLOW-UP.md, "Spoticar dietro Akamai"):
    cio' che il sito rifiuta e' la SESSIONE -- i cookie ak_bmsc/bm_sv che
    Akamai le ha attaccato -- non l'indirizzo. Senza questo, la pausa dopo un
    blocco (PAUSA_DOPO_BLOCCO_SECONDI in run_manager.py) restituiva alla
    richiesta successiva lo stesso identico barattolo di cookie gia'
    bruciato, cioe' aspettava tre minuti per ripresentarsi con il documento
    che era appena stato respinto.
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

    def _header_di_navigazione(self) -> dict[str, str]:
        """Gli header COMPLETI di questa richiesta, nell'ordine di
        SPOTICAR_HEADERS, con i due valori di navigazione sostituiti al loro
        posto.

        Non e' pignoleria: httpx unisce gli header passati a get() con quelli
        del client tramite Headers.update(), che per ogni chiave TOGLIE la
        voce esistente e la RIMETTE IN CODA. Passando una sovrapposizione di
        due chiavi (com'era prima), "Sec-Fetch-Site" spariva dal mezzo e
        ricompariva in fondo: misurato il 05/09/2026, la richiesta 1 di una
        sessione mandava ... sec-fetch-dest, sec-fetch-mode, SEC-FETCH-SITE,
        sec-fetch-user, upgrade-insecure-requests e la richiesta 2 mandava
        ... sec-fetch-dest, sec-fetch-mode, sec-fetch-user,
        upgrade-insecure-requests, SEC-FETCH-SITE, referer. Due ordini
        diversi nella stessa sessione, e nessuno dei due quello di un
        browser. L'ordine degli header in HTTP/2 e' uno dei segnali classici
        dei bot manager, ed e' proprio per assomigliare a un browser che
        questi header esistono: mandarli in due ordini diversi lavora contro
        lo scopo del cambiamento.

        Passando invece il dizionario intero, ogni chiave viene rimessa
        nell'ordine in cui la si scrive qui, che e' quello di
        SPOTICAR_HEADERS: identico a ogni richiesta. Il Referer e' l'unica
        voce che cambia fra la prima richiesta e le successive, ed e' giusto
        cosi' -- anche un browser non ne manda uno alla prima pagina di una
        navigazione. La sua posizione (in coda) e' fissa.
        """
        headers = dict(SPOTICAR_HEADERS)
        if not self._prima_richiesta and self._url_precedente:
            # SPOTICAR_HEADERS manda gia' "Sec-Fetch-Site: none" e nessun
            # Referer, che e' cio' che un browser manda alla primissima
            # richiesta di una navigazione (arrivo da fuori, o URL digitato).
            # Muovendosi da una pagina all'altra dello stesso sito manda
            # invece "same-origin" e un Referer verso la pagina di
            # provenienza: ripetere "none" per migliaia di richieste di fila,
            # come faceva questo client prima, e' un segnale che nessun
            # browser vero produce. Misura e decisione del 05/09/2026
            # (docs/FOLLOW-UP.md, "Header coerenti").
            headers["Sec-Fetch-Site"] = "same-origin"
            headers["Referer"] = self._url_precedente
        return headers

    def _ricambia(self) -> None:
        self._client.close()
        self._client = self._client_factory()
        self._richieste = 0
        # Un client ricostruito e' una sessione nuova agli occhi di Akamai:
        # la prima richiesta della sessione nuova deve tornare a "none",
        # coerente con un visitatore che non ha ancora navigato da nessuna
        # parte.
        self._prima_richiesta = True
        self._url_precedente = None

    def get(self, url: str, follow_redirects: bool | None = None) -> httpx.Response:
        """Una richiesta, con un secondo tentativo se la sessione muore.

        Un 403 di Akamai su questo sito non e' un errore: e' la fine naturale
        della vita di una sessione. Misurato il 05/09/2026 -- un client fa 16
        richieste e alla 17a prende 403; un client nuovo creato subito dopo,
        senza alcuna attesa, ne fa altre 6 tutte a 200.

        Trattarlo come un errore costava due volte: il concessionario in corso
        veniva perso per l'intero giro, e il blocco veniva contato come
        segnale di ritmo eccessivo facendo raddoppiare i ritardi -- una
        correzione inutile, perche' la sessione muore dopo lo stesso numero di
        richieste a qualunque velocita'.

        Quindi: si ricambia e si riprova una volta sola. Se anche il tentativo
        con la sessione nuova viene rifiutato, allora il blocco non e' di
        sessione, e a quel punto l'eccezione risale e la conta
        l'interruttore.
        """
        try:
            return self._una_richiesta(url, follow_redirects)
        except BlockedError:
            # Il finally di _una_richiesta ha gia' ricambiato il client: qui
            # si riprova sulla sessione nuova, una volta sola. Ricambiare di
            # nuovo qui sprecherebbe una sessione mai usata.
            return self._una_richiesta(url, follow_redirects)

    def _una_richiesta(self, url: str, follow_redirects: bool | None = None) -> httpx.Response:
        headers = self._header_di_navigazione()
        bloccato = False
        try:
            return self._client.get(url, follow_redirects=follow_redirects, headers=headers)
        except BlockedError:
            # La sessione, non l'indirizzo: vedi la docstring della classe.
            # Va segnato qui e non nel finally perche' il finally non sa che
            # eccezione sta passando.
            bloccato = True
            raise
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
            if bloccato or self._richieste >= self._refresh_ogni:
                self._ricambia()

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
    """Il client_factory usato dal giro Spoticar.

    Il BlockRateTracker resta costruito e restituito, ma **non viene passato
    ai client**, e questo e' deliberato.

    Il rallentamento adattivo e' la risposta giusta al rate limiting: se il
    sito rifiuta perche' si va troppo forte, andare piu' piano riduce i
    rifiuti. Su spoticar.it il guasto non ha quella forma. Misurato il
    05/09/2026: una sessione muore dopo un numero di richieste (16 in una
    prova a ritmo 1-2 s, 7 in una a ritmo 3-8 s) e un client nuovo riparte
    subito. Il numero di richieste che una sessione regge non migliora
    andando piu' piano -- si allunga solo il tempo per consumarle.

    Agganciarlo faceva danno misurabile. Nel giro delle 16:49 il moltiplicatore
    e' scattato a 2.0 portando i ritardi a 16-24 secondi: meta' della resa, in
    cambio di nessun blocco risparmiato, perche' ogni sessione moriva comunque
    dopo le stesse richieste.

    Cio' che risolve i blocchi di sessione e' il ricambio con riprova, in
    ClientConRicambio.get. Cio' che copre il caso opposto -- un blocco che
    sopravvive al ricambio, cioe' non di sessione -- e' l'interruttore in
    run_manager, che si apre dopo cinque blocchi consecutivi.

    Il tracker resta restituito perche' lo script lo registra nell'esito del
    giro, e perche' se un giorno si osservasse un rifiuto che il ricambio non
    scioglie, ripassarlo ai client e' una riga.
    """
    rate_controller = BlockRateTracker(on_backoff_change=_logga_cambio_backoff)

    def _factory() -> RateLimitedClient:
        # Nessun rate_controller: vedi la docstring qui sopra.
        return make_spoticar_client(sleep_fn=sleep_fn)

    return _factory, rate_controller
