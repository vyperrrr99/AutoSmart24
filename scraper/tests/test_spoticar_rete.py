from pathlib import Path

from autosmart24.spoticar.rete import (
    Concessionario,
    concessionari_dalla_sitemap,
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
    # Il titolo grezzo e' "SPOTICAR STELLANTIS &YOU SESTO SAN GIOVANNI a
    # SESTO SAN GIOVANNI": il suffisso " a SESTO SAN GIOVANNI" va tolto
    # perche' e' il pattern SEO templato, non parte del nome.
    assert c.name == "SPOTICAR STELLANTIS &YOU SESTO SAN GIOVANNI"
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


def _pagina(titolo: str, cap_citta: tuple[str, str] | None) -> str:
    """Costruisce un HTML minimo con solo titolo e (opzionale) blocco indirizzo."""
    indirizzo = ""
    if cap_citta:
        cap, citta = cap_citta
        indirizzo = f'<span class=" zip-code">{cap}</span><span>{citta}</span>'
    return f"<title>{titolo} | SPOTICAR</title>{indirizzo}"


def test_il_nome_perde_il_suffisso_a_citta_solo_se_combacia():
    # Caso decisivo: il nome base non contiene affatto la citta', quindi con
    # uno split ingenuo su " a " o senza alcuna pulizia il test fallirebbe.
    html = _pagina("GUADAGNI S.P.A. a AGRIGENTO", ("92100", "AGRIGENTO"))
    c = estrai_concessionario(html, "/concessionari/agrigento-0000000002")
    assert c.name == "GUADAGNI S.P.A."

    # Il nome contiene gia' "FERRARA" per conto suo: solo il suffisso finale
    # va tolto, non un " a FERRARA" trovato piu' in mezzo per caso.
    html = _pagina(
        "SPOTICAR AUTOMASTER DUE FERRARA a FERRARA", ("44100", "FERRARA")
    )
    c = estrai_concessionario(html, "/concessionari/ferrara-0000000003")
    assert c.name == "SPOTICAR AUTOMASTER DUE FERRARA"

    # Il suffisso finale " a X" non corrisponde alla citta' estratta: si
    # lascia stare, non si splitta su " a " in generale. Un concessionario
    # chiamato "AUTO A MOTORE" non deve perdere pezzi di nome per sbaglio.
    html = _pagina("AUTO A MOTORE a ROMA", ("20100", "MILANO"))
    c = estrai_concessionario(html, "/concessionari/milano-0000000004")
    assert c.name == "AUTO A MOTORE a ROMA"

    # Senza blocco indirizzo non c'e' una citta' con cui confrontare: meglio
    # lasciare il nome intatto che indovinare.
    html = _pagina("GUADAGNI S.P.A. a AGRIGENTO", None)
    c = estrai_concessionario(html, "/concessionari/agrigento-0000000005")
    assert c.name == "GUADAGNI S.P.A. a AGRIGENTO"


def test_un_blocco_drupal_che_non_e_un_oggetto_non_fa_esplodere_lestrazione():
    # json.loads accetta qualunque valore JSON, non solo un oggetto: se quel
    # blocco si riduce a una lista, il `.get` successivo alzerebbe
    # AttributeError. Nel ciclo sui 690 concessionari quell'eccezione non e'
    # fra quelle intercettate, quindi fermerebbe il giro della rete.
    html = (
        '<html><head><title>ROSSI AUTO a MILANO | SPOTICAR</title></head>'
        '<body><span class="zip-code">20100</span><span>MILANO</span>'
        '<script data-drupal-selector="drupal-settings-json" '
        'type="application/json">[1, 2, 3]</script></body></html>'
    )
    c = estrai_concessionario(html, "/concessionari/milano-0000114856")
    assert c.geo_code == "0000114856"
    assert c.name == "ROSSI AUTO"
    assert c.latitude is None and c.longitude is None


def test_un_url_illeggibile_conta_come_fallimento():
    # La disattivazione dei concessionari spariti dalla sitemap e' subordinata
    # a "il giro della rete si e' concluso senza fallimenti". Un URL il cui
    # codice non si estrae E' un fallimento: se il sito cambiasse il formato di
    # quegli indirizzi, un elenco letto a meta' passerebbe per completo e ogni
    # concessionario non riconosciuto verrebbe spento in silenzio.
    coppie, illeggibili = concessionari_dalla_sitemap([
        "https://www.spoticar.it/concessionari/sesto-san-giovanni-0000114856",
        "https://www.spoticar.it/concessionari/formato-nuovo-senza-codice",
        "https://www.spoticar.it/concessionari/voghera-0000111333-0",
    ])

    assert illeggibili == 1
    assert [g for g, _ in coppie] == ["0000114856", "0000111333"]


def test_due_url_con_lo_stesso_codice_si_visitano_una_volta_sola():
    # Il suffisso "-0" di disambiguazione produce due indirizzi diversi per lo
    # stesso codice. Visitarlo due volte nello stesso giro tenterebbe un
    # secondo INSERT con la stessa chiave primaria.
    coppie, illeggibili = concessionari_dalla_sitemap([
        "https://www.spoticar.it/concessionari/voghera-0000111333",
        "https://www.spoticar.it/concessionari/voghera-0000111333-0",
    ])

    assert illeggibili == 0
    assert len(coppie) == 1
