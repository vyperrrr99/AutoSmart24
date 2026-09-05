"""aggiorna_rete: il ciclo che il 05/09/2026 ha incontrato un blocco presto e
ha continuato per altri 685 concessionari, tutti falliti, per 66 minuti prima
di fermarsi da solo. Prima di questo fix il ciclo viveva come codice di modulo
dentro scripts/spoticar-giro.py, eseguito all'import: non richiamabile da un
test, quindi non testabile. E' stato spostato qui perche' l'interruttore e la
pausa dopo un blocco potessero avere una prova che fallisse prima della
correzione.

Dal 05/09/2026 il roster nasce dalla sola sitemap, senza una richiesta per
concessionario (le 690 richieste su cui il round era caduto): le uniche
richieste per concessionario che restano sono il rivolo di coordinate (vedi
i test "trickle" sotto), quindi la maggior parte dei test qui passa
`tetto_coordinate=0` per isolare il comportamento del roster da quello,
testato a parte.
"""
import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarDealer
from autosmart24.spoticar.client import make_spoticar_client
from autosmart24.spoticar.run_manager import (
    CONCESSIONARI_COORDINATE_PER_GIRO, PAUSA_DOPO_BLOCCO_SECONDI,
    InterruttoreBlocchi, aggiorna_rete,
)

ORA = dt.datetime(2026, 9, 5, 8, 0, 0)
PRIMA = ORA - dt.timedelta(days=2)
DOPO = ORA - dt.timedelta(days=1)

SITEMAP = """<?xml version="1.0"?>
<urlset>
<url><loc>https://www.spoticar.it/concessionari/aosta-0000000001</loc></url>
<url><loc>https://www.spoticar.it/concessionari/bari-0000000002</loc></url>
<url><loc>https://www.spoticar.it/concessionari/cuneo-0000000003</loc></url>
</urlset>
"""

PAGINA_CONCESSIONARIO = (
    '<html><head><title>ROSSI AUTO a MILANO | SPOTICAR</title></head>'
    '<body><span class="zip-code">20100</span><span>MILANO</span>'
    '<script data-drupal-selector="drupal-settings-json" type="application/json">'
    '{"field_pdv_coord_x": 9.19, "field_pdv_coord_y": 45.46}</script></body></html>'
)


def _istantaneo():
    return make_spoticar_client(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)


@respx.mock
def test_un_concessionario_nuovo_viene_inserito_dalla_sola_sitemap(db_session):
    # Nessuna rotta registrata per le pagine dei concessionari: se il codice
    # ne contattasse anche solo una, respx alzerebbe AllMockedAssertionError
    # e il test fallirebbe. tetto_coordinate=0 isola questo comportamento dal
    # rivolo delle coordinate, testato a parte sotto.
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, tetto_coordinate=0)
    db_session.commit()

    assert esito.nuovi == 3
    assert esito.falliti == 0
    assert esito.interrotto_da_blocchi is False
    righe = db_session.query(SpoticarDealer).all()
    assert len(righe) == 3
    # Solo geo_code, url e le date: nome, citta', CAP e coordinate restano
    # None finche' non arrivano da una scheda di dettaglio (name/city/zip,
    # vedi applica_dettaglio) o dal rivolo (latitude/longitude).
    for riga in righe:
        assert riga.name is None
        assert riga.city is None
        assert riga.zip_code is None
        assert riga.latitude is None
        assert riga.longitude is None
        assert riga.url is not None


@respx.mock
def test_un_concessionario_gia_noto_non_viene_ricreato(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000000001", name="Vecchio", url="/concessionari/x-0000000001",
            first_seen_at=ORA, last_seen_at=ORA, active=False,
            latitude=45.0, longitude=9.0,
        )
    )
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, tetto_coordinate=0)
    db_session.commit()

    assert esito.nuovi == 2
    riga = db_session.get(SpoticarDealer, "0000000001")
    assert riga.name == "Vecchio", "un concessionario gia' noto non va sovrascritto qui"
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

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, tetto_coordinate=0)
    db_session.commit()

    assert esito.disattivati == 1
    assert db_session.get(SpoticarDealer, "0000099999").active is False


@respx.mock
def test_un_blocco_sulla_sitemap_non_crea_nulla_ma_non_esplode(db_session):
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, tetto_coordinate=0)
    db_session.commit()

    assert esito.nuovi == 0
    assert esito.falliti == 1
    assert db_session.query(SpoticarDealer).count() == 0


# --- Il rivolo delle coordinate --------------------------------------------


def _concessionario_senza_coordinate(session, geo, *, primo_avvistamento, url=None):
    session.add(
        SpoticarDealer(
            geo_code=geo, url=url or f"https://www.spoticar.it/concessionari/x-{geo}",
            first_seen_at=primo_avvistamento, last_seen_at=primo_avvistamento,
            active=True,
        )
    )


@respx.mock
def test_il_tetto_di_default_e_venti(db_session):
    # Non una misura su Spoticar (il blocco del 05/09/2026 impedisce di
    # rimisurare adesso): la cifra decisa con l'utente in docs/FOLLOW-UP.md
    # ("Meno richieste"). Un test che fallirebbe se qualcuno la cambiasse
    # senza accorgersene.
    assert CONCESSIONARI_COORDINATE_PER_GIRO == 20


@respx.mock
def test_il_rivolo_geolocalizza_i_piu_vecchi_prima_fino_al_tetto(db_session):
    _concessionario_senza_coordinate(db_session, "0000000001", primo_avvistamento=PRIMA)
    _concessionario_senza_coordinate(db_session, "0000000002", primo_avvistamento=DOPO)
    _concessionario_senza_coordinate(db_session, "0000000003", primo_avvistamento=ORA)
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text="<urlset></urlset>")
    )
    rotta_1 = respx.get("https://www.spoticar.it/concessionari/x-0000000001").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )
    rotta_2 = respx.get("https://www.spoticar.it/concessionari/x-0000000002").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )
    # Nessuna rotta per 0000000003: e' il piu' recente, non deve essere
    # contattato con un tetto di 2.

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, tetto_coordinate=2)
    db_session.commit()

    assert rotta_1.called is True
    assert rotta_2.called is True
    assert esito.coordinate_aggiornate == 2
    assert db_session.get(SpoticarDealer, "0000000001").latitude is not None
    assert db_session.get(SpoticarDealer, "0000000002").latitude is not None
    assert db_session.get(SpoticarDealer, "0000000003").latitude is None


@respx.mock
def test_il_rivolo_non_tocca_chi_ha_gia_le_coordinate(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000000001", url="https://www.spoticar.it/concessionari/x-0000000001",
            first_seen_at=PRIMA, last_seen_at=PRIMA, active=True,
            latitude=45.0, longitude=9.0,
        )
    )
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text="<urlset></urlset>")
    )
    # Nessuna rotta per la sua pagina: se venisse ricontattato, respx
    # alzerebbe AllMockedAssertionError.

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, tetto_coordinate=20)
    db_session.commit()

    assert esito.coordinate_aggiornate == 0


@respx.mock
def test_un_blocco_nel_rivolo_apre_linterruttore_e_si_ferma(db_session):
    _concessionario_senza_coordinate(db_session, "0000000001", primo_avvistamento=PRIMA)
    _concessionario_senza_coordinate(db_session, "0000000002", primo_avvistamento=DOPO)
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text="<urlset></urlset>")
    )
    respx.get("https://www.spoticar.it/concessionari/x-0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    seconda_rotta = respx.get("https://www.spoticar.it/concessionari/x-0000000002").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )

    esito = aggiorna_rete(
        db_session, _istantaneo(), ora=ORA, tetto_coordinate=20,
        breaker=InterruttoreBlocchi(soglia=1), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert esito.coordinate_aggiornate == 0
    assert seconda_rotta.called is False, "il secondo non doveva essere contattato"


@respx.mock
def test_un_blocco_isolato_nel_rivolo_non_ferma_gli_altri(db_session):
    _concessionario_senza_coordinate(db_session, "0000000001", primo_avvistamento=PRIMA)
    _concessionario_senza_coordinate(db_session, "0000000002", primo_avvistamento=DOPO)
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text="<urlset></urlset>")
    )
    respx.get("https://www.spoticar.it/concessionari/x-0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    respx.get("https://www.spoticar.it/concessionari/x-0000000002").mock(
        return_value=httpx.Response(200, text=PAGINA_CONCESSIONARIO)
    )
    pause = []

    esito = aggiorna_rete(
        db_session, _istantaneo(), ora=ORA, tetto_coordinate=20,
        sleep_fn=lambda s: pause.append(s),
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is False
    assert esito.coordinate_aggiornate == 1
    assert pause == [PAUSA_DOPO_BLOCCO_SECONDI]
