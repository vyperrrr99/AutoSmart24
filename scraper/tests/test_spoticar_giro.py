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
<!-- Il pannello faccette e' quello che permette a esegui_giro di separare
     marca e modello (separa_marca_modello ha bisogno dell'elenco marche).
     Una pagina reale ne porta centinaia; qui basta quella che serve alla
     scheda sotto, altrimenti il titolo non si dividerebbe mai e brand
     resterebbe "Renault Clio" per intero -- non e' un caso limite, e' cio'
     che succede davvero se questo pannello manca. -->
<span class="option-label">RENAULT</span><span class="option-new-count">(1)</span>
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


def _annuncio_preesistente(session, ref, geo):
    """Un annuncio gia' attivo, non toccato dai mock di lista di questo
    concessionario. Serve a verificare che un concessionario non raggiunto
    (bloccato o in errore) non trascini nella sparizione cio' che era attivo
    prima del giro: non guardarlo non e' una prova che non ci sia piu'."""
    session.add(
        SpoticarListing(
            ref=ref, url=f"/trova-veicoli-usati/vecchio-annuncio-{ref}",
            dealer_geo_code=geo, status="active",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            detail_scraped=True,
        )
    )


@respx.mock
def test_il_giro_legge_le_liste_e_si_ferma_a_pagina_vuota(db_session):
    _concessionario(db_session)
    db_session.commit()
    # La rotta con query va registrata PRIMA di quella senza: respx sceglie la
    # prima rotta che accetta la richiesta, e una rotta senza vincoli sulla
    # query ne accetta qualunque, query compresa. Registrata dopo, non
    # interferisce mai; registrata prima, inghiotte anche le richieste con
    # ?page=2 e il giro rilegge la pagina 1 all'infinito (fino al tetto pagine,
    # che sembra un blocco del codice ma e' un difetto del test).
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.concessionari == 1
    assert esito.pagine == 2
    assert esito.nuovi == 1
    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.brand == "Renault"
    assert riga.model == "Clio"


@respx.mock
def test_un_concessionario_bloccato_non_ferma_gli_altri(db_session):
    # La lezione del pool che svuota la coda: un guasto su un elemento non
    # deve costare l'intero giro.
    _concessionario(db_session, "0000000001")
    _concessionario(db_session, "0000114856")
    # Un annuncio gia' presente per il concessionario bloccato: il giro non
    # lo vede nemmeno una volta (la prima richiesta e' gia' un 403), quindi
    # non deve finire fra gli spariti -- non averlo guardato non e' una prova
    # che non ci sia piu'.
    _annuncio_preesistente(db_session, "800001", "0000000001")
    db_session.commit()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.bloccati == 1
    assert esito.falliti == 0
    assert esito.concessionari == 1
    assert esito.nuovi == 1
    # Il concessionario bloccato non deve comparire come se fosse stato letto
    # con successo: solo quello raggiungibile conta come "visto".
    assert db_session.get(SpoticarListing, "1202504156") is not None
    # L'annuncio del concessionario bloccato resta attivo: il blocco non e'
    # una prova di sparizione.
    vecchio = db_session.get(SpoticarListing, "800001")
    assert vecchio.status == "active"
    assert vecchio.disappeared_at is None


@respx.mock
def test_un_concessionario_con_errore_del_server_non_ferma_gli_altri(db_session):
    # client.get() alza BlockedError solo su 403/429: un 500 alza
    # httpx.HTTPStatusError, un'eccezione diversa che va contata a parte
    # (falliti, non bloccati) e che non deve fermare gli altri concessionari
    # -- lo stesso guasto che sul lato AutoScout24 e' costato sei scansioni
    # di marca perse in due giorni.
    _concessionario(db_session, "0000000002")
    _concessionario(db_session, "0000114856")
    _annuncio_preesistente(db_session, "800002", "0000000002")
    db_session.commit()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000002").mock(
        return_value=httpx.Response(500, text="Internal Server Error")
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.falliti == 1
    assert esito.bloccati == 0
    # Il concessionario che ha risposto bene e' stato comunque processato:
    # un 500 sull'altro non deve avere fermato il giro.
    assert esito.concessionari == 1
    assert esito.nuovi == 1
    assert db_session.get(SpoticarListing, "1202504156") is not None
    # L'annuncio del concessionario in errore resta attivo, per lo stesso
    # motivo del caso bloccato.
    vecchio = db_session.get(SpoticarListing, "800002")
    assert vecchio.status == "active"
    assert vecchio.disappeared_at is None
