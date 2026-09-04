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
