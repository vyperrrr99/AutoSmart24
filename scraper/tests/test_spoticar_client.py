import httpx
import respx

from autosmart24.scraping.http_client import RateLimitedClient
from autosmart24.spoticar.client import BASE_URL, SPOTICAR_HEADERS, make_spoticar_client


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


def test_il_client_autoscout_resta_in_http1():
    assert RateLimitedClient(
        min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None
    ).http2 is False
