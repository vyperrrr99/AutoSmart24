"""aggiorna_rete: il ciclo che il 05/09/2026 ha incontrato un blocco presto e
ha continuato per altri 685 concessionari, tutti falliti, per 66 minuti prima
di fermarsi da solo. Prima di questo fix il ciclo viveva come codice di modulo
dentro scripts/spoticar-giro.py, eseguito all'import: non richiamabile da un
test, quindi non testabile. E' stato spostato qui perche' l'interruttore e la
pausa dopo un blocco potessero avere una prova che fallisse prima della
correzione.

Dal 05/09/2026 il roster nasce dalla sola sitemap, senza NESSUNA richiesta
per concessionario -- ne' le 690 su cui il round era caduto, ne' il "rivolo"
di venti pagine a giro che teneva vive le coordinate. Le coordinate stanno
nella scheda di dettaglio (vedi test_spoticar_coda_dettaglio.py), quindi
aggiorna_rete fa esattamente UNA richiesta HTTP: la sitemap. Nessun test qui
registra rotte per le pagine dei concessionari: se il codice ne contattasse
una, respx alzerebbe AllMockedAssertionError e il test fallirebbe.
"""
import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarDealer
from autosmart24.spoticar.client import make_spoticar_client
from autosmart24.spoticar.run_manager import InterruttoreBlocchi, aggiorna_rete

ORA = dt.datetime(2026, 9, 5, 8, 0, 0)
PRIMA = ORA - dt.timedelta(days=2)

SITEMAP = """<?xml version="1.0"?>
<urlset>
<url><loc>https://www.spoticar.it/concessionari/aosta-0000000001</loc></url>
<url><loc>https://www.spoticar.it/concessionari/bari-0000000002</loc></url>
<url><loc>https://www.spoticar.it/concessionari/cuneo-0000000003</loc></url>
</urlset>
"""


def _istantaneo():
    return make_spoticar_client(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)


@respx.mock
def test_un_concessionario_nuovo_viene_inserito_dalla_sola_sitemap(db_session):
    # Nessuna rotta registrata per le pagine dei concessionari: se il codice
    # ne contattasse anche solo una, respx alzerebbe AllMockedAssertionError
    # e il test fallirebbe.
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert esito.nuovi == 3
    assert esito.falliti == 0
    assert esito.interrotto_da_blocchi is False
    righe = db_session.query(SpoticarDealer).all()
    assert len(righe) == 3
    # Solo geo_code, url e le date: nome, citta', CAP e coordinate restano
    # None finche' non arrivano da una scheda di dettaglio -- tutti e cinque,
    # vedi applica_dettaglio.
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

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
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

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert esito.disattivati == 1
    assert db_session.get(SpoticarDealer, "0000099999").active is False


@respx.mock
def test_un_blocco_sulla_sitemap_non_crea_nulla_ma_non_esplode(db_session):
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert esito.nuovi == 0
    assert esito.falliti == 1
    assert db_session.query(SpoticarDealer).count() == 0


# --- L'interruttore condiviso ----------------------------------------------


@respx.mock
def test_un_blocco_sulla_sitemap_conta_sullinterruttore_condiviso(db_session):
    # L'interruttore e' UNO per tutto il giro (vedi scripts/spoticar-giro.py):
    # un blocco qui deve gia' contare verso la soglia, altrimenti la fase
    # successiva riscopre da capo un sito che ci ha appena respinti. Prima
    # aggiorna_rete assorbiva il BlockedError della sitemap senza toccare
    # l'interruttore -- l'unica richiesta HTTP che questa funzione fa non
    # arrivava mai al contatore.
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    breaker = InterruttoreBlocchi(soglia=5)

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, breaker=breaker)
    db_session.commit()

    assert esito.falliti == 1
    assert breaker.consecutivi == 1, "il blocco sulla sitemap deve contare"


@respx.mock
def test_un_blocco_sulla_sitemap_puo_far_scattare_linterruttore(db_session):
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )

    esito = aggiorna_rete(
        db_session, _istantaneo(), ora=ORA, breaker=InterruttoreBlocchi(soglia=1)
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True


@respx.mock
def test_un_errore_del_server_sulla_sitemap_non_tocca_linterruttore(db_session):
    # 500 non e' 403: il sito non ci ha riconosciuti, ha sbagliato. Confondere
    # i due riempirebbe l'interruttore di eventi che non sono blocchi.
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(500, text="Boom")
    )
    breaker = InterruttoreBlocchi(soglia=5)

    esito = aggiorna_rete(db_session, _istantaneo(), ora=ORA, breaker=breaker)
    db_session.commit()

    assert esito.falliti == 1
    assert breaker.consecutivi == 0
    assert esito.interrotto_da_blocchi is False


@respx.mock
def test_aggiorna_rete_non_apre_nessuna_pagina_di_concessionario(db_session):
    # Il rivolo delle coordinate e' stato tolto il 05/09/2026: le coordinate
    # erano gia' nella scheda di dettaglio (nello stesso blocco Drupal da cui
    # si legge voRefbase), quindi quelle richieste non compravano niente che
    # non arrivasse gratis. Nessuna rotta e' registrata per le pagine dei
    # concessionari: se ne venisse aperta una, respx farebbe fallire il test.
    db_session.add(
        SpoticarDealer(
            geo_code="0000000001", url="https://www.spoticar.it/concessionari/x-0000000001",
            first_seen_at=PRIMA, last_seen_at=PRIMA, active=True,
        )
    )
    db_session.commit()
    respx.get("https://www.spoticar.it/sitemaps/35/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP)
    )

    aggiorna_rete(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert db_session.get(SpoticarDealer, "0000000001").latitude is None
