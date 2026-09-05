import httpx
import pytest
import respx

from autosmart24.scraping.http_client import BlockedError, RateLimitedClient
from autosmart24.scraping.rate_control import BlockRateTracker
from autosmart24.spoticar.client import (
    BASE_URL, SESSION_REFRESH_REQUESTS, SPOTICAR_HEADERS, ClientConRicambio,
    crea_client_factory, make_spoticar_client,
)


def _istantaneo(**kwargs) -> RateLimitedClient:
    return make_spoticar_client(
        min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None, **kwargs
    )


def test_gli_header_arrivano_davvero_a_httpx():
    # Non basta che il client sappia quali header vuole: devono essere
    # nell'oggetto httpx che fa la richiesta. Con il proxy, ad agosto, il test
    # passava mentre il valore non ci arrivava mai.
    #
    # Il confronto e' contro una copia letterale, non contro SPOTICAR_HEADERS
    # stesso: se qualcuno toglie una voce dal dizionario del modulo, un ciclo
    # su SPOTICAR_HEADERS.items() si accorcerebbe insieme a lui e il test
    # continuerebbe a passare senza aver controllato nulla. Ogni riga qui e'
    # stata pagata con un 403 di Akamai; deve restare protetta singolarmente.
    attesi = {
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
    assert SPOTICAR_HEADERS == attesi

    client = _istantaneo()
    inviati = client.client.headers
    for chiave, valore in attesi.items():
        assert inviati.get(chiave) == valore, f"header mancante o diverso: {chiave}"


@respx.mock
def test_gli_header_sono_sulla_richiesta_vera():
    rotta = respx.get("https://www.spoticar.it/prova").mock(
        return_value=httpx.Response(200, text="ok")
    )
    _istantaneo().get(f"{BASE_URL}/prova")
    inviati = rotta.calls[0].request.headers
    assert inviati["sec-ch-ua-platform"] == '"Linux"'
    assert inviati["Sec-Fetch-Dest"] == "document"


def test_il_client_autoscout_resta_come_prima():
    # L'aggiunta di extra_headers non deve cambiare cio' che AutoScout24 manda.
    # "host" non compare qui: httpx lo aggiunge alla richiesta vera, costruita
    # a partire dall'URL, non ai default del Client -- verificato leggendo
    # base.client.headers prima di qualunque get().
    base = RateLimitedClient(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)
    assert set(base.client.headers) == {
        "user-agent", "accept", "accept-encoding", "connection", "accept-language",
    }
    assert base.client.headers["accept-language"] == "it-IT,it;q=0.9"


def test_il_client_spoticar_parla_http2():
    # Non e' una preferenza di prestazioni: su spoticar.it Akamai risponde 403
    # a qualunque richiesta in HTTP/1.1, anche con gli header perfetti.
    # Misurato il 05/09/2026 dallo stesso IP: curl --http2 -> 200,
    # curl --http1.1 -> 403.
    #
    # Questo test controlla la configurazione, non la rete: la prova che il
    # sito risponda davvero e' scripts/prova-spoticar.py, perche' nessun test
    # con mock puo' accorgersi di un protocollo sbagliato.
    assert _istantaneo().http2 is True
    import h2  # noqa: F401  -- senza il pacchetto, http2=True esplode a runtime


def test_i_ritardi_di_default_seguono_il_crawl_delay_dichiarato():
    # robots.txt di spoticar.it dichiara Crawl-delay: 10 (misurato il
    # 05/09/2026). 8-12 secondi centra quel valore; il vecchio 3-8 (ancora il
    # default di RateLimitedClient, ereditato da AutoScout24) ci sta spesso
    # sotto.
    client = make_spoticar_client(sleep_fn=lambda _: None)
    assert client.min_delay_seconds == 8.0
    assert client.max_delay_seconds == 12.0


def test_il_client_autoscout_resta_in_http1():
    assert RateLimitedClient(
        min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None
    ).http2 is False


@respx.mock
def test_get_senza_largomento_headers_non_cambia_niente_per_autoscout():
    # Il parametro `headers` di RateLimitedClient.get e' additivo: il
    # comportamento di AutoScout24, che non lo passa mai, deve restare
    # identico a prima che esistesse.
    rotta = respx.get("https://example.test/x").mock(return_value=httpx.Response(200, text="ok"))
    base = RateLimitedClient(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)
    base.get("https://example.test/x")
    inviati = rotta.calls[0].request.headers
    assert "referer" not in inviati


@respx.mock
def test_get_con_headers_li_aggiunge_sopra_i_default_senza_sostituirli():
    # Additivo per davvero: un header passato a get() deve arrivare sulla
    # richiesta vera SENZA far sparire gli altri header di default del
    # client (user-agent compreso).
    rotta = respx.get("https://example.test/x").mock(return_value=httpx.Response(200, text="ok"))
    client = RateLimitedClient(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)
    client.get("https://example.test/x", headers={"Referer": "https://example.test/prima"})
    inviati = rotta.calls[0].request.headers
    assert inviati["referer"] == "https://example.test/prima"
    assert "user-agent" in inviati, "gli header passati a get() non devono cancellare i default"


class _ClientFinto:
    """Un doppio di RateLimitedClient che non tocca la rete: serve a
    verificare il CONTATORE di ClientConRicambio senza dipendere da respx
    o da httpx, che qui non farebbero altro che rumore."""

    def __init__(self, id_: int, esplode: bool = False):
        self.id = id_
        self.chiuso = False
        self._esplode = esplode

    def get(self, url, follow_redirects=None, headers=None):
        if self._esplode:
            raise BlockedError(403, url)
        return f"ok-{self.id}-{url}-{follow_redirects}"

    def close(self):
        self.chiuso = True


def test_il_client_si_ricostruisce_ogni_n_richieste():
    creati: list[_ClientFinto] = []

    def factory():
        c = _ClientFinto(len(creati))
        creati.append(c)
        return c

    client = ClientConRicambio(factory, refresh_ogni=3)
    for _ in range(3):
        client.get("https://x/1")
    # Il terzo tentativo e' quello che raggiunge la soglia: il client
    # iniziale (creati[0]) ha gia' servito le tre richieste e viene chiuso e
    # sostituito subito, non alla richiesta successiva.
    assert len(creati) == 2, "il terzo tentativo deve aver ricreato il client"
    assert creati[0].chiuso is True, "il client vecchio va chiuso, non abbandonato"
    assert creati[1].chiuso is False

    client.get("https://x/1")
    assert len(creati) == 2, "il quarto tentativo usa il client nuovo, non ne crea un terzo"


def test_il_ricambio_conta_anche_un_tentativo_bloccato():
    # Un client appena bloccato e' un client che vale comunque la pena
    # ricambiare -- la stessa scelta fatta in run_worker_pool per un job
    # fallito (scraping/concurrency.py). Senza un try/finally attorno alla
    # chiamata, un'eccezione salterebbe il conteggio e il client bloccato
    # resterebbe in uso per l'intero giro.
    creati: list[_ClientFinto] = []

    def factory():
        c = _ClientFinto(len(creati), esplode=(len(creati) == 0))
        creati.append(c)
        return c

    client = ClientConRicambio(factory, refresh_ogni=1)
    # Non solleva piu': il blocco di sessione viene sciolto dal ricambio e la
    # richiesta riprovata sul client nuovo. Misurato il 05/09/2026 -- un
    # client nuovo creato subito dopo un blocco, senza attesa, riceve 200.
    client.get("https://x")

    # Tre, e l'aritmetica va detta perche' altrimenti sembra un errore: il
    # tentativo bloccato ricambia (client 2), la riprova sul client 2 riesce,
    # e con refresh_ogni=1 anche quella riuscita fa scattare la soglia
    # (client 3). Entrambi i percorsi di ricambio funzionano, che e' cio' che
    # questo test verifica.
    assert len(creati) == 3, "il tentativo fallito deve comunque far scattare il ricambio"


def test_il_ricambio_inoltra_largomento_e_il_risultato():
    creati: list[_ClientFinto] = []

    def factory():
        c = _ClientFinto(len(creati))
        creati.append(c)
        return c

    client = ClientConRicambio(factory, refresh_ogni=10)
    risultato = client.get("https://x/pagina", follow_redirects=False)
    assert risultato == "ok-0-https://x/pagina-False"


def test_chiudere_il_ricambio_chiude_il_client_attuale():
    creati: list[_ClientFinto] = []

    def factory():
        c = _ClientFinto(len(creati))
        creati.append(c)
        return c

    client = ClientConRicambio(factory, refresh_ogni=10)
    client.close()
    assert creati[0].chiuso is True


@respx.mock
def test_la_prima_richiesta_del_ricambio_manda_none_e_niente_referer():
    # SPOTICAR_HEADERS gia' manda "Sec-Fetch-Site: none" e nessun Referer di
    # default: la primissima richiesta di una sessione non deve avere un
    # Referer aggiunto sopra.
    rotta = respx.get(f"{BASE_URL}/a").mock(return_value=httpx.Response(200, text="ok"))
    client = ClientConRicambio(lambda: _istantaneo(), refresh_ogni=100)
    client.get(f"{BASE_URL}/a")
    inviati = rotta.calls[0].request.headers
    assert inviati["sec-fetch-site"] == "none"
    assert "referer" not in inviati


@respx.mock
def test_la_seconda_richiesta_manda_same_origin_e_il_referer_della_precedente():
    # Un browser che passa da una pagina all'altra dello stesso sito manda
    # "Sec-Fetch-Site: same-origin" e un Referer verso la pagina di
    # provenienza -- mandare "none" per migliaia di richieste di fila (come
    # succedeva prima) e' un segnale piatto che nessun browser produce.
    respx.get(f"{BASE_URL}/a").mock(return_value=httpx.Response(200, text="ok"))
    rotta_b = respx.get(f"{BASE_URL}/b").mock(return_value=httpx.Response(200, text="ok"))
    client = ClientConRicambio(lambda: _istantaneo(), refresh_ogni=100)
    client.get(f"{BASE_URL}/a")
    client.get(f"{BASE_URL}/b")
    inviati = rotta_b.calls[0].request.headers
    assert inviati["sec-fetch-site"] == "same-origin"
    assert inviati["referer"] == f"{BASE_URL}/a"


@respx.mock
def test_un_ricambio_di_sessione_torna_allo_stato_di_prima_richiesta():
    # Un client ricostruito e' una sessione nuova agli occhi di Akamai: la
    # prima richiesta della sessione nuova deve tornare a "none", non
    # continuare a portare il Referer della sessione appena chiusa.
    respx.get(f"{BASE_URL}/a").mock(return_value=httpx.Response(200, text="ok"))
    respx.get(f"{BASE_URL}/b").mock(return_value=httpx.Response(200, text="ok"))
    rotta_c = respx.get(f"{BASE_URL}/c").mock(return_value=httpx.Response(200, text="ok"))
    client = ClientConRicambio(lambda: _istantaneo(), refresh_ogni=2)
    client.get(f"{BASE_URL}/a")
    client.get(f"{BASE_URL}/b")  # il secondo tentativo fa scattare il ricambio
    client.get(f"{BASE_URL}/c")  # prima richiesta della sessione nuova
    inviati = rotta_c.calls[0].request.headers
    assert inviati["sec-fetch-site"] == "none"
    assert "referer" not in inviati


def test_crea_client_factory_non_aggancia_il_rate_controller():
    # Prima di questa funzione lo script Spoticar chiamava
    # make_spoticar_client() senza passare rate_controller: il parametro
    # esiste dalla nascita del client (serve per HTTP/2), ma senza
    # un'istanza di BlockRateTracker da passargli non faceva nulla -- lato
    # AutoScout24 questo aggancio esiste in api/app.py, qui non esisteva.
    factory, rate_controller = crea_client_factory(sleep_fn=lambda _: None)
    assert isinstance(rate_controller, BlockRateTracker), "resta costruito: lo script lo registra nell'esito"

    client = factory()
    # Deliberatamente NON agganciato. Il backoff adattivo risponde al rate
    # limiting: se il sito rifiuta perche' si va troppo forte, andare piu'
    # piano riduce i rifiuti. Qui il guasto non ha quella forma -- misurato il
    # 05/09/2026, una sessione muore dopo un numero di richieste (16 a ritmo
    # 1-2 s, 7 a ritmo 3-8 s) e il ritmo non cambia quel numero. Agganciarlo
    # dimezzava la resa senza risparmiare un solo blocco: nel giro delle 16:49
    # il moltiplicatore e' scattato a 2.0 portando i ritardi a 16-24 secondi.
    assert client.rate_controller is None

    # Lo stesso rate_controller sopravvive a un client ricostruito: il
    # backoff adattivo racconta il comportamento del sito, non quello di un
    # singolo oggetto client.
    altro_client = factory()
    assert altro_client.rate_controller is None


def test_il_rate_controller_di_crea_client_factory_logga_il_backoff(caplog):
    factory, rate_controller = crea_client_factory(sleep_fn=lambda _: None)
    with caplog.at_level("WARNING"):
        rate_controller.record_blocked()
    assert any(
        "backoff" in r.getMessage().lower() for r in caplog.records
    ), "il cambio di passo del backoff adattivo deve finire nel log: e' l'unico canale di osservazione per questo giro"


def test_un_blocco_ricambia_subito_il_client_senza_aspettare_la_soglia():
    # E' l'unico adattamento che la misura del 05/09/2026 sostiene davvero:
    # quel giorno un processo nuovo, dallo stesso IP e subito dopo un blocco,
    # ha ripreso a ricevere 200 (docs/FOLLOW-UP.md). Cio' che il sito rifiuta
    # e' la sessione, non l'indirizzo.
    #
    # La soglia qui e' 100 apposta: senza il ricambio forzato dal blocco, il
    # contatore arriverebbe a 1 su 100 e la richiesta successiva
    # ripresenterebbe lo stesso barattolo di cookie gia' respinto -- che e'
    # esattamente cio' che succedeva prima, pausa di tre minuti compresa.
    creati: list[_ClientFinto] = []

    def factory():
        c = _ClientFinto(len(creati), esplode=(len(creati) == 0))
        creati.append(c)
        return c

    client = ClientConRicambio(factory, refresh_ogni=100)
    client.get("https://x")

    assert len(creati) == 2, "un client appena bloccato non va riusato: va sostituito subito"


def test_un_blocco_che_sopravvive_al_ricambio_risale():
    # Il caso opposto, ed e' quello che l'interruttore deve poter vedere: se
    # anche la sessione nuova viene rifiutata, il blocco non e' di sessione
    # (sara' l'indirizzo, o il sito che ha alzato la guardia) e insistere non
    # serve. Solo allora l'eccezione risale al chiamante.
    creati: list[_ClientFinto] = []

    def factory():
        c = _ClientFinto(len(creati), esplode=True)   # ogni client viene rifiutato
        creati.append(c)
        return c

    client = ClientConRicambio(factory, refresh_ogni=100)
    with pytest.raises(BlockedError):
        client.get("https://x")

    # Tre e non due: il primo blocco ricambia (client 2), il secondo blocco
    # ricambia a sua volta (client 3) prima di lasciar risalire l'eccezione --
    # cosi' la chiamata successiva non riceve in mano una sessione gia'
    # respinta. Quello che conta e' che i TENTATIVI siano due, non tre.
    assert len(creati) == 3, "si riprova una volta sola, non all'infinito"
    assert creati[0].chiuso is True, "il client bloccato va chiuso, non abbandonato"


def test_la_soglia_di_ricambio_sta_sotto_il_punto_di_blocco_misurato():
    # Misurato il 05/09/2026 (docs/FOLLOW-UP.md, "Spoticar dietro Akamai"):
    # 7 richieste passano, poi arriva 403. Una soglia pari o superiore a 7
    # non farebbe mai in tempo a ricambiare la sessione prima del blocco --
    # era il caso del vecchio 30, ereditato da AutoScout24.
    assert SESSION_REFRESH_REQUESTS < 7
    assert SESSION_REFRESH_REQUESTS == 5


@respx.mock
def test_lordine_degli_header_e_lo_stesso_alla_prima_richiesta_e_alle_successive():
    # L'ordine degli header in HTTP/2 e' uno dei segnali classici dei bot
    # manager, e questi header esistono proprio per assomigliare a un
    # browser. Con la vecchia sovrapposizione di due sole chiavi httpx
    # spostava "Sec-Fetch-Site" in coda (Headers.update toglie la voce e la
    # rimette in fondo): la richiesta 1 e la richiesta 2 della stessa
    # sessione presentavano due ordini diversi, e nessuno dei due era quello
    # di un browser.
    respx.get(f"{BASE_URL}/a").mock(return_value=httpx.Response(200, text="ok"))
    rotta_b = respx.get(f"{BASE_URL}/b").mock(return_value=httpx.Response(200, text="ok"))
    rotta_a = respx.get(f"{BASE_URL}/a")
    client = ClientConRicambio(lambda: _istantaneo(), refresh_ogni=100)
    client.get(f"{BASE_URL}/a")
    client.get(f"{BASE_URL}/b")

    prima = list(rotta_a.calls[0].request.headers.keys())
    seconda = list(rotta_b.calls[0].request.headers.keys())
    # Il Referer e' l'unica voce che puo' comparire in piu': anche un browser
    # non ne manda uno alla prima pagina di una navigazione. Tolta quella,
    # l'ordine deve essere identico, voce per voce.
    assert [k for k in seconda if k != "referer"] == prima
    assert seconda[-1] == "referer", "la posizione del Referer deve essere fissa"
    # E "Sec-Fetch-Site" deve restare dov'era, non finire in coda.
    assert prima.index("sec-fetch-site") == seconda.index("sec-fetch-site")
