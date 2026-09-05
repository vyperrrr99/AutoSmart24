import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarListing
from autosmart24.spoticar.client import BASE_URL, make_spoticar_client
from autosmart24.spoticar.run_manager import (
    InterruttoreBlocchi,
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
def test_un_redirect_a_una_lista_senza_la_nostra_referenza_conferma_la_sparizione():
    # Corretto nel fix round 1 del Task 8: la prima versione di questo test
    # si aspettava False qui, ragionando per analogia col caso AutoScout24
    # (dove SEGUIRE un redirect verso una lista ha prodotto 373 vendite
    # inventate). Ma li' il difetto era seguire il redirect e concludere
    # "venduto" senza prova; qui non si segue nulla e si scrive solo
    # "sparito". La misura sul sito vero (vedi il test sotto) conferma che
    # un redirect verso una destinazione senza la nostra referenza e'
    # esattamente il segnale che spoticar.it manda per un annuncio tolto.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(
            302, headers={"location": "https://www.spoticar.it/trova-veicoli-usati/renault"}
        )
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is True


@respx.mock
def test_un_redirect_alla_stessa_referenza_e_solo_un_cambio_di_indirizzo():
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(
            301,
            headers={"location": "https://www.spoticar.it/trova-veicoli-usati/auto-nuovo-slug-2"},
        )
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is False


@respx.mock
def test_il_307_reale_misurato_su_spoticar_il_04_09_2026_conferma_la_sparizione():
    # Misura diretta sul sito vero il 04/09/2026: una referenza inesistente,
    # uno slug sbagliato con una referenza vera, e una referenza malformata
    # hanno dato tutte e tre 307 verso la ricerca generica -- mai 404. E'
    # questo il segnale che conferma_sparizione deve riconoscere davvero in
    # produzione: il ramo 404/410 e' insurance per un cambio futuro del
    # sito, ma oggi non si attiva mai.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(
            307, headers={"location": "https://www.spoticar.it/trova-veicoli-usati"}
        )
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is True


def test_marcare_sparito_registra_la_data(db_session):
    _annuncio(db_session, "2")
    db_session.commit()

    marca_sparito(db_session, "2", ora=ORA)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "2")
    assert riga.status == "disappeared"
    assert riga.disappeared_at == ORA


@respx.mock
def test_un_timeout_non_conferma_la_sparizione():
    # httpx.TransportError e' quello che il client rilancia dopo aver esaurito
    # i tentativi. Non e' parente di HTTPStatusError e va intercettato a
    # parte. Non aver potuto guardare non e' una prova che l'annuncio non ci
    # sia piu': si risponde False, come per un blocco. Senza questo ramo
    # l'eccezione risaliva fino a esegui_giro e fermava il giro intero.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        side_effect=httpx.ConnectTimeout("timeout")
    )
    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2") is False


@respx.mock
def test_un_blocco_durante_conferma_sparizione_alimenta_linterruttore():
    # conferma_sparizione assorbe da sola il BlockedError (vedi il commento
    # sopra): senza passargli il breaker esplicitamente, un blocco su questo
    # percorso non arriverebbe MAI all'interruttore condiviso dal giro,
    # perche' l'eccezione non risale a esegui_giro. E' esattamente il buco
    # per cui il ciclo delle sparizioni continuava a essere "isolato" anche
    # per un blocco sistemico.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    breaker = InterruttoreBlocchi(soglia=2)

    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2", breaker=breaker) is False
    assert breaker.consecutivi == 1
    assert breaker.scattato is False

    assert conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2", breaker=breaker) is False
    assert breaker.scattato is True


@respx.mock
def test_una_conferma_non_bloccata_riazzera_linterruttore():
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(200, text="<html>c'e' ancora</html>")
    )
    breaker = InterruttoreBlocchi(soglia=2)
    breaker.registra_blocco()

    conferma_sparizione(_istantaneo(), "/trova-veicoli-usati/auto-2", "2", breaker=breaker)

    assert breaker.consecutivi == 0


@respx.mock
def test_un_url_gia_assoluto_non_viene_concatenato_di_nuovo():
    # Le due convenzioni per costruire l'URL assoluto dentro run_manager sono
    # state unificate in _url_assoluto: un URL gia' assoluto non deve
    # diventare "https://www.spoticar.ithttps://...".
    respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-2").mock(
        return_value=httpx.Response(404, text="non c'e'")
    )
    assert conferma_sparizione(
        _istantaneo(), f"{BASE_URL}/trova-veicoli-usati/auto-2", "2"
    ) is True
