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
    # Il file 35 contiene esattamente 690 concessionari (misurato sul fixture
    # reale): un intervallo stretto intorno a quel numero, non solo "> 100",
    # perche' un regex che catturasse solo una parte delle loc passerebbe
    # comunque una soglia troppo bassa.
    assert 600 <= len(url) <= 800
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
    assert c.city == "SESTO SAN GIOVANNI"
    assert c.zip_code == "20099"
    # Sesto San Giovanni e' vicino Milano: latitudine ~45.5, longitudine ~9.2.
    # Un'inversione lat/lon (l'insidia che il Drupal settings JSON nasconde,
    # con field_pdv_coord_x = longitudine) porterebbe la latitudine a ~9 e la
    # longitudine a ~45, valori che cadrebbero fuori da questi intervalli.
    assert c.latitude is not None and 44.0 < c.latitude < 47.0
    assert c.longitude is not None and 8.0 < c.longitude < 10.0


def test_una_pagina_vuota_non_esplode():
    c = estrai_concessionario("<html></html>", "/concessionari/x-0000000001")
    assert c.geo_code == "0000000001"
    assert c.name is None
    assert c.city is None
    assert c.zip_code is None
    assert c.latitude is None
    assert c.longitude is None
