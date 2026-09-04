# Rete Spoticar — Piano di implementazione

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Raccogliere ogni giorno lo stock di spoticar.it e accoppiarlo con gli
annunci che gli stessi concessionari pubblicano su AutoScout24, per misurare
copertura, scarti di prezzo e durata degli annunci sui due siti.

**Architecture:** Nuovo pacchetto `autosmart24.spoticar` dentro lo scraper
esistente, con cinque tabelle nuove nello stesso database. I parser sono
funzioni pure HTML→dati, testabili senza rete; la rete sta solo nel client e
nell'orchestratore. L'accoppiamento e' SQL puro in due passate.

**Tech Stack:** Python 3, httpx, SQLAlchemy 2.0, Alembic, pytest, respx.
**Nessuna dipendenza nuova** (vedi vincoli).

**Spec:** `docs/superpowers/specs/2026-09-04-spoticar-network-design.md`

## Global Constraints

- **Nessuna dipendenza nuova.** I test girano montando il sorgente in un
  container gia' costruito (`-v "$PWD/scraper:/app"`): un pacchetto aggiunto a
  `requirements.txt` non sarebbe installato, e ricostruire l'immagine mentre lo
  scraper produce e' escluso. Si usano `html.parser`, `json`, `re`, `xml` della
  libreria standard.
- **Non cambiare il comportamento dello scraper AutoScout24.** L'unico file
  esistente che si tocca e' `scraping/http_client.py`, e solo in modo additivo:
  un parametro nuovo con default che riproduce esattamente il comportamento di
  oggi, piu' un test che lo dimostra.
- **Lo scraper gira in produzione durante lo sviluppo.** Non ricostruire i
  container, non riavviare `app`, non applicare migrazioni a mano fuori dalla
  finestra libera. La migrazione si applica tramite
  `scripts/riavvia-a-coda-libera.sh`, che aspetta la coda ferma, migra e solo
  se la migrazione riesce riavvia.
- **Repo pubblico.** Nessuna credenziale, nessun token, nessun percorso
  personale nei commit.
- **Comando di test:**
  `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/<file> -v`
  (SQLite in memoria, sicuro durante lo scraping).
- **Nessun filtro di ricerca viene usato.** La spec (§2.2, §9) avverte che una
  chiave di filtro sconosciuta viene ignorata in silenzio e produce una
  spazzata completa senza segnalare nulla. Questo piano non usa filtri: pagina
  per concessionario (`/trova-veicoli-usati/<codice-geo>`), che e' un percorso
  e non un parametro. La guardia sul conteggio non serve quindi finche' non si
  introduce un filtro; chi ne aggiungera' uno deve aggiungerla insieme.
- **Un test che non puo' fallire non e' copertura.** Ogni test va visto fallire
  prima di far passare il codice, e dove il piano non lo prevede va rotto
  apposta il codice per verificarlo.
- **Commenti in italiano**, come il resto del codice recente, e spiegano il
  *perche'* non il *cosa*.

---

## Struttura dei file

| file | responsabilita' |
|---|---|
| `scraper/src/autosmart24/spoticar/__init__.py` | pacchetto vuoto |
| `scraper/src/autosmart24/spoticar/client.py` | l'impronta di header che passa Akamai, `BASE_URL` |
| `scraper/src/autosmart24/spoticar/lista.py` | parser puro: HTML di lista → schede, conteggio, faccette marca |
| `scraper/src/autosmart24/spoticar/dettaglio.py` | parser puro: HTML scheda → targa, telaio, dotazioni, concessionario |
| `scraper/src/autosmart24/spoticar/rete.py` | sitemap → URL concessionari; HTML concessionario → anagrafica |
| `scraper/src/autosmart24/spoticar/accoppiamento.py` | le due passate, solo SQL |
| `scraper/src/autosmart24/spoticar/run_manager.py` | orchestrazione del giro |
| `scraper/src/autosmart24/db/models.py` | *modificato*: cinque modelli nuovi in coda al file |
| `scraper/src/autosmart24/scraping/http_client.py` | *modificato*: parametro `extra_headers` additivo |
| `scraper/migrations/versions/0012_spoticar.py` | le cinque tabelle |
| `scripts/spoticar-giro.sh` | avvio del giro da cron |

---

### Task 1: Client con l'impronta che passa Akamai

**Files:**
- Modify: `scraper/src/autosmart24/scraping/http_client.py`
- Create: `scraper/src/autosmart24/spoticar/__init__.py` (vuoto)
- Create: `scraper/src/autosmart24/spoticar/client.py`
- Create: `scraper/tests/fixtures/spoticar/` (quattro file, vedi Step 1)
- Test: `scraper/tests/test_spoticar_client.py`

**Interfaces:**
- Consumes: `RateLimitedClient`, `make_client` da `autosmart24.scraping.http_client`
- Produces: `SPOTICAR_HEADERS: dict[str, str]`, `BASE_URL: str`,
  `make_spoticar_client(min_delay_seconds: float = 3.0, max_delay_seconds: float = 8.0, **kwargs) -> RateLimitedClient`

- [ ] **Step 1: Salvare le fixture reali**

Il set di header sotto e' quello misurato il 04/09/2026. Serve anche per
scaricare le fixture: senza, il sito risponde 403.

```bash
cd /home/vperrone/AutoSmart24/scraper/tests/fixtures
mkdir -p spoticar
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
sp() {
  curl -s --max-time 30 --compressed -A "$UA" \
    -H 'Accept: text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8' \
    -H 'Accept-Language: it-IT,it;q=0.9,en;q=0.8' \
    -H 'Accept-Encoding: gzip, deflate, br' \
    -H 'sec-ch-ua: "Chromium";v="126", "Not)A;Brand";v="24"' \
    -H 'sec-ch-ua-mobile: ?0' -H 'sec-ch-ua-platform: "Linux"' \
    -H 'Sec-Fetch-Dest: document' -H 'Sec-Fetch-Mode: navigate' \
    -H 'Sec-Fetch-Site: none' -H 'Sec-Fetch-User: ?1' \
    -H 'Upgrade-Insecure-Requests: 1' "$1"
}
sp "https://www.spoticar.it/trova-veicoli-usati?page=2" > spoticar/lista_globale.html
sp "https://www.spoticar.it/trova-veicoli-usati/0000114856" > spoticar/lista_concessionario.html
sp "https://www.spoticar.it/concessionari/sesto-san-giovanni-0000114856" > spoticar/concessionario.html
sp "https://www.spoticar.it/sitemaps/35/sitemap.xml" > spoticar/sitemap_35.xml
sp "https://www.spoticar.it/trova-veicoli-usati/renault-clio-10-sce-49kw-evolution-lombardia-sesto-san-giovanni-1202504156" > spoticar/dettaglio.html
for f in spoticar/*; do echo "$f $(wc -c < "$f")"; done
```

Ogni file deve superare i 20.000 byte. Un file da 394 byte e' la pagina
"Access Denied" di Akamai: in quel caso un header manca o e' scritto male.

Se la scheda di dettaglio non esiste piu' (l'auto e' stata venduta), aprire
`spoticar/lista_concessionario.html`, prendere il primo `href` che finisce con
una referenza numerica e usare quello. Il nome del file resta `dettaglio.html`
e i test vanno adeguati ai valori di quell'auto.

- [ ] **Step 2: Scrivere il test che fallisce**

`scraper/tests/test_spoticar_client.py`:

```python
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
    client = _istantaneo()
    inviati = client.client.headers
    for chiave, valore in SPOTICAR_HEADERS.items():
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
    base = RateLimitedClient(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)
    assert set(base.client.headers) == {
        "host", "user-agent", "accept", "accept-encoding", "connection", "accept-language",
    }
    assert base.client.headers["accept-language"] == "it-IT,it;q=0.9"
```

- [ ] **Step 3: Verificare che fallisca**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_client.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'autosmart24.spoticar'`

- [ ] **Step 4: Aggiungere `extra_headers` a `RateLimitedClient`**

In `scraping/http_client.py`, aggiungere il campo dopo `proxy_url` e usarlo in
`__post_init__`:

```python
    # Header aggiuntivi per un sito che non si accontenta dello user-agent.
    # Spoticar sta dietro Akamai, che rifiuta con 403 chi non manda l'insieme
    # completo di un browser -- misurato il 04/09/2026 togliendone uno alla
    # volta. Default `None`: AutoScout24 continua a mandare esattamente cio'
    # che mandava prima.
    extra_headers: dict[str, str] | None = None
```

e dentro `__post_init__`, al posto del dizionario inline:

```python
    def __post_init__(self) -> None:
        headers = {"User-Agent": self.user_agent, "Accept-Language": "it-IT,it;q=0.9"}
        if self.extra_headers:
            headers.update(self.extra_headers)
        self.client = httpx.Client(
            headers=headers,
            timeout=15.0,
            follow_redirects=True,
            proxy=self.proxy_url,
        )
```

In `make_client`, aggiungere il parametro e passarlo:

```python
def make_client(
    min_delay_seconds: float,
    max_delay_seconds: float,
    rate_controller: BlockRateTracker | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    retries: int = 2,
    proxy_url: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> RateLimitedClient:
```

e nella costruzione: `extra_headers=extra_headers,`.

- [ ] **Step 5: Scrivere `spoticar/client.py`**

```python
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
    )
    # make_client sceglie uno user-agent a caso fra quelli di AutoScout24;
    # SPOTICAR_HEADERS lo sovrascrive, ma il campo dell'oggetto resterebbe
    # incoerente con cio' che viene davvero inviato.
    client.user_agent = SPOTICAR_HEADERS["User-Agent"]
    return client
```

Creare anche `spoticar/__init__.py` vuoto.

- [ ] **Step 6: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_client.py tests/test_http_client.py -v`
Expected: PASS su entrambi i file. `test_http_client.py` deve continuare a
passare senza modifiche: e' la prova che il cambiamento e' additivo.

- [ ] **Step 7: Rompere il codice per verificare che i test possano fallire**

Togliere una riga da `SPOTICAR_HEADERS` (per esempio `Sec-Fetch-Dest`) e
rilanciare: `test_gli_header_arrivano_davvero_a_httpx` e
`test_gli_header_sono_sulla_richiesta_vera` devono fallire. Rimettere la riga.

- [ ] **Step 8: Commit**

```bash
git add scraper/src/autosmart24/spoticar/ scraper/src/autosmart24/scraping/http_client.py \
        scraper/tests/test_spoticar_client.py scraper/tests/fixtures/spoticar/
git commit -m "feat(spoticar): il set di header che passa Akamai, con la prova che arriva a httpx"
```

---

### Task 2: Parser della lista

**Files:**
- Create: `scraper/src/autosmart24/spoticar/lista.py`
- Test: `scraper/tests/test_spoticar_lista.py`

**Interfaces:**
- Consumes: le fixture di Task 1
- Produces:
  - `@dataclass(frozen=True) SchedaLista` con campi `ref: str`, `vo_id: str`,
    `url: str`, `titolo: str`, `versione: str | None`, `mileage_km: int | None`,
    `fuel: str | None`, `first_registration: dt.date | None`,
    `gearbox: str | None`, `price: int | None`
  - `estrai_schede(html: str) -> list[SchedaLista]`
  - `estrai_conteggio(html: str) -> int | None`
  - `estrai_marche(html: str) -> dict[str, int]`
  - `separa_marca_modello(titolo: str, marche: Iterable[str]) -> tuple[str, str]`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_lista.py`:

```python
import datetime as dt
from pathlib import Path

from autosmart24.spoticar.lista import (
    SchedaLista,
    estrai_conteggio,
    estrai_marche,
    estrai_schede,
    separa_marca_modello,
)

FIXTURES = Path(__file__).parent / "fixtures" / "spoticar"


def _lista() -> str:
    return (FIXTURES / "lista_globale.html").read_text(encoding="utf-8")


def test_estrae_dodici_schede_per_pagina():
    schede = estrai_schede(_lista())
    assert len(schede) == 12
    assert all(isinstance(s, SchedaLista) for s in schede)


def test_ogni_scheda_ha_referenza_e_url():
    for s in estrai_schede(_lista()):
        assert s.ref.isdigit(), s.ref
        assert len(s.ref) >= 9
        assert s.url.startswith("/trova-veicoli-usati/")
        assert s.url.endswith(s.ref)


def test_i_campi_numerici_sono_numeri():
    # "63 436 km" e "12 900 EUR" arrivano con lo spazio come separatore delle
    # migliaia; se restassero stringhe nessuna somma funzionerebbe.
    schede = [s for s in estrai_schede(_lista()) if s.mileage_km is not None]
    assert schede, "nessuna scheda con chilometraggio: il parser non ha letto i tag"
    for s in schede:
        assert isinstance(s.mileage_km, int)
        assert 0 <= s.mileage_km < 1_000_000
    prezzi = [s.price for s in estrai_schede(_lista()) if s.price is not None]
    assert prezzi and all(isinstance(p, int) and 100 < p < 500_000 for p in prezzi)


def test_la_data_di_immatricolazione_e_il_primo_del_mese():
    # Il sito dichiara solo mese e anno ("05-2024"). Si normalizza al primo
    # giorno per poter confrontare con `first_registration` di AutoScout24,
    # che e' una data.
    date = [s.first_registration for s in estrai_schede(_lista()) if s.first_registration]
    assert date, "nessuna data letta"
    for d in date:
        assert isinstance(d, dt.date)
        assert d.day == 1
        assert 1990 <= d.year <= dt.date.today().year + 1


def test_il_conteggio_totale_e_un_numero_plausibile():
    n = estrai_conteggio(_lista())
    assert isinstance(n, int)
    assert n > 1000


def test_le_faccette_marca_hanno_i_conteggi():
    marche = estrai_marche(_lista())
    assert len(marche) > 20
    assert "FIAT" in marche
    assert marche["FIAT"] > 100


def test_separa_marca_modello_sui_nomi_composti():
    marche = ["RENAULT", "ALFA ROMEO", "LAND ROVER", "MERCEDES"]
    assert separa_marca_modello("Renault Clio", marche) == ("Renault", "Clio")
    assert separa_marca_modello("Alfa Romeo Giulia", marche) == ("Alfa Romeo", "Giulia")
    # Il prefisso piu' lungo vince: "Land" da solo non e' una marca, e senza
    # questa regola "Land Rover Range Rover Velar" darebbe modello "Rover ...".
    assert separa_marca_modello("Land Rover Range Rover Velar", marche) == (
        "Land Rover",
        "Range Rover Velar",
    )


def test_separa_marca_modello_con_marca_sconosciuta():
    # Una marca nuova non deve far esplodere il giro: si tiene tutto come
    # marca e modello vuoto, e l'anomalia resta visibile nei dati.
    assert separa_marca_modello("Fantasia XY", ["RENAULT"]) == ("Fantasia XY", "")
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_lista.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'autosmart24.spoticar.lista'`

- [ ] **Step 3: Scrivere `spoticar/lista.py`**

```python
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Iterable

# Una scheda comincia con il div che porta l'identificativo interno. Si taglia
# l'HTML sui confini fra un `data-vo-id` e il successivo invece di cercare la
# chiusura del div: i div annidati renderebbero la chiusura ambigua, e a noi
# serve solo un blocco che contenga i campi della scheda.
_INIZIO_SCHEDA = re.compile(r'<div class="vehicle-card[^"]*"\s*\n?\s*data-vo-id="(\d+)"')
_URL_SCHEDA = re.compile(r'href="(/trova-veicoli-usati/[^"]*?-(\d{9,12}))"')
_TITOLO = re.compile(r"<h3>\s*(.*?)</h3>", re.S)
_VERSIONE = re.compile(r'<span class="car-version">\s*(.*?)\s*</span>', re.S)
_TAG = re.compile(r'<span class="tag">\s*(.*?)\s*</span>', re.S)
_PREZZO = re.compile(r'price-value">\s*(.*?)\s*</span>', re.S)
_CONTEGGIO = re.compile(r'"count":(\d+)')
_FACCETTA = re.compile(
    r'option-label">\s*([^<]{2,60}?)\s*</span>(?:\s*<[^>]*>\s*)*'
    r'<span class="option-new-count">\((\d+)\)'
)
_MESE_ANNO = re.compile(r"^(\d{2})-(\d{4})$")
_SOLO_CIFRE = re.compile(r"\d+")


@dataclass(frozen=True)
class SchedaLista:
    ref: str
    vo_id: str
    url: str
    titolo: str
    versione: str | None
    mileage_km: int | None
    fuel: str | None
    first_registration: dt.date | None
    gearbox: str | None
    price: int | None


def _testo(grezzo: str) -> str:
    """Toglie i tag interni e normalizza gli spazi, nbsp compreso."""
    senza_tag = re.sub(r"<[^>]+>", " ", grezzo)
    return " ".join(senza_tag.replace("\xa0", " ").split())


def _numero(grezzo: str) -> int | None:
    """"63 436 km" -> 63436. Il separatore delle migliaia e' uno spazio."""
    cifre = "".join(_SOLO_CIFRE.findall(grezzo.replace("\xa0", " ")))
    return int(cifre) if cifre else None


def _blocchi(html: str) -> Iterable[tuple[str, str]]:
    inizi = [(m.start(), m.group(1)) for m in _INIZIO_SCHEDA.finditer(html)]
    for i, (pos, vo_id) in enumerate(inizi):
        fine = inizi[i + 1][0] if i + 1 < len(inizi) else len(html)
        yield vo_id, html[pos:fine]


def estrai_schede(html: str) -> list[SchedaLista]:
    schede: list[SchedaLista] = []
    for vo_id, blocco in _blocchi(html):
        m_url = _URL_SCHEDA.search(blocco)
        if not m_url:
            # Senza URL non c'e' referenza, e senza referenza la scheda non e'
            # identificabile: si salta invece di inventare una chiave.
            continue
        url, ref = m_url.group(1), m_url.group(2)

        m_titolo = _TITOLO.search(blocco)
        titolo_grezzo = m_titolo.group(1) if m_titolo else ""
        m_versione = _VERSIONE.search(blocco)
        versione = _testo(m_versione.group(1)) if m_versione else None
        # Il titolo contiene anche lo span della versione: va tolto, altrimenti
        # "Renault Clio" diventerebbe "Renault Clio 1.0 SCE 49KW EVOLUTION".
        if m_versione:
            titolo_grezzo = titolo_grezzo.replace(m_versione.group(0), " ")
        titolo = _testo(titolo_grezzo)

        tag = [_testo(t) for t in _TAG.findall(blocco)]
        mileage_km = next((_numero(t) for t in tag if t.endswith("km")), None)
        first_registration = None
        for t in tag:
            m = _MESE_ANNO.match(t)
            if m:
                first_registration = dt.date(int(m.group(2)), int(m.group(1)), 1)
                break
        # I tag non sono etichettati: alimentazione e cambio si riconoscono
        # per appartenenza a un insieme chiuso, non per posizione, perche'
        # l'ordine cambia da scheda a scheda.
        fuel = next((t for t in tag if t.lower() in _ALIMENTAZIONI), None)
        gearbox = next((t for t in tag if t.lower() in _CAMBI), None)

        m_prezzo = _PREZZO.search(blocco)
        price = _numero(_testo(m_prezzo.group(1))) if m_prezzo else None

        schede.append(
            SchedaLista(
                ref=ref,
                vo_id=vo_id,
                url=url,
                titolo=titolo,
                versione=versione or None,
                mileage_km=mileage_km,
                fuel=fuel,
                first_registration=first_registration,
                gearbox=gearbox,
                price=price,
            )
        )
    return schede


_ALIMENTAZIONI = {
    "benzina", "diesel", "ibrido", "elettrico", "elettrica",
    "ibrido plug-in", "gpl", "metano", "gpl/metano",
}
_CAMBI = {"manuale", "automatico", "automatica"}


def estrai_conteggio(html: str) -> int | None:
    m = _CONTEGGIO.search(html)
    return int(m.group(1)) if m else None


def estrai_marche(html: str) -> dict[str, int]:
    """Le faccette con il loro conteggio, marche e modelli insieme.

    Il sito le pubblica tutte nello stesso formato senza distinguere il gruppo
    di appartenenza; chi chiama filtra per cio' che gli serve.
    """
    return {etichetta: int(n) for etichetta, n in _FACCETTA.findall(html)}


def separa_marca_modello(titolo: str, marche: Iterable[str]) -> tuple[str, str]:
    """Divide "Alfa Romeo Giulia" in ("Alfa Romeo", "Giulia").

    La scheda di lista non separa marca e modello. Si confronta con l'elenco
    delle marche noto dalle faccette, prendendo il prefisso piu' lungo: senza
    quella regola "Land Rover Range Rover Velar" darebbe marca "Land".
    """
    normalizzato = titolo.strip()
    candidati = sorted(marche, key=len, reverse=True)
    for marca in candidati:
        if normalizzato.lower().startswith(marca.lower() + " "):
            return normalizzato[: len(marca)], normalizzato[len(marca) :].strip()
        if normalizzato.lower() == marca.lower():
            return normalizzato, ""
    return normalizzato, ""
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_lista.py -v`
Expected: PASS, 8 test.

Se `test_estrae_dodici_schede_per_pagina` fallisce con un numero diverso da 12,
**non cambiare il numero atteso**: contare a mano le occorrenze di
`data-vo-id=` nella fixture (`grep -c 'data-vo-id=' tests/fixtures/spoticar/lista_globale.html`)
e capire perche' il parser ne perde o ne inventa.

- [ ] **Step 5: Commit**

```bash
git add scraper/src/autosmart24/spoticar/lista.py scraper/tests/test_spoticar_lista.py
git commit -m "feat(spoticar): parser della lista, con marca e modello separati sul prefisso piu' lungo"
```

---

### Task 3: Parser del dettaglio

**Files:**
- Create: `scraper/src/autosmart24/spoticar/dettaglio.py`
- Test: `scraper/tests/test_spoticar_dettaglio.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) SchedaDettaglio` con campi `ref: str | None`,
    `plate: str | None`, `vin_partial: str | None`,
    `registration_date: dt.date | None`, `body_color: str | None`,
    `co2_emissions_g_km: int | None`, `origin: str | None`,
    `equipment: list[str]`, `dealer_geo_code: str | None`,
    `dealer_name: str | None`, `dealer_city: str | None`,
    `dealer_zip: str | None`
  - `estrai_dettaglio(html: str) -> SchedaDettaglio`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_dettaglio.py`:

```python
import datetime as dt
from pathlib import Path

from autosmart24.spoticar.dettaglio import SchedaDettaglio, estrai_dettaglio

FIXTURES = Path(__file__).parent / "fixtures" / "spoticar"


def _dettaglio() -> SchedaDettaglio:
    return estrai_dettaglio((FIXTURES / "dettaglio.html").read_text(encoding="utf-8"))


def test_legge_il_concessionario_dal_datalayer():
    d = _dettaglio()
    assert d.dealer_geo_code and d.dealer_geo_code.isdigit()
    assert d.dealer_name
    assert d.dealer_zip and len(d.dealer_zip) == 5
    assert d.dealer_city


def test_legge_la_data_di_immatricolazione_al_giorno():
    d = _dettaglio()
    assert isinstance(d.registration_date, dt.date)
    # E' il valore che la lista non da': li' c'e' solo il mese.
    assert 1990 <= d.registration_date.year <= dt.date.today().year + 1


def test_legge_targa_e_telaio_parziale():
    d = _dettaglio()
    assert d.plate and 6 <= len(d.plate) <= 8
    assert d.vin_partial and "." in d.vin_partial


def test_legge_le_dotazioni():
    d = _dettaglio()
    assert len(d.equipment) >= 10
    assert all(isinstance(v, str) and v.strip() for v in d.equipment)
    # Le entita' HTML vanno sciolte: "start&amp;stop" a database sarebbe
    # un valore che nessuna ricerca testuale trova.
    assert not any("&amp;" in v for v in d.equipment)


def test_una_pagina_senza_datalayer_non_esplode():
    # Una 404 o una pagina di manutenzione non deve far cadere il giro:
    # restituisce campi vuoti, e chi chiama decide.
    d = estrai_dettaglio("<html><body>niente</body></html>")
    assert d.dealer_geo_code is None
    assert d.plate is None
    assert d.equipment == []
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_dettaglio.py -v`
Expected: FAIL con `ModuleNotFoundError`

- [ ] **Step 3: Scrivere `spoticar/dettaglio.py`**

```python
from __future__ import annotations

import datetime as dt
import html as html_mod
import json
import re
from dataclasses import dataclass, field

# Il grosso dei dati e' gia' strutturato in due blocchi JSON dentro la pagina:
# il dataLayer di Google Tag Manager e le impostazioni Drupal. Leggerli e'
# molto piu' solido che inseguire il markup, che cambia a ogni restyling.
_DATALAYER = re.compile(r"var dataLayer = (\[.*?\]);", re.S)
_DRUPAL = re.compile(
    r'data-drupal-selector="drupal-settings-json"[^>]*>(.*?)</script>', re.S
)
# Targa e telaio stanno solo nella tabella delle caratteristiche, non nel JSON.
_RIGA_CARATTERISTICA = re.compile(
    r">\s*(Targa|Numero di telaio|Origine)\s*<.*?>\s*([^<>\s][^<>]*?)\s*<", re.S
)
_DOTAZIONI = re.compile(r"<li[^>]*>\s*([^<]{3,80}?)\s*</li>", re.S)


@dataclass(frozen=True)
class SchedaDettaglio:
    ref: str | None = None
    plate: str | None = None
    vin_partial: str | None = None
    registration_date: dt.date | None = None
    body_color: str | None = None
    co2_emissions_g_km: int | None = None
    origin: str | None = None
    equipment: list[str] = field(default_factory=list)
    dealer_geo_code: str | None = None
    dealer_name: str | None = None
    dealer_city: str | None = None
    dealer_zip: str | None = None


def _json_o_niente(testo: str) -> dict | list | None:
    try:
        return json.loads(testo)
    except (ValueError, TypeError):
        return None


def _intero(valore) -> int | None:
    try:
        return int(str(valore).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def _data(valore) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(valore).strip())
    except (ValueError, TypeError):
        return None


def estrai_dettaglio(html: str) -> SchedaDettaglio:
    dl: dict = {}
    m = _DATALAYER.search(html)
    if m:
        caricato = _json_o_niente(m.group(1))
        if isinstance(caricato, list) and caricato and isinstance(caricato[0], dict):
            dl = caricato[0]

    drupal: dict = {}
    m = _DRUPAL.search(html)
    if m:
        caricato = _json_o_niente(m.group(1))
        if isinstance(caricato, dict):
            drupal = caricato

    caratteristiche = {
        etichetta: html_mod.unescape(valore).strip()
        for etichetta, valore in _RIGA_CARATTERISTICA.findall(html)
    }

    # Le dotazioni stanno nella finestra "Vedi tutte le dotazioni". Si legge
    # solo quel blocco: la pagina e' piena di altri <li> (menu, footer) che
    # finirebbero fra gli accessori dell'auto.
    dotazioni: list[str] = []
    i = html.find("equipments-search")
    if i >= 0:
        for voce in _DOTAZIONI.findall(html[i : i + 12000]):
            pulita = html_mod.unescape(voce).strip()
            if pulita and pulita not in dotazioni:
                dotazioni.append(pulita)

    return SchedaDettaglio(
        ref=str(drupal.get("voRefbase")) if drupal.get("voRefbase") else None,
        plate=caratteristiche.get("Targa"),
        vin_partial=caratteristiche.get("Numero di telaio"),
        registration_date=_data(dl.get("vehicleRegistration")),
        body_color=dl.get("vehicleBodyColorLabel") or None,
        co2_emissions_g_km=_intero(dl.get("vehicleCO2")),
        origin=caratteristiche.get("Origine"),
        equipment=dotazioni,
        dealer_geo_code=str(dl.get("edealerSiteGeo")) if dl.get("edealerSiteGeo") else None,
        dealer_name=dl.get("edealerName") or None,
        dealer_city=dl.get("edealerCity") or None,
        dealer_zip=str(dl.get("edealerPostalCode")) if dl.get("edealerPostalCode") else None,
    )
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_dettaglio.py -v`
Expected: PASS, 5 test.

- [ ] **Step 5: Rompere il codice per verificare i test**

Cambiare `"Targa"` in `"Targhetta"` dentro `_RIGA_CARATTERISTICA`:
`test_legge_targa_e_telaio_parziale` deve fallire. Rimettere.

- [ ] **Step 6: Commit**

```bash
git add scraper/src/autosmart24/spoticar/dettaglio.py scraper/tests/test_spoticar_dettaglio.py
git commit -m "feat(spoticar): parser del dettaglio, dal dataLayer invece che dal markup"
```

---

### Task 4: Modelli e migrazione 0012

**Files:**
- Modify: `scraper/src/autosmart24/db/models.py` (in coda al file)
- Create: `scraper/migrations/versions/0012_spoticar.py`
- Test: `scraper/tests/test_spoticar_models.py`

**Interfaces:**
- Produces: `SpoticarDealer`, `SpoticarListing`, `SpoticarPriceHistory`,
  `SpoticarMatch`, `SpoticarDealerMap` da `autosmart24.db.models`

- [ ] **Step 1: Scrivere il test che fallisce**

`scraper/tests/test_spoticar_models.py`:

```python
import datetime as dt

from autosmart24.db.models import (
    SpoticarDealer,
    SpoticarDealerMap,
    SpoticarListing,
    SpoticarMatch,
    SpoticarPriceHistory,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def test_un_concessionario_e_le_sue_auto_sopravvivono_al_giro(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856",
            name="Spoticar Stellantis &You Sesto San Giovanni",
            city="sesto san giovanni",
            zip_code="20099",
            latitude=45.5319031,
            longitude=9.220013,
            url="/concessionari/sesto-san-giovanni-0000114856",
            first_seen_at=ORA,
            last_seen_at=ORA,
            active=True,
        )
    )
    db_session.add(
        SpoticarListing(
            ref="1202504156",
            vo_id="1893795",
            url="/trova-veicoli-usati/renault-clio-1202504156",
            dealer_geo_code="0000114856",
            brand="Renault",
            model="Clio",
            version="1.0 SCE 49KW EVOLUTION",
            first_registration=dt.date(2024, 5, 1),
            mileage_km=63436,
            price=12900,
            fuel="Benzina",
            gearbox="Manuale",
            first_seen_at=ORA,
            last_seen_at=ORA,
            last_checked_at=ORA,
            status="active",
            detail_scraped=False,
        )
    )
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.mileage_km == 63436
    assert riga.dealer_geo_code == "0000114856"
    assert riga.status == "active"
    assert riga.detail_scraped is False
    assert riga.plate is None


def test_lo_storico_prezzi_accetta_piu_righe_per_annuncio(db_session):
    db_session.add(
        SpoticarListing(
            ref="1202504156", url="/x", brand="Renault",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    db_session.add(SpoticarPriceHistory(ref="1202504156", price=12900, recorded_at=ORA))
    db_session.add(
        SpoticarPriceHistory(
            ref="1202504156", price=12400,
            recorded_at=ORA + dt.timedelta(days=7),
        )
    )
    db_session.commit()

    righe = db_session.query(SpoticarPriceHistory).filter_by(ref="1202504156").all()
    assert [r.price for r in righe] == [12900, 12400]


def test_un_accoppiamento_registra_metodo_e_confidenza(db_session):
    db_session.add(
        SpoticarMatch(
            spoticar_ref="1202504156",
            listing_id="0f4e2d1c-0000-0000-0000-000000000001",
            method="larga",
            confidence=0.9,
            first_matched_at=ORA,
            last_confirmed_at=ORA,
        )
    )
    db_session.add(
        SpoticarDealerMap(
            geo_code="0000114856", dealer_id=13456158,
            match_count=7, confirmed=True, derived_at=ORA,
        )
    )
    db_session.commit()

    m = db_session.query(SpoticarMatch).one()
    assert m.method == "larga"
    assert m.broken_at is None
    mappa = db_session.query(SpoticarDealerMap).one()
    assert mappa.match_count == 7
```

- [ ] **Step 2: Verificare che fallisca**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_models.py -v`
Expected: FAIL con `ImportError: cannot import name 'SpoticarDealer'`

- [ ] **Step 3: Aggiungere i modelli in coda a `db/models.py`**

```python
class SpoticarDealer(Base):
    """Un punto vendita della rete Spoticar.

    La chiave e' il codice geografico che compare nell'URL
    (`/concessionari/sesto-san-giovanni-0000114856`) ed e' lo stesso che
    filtra la lista: `/trova-veicoli-usati/0000114856`. E' l'unico
    identificativo stabile che il sito espone.
    """

    __tablename__ = "spoticar_dealers"

    geo_code: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class SpoticarListing(Base):
    """Un annuncio sul sito Spoticar.

    La chiave e' la referenza in coda all'URL (`...-1202504156`), non
    l'identificativo interno `vo_id`: la referenza compare anche nella scheda
    di dettaglio e nel codice annuncio (`IT_IT00EJS_1202504156`), quindi e'
    quella che regge il confronto fra pagine diverse.
    """

    __tablename__ = "spoticar_listings"

    ref: Mapped[str] = mapped_column(String(24), primary_key=True)
    vo_id: Mapped[str | None] = mapped_column(String(24), nullable=True)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    dealer_geo_code: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("spoticar_dealers.geo_code"), nullable=True, index=True
    )

    brand: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[str | None] = mapped_column(String(256), nullable=True)
    first_registration: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    mileage_km: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fuel: Mapped[str | None] = mapped_column(String(64), nullable=True)
    gearbox: Mapped[str | None] = mapped_column(String(64), nullable=True)
    warranty: Mapped[str | None] = mapped_column(String(128), nullable=True)
    monthly_payment: Mapped[int | None] = mapped_column(Integer, nullable=True)

    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_checked_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active", index=True)
    disappeared_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    detail_scraped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    plate: Mapped[str | None] = mapped_column(String(16), nullable=True)
    vin_partial: Mapped[str | None] = mapped_column(String(32), nullable=True)
    registration_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    body_color: Mapped[str | None] = mapped_column(String(64), nullable=True)
    co2_emissions_g_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    origin: Mapped[str | None] = mapped_column(String(64), nullable=True)
    equipment: Mapped[list | None] = mapped_column(JSONVariant, nullable=True)


class SpoticarPriceHistory(Base):
    """Una riga alla prima comparsa e una a ogni variazione.

    Tenuta separata da `price_history`, che e' quella di AutoScout24: i due
    siti vanno confrontati, quindi i loro storici non si mescolano.
    """

    __tablename__ = "spoticar_price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ref: Mapped[str] = mapped_column(
        String(24), ForeignKey("spoticar_listings.ref"), nullable=False, index=True
    )
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)


class SpoticarMatch(Base):
    """L'accoppiamento fra un annuncio Spoticar e uno AutoScout24.

    `method` dice quale passata l'ha prodotto e `confidence` quanto vale, cosi'
    l'analisi puo' misurare se la passata stretta serve davvero invece di
    doverlo decidere a priori.
    """

    __tablename__ = "spoticar_matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    spoticar_ref: Mapped[str] = mapped_column(
        String(24), ForeignKey("spoticar_listings.ref"), nullable=False, index=True
    )
    listing_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("listings.id"), nullable=False, index=True
    )
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    first_matched_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_confirmed_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    broken_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class SpoticarDealerMap(Base):
    """Quale concessionario Spoticar corrisponde a quale venditore AutoScout24.

    Dedotta dagli accoppiamenti, non dichiarata: i nomi non coincidono sempre,
    e i concessionari che su AutoScout24 non citano Spoticar sono proprio
    quelli che vogliamo scoprire.
    """

    __tablename__ = "spoticar_dealer_map"

    geo_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("spoticar_dealers.geo_code"), primary_key=True
    )
    dealer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dealers.id"), primary_key=True
    )
    match_count: Mapped[int] = mapped_column(Integer, nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    derived_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_models.py tests/test_db_smoke.py -v`
Expected: PASS. `test_db_smoke.py` deve continuare a passare: le tabelle nuove
non devono disturbare quelle esistenti.

- [ ] **Step 5: Scrivere la migrazione**

`scraper/migrations/versions/0012_spoticar.py`. Le colonne devono coincidere
esattamente con i modelli dello Step 3.

```python
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_spoticar"
down_revision = "0011_redirect_to"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "spoticar_dealers",
        sa.Column("geo_code", sa.String(16), primary_key=True),
        sa.Column("name", sa.String(256), nullable=True),
        sa.Column("city", sa.String(128), nullable=True),
        sa.Column("zip_code", sa.String(16), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("url", sa.String(512), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "spoticar_listings",
        sa.Column("ref", sa.String(24), primary_key=True),
        sa.Column("vo_id", sa.String(24), nullable=True),
        sa.Column("url", sa.String(512), nullable=False),
        sa.Column(
            "dealer_geo_code", sa.String(16),
            sa.ForeignKey("spoticar_dealers.geo_code"), nullable=True,
        ),
        sa.Column("brand", sa.String(64), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("version", sa.String(256), nullable=True),
        sa.Column("first_registration", sa.Date(), nullable=True),
        sa.Column("mileage_km", sa.Integer(), nullable=True),
        sa.Column("price", sa.Integer(), nullable=True),
        sa.Column("fuel", sa.String(64), nullable=True),
        sa.Column("gearbox", sa.String(64), nullable=True),
        sa.Column("warranty", sa.String(128), nullable=True),
        sa.Column("monthly_payment", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("disappeared_at", sa.DateTime(), nullable=True),
        sa.Column("detail_scraped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("plate", sa.String(16), nullable=True),
        sa.Column("vin_partial", sa.String(32), nullable=True),
        sa.Column("registration_date", sa.Date(), nullable=True),
        sa.Column("body_color", sa.String(64), nullable=True),
        sa.Column("co2_emissions_g_km", sa.Integer(), nullable=True),
        sa.Column("origin", sa.String(64), nullable=True),
        sa.Column("equipment", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_spoticar_listings_brand", "spoticar_listings", ["brand"])
    op.create_index("ix_spoticar_listings_status", "spoticar_listings", ["status"])
    op.create_index("ix_spoticar_listings_mileage_km", "spoticar_listings", ["mileage_km"])
    op.create_index(
        "ix_spoticar_listings_dealer", "spoticar_listings", ["dealer_geo_code"]
    )
    # L'indice che regge la passata larga dell'accoppiamento: senza, ogni giro
    # farebbe una scansione completa di 16.000 righe per ognuna delle 289.000
    # di AutoScout24.
    op.create_index(
        "ix_spoticar_listings_chiave",
        "spoticar_listings",
        ["brand", "first_registration", "mileage_km"],
    )

    op.create_table(
        "spoticar_price_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ref", sa.String(24), sa.ForeignKey("spoticar_listings.ref"), nullable=False),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_spoticar_price_history_ref", "spoticar_price_history", ["ref"])

    op.create_table(
        "spoticar_matches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("spoticar_ref", sa.String(24), sa.ForeignKey("spoticar_listings.ref"), nullable=False),
        sa.Column("listing_id", sa.String(36), sa.ForeignKey("listings.id"), nullable=False),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("first_matched_at", sa.DateTime(), nullable=False),
        sa.Column("last_confirmed_at", sa.DateTime(), nullable=False),
        sa.Column("broken_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_spoticar_matches_ref", "spoticar_matches", ["spoticar_ref"])
    op.create_index("ix_spoticar_matches_listing", "spoticar_matches", ["listing_id"])

    op.create_table(
        "spoticar_dealer_map",
        sa.Column("geo_code", sa.String(16), sa.ForeignKey("spoticar_dealers.geo_code"), primary_key=True),
        sa.Column("dealer_id", sa.Integer(), sa.ForeignKey("dealers.id"), primary_key=True),
        sa.Column("match_count", sa.Integer(), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("derived_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("spoticar_dealer_map")
    op.drop_table("spoticar_matches")
    op.drop_table("spoticar_price_history")
    op.drop_table("spoticar_listings")
    op.drop_table("spoticar_dealers")
```

- [ ] **Step 6: NON applicare la migrazione a mano**

La migrazione si applica solo dentro la finestra libera, tramite lo script che
esiste gia'. Verificarne invece la sintassi senza toccare il database:

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app python -c "import importlib.util,sys; spec=importlib.util.spec_from_file_location('m','migrations/versions/0012_spoticar.py'); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); print(m.revision, '<-', m.down_revision)"`
Expected: `0012_spoticar <- 0011_redirect_to`

- [ ] **Step 7: Commit**

```bash
git add scraper/src/autosmart24/db/models.py scraper/migrations/versions/0012_spoticar.py \
        scraper/tests/test_spoticar_models.py
git commit -m "feat(spoticar): cinque tabelle per rete, annunci, prezzi e accoppiamenti"
```

---

### Task 5: Dalla sitemap ai concessionari

**Files:**
- Create: `scraper/src/autosmart24/spoticar/rete.py`
- Test: `scraper/tests/test_spoticar_rete.py`

**Interfaces:**
- Consumes: `estrai_dettaglio` non serve qui; usa solo le fixture
- Produces:
  - `@dataclass(frozen=True) Concessionario` con `geo_code: str`, `url: str`,
    `name: str | None`, `city: str | None`, `zip_code: str | None`,
    `latitude: float | None`, `longitude: float | None`
  - `estrai_url_concessionari(sitemap_xml: str) -> list[str]`
  - `geo_code_da_url(url: str) -> str | None`
  - `estrai_concessionario(html: str, url: str) -> Concessionario`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_rete.py`:

```python
from pathlib import Path

from autosmart24.spoticar.rete import (
    Concessionario,
    estrai_concessionario,
    estrai_url_concessionari,
    geo_code_da_url,
)

FIXTURES = Path(__file__).parent / "fixtures" / "spoticar"


def test_la_sitemap_da_le_pagine_dei_concessionari():
    xml = (FIXTURES / "sitemap_35.xml").read_text(encoding="utf-8")
    url = estrai_url_concessionari(xml)
    assert len(url) > 100, "la sitemap 35 contiene circa 690 concessionari"
    assert all("/concessionari/" in u for u in url)
    assert len(set(url)) == len(url), "URL duplicati"


def test_il_codice_geografico_si_ricava_dallURL():
    assert (
        geo_code_da_url("https://www.spoticar.it/concessionari/sesto-san-giovanni-0000114856")
        == "0000114856"
    )
    # Alcuni URL portano un suffisso di disambiguazione: il codice resta quello.
    assert geo_code_da_url("/concessionari/voghera-0000111333-0") == "0000111333"
    assert geo_code_da_url("/trova-veicoli-usati/fiat") is None


def test_la_pagina_del_concessionario_da_lanagrafica():
    html = (FIXTURES / "concessionario.html").read_text(encoding="utf-8")
    c = estrai_concessionario(html, "/concessionari/sesto-san-giovanni-0000114856")
    assert isinstance(c, Concessionario)
    assert c.geo_code == "0000114856"
    assert c.name and "SESTO SAN GIOVANNI" in c.name.upper()
    assert c.city


def test_una_pagina_vuota_non_esplode():
    c = estrai_concessionario("<html></html>", "/concessionari/x-0000000001")
    assert c.geo_code == "0000000001"
    assert c.name is None
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_rete.py -v`
Expected: FAIL con `ModuleNotFoundError`

- [ ] **Step 3: Scrivere `spoticar/rete.py`**

```python
from __future__ import annotations

import json
import re
from dataclasses import dataclass

# La sitemap e' enorme (227 file, circa 1,13 milioni di URL) ed e' quasi tutta
# una fattoria di pagine SEO marca/modello/comune: inutile per trovare le auto.
# L'unica parte che serve sono i circa 690 URL dei concessionari, che stanno
# tutti nel file 35.
SITEMAP_CONCESSIONARI = "https://www.spoticar.it/sitemaps/35/sitemap.xml"

_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")
_GEO = re.compile(r"/concessionari/[^/]*?-(\d{8,12})(?:-\d+)?/?$")
_TITOLO = re.compile(r"<title>\s*(.*?)\s*</title>", re.S)
_DRUPAL = re.compile(
    r'data-drupal-selector="drupal-settings-json"[^>]*>(.*?)</script>', re.S
)
_DATALAYER = re.compile(r"var dataLayer = (\[.*?\]);", re.S)


@dataclass(frozen=True)
class Concessionario:
    geo_code: str
    url: str
    name: str | None = None
    city: str | None = None
    zip_code: str | None = None
    latitude: float | None = None
    longitude: float | None = None


def estrai_url_concessionari(sitemap_xml: str) -> list[str]:
    visti: list[str] = []
    for url in _LOC.findall(sitemap_xml):
        if "/concessionari/" in url and url not in visti:
            visti.append(url)
    return visti


def geo_code_da_url(url: str) -> str | None:
    m = _GEO.search(url.split("?")[0])
    return m.group(1) if m else None


def _reale(valore) -> float | None:
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


def estrai_concessionario(html: str, url: str) -> Concessionario:
    geo = geo_code_da_url(url) or ""

    nome = None
    m = _TITOLO.search(html)
    if m:
        # Il titolo e' "NOME a CITTA | SPOTICAR": si tiene la parte prima
        # della barra, che e' il nome commerciale completo.
        nome = m.group(1).split("|")[0].strip() or None

    citta = cap = None
    lat = lon = None
    m = _DATALAYER.search(html)
    if m:
        try:
            dl = json.loads(m.group(1))[0]
        except (ValueError, IndexError, KeyError):
            dl = {}
        citta = dl.get("edealerCity") or None
        cap = str(dl.get("edealerPostalCode")) if dl.get("edealerPostalCode") else None
    m = _DRUPAL.search(html)
    if m:
        try:
            d = json.loads(m.group(1))
        except ValueError:
            d = {}
        # Nel Drupal settings le coordinate sono x = longitudine e
        # y = latitudine, cioe' l'ordine opposto a quello che si scrive di
        # solito. Invertirle metterebbe i concessionari italiani in Somalia.
        lon = _reale(d.get("field_pdv_coord_x"))
        lat = _reale(d.get("field_pdv_coord_y"))

    return Concessionario(
        geo_code=geo, url=url, name=nome, city=citta,
        zip_code=cap, latitude=lat, longitude=lon,
    )
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_rete.py -v`
Expected: PASS, 4 test.

- [ ] **Step 5: Commit**

```bash
git add scraper/src/autosmart24/spoticar/rete.py scraper/tests/test_spoticar_rete.py
git commit -m "feat(spoticar): la rete dei concessionari dalla sitemap"
```

---

### Task 6: Il giro sulle liste, con lo storico prezzi

**Files:**
- Create: `scraper/src/autosmart24/spoticar/run_manager.py`
- Test: `scraper/tests/test_spoticar_run_manager.py`

**Interfaces:**
- Consumes: `SchedaLista`, `separa_marca_modello` da `spoticar.lista`;
  i modelli di Task 4
- Produces:
  - `aggiorna_annunci(session, schede: list[SchedaLista], geo_code: str, marche: Iterable[str], *, ora: dt.datetime) -> tuple[int, int]`
    che restituisce `(nuovi, prezzi_cambiati)`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_run_manager.py`:

```python
import datetime as dt

from autosmart24.db.models import SpoticarListing, SpoticarPriceHistory
from autosmart24.spoticar.lista import SchedaLista
from autosmart24.spoticar.run_manager import aggiorna_annunci

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)
POI = ORA + dt.timedelta(days=1)
MARCHE = ["RENAULT", "ALFA ROMEO"]


def _scheda(ref="1202504156", price=12900, km=63436) -> SchedaLista:
    return SchedaLista(
        ref=ref, vo_id="1893795",
        url=f"/trova-veicoli-usati/renault-clio-{ref}",
        titolo="Renault Clio", versione="1.0 SCE 49KW EVOLUTION",
        mileage_km=km, fuel="Benzina",
        first_registration=dt.date(2024, 5, 1),
        gearbox="Manuale", price=price,
    )


def test_un_annuncio_nuovo_viene_inserito_con_marca_e_modello_separati(db_session):
    nuovi, cambiati = aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()

    assert (nuovi, cambiati) == (1, 0)
    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.brand == "Renault"
    assert riga.model == "Clio"
    assert riga.dealer_geo_code == "0000114856"
    assert riga.detail_scraped is False


def test_il_primo_prezzo_finisce_subito_nello_storico(db_session):
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()

    righe = db_session.query(SpoticarPriceHistory).all()
    assert [(r.price, r.recorded_at) for r in righe] == [(12900, ORA)]


def test_un_prezzo_invariato_non_scrive_una_seconda_riga(db_session):
    # Su AutoScout24 l'1,2% delle righe di price_history ripete il prezzo
    # precedente, perche' due percorsi registrano la stessa variazione nello
    # stesso giro. Qui la riga si scrive solo se il prezzo differisce
    # dall'ultimo registrato a database, non da quello in memoria.
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    assert db_session.query(SpoticarPriceHistory).count() == 1


def test_un_prezzo_cambiato_aggiunge_una_riga(db_session):
    aggiorna_annunci(db_session, [_scheda(price=12900)], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    nuovi, cambiati = aggiorna_annunci(
        db_session, [_scheda(price=12400)], "0000114856", MARCHE, ora=POI
    )
    db_session.commit()

    assert (nuovi, cambiati) == (0, 1)
    assert db_session.get(SpoticarListing, "1202504156").price == 12400
    prezzi = [r.price for r in db_session.query(SpoticarPriceHistory).order_by(SpoticarPriceHistory.id)]
    assert prezzi == [12900, 12400]


def test_rivedere_un_annuncio_ne_aggiorna_le_date_ma_non_la_prima(db_session):
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    aggiorna_annunci(db_session, [_scheda(km=64000)], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.first_seen_at == ORA
    assert riga.last_seen_at == POI
    assert riga.mileage_km == 64000


def test_un_annuncio_ricomparso_torna_attivo(db_session):
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    riga = db_session.get(SpoticarListing, "1202504156")
    riga.status = "disappeared"
    riga.disappeared_at = ORA
    db_session.commit()

    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.status == "active"
    assert riga.disappeared_at is None
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_run_manager.py -v`
Expected: FAIL con `ModuleNotFoundError`

- [ ] **Step 3: Scrivere `aggiorna_annunci` in `spoticar/run_manager.py`**

```python
from __future__ import annotations

import datetime as dt
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import SpoticarListing, SpoticarPriceHistory
from autosmart24.spoticar.lista import SchedaLista, separa_marca_modello


def _ultimo_prezzo_registrato(session: Session, ref: str) -> int | None:
    return session.execute(
        select(SpoticarPriceHistory.price)
        .where(SpoticarPriceHistory.ref == ref)
        .order_by(SpoticarPriceHistory.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def aggiorna_annunci(
    session: Session,
    schede: list[SchedaLista],
    geo_code: str,
    marche: Iterable[str],
    *,
    ora: dt.datetime,
) -> tuple[int, int]:
    """Inserisce o aggiorna gli annunci di un concessionario.

    Restituisce (nuovi, prezzi_cambiati).
    """
    marche = list(marche)
    nuovi = cambiati = 0

    for scheda in schede:
        brand, model = separa_marca_modello(scheda.titolo, marche)
        riga = session.get(SpoticarListing, scheda.ref)

        if riga is None:
            riga = SpoticarListing(
                ref=scheda.ref,
                first_seen_at=ora,
                detail_scraped=False,
            )
            session.add(riga)
            nuovi += 1

        riga.vo_id = scheda.vo_id
        riga.url = scheda.url
        riga.dealer_geo_code = geo_code
        riga.brand = brand or None
        riga.model = model or None
        riga.version = scheda.versione
        riga.first_registration = scheda.first_registration
        riga.mileage_km = scheda.mileage_km
        riga.fuel = scheda.fuel
        riga.gearbox = scheda.gearbox
        riga.last_seen_at = ora
        riga.last_checked_at = ora
        # Un annuncio che ricompare non e' piu' sparito. Puo' succedere: una
        # scheda tolta e rimessa, o un giro che l'aveva mancata.
        riga.status = "active"
        riga.disappeared_at = None

        if scheda.price is not None:
            precedente = riga.price
            riga.price = scheda.price
            # Il confronto e' con l'ultima riga *a database*, non con il valore
            # in memoria: e' l'unico modo di non riscrivere lo stesso prezzo
            # se due percorsi diversi lo registrano nello stesso giro.
            ultimo = _ultimo_prezzo_registrato(session, scheda.ref)
            if ultimo != scheda.price:
                session.add(
                    SpoticarPriceHistory(
                        ref=scheda.ref, price=scheda.price, recorded_at=ora
                    )
                )
                if precedente is not None and precedente != scheda.price:
                    cambiati += 1

    return nuovi, cambiati
```

Nota per chi implementa: `session.get` su una riga appena aggiunta ma non ancora
scaricata richiede che SQLAlchemy faccia autoflush. Se il test
`test_il_primo_prezzo_finisce_subito_nello_storico` fallisce perche'
`_ultimo_prezzo_registrato` non vede la riga appena inserita, aggiungere
`session.flush()` subito dopo `session.add(riga)`.

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_run_manager.py -v`
Expected: PASS, 6 test.

- [ ] **Step 5: Rompere il codice per verificare i test**

Sostituire la condizione `if ultimo != scheda.price:` con `if True:` e
rilanciare: `test_un_prezzo_invariato_non_scrive_una_seconda_riga` deve
fallire. Rimettere.

- [ ] **Step 6: Commit**

```bash
git add scraper/src/autosmart24/spoticar/run_manager.py scraper/tests/test_spoticar_run_manager.py
git commit -m "feat(spoticar): aggiornamento annunci e storico prezzi senza righe doppie"
```

---

### Task 7: Coda di dettaglio con tetto per giro

**Files:**
- Modify: `scraper/src/autosmart24/spoticar/run_manager.py`
- Test: `scraper/tests/test_spoticar_coda_dettaglio.py`

**Interfaces:**
- Consumes: `estrai_dettaglio`, `SchedaDettaglio` da `spoticar.dettaglio`
- Produces:
  - `DETTAGLIO_PER_GIRO: int = 2000`
  - `annunci_da_arricchire(session, *, tetto: int = DETTAGLIO_PER_GIRO) -> list[str]`
  - `applica_dettaglio(session, ref: str, dettaglio: SchedaDettaglio, *, ora: dt.datetime) -> None`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_coda_dettaglio.py`:

```python
import datetime as dt

from autosmart24.db.models import SpoticarListing
from autosmart24.spoticar.dettaglio import SchedaDettaglio
from autosmart24.spoticar.run_manager import annunci_da_arricchire, applica_dettaglio

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _annuncio(session, ref, *, detail_scraped=False, status="active"):
    session.add(
        SpoticarListing(
            ref=ref, url=f"/x/{ref}", brand="Renault",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status=status, detail_scraped=detail_scraped,
        )
    )


def test_la_coda_contiene_solo_i_mai_arricchiti_e_attivi(db_session):
    _annuncio(db_session, "1")
    _annuncio(db_session, "2", detail_scraped=True)
    _annuncio(db_session, "3", status="disappeared")
    db_session.commit()

    assert annunci_da_arricchire(db_session) == ["1"]


def test_il_tetto_limita_la_coda(db_session):
    for i in range(10):
        _annuncio(db_session, f"ref{i:02d}")
    db_session.commit()

    assert len(annunci_da_arricchire(db_session, tetto=4)) == 4


def test_applicare_il_dettaglio_riempie_i_campi_e_chiude_la_coda(db_session):
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(
            ref="1202504156", plate="GV657CT", vin_partial="VF1......72646226",
            registration_date=dt.date(2024, 5, 7), body_color="arancione",
            co2_emissions_g_km=121, origin="Aziendale",
            equipment=["climatizzatore", "abs"],
            dealer_geo_code="0000114856", dealer_name="Spoticar Sesto",
            dealer_city="sesto san giovanni", dealer_zip="20099",
        ),
        ora=ORA,
    )
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.plate == "GV657CT"
    assert riga.registration_date == dt.date(2024, 5, 7)
    assert riga.equipment == ["climatizzatore", "abs"]
    assert riga.detail_scraped is True
    # Fuori dalla coda al giro successivo: e' cio' che rende il costo a regime
    # pari ai soli arrivi nuovi.
    assert annunci_da_arricchire(db_session) == []


def test_un_dettaglio_vuoto_non_marca_larricchimento_come_fatto(db_session):
    # Se la pagina non risponde come previsto, segnare `detail_scraped` la
    # toglierebbe dalla coda per sempre lasciando i campi vuoti: e' il modo in
    # cui un buco diventa permanente e invisibile.
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(db_session, "1202504156", SchedaDettaglio(), ora=ORA)
    db_session.commit()

    assert db_session.get(SpoticarListing, "1202504156").detail_scraped is False
    assert annunci_da_arricchire(db_session) == ["1202504156"]
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_coda_dettaglio.py -v`
Expected: FAIL con `ImportError: cannot import name 'annunci_da_arricchire'`

- [ ] **Step 3: Aggiungere a `spoticar/run_manager.py`**

```python
from autosmart24.spoticar.dettaglio import SchedaDettaglio

# Quante schede di dettaglio si leggono al massimo in un giro.
#
# Alla prima esecuzione la coda contiene tutto lo stock (circa 16.200 auto):
# senza tetto il primo giro durerebbe un giorno intero. Con 2.000 a giro
# l'arretrato iniziale si smaltisce in circa otto notti, e da li' in poi la
# coda contiene solo gli arrivi nuovi e il tetto non morde piu'.
#
# Va tarato misurando la durata del primo giro, come si e' fatto per
# DETAIL_PAGES_PER_RUN su AutoScout24.
DETTAGLIO_PER_GIRO = 2000


def annunci_da_arricchire(
    session: Session, *, tetto: int = DETTAGLIO_PER_GIRO
) -> list[str]:
    return list(
        session.execute(
            select(SpoticarListing.ref)
            .where(
                SpoticarListing.status == "active",
                SpoticarListing.detail_scraped.is_(False),
            )
            .order_by(SpoticarListing.first_seen_at, SpoticarListing.ref)
            .limit(tetto)
        ).scalars()
    )


def applica_dettaglio(
    session: Session,
    ref: str,
    dettaglio: SchedaDettaglio,
    *,
    ora: dt.datetime,
) -> None:
    riga = session.get(SpoticarListing, ref)
    if riga is None:
        return

    riga.last_checked_at = ora

    # Se la pagina non ha restituito nulla di riconoscibile non si segna
    # l'arricchimento come fatto: altrimenti l'annuncio uscirebbe dalla coda
    # per sempre con i campi vuoti, e il buco diventerebbe invisibile.
    if dettaglio.dealer_geo_code is None and dettaglio.plate is None and not dettaglio.equipment:
        return

    riga.plate = dettaglio.plate or riga.plate
    riga.vin_partial = dettaglio.vin_partial or riga.vin_partial
    riga.registration_date = dettaglio.registration_date or riga.registration_date
    riga.body_color = dettaglio.body_color or riga.body_color
    riga.co2_emissions_g_km = dettaglio.co2_emissions_g_km or riga.co2_emissions_g_km
    riga.origin = dettaglio.origin or riga.origin
    if dettaglio.equipment:
        riga.equipment = dettaglio.equipment
    if dettaglio.dealer_geo_code:
        riga.dealer_geo_code = dettaglio.dealer_geo_code
    riga.detail_scraped = True
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_coda_dettaglio.py -v`
Expected: PASS, 4 test.

- [ ] **Step 5: Commit**

```bash
git add scraper/src/autosmart24/spoticar/run_manager.py scraper/tests/test_spoticar_coda_dettaglio.py
git commit -m "feat(spoticar): coda di dettaglio con tetto, e un dettaglio vuoto non chiude la coda"
```

---

### Task 8: Conferma delle sparizioni

**Files:**
- Modify: `scraper/src/autosmart24/spoticar/run_manager.py`
- Test: `scraper/tests/test_spoticar_sparizioni.py`

**Interfaces:**
- Produces:
  - `candidati_spariti(session, geo_code: str, ref_visti: set[str]) -> list[str]`
  - `conferma_sparizione(client, url: str, ref: str) -> bool`
  - `marca_sparito(session, ref: str, *, ora: dt.datetime) -> None`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_sparizioni.py`:

```python
import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarListing
from autosmart24.spoticar.client import BASE_URL, make_spoticar_client
from autosmart24.spoticar.run_manager import (
    candidati_spariti,
    conferma_sparizione,
    marca_sparito,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _istantaneo():
    return make_spoticar_client(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)


def _annuncio(session, ref, geo="0000114856"):
    session.add(
        SpoticarListing(
            ref=ref, url=f"/trova-veicoli-usati/auto-{ref}", brand="Renault",
            dealer_geo_code=geo,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )


def test_solo_gli_annunci_non_visti_sono_candidati(db_session):
    _annuncio(db_session, "1")
    _annuncio(db_session, "2")
    _annuncio(db_session, "3", geo="0000999999")
    db_session.commit()

    # "1" e' stato visto nel giro, "3" e' di un altro concessionario.
    assert candidati_spariti(db_session, "0000114856", {"1"}) == ["2"]


@respx.mock
def test_un_404_conferma_la_sparizione():
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(404, text="non c'e'")
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is True


@respx.mock
def test_una_pagina_ancora_viva_non_conferma_nulla():
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(200, text="<html>l'auto c'e' ancora</html>")
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is False


@respx.mock
def test_un_redirect_alla_lista_non_conferma_la_sparizione():
    # E' la trappola che su AutoScout24 ha prodotto 373 vendite inventate:
    # la pagina sparita rimanda alla lista del modello, e seguire il redirect
    # fa credere che l'annuncio esista ancora -- o, peggio, lo fa contare come
    # venduto senza prova. Qui la destinazione non porta la nostra referenza,
    # quindi non prova nulla.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(
            302, headers={"location": "https://www.spoticar.it/trova-veicoli-usati/renault"}
        )
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is False


@respx.mock
def test_un_redirect_alla_stessa_referenza_e_solo_un_cambio_di_indirizzo():
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(
            301,
            headers={"location": "https://www.spoticar.it/trova-veicoli-usati/auto-nuovo-slug-2"},
        )
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is False


def test_marcare_sparito_registra_la_data(db_session):
    _annuncio(db_session, "2")
    db_session.commit()

    marca_sparito(db_session, "2", ora=ORA)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "2")
    assert riga.status == "disappeared"
    assert riga.disappeared_at == ORA
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_sparizioni.py -v`
Expected: FAIL con `ImportError: cannot import name 'candidati_spariti'`

- [ ] **Step 3: Aggiungere a `spoticar/run_manager.py`**

```python
import httpx

from autosmart24.scraping.http_client import BlockedError, RateLimitedClient
from autosmart24.spoticar.client import BASE_URL


def candidati_spariti(
    session: Session, geo_code: str, ref_visti: set[str]
) -> list[str]:
    """Gli annunci attivi di quel concessionario che il giro non ha visto.

    Sono *candidati*, non spariti: l'assenza da una lista non e' una prova.
    Su AutoScout24 questa distinzione e' costata 139 falsi positivi in un
    giorno solo, tutti annunci ancora vivi sul sito.
    """
    filtri = [
        SpoticarListing.dealer_geo_code == geo_code,
        SpoticarListing.status == "active",
    ]
    # Il filtro si aggiunge solo se c'e' qualcosa da escludere: `not_in` su un
    # insieme vuoto e' valido ma inutile, e passare `True` a `where()` non e'
    # accettato da SQLAlchemy 2.0.
    if ref_visti:
        filtri.append(SpoticarListing.ref.not_in(ref_visti))
    return list(session.execute(select(SpoticarListing.ref).where(*filtri)).scalars())


def conferma_sparizione(client: RateLimitedClient, url: str, ref: str) -> bool:
    """Rilegge la scheda e dice se e' davvero sparita.

    Un 404 e' una prova. Un redirect lo e' solo se porta altrove: se la
    destinazione contiene ancora la nostra referenza, il sito ha soltanto
    cambiato l'indirizzo della stessa auto.
    """
    completo = url if url.startswith("http") else f"{BASE_URL}{url}"
    try:
        risposta = client.get(completo, follow_redirects=False)
    except httpx.HTTPStatusError as exc:
        return exc.response.status_code in (404, 410)
    except BlockedError:
        # Un blocco non e' una sparizione: si lascia l'annuncio attivo e si
        # ritenta al giro successivo.
        return False

    if risposta.is_redirect:
        destinazione = str(risposta.headers.get("location", ""))
        return ref not in destinazione
    return False


def marca_sparito(session: Session, ref: str, *, ora: dt.datetime) -> None:
    riga = session.get(SpoticarListing, ref)
    if riga is None:
        return
    riga.status = "disappeared"
    riga.disappeared_at = ora
    riga.last_checked_at = ora
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_sparizioni.py -v`
Expected: PASS, 6 test.

- [ ] **Step 5: Rompere il codice per verificare i test**

In `conferma_sparizione`, sostituire `return ref not in destinazione` con
`return True`: `test_un_redirect_alla_stessa_referenza_e_solo_un_cambio_di_indirizzo`
deve fallire. Rimettere.

- [ ] **Step 6: Commit**

```bash
git add scraper/src/autosmart24/spoticar/run_manager.py scraper/tests/test_spoticar_sparizioni.py
git commit -m "feat(spoticar): sparizioni confermate rileggendo la scheda, col controllo di identita'"
```

---

### Task 9: Accoppiamento, passata larga

**Files:**
- Create: `scraper/src/autosmart24/spoticar/accoppiamento.py`
- Test: `scraper/tests/test_spoticar_accoppiamento.py`

**Interfaces:**
- Produces:
  - `normalizza(testo: str | None) -> str`
  - `passata_larga(session, *, ora: dt.datetime) -> int` — restituisce quanti
    accoppiamenti nuovi ha creato

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_accoppiamento.py`:

```python
import datetime as dt

from autosmart24.db.models import Listing, SpoticarListing, SpoticarMatch
from autosmart24.spoticar.accoppiamento import normalizza, passata_larga

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _as24(session, id_, brand, model, reg, km, price=10000):
    session.add(
        Listing(
            id=id_, brand=brand, model=model, first_registration=reg,
            mileage_km=km, price=price, url=f"https://autoscout24.it/{id_}",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )


def _spoticar(session, ref, brand, model, reg, km, price=10000):
    session.add(
        SpoticarListing(
            ref=ref, url=f"/x/{ref}", brand=brand, model=model,
            first_registration=reg, mileage_km=km, price=price,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )


def test_normalizza_toglie_accenti_maiuscole_e_punteggiatura():
    assert normalizza("Citroën C3") == "citroen c3"
    assert normalizza("DS 3 Crossback") == "ds 3 crossback"
    assert normalizza("  Range   Rover  ") == "range rover"
    assert normalizza(None) == ""


def test_accoppia_su_marca_modello_data_e_km(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865, price=13990)
    _spoticar(db_session, "111", "Citroën", "C3", dt.date(2025, 5, 1), 2865, price=13990)
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).one()
    assert (m.spoticar_ref, m.listing_id, m.method) == ("111", "aaa", "larga")


def test_un_km_diverso_non_accoppia(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2900)
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0


def test_due_auto_con_lo_stesso_km_restano_sospese(db_session):
    # Sul sito esistono davvero: una Jeep Avenger e una Peugeot 208 con
    # 9.298 km entrambe. Qui il caso e' piu' duro -- stessa marca e modello --
    # e senza un criterio in piu' sceglierne una sarebbe inventare.
    _as24(db_session, "aaa", "Jeep", "Avenger", dt.date(2024, 10, 1), 9298)
    _as24(db_session, "bbb", "Jeep", "Avenger", dt.date(2024, 10, 1), 9298)
    _spoticar(db_session, "111", "Jeep", "Avenger", dt.date(2024, 10, 1), 9298)
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0
    assert db_session.query(SpoticarMatch).count() == 0


def test_rieseguire_non_duplica_ma_conferma(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    db_session.commit()

    passata_larga(db_session, ora=ORA)
    db_session.commit()
    dopo = ORA + dt.timedelta(days=1)
    assert passata_larga(db_session, ora=dopo) == 0
    db_session.commit()

    m = db_session.query(SpoticarMatch).one()
    assert m.first_matched_at == ORA
    assert m.last_confirmed_at == dopo


def test_gli_annunci_non_attivi_non_si_accoppiano(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    db_session.query(Listing).filter_by(id="aaa").one().status = "sold"
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_accoppiamento.py -v`
Expected: FAIL con `ModuleNotFoundError`

- [ ] **Step 3: Scrivere `spoticar/accoppiamento.py`**

```python
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import Listing, SpoticarListing, SpoticarMatch

_NON_ALFANUM = re.compile(r"[^a-z0-9]+")

# La passata larga accoppia su una chiave esatta, quindi la confidenza e' alta
# ma non massima: resta il caso di due auto identiche nello stesso stato.
CONFIDENZA_LARGA = 0.9


def normalizza(testo: str | None) -> str:
    """Minuscolo, senza accenti, senza punteggiatura, spazi compressi.

    Serve perche' i due siti scrivono lo stesso modello in modi diversi:
    "Citroën C3" contro "Citroen C3", "DS 3 Crossback" contro "DS3 Crossback".
    """
    if not testo:
        return ""
    piatto = unicodedata.normalize("NFKD", testo)
    piatto = "".join(c for c in piatto if not unicodedata.combining(c))
    return " ".join(_NON_ALFANUM.sub(" ", piatto.lower()).split())


def _chiave(brand, model, first_registration, mileage_km):
    if first_registration is None or mileage_km is None:
        return None
    return (
        normalizza(brand),
        normalizza(model),
        first_registration.year,
        first_registration.month,
        mileage_km,
    )


def passata_larga(session: Session, *, ora: dt.datetime) -> int:
    """Accoppia ignorando il venditore, su marca+modello+mese+km esatto.

    Dove la chiave individua piu' di un'auto da un lato o dall'altro il match
    resta *sospeso*: scegliere a caso produrrebbe un dato plausibile e falso,
    che e' peggio di un dato mancante.
    """
    per_chiave_as24: dict[tuple, list[str]] = defaultdict(list)
    for riga in session.execute(
        select(
            Listing.id, Listing.brand, Listing.model,
            Listing.first_registration, Listing.mileage_km,
        ).where(Listing.status == "active")
    ):
        k = _chiave(riga.brand, riga.model, riga.first_registration, riga.mileage_km)
        if k:
            per_chiave_as24[k].append(riga.id)

    per_chiave_sp: dict[tuple, list[str]] = defaultdict(list)
    for riga in session.execute(
        select(
            SpoticarListing.ref, SpoticarListing.brand, SpoticarListing.model,
            SpoticarListing.first_registration, SpoticarListing.mileage_km,
        ).where(SpoticarListing.status == "active")
    ):
        k = _chiave(riga.brand, riga.model, riga.first_registration, riga.mileage_km)
        if k:
            per_chiave_sp[k].append(riga.ref)

    esistenti = {
        (m.spoticar_ref, m.listing_id): m
        for m in session.execute(
            select(SpoticarMatch).where(SpoticarMatch.method == "larga")
        ).scalars()
    }

    nuovi = 0
    for k, ref_list in per_chiave_sp.items():
        id_list = per_chiave_as24.get(k, [])
        # Uno e uno soltanto da ciascun lato: altrimenti e' ambiguo.
        if len(ref_list) != 1 or len(id_list) != 1:
            continue
        ref, listing_id = ref_list[0], id_list[0]
        esistente = esistenti.get((ref, listing_id))
        if esistente is not None:
            esistente.last_confirmed_at = ora
            esistente.broken_at = None
            continue
        session.add(
            SpoticarMatch(
                spoticar_ref=ref, listing_id=listing_id,
                method="larga", confidence=CONFIDENZA_LARGA,
                first_matched_at=ora, last_confirmed_at=ora,
            )
        )
        nuovi += 1
    return nuovi
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_accoppiamento.py -v`
Expected: PASS, 6 test.

- [ ] **Step 5: Rompere il codice per verificare i test**

Sostituire `if len(ref_list) != 1 or len(id_list) != 1:` con
`if len(ref_list) != 1:`: `test_due_auto_con_lo_stesso_km_restano_sospese`
deve fallire. Rimettere.

- [ ] **Step 6: Commit**

```bash
git add scraper/src/autosmart24/spoticar/accoppiamento.py scraper/tests/test_spoticar_accoppiamento.py
git commit -m "feat(spoticar): passata larga di accoppiamento, ambiguita' lasciate sospese"
```

---

### Task 10: Mappa dei concessionari e passata stretta

**Files:**
- Modify: `scraper/src/autosmart24/spoticar/accoppiamento.py`
- Test: `scraper/tests/test_spoticar_mappa.py`

**Interfaces:**
- Consumes: `normalizza`, `passata_larga` da Task 9
- Produces:
  - `SOGLIA_MAPPA: int = 3`, `TOLLERANZA_KM: int = 500`, `CONFIDENZA_STRETTA: float = 0.7`
  - `deduci_mappa_concessionari(session, *, soglia: int = SOGLIA_MAPPA, ora: dt.datetime) -> int`
  - `passata_stretta(session, *, tolleranza_km: int = TOLLERANZA_KM, ora: dt.datetime) -> int`

- [ ] **Step 1: Scrivere i test che falliscono**

`scraper/tests/test_spoticar_mappa.py`:

```python
import datetime as dt

from autosmart24.db.models import (
    Dealer, Listing, SpoticarDealer, SpoticarDealerMap, SpoticarListing, SpoticarMatch,
)
from autosmart24.spoticar.accoppiamento import (
    deduci_mappa_concessionari, passata_stretta,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _prepara(session):
    session.add(Dealer(id=13456158, company_name="Spoticar Sesto", synced_at=ORA))
    session.add(
        SpoticarDealer(
            geo_code="0000114856", name="Spoticar Sesto", url="/c/x",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )


def _coppia(session, n, *, km_as24, km_sp, brand="Jeep", model="Avenger", accoppia=True):
    session.add(
        Listing(
            id=f"as{n}", brand=brand, model=model, dealer_id=13456158,
            first_registration=dt.date(2024, 10, 1), mileage_km=km_as24, price=18490,
            url=f"https://autoscout24.it/as{n}",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    session.add(
        SpoticarListing(
            ref=f"sp{n}", url=f"/x/sp{n}", brand=brand, model=model,
            dealer_geo_code="0000114856",
            first_registration=dt.date(2024, 10, 1), mileage_km=km_sp, price=18490,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    if accoppia:
        session.add(
            SpoticarMatch(
                spoticar_ref=f"sp{n}", listing_id=f"as{n}", method="larga",
                confidence=0.9, first_matched_at=ORA, last_confirmed_at=ORA,
            )
        )


def test_la_mappa_nasce_dai_match_sopra_soglia(db_session):
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()

    assert deduci_mappa_concessionari(db_session, soglia=3, ora=ORA) == 1
    m = db_session.query(SpoticarDealerMap).one()
    assert (m.geo_code, m.dealer_id, m.match_count) == ("0000114856", 13456158, 3)


def test_sotto_soglia_non_si_mappa_nulla(db_session):
    _prepara(db_session)
    for n in range(2):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()

    assert deduci_mappa_concessionari(db_session, soglia=3, ora=ORA) == 0
    assert db_session.query(SpoticarDealerMap).count() == 0


def test_la_passata_stretta_recupera_un_km_disallineato(db_session):
    _prepara(db_session)
    # Tre coppie gia' accoppiate fondano la mappa...
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    # ...e una quarta auto ha il chilometraggio aggiornato su un solo sito,
    # quindi la passata larga non la vede.
    _coppia(db_session, 9, km_as24=20000, km_sp=20300, accoppia=False)
    db_session.commit()

    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).filter_by(method="stretta").one()
    assert (m.spoticar_ref, m.listing_id) == ("sp9", "as9")
    assert m.confidence < 0.9


def test_la_passata_stretta_non_esce_dal_concessionario_mappato(db_session):
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    # Un'auto compatibile ma di un venditore diverso non deve essere presa.
    db_session.add(
        Listing(
            id="altrove", brand="Jeep", model="Avenger", dealer_id=None,
            first_registration=dt.date(2024, 10, 1), mileage_km=30300, price=18490,
            url="https://autoscout24.it/altrove",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    db_session.add(
        SpoticarListing(
            ref="spx", url="/x/spx", brand="Jeep", model="Avenger",
            dealer_geo_code="0000114856",
            first_registration=dt.date(2024, 10, 1), mileage_km=30000, price=18490,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0


def test_la_passata_stretta_non_riaccoppia_cio_che_e_gia_accoppiato(db_session):
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0
```

- [ ] **Step 2: Verificare che falliscano**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_mappa.py -v`
Expected: FAIL con `ImportError: cannot import name 'deduci_mappa_concessionari'`

- [ ] **Step 3: Aggiungere a `spoticar/accoppiamento.py`**

```python
from autosmart24.db.models import SpoticarDealerMap

# Quanti accoppiamenti servono per credere che due venditori siano lo stesso.
#
# Tre e' un punto di partenza, non una misura: va rivisto guardando la
# distribuzione reale dei conteggi dopo i primi giri. Troppo basso e due
# concessionari vicini che vendono le stesse utilitarie si fondono; troppo
# alto e i piccoli non entrano mai in mappa.
SOGLIA_MAPPA = 3

# Di quanto puo' differire il chilometraggio nella passata stretta. Dentro un
# concessionario mappato lo spazio e' di poche decine di auto, quindi allentare
# il criterio costa poco; fuori sarebbe pericoloso.
TOLLERANZA_KM = 500

# Piu' bassa della larga: il criterio e' approssimato, e l'analisi deve poter
# distinguere i due gruppi per decidere se questa passata serve davvero.
CONFIDENZA_STRETTA = 0.7


def deduci_mappa_concessionari(
    session: Session, *, soglia: int = SOGLIA_MAPPA, ora: dt.datetime
) -> int:
    """Conta le coppie (concessionario Spoticar, venditore AutoScout24)
    emerse dagli accoppiamenti, e promuove quelle sopra soglia."""
    conteggi: dict[tuple[str, int], int] = defaultdict(int)
    righe = session.execute(
        select(SpoticarListing.dealer_geo_code, Listing.dealer_id)
        .select_from(SpoticarMatch)
        .join(SpoticarListing, SpoticarListing.ref == SpoticarMatch.spoticar_ref)
        .join(Listing, Listing.id == SpoticarMatch.listing_id)
        .where(
            SpoticarMatch.broken_at.is_(None),
            SpoticarListing.dealer_geo_code.is_not(None),
            Listing.dealer_id.is_not(None),
        )
    )
    for geo_code, dealer_id in righe:
        conteggi[(geo_code, dealer_id)] += 1

    nuove = 0
    for (geo_code, dealer_id), n in conteggi.items():
        if n < soglia:
            continue
        riga = session.get(SpoticarDealerMap, (geo_code, dealer_id))
        if riga is None:
            session.add(
                SpoticarDealerMap(
                    geo_code=geo_code, dealer_id=dealer_id,
                    match_count=n, confirmed=True, derived_at=ora,
                )
            )
            nuove += 1
        else:
            riga.match_count = n
            riga.derived_at = ora
    return nuove


def passata_stretta(
    session: Session, *, tolleranza_km: int = TOLLERANZA_KM, ora: dt.datetime
) -> int:
    """Riaccoppia con criteri piu' larghi, ma solo dentro una coppia mappata.

    Recupera i casi che la passata larga perde -- chilometraggio aggiornato su
    un lato solo, versione scritta diversamente -- senza pagarli in falsi
    positivi, perche' lo spazio di ricerca sono le poche decine di auto di quel
    concessionario.
    """
    gia_accoppiati_sp = set(
        session.execute(
            select(SpoticarMatch.spoticar_ref).where(SpoticarMatch.broken_at.is_(None))
        ).scalars()
    )
    gia_accoppiati_as = set(
        session.execute(
            select(SpoticarMatch.listing_id).where(SpoticarMatch.broken_at.is_(None))
        ).scalars()
    )

    nuovi = 0
    coppie = session.execute(
        select(SpoticarDealerMap.geo_code, SpoticarDealerMap.dealer_id)
        .where(SpoticarDealerMap.confirmed.is_(True))
    ).all()

    for geo_code, dealer_id in coppie:
        candidati_sp = [
            r for r in session.execute(
                select(SpoticarListing).where(
                    SpoticarListing.dealer_geo_code == geo_code,
                    SpoticarListing.status == "active",
                )
            ).scalars()
            if r.ref not in gia_accoppiati_sp
        ]
        candidati_as = [
            r for r in session.execute(
                select(Listing).where(
                    Listing.dealer_id == dealer_id,
                    Listing.status == "active",
                )
            ).scalars()
            if r.id not in gia_accoppiati_as
        ]

        for sp in candidati_sp:
            if sp.first_registration is None or sp.mileage_km is None:
                continue
            compatibili = [
                a for a in candidati_as
                if a.first_registration == sp.first_registration
                and a.mileage_km is not None
                and abs(a.mileage_km - sp.mileage_km) <= tolleranza_km
                and normalizza(a.brand) == normalizza(sp.brand)
                and normalizza(a.model) == normalizza(sp.model)
            ]
            # Anche qui: uno e uno soltanto, altrimenti resta sospeso.
            if len(compatibili) != 1:
                continue
            scelto = compatibili[0]
            session.add(
                SpoticarMatch(
                    spoticar_ref=sp.ref, listing_id=scelto.id,
                    method="stretta", confidence=CONFIDENZA_STRETTA,
                    first_matched_at=ora, last_confirmed_at=ora,
                )
            )
            gia_accoppiati_sp.add(sp.ref)
            gia_accoppiati_as.add(scelto.id)
            candidati_as = [a for a in candidati_as if a.id != scelto.id]
            nuovi += 1
    return nuovi
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_mappa.py tests/test_spoticar_accoppiamento.py -v`
Expected: PASS, 11 test in tutto.

- [ ] **Step 5: Rompere il codice per verificare i test**

Togliere il filtro `Listing.dealer_id == dealer_id` da `candidati_as`:
`test_la_passata_stretta_non_esce_dal_concessionario_mappato` deve fallire.
Rimettere.

- [ ] **Step 6: Commit**

```bash
git add scraper/src/autosmart24/spoticar/accoppiamento.py scraper/tests/test_spoticar_mappa.py
git commit -m "feat(spoticar): mappa dei concessionari dedotta dai match, e passata stretta dentro la coppia"
```

---

### Task 11: Orchestrazione del giro e pianificazione

**Files:**
- Modify: `scraper/src/autosmart24/spoticar/run_manager.py`
- Create: `scripts/spoticar-giro.sh`
- Test: `scraper/tests/test_spoticar_giro.py`

**Interfaces:**
- Consumes: tutto quanto sopra
- Produces:
  - `@dataclass RisultatoGiro` con `concessionari: int`, `pagine: int`,
    `nuovi: int`, `prezzi_cambiati: int`, `spariti: int`, `arricchiti: int`,
    `bloccati: int`
  - `esegui_giro(session, client, *, ora: dt.datetime, tetto_dettaglio: int = DETTAGLIO_PER_GIRO) -> RisultatoGiro`

- [ ] **Step 1: Scrivere il test che fallisce**

`scraper/tests/test_spoticar_giro.py`:

```python
import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarDealer, SpoticarListing
from autosmart24.spoticar.client import BASE_URL, make_spoticar_client
from autosmart24.spoticar.run_manager import esegui_giro

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)

PAGINA = """
<html><body>
<script>{"count":2}</script>
<div class="vehicle-card   " data-vo-id="900001">
  <a href="/trova-veicoli-usati/renault-clio-1202504156"></a>
  <h3>Renault Clio<span class="car-version"> 1.0 SCE </span></h3>
  <span class="tag">63 436 km</span><span class="tag">Benzina</span>
  <span class="tag">05-2024</span><span class="tag">Manuale</span>
  <span class="price-value">12 900 EUR</span>
</div>
</body></html>
"""

VUOTA = '<html><body><script>{"count":2}</script></body></html>'


def _istantaneo():
    return make_spoticar_client(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)


def _concessionario(session, geo="0000114856"):
    session.add(
        SpoticarDealer(
            geo_code=geo, name="Spoticar Sesto", url=f"/concessionari/x-{geo}",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )


@respx.mock
def test_il_giro_legge_le_liste_e_si_ferma_a_pagina_vuota(db_session):
    _concessionario(db_session)
    db_session.commit()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.concessionari == 1
    assert esito.nuovi == 1
    assert db_session.get(SpoticarListing, "1202504156").brand == "Renault"


@respx.mock
def test_un_concessionario_bloccato_non_ferma_gli_altri(db_session):
    # La lezione del pool che svuota la coda: un guasto su un elemento non
    # deve costare l'intero giro.
    _concessionario(db_session, "0000000001")
    _concessionario(db_session, "0000114856")
    db_session.commit()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.bloccati == 1
    assert esito.nuovi == 1
```

- [ ] **Step 2: Verificare che fallisca**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_giro.py -v`
Expected: FAIL con `ImportError: cannot import name 'esegui_giro'`

- [ ] **Step 3: Aggiungere l'orchestratore a `spoticar/run_manager.py`**

```python
import logging
from dataclasses import dataclass

from autosmart24.db.models import SpoticarDealer
from autosmart24.spoticar.dettaglio import estrai_dettaglio
from autosmart24.spoticar.lista import estrai_marche, estrai_schede

logger = logging.getLogger(__name__)

# Oltre questo numero di pagine per concessionario qualcosa non torna: il piu'
# grande della rete ne ha poche decine. Serve a non restare in un ciclo se il
# sito ripete la stessa pagina invece di finire.
PAGINE_MASSIME_PER_CONCESSIONARIO = 60


@dataclass
class RisultatoGiro:
    concessionari: int = 0
    pagine: int = 0
    nuovi: int = 0
    prezzi_cambiati: int = 0
    spariti: int = 0
    arricchiti: int = 0
    bloccati: int = 0


def esegui_giro(
    session: Session,
    client: RateLimitedClient,
    *,
    ora: dt.datetime,
    tetto_dettaglio: int = DETTAGLIO_PER_GIRO,
) -> RisultatoGiro:
    esito = RisultatoGiro()
    marche: list[str] = []

    concessionari = list(
        session.execute(
            select(SpoticarDealer.geo_code).where(SpoticarDealer.active.is_(True))
        ).scalars()
    )

    for geo_code in concessionari:
        visti: set[str] = set()
        try:
            for pagina in range(1, PAGINE_MASSIME_PER_CONCESSIONARIO + 1):
                url = f"{BASE_URL}/trova-veicoli-usati/{geo_code}"
                if pagina > 1:
                    url = f"{url}?page={pagina}"
                risposta = client.get(url)
                esito.pagine += 1
                # L'elenco delle marche serve a separare marca e modello nel
                # titolo. Si prende dalla prima pagina utile del giro: e' lo
                # stesso per tutto il sito.
                if not marche:
                    marche = [m for m in estrai_marche(risposta.text) if m.isupper()]
                schede = estrai_schede(risposta.text)
                if not schede:
                    break
                nuovi, cambiati = aggiorna_annunci(
                    session, schede, geo_code, marche, ora=ora
                )
                esito.nuovi += nuovi
                esito.prezzi_cambiati += cambiati
                visti.update(s.ref for s in schede)
        except BlockedError:
            # Un blocco su un concessionario non deve costare gli altri: si
            # registra e si prosegue. Gli annunci non visti restano attivi,
            # perche' non averli letti non e' una prova che siano spariti.
            logger.warning("Spoticar: bloccati sul concessionario %s", geo_code)
            esito.bloccati += 1
            session.rollback()
            continue

        esito.concessionari += 1
        for ref in candidati_spariti(session, geo_code, visti):
            riga = session.get(SpoticarListing, ref)
            if riga and conferma_sparizione(client, riga.url, ref):
                marca_sparito(session, ref, ora=ora)
                esito.spariti += 1
        session.commit()

    for ref in annunci_da_arricchire(session, tetto=tetto_dettaglio):
        riga = session.get(SpoticarListing, ref)
        if riga is None:
            continue
        try:
            risposta = client.get(f"{BASE_URL}{riga.url}")
        except (BlockedError, httpx.HTTPStatusError):
            continue
        applica_dettaglio(session, ref, estrai_dettaglio(risposta.text), ora=ora)
        esito.arricchiti += 1
    session.commit()

    return esito
```

- [ ] **Step 4: Verificare che passi**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/test_spoticar_giro.py -v`
Expected: PASS, 2 test.

- [ ] **Step 5: Lanciare tutta la suite**

Run: `sudo -n docker compose run --rm --no-deps -v "$PWD/scraper:/app" app pytest tests/ -q`
Expected: tutti verdi. Nessun test preesistente deve essere cambiato.

- [ ] **Step 6: Scrivere `scripts/spoticar-giro.sh`**

```bash
#!/usr/bin/env bash
# Un giro completo sulla rete Spoticar. Da cron, una volta al giorno.
#
# Puo' girare in parallelo alla scansione AutoScout24: e' un altro host, quindi
# non compete per il budget di richieste di autoscout24.it. Non usa il
# BrandRunGuard e non tocca la coda delle marche.
set -uo pipefail
cd /home/vperrone/AutoSmart24 || exit 1

REGISTRO=stato/spoticar-giri.jsonl

if ! OUT=$(sudo -n docker compose run --rm --no-deps \
      -v "$PWD/scripts:/scripts" \
      app python /scripts/spoticar-giro.py 2>&1); then
  echo "$(date '+%d/%m %H:%M') GIRO SPOTICAR FALLITO"
  echo "$OUT" | tail -5 | sed 's/^/    /'
  printf '{"quando":"%s","esito":"fallito"}\n' "$(date '+%Y-%m-%dT%H:%M:%S%:z')" >> "$REGISTRO"
  exit 1
fi
echo "$OUT" | grep -vE 'Deprecation|warnings.warn' | tail -8 | sed 's/^/  /'
```

E `scripts/spoticar-giro.py`, che collega i pezzi:

```python
"""Un giro Spoticar completo: rete, liste, dettagli, accoppiamento."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, "/app/src")

from autosmart24.db.models import SpoticarDealer  # noqa: E402
from autosmart24.db.session import make_engine, make_session_factory  # noqa: E402
from autosmart24.spoticar.accoppiamento import (  # noqa: E402
    deduci_mappa_concessionari, passata_larga, passata_stretta,
)
from autosmart24.spoticar.client import BASE_URL, make_spoticar_client  # noqa: E402
from autosmart24.spoticar.rete import (  # noqa: E402
    SITEMAP_CONCESSIONARI, estrai_concessionario, estrai_url_concessionari,
    geo_code_da_url,
)
from autosmart24.spoticar.run_manager import esegui_giro  # noqa: E402

ora = dt.datetime.utcnow()
engine = make_engine(os.environ["DATABASE_URL"])
sessione = make_session_factory(engine)()
client = make_spoticar_client()

# 1. La rete. Le pagine dei concessionari si leggono solo alla prima comparsa:
#    690 richieste una volta sola, poi zero.
url_rete = estrai_url_concessionari(client.get(SITEMAP_CONCESSIONARI).text)
nuovi_concessionari = 0
for url in url_rete:
    geo = geo_code_da_url(url)
    if not geo:
        continue
    riga = sessione.get(SpoticarDealer, geo)
    if riga is not None:
        riga.last_seen_at = ora
        riga.active = True
        continue
    c = estrai_concessionario(client.get(url).text, url)
    sessione.add(
        SpoticarDealer(
            geo_code=c.geo_code, name=c.name, city=c.city, zip_code=c.zip_code,
            latitude=c.latitude, longitude=c.longitude, url=c.url,
            first_seen_at=ora, last_seen_at=ora, active=True,
        )
    )
    nuovi_concessionari += 1
sessione.commit()

# 2. Il giro sulle liste, le sparizioni e la coda di dettaglio.
esito = esegui_giro(sessione, client, ora=ora)

# 3. L'accoppiamento, nell'ordine: larga, mappa, stretta. La mappa nasce dai
#    match della larga, quindi la stretta non puo' precederla.
larghi = passata_larga(sessione, ora=ora)
sessione.commit()
mappati = deduci_mappa_concessionari(sessione, ora=ora)
sessione.commit()
stretti = passata_stretta(sessione, ora=ora)
sessione.commit()

print(json.dumps({
    "quando": ora.isoformat(),
    "concessionari_nuovi": nuovi_concessionari,
    "concessionari": esito.concessionari,
    "pagine": esito.pagine,
    "annunci_nuovi": esito.nuovi,
    "prezzi_cambiati": esito.prezzi_cambiati,
    "spariti": esito.spariti,
    "arricchiti": esito.arricchiti,
    "bloccati": esito.bloccati,
    "match_larghi": larghi,
    "concessionari_mappati": mappati,
    "match_stretti": stretti,
}, ensure_ascii=False))
```

```bash
chmod +x scripts/spoticar-giro.sh
```

- [ ] **Step 7: Applicare la migrazione nella finestra libera**

**Non prima di qui**, e non a mano. Lo script esistente aspetta che nessuna
marca sia in corso, applica la migrazione, e riavvia `app` solo se riesce:

```bash
cd /home/vperrone/AutoSmart24
nohup ./scripts/riavvia-a-coda-libera.sh >> stato/riavvio.log 2>&1 &
```

Verificare dopo che sia passato:

```bash
sudo -n docker exec -i autosmart24-postgres-1 psql -U autosmart24 -tA -d autosmart24 \
  -c "select tablename from pg_tables where tablename like 'spoticar%' order by 1;"
```
Expected: le cinque tabelle.

- [ ] **Step 8: Primo giro a mano, prima del cron**

```bash
cd /home/vperrone/AutoSmart24
./scripts/spoticar-giro.sh
```

Il primo giro legge le 690 pagine dei concessionari e circa 1.400 di lista, poi
2.000 schede di dettaglio: prevedere qualche ora. Controllare l'esito JSON:
`bloccati` deve essere 0. Se non lo e', la prima cosa da guardare sono gli
header (§Task 1), non il volume.

- [ ] **Step 9: Aggiungere il cron**

```bash
crontab -l > /tmp/cron.attuale
echo '30 3 * * * cd /home/vperrone/AutoSmart24 && ./scripts/spoticar-giro.sh >> stato/spoticar.log 2>&1' >> /tmp/cron.attuale
crontab /tmp/cron.attuale
crontab -l | tail -3
cp /tmp/cron.attuale stato/crontab-attuale.txt
```

Verificare che la riga ci sia **e** che le righe preesistenti siano tutte al
loro posto: nell'agosto 2026 un `sed` fallito ha prodotto un crontab vuoto che
e' stato installato tale e quale.

- [ ] **Step 10: Commit**

```bash
git add scraper/src/autosmart24/spoticar/run_manager.py scraper/tests/test_spoticar_giro.py \
        scripts/spoticar-giro.sh scripts/spoticar-giro.py stato/crontab-attuale.txt
git commit -m "feat(spoticar): orchestrazione del giro, script di avvio e pianificazione"
```

---

## Dopo il piano

Il valore arriva dalle interrogazioni, non dalle tabelle. Le prime quattro, che
rispondono alle domande lasciate aperte in §12 della spec:

```sql
-- 1. Copertura per concessionario: quante auto su entrambi i siti.
SELECT d.name,
       count(DISTINCT s.ref)  AS su_spoticar,
       count(DISTINCT l.id)   AS su_autoscout,
       count(DISTINCT m.id)   AS in_comune
FROM spoticar_dealer_map dm
JOIN spoticar_dealers d  ON d.geo_code = dm.geo_code
LEFT JOIN spoticar_listings s ON s.dealer_geo_code = dm.geo_code AND s.status = 'active'
LEFT JOIN listings l          ON l.dealer_id = dm.dealer_id      AND l.status = 'active'
LEFT JOIN spoticar_matches m  ON m.spoticar_ref = s.ref AND m.broken_at IS NULL
GROUP BY d.name ORDER BY in_comune DESC;

-- 2. Dove i prezzi divergono.
SELECT s.brand, s.model, s.price AS spoticar, l.price AS autoscout,
       l.price - s.price AS scarto, m.method
FROM spoticar_matches m
JOIN spoticar_listings s ON s.ref = m.spoticar_ref
JOIN listings l          ON l.id  = m.listing_id
WHERE m.broken_at IS NULL AND s.price IS DISTINCT FROM l.price
ORDER BY abs(l.price - s.price) DESC;

-- 3. Quanto vale la passata stretta rispetto alla larga.
SELECT method, count(*) FROM spoticar_matches WHERE broken_at IS NULL GROUP BY method;

-- 4. Chi ritira prima.
SELECT s.brand, s.model,
       s.disappeared_at AS sparita_da_spoticar,
       l.sold_at        AS sparita_da_autoscout,
       l.status
FROM spoticar_matches m
JOIN spoticar_listings s ON s.ref = m.spoticar_ref
JOIN listings l          ON l.id  = m.listing_id
WHERE s.status = 'disappeared' OR l.status <> 'active';
```
