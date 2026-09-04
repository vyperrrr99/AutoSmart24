from __future__ import annotations

import html as html_mod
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
# Citta' e CAP non sono nel dataLayer di questa pagina (a differenza della
# scheda veicolo in dettaglio.py: qui il dataLayer non porta ne'
# edealerCity ne' edealerPostalCode, verificato sul fixture reale). Stanno
# invece nel blocco indirizzo del markup, sempre nella stessa forma.
_INDIRIZZO = re.compile(
    r'zip-code">\s*(\d{5})\s*</span>\s*<span>\s*([^<]+?)\s*</span>', re.S
)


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

    citta = cap = None
    m = _INDIRIZZO.search(html)
    if m:
        cap, citta = m.group(1), html_mod.unescape(m.group(2)).strip() or None

    nome = None
    m = _TITOLO.search(html)
    if m:
        # Il titolo e' sempre "NOME a CITTA | SPOTICAR": " a CITTA" e' un
        # suffisso SEO templato, non parte del nome commerciale. Prova
        # decisiva: "SPOTICAR AUTOMASTER DUE FERRARA a FERRARA", dove
        # "FERRARA" compare due volte, una nel nome vero e una nel suffisso.
        # Si toglie il suffisso solo se combacia esattamente con la citta'
        # gia' estratta dall'indirizzo, non splittando su " a " in generale:
        # un concessionario chiamato "AUTO A MOTORE" verrebbe troncato in
        # silenzio. Senza una citta' con cui confrontare, si lascia stare.
        nome = html_mod.unescape(m.group(1).split("|")[0]).strip() or None
        if nome and citta:
            suffisso = f" a {citta}"
            if nome.lower().endswith(suffisso.lower()):
                nome = nome[: -len(suffisso)].strip() or None

    lat = lon = None
    m = _DRUPAL.search(html)
    if m:
        try:
            d = json.loads(m.group(1))
        except ValueError:
            d = {}
        # Stessa guardia del gemello in dettaglio.py: `json.loads` restituisce
        # qualunque valore JSON valido, non necessariamente un oggetto. Un
        # blocco Drupal che si riduca a una lista farebbe alzare AttributeError
        # al `.get` qui sotto, e nel ciclo sui 690 concessionari
        # quell'eccezione non e' fra quelle intercettate: fermerebbe il giro
        # della rete.
        if not isinstance(d, dict):
            d = {}
        # Nel Drupal settings le coordinate sono x = longitudine e
        # y = latitudine, cioe' l'ordine opposto a quello che si scrive di
        # solito. Verificato sul fixture reale (Sesto San Giovanni, MI):
        # field_pdv_coord_x = 9.22 e field_pdv_coord_y = 45.53, che sono
        # rispettivamente longitudine e latitudine di quella zona.
        # Invertirle metterebbe i concessionari italiani in Somalia.
        lon = _reale(d.get("field_pdv_coord_x"))
        lat = _reale(d.get("field_pdv_coord_y"))

    return Concessionario(
        geo_code=geo, url=url, name=nome, city=citta,
        zip_code=cap, latitude=lat, longitude=lon,
    )
