"""aggiorna_rete: il ciclo che il 05/09/2026 ha incontrato un blocco presto e
ha continuato per altri 685 concessionari, tutti falliti, per 66 minuti prima
di fermarsi da solo. Prima di questo fix il ciclo viveva come codice di modulo
dentro scripts/spoticar-giro.py, eseguito all'import: non richiamabile da un
test, quindi non testabile. E' stato spostato qui perche' l'interruttore e la
pausa dopo un blocco potessero avere una prova che fallisse prima della
correzione.
"""
import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarDealer
from autosmart24.spoticar.client import make_spoticar_client
from autosmart24.spoticar.run_manager import (
    PAUSA_DOPO_BLOCCO_SECONDI, InterruttoreBlocchi, aggiorna_rete,
)

ORA = dt.datetime(2026, 9, 5, 8, 0, 0)

SITEMAP = """<?xml version="1.0"?>
<urlset>
<url><loc>https://www.spoticar.it/concessionari/aosta-0000000001</loc></url>
<url><loc>https://www.spoticar.it/concessionari/bari-0000000002</loc></url>
<url><loc>https://www.spoticar.it/concessionari/cuneo-0000000003</loc></url>
</urlset>
"""

PAGINA_CONCESSIONARIO = (
    '<html><head><title>ROSSI AUTO a MILANO | SPOTICAR</title></head>'
    '<body><span class="zip-code">20100</span><span>MILANO</span></body></html>'
)


def _istantaneo():
    return make_spoticar_client(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)


@respx.mock
def test_un_concessionario_nuovo_viene_inserito(db_session):
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )
    respx.get(url__regex=r"https://www\.spoticar\.it/concessionari/.*").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert esito.nuovi == 3
    assert esito.falliti == 0
    assert esito.interrotto_da_blocchi is False
    assert db_session.query(SpoticarDealer).count() == 3


@respx.mock
def test_un_concessionario_gia_noto_non_viene_richiesto_di_nuovo(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000000001", name="Vecchio", url="/concessionari/x-0000000001",
            first_seen_at=ORA, last_seen_at=ORA, active=False,
        )
    )
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )
    pagina_nota = respx.get("https://www.spoticar.it/concessionari/aosta-0000000001").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )
    respx.get(url__regex=r"https://www\.spoticar\.it/concessionari/(bari|cuneo).*").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert pagina_nota.called is False, "un concessionario gia' a database non va richiesto"
    assert esito.nuovi == 2
    riga = db_session.get(SpoticarDealer, "0000000001")
    assert riga.active is True, "un concessionario ricomparso nella sitemap torna attivo"
    assert riga.last_seen_at == ORA


@respx.mock
def test_i_concessionari_spariti_dalla_sitemap_si_disattivano_solo_senza_fallimenti(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000099999", name="Sparito", url="/concessionari/x-0000099999",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )
    respx.get(url__regex=r"https://www\.spoticar\.it/concessionari/.*").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert esito.disattivati == 1
    assert db_session.get(SpoticarDealer, "0000099999").active is False


@respx.mock
def test_un_solo_blocco_non_ferma_il_ciclo_ma_guadagna_una_pausa(db_session):
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )
    respx.get("https://www.spoticar.it/concessionari/aosta-0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    respx.get(url__regex=r"https://www\.spoticar\.it/concessionari/(bari|cuneo).*").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )
    pause = []

    esito = aggiorna_rete(
        db_session, _istantaneo(), ora=ORA, sleep_fn=lambda s: pause.append(s),
    )
    db_session.commit()

    assert esito.nuovi == 2, "gli altri due concessionari vanno comunque visitati"
    assert esito.falliti == 1
    assert esito.interrotto_da_blocchi is False
    assert pause == [PAUSA_DOPO_BLOCCO_SECONDI]


@respx.mock
def test_linterruttore_ferma_il_ciclo_della_rete_dopo_blocchi_consecutivi(db_session):
    # L'incidente vero e proprio del 05/09/2026: senza l'interruttore, questo
    # scenario continuerebbe a contattare ogni concessionario rimasto.
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )
    respx.get("https://www.spoticar.it/concessionari/aosta-0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    respx.get("https://www.spoticar.it/concessionari/bari-0000000002").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    terza_rotta = respx.get("https://www.spoticar.it/concessionari/cuneo-0000000003").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )

    esito = aggiorna_rete(
        db_session, _istantaneo(), ora=ORA,
        breaker=InterruttoreBlocchi(soglia=2), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert esito.nuovi == 0
    assert esito.falliti == 2
    assert terza_rotta.called is False, "il terzo concessionario non doveva essere contattato"
    assert db_session.query(SpoticarDealer).count() == 0
