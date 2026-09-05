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
# Targa, telaio e origine stanno solo nella tabella delle caratteristiche, non
# nel JSON. Sul fixture reale (453KB) la label e il valore compaiono una sola
# volta ciascuno, quindi qui non c'e' l'ambiguita' su cui inciampava il piano
# per la lista (vedi lista.py, _FACCETTA): misurato, il findall completo su
# tutta la pagina impiega ~2ms, nessun backtracking catastrofico.
_RIGA_CARATTERISTICA = re.compile(
    r">\s*(Targa|Numero di telaio|Origine)\s*<.*?>\s*([^<>\s][^<>]*?)\s*<", re.S
)
# Le dotazioni stanno negli <li class="equipment-item"> dentro la finestra
# "Vedi tutte le dotazioni". La classe e' specifica di quel blocco, quindi
# si cerca su tutta la pagina invece che tagliare una finestra di caratteri
# dopo "equipments-search": una finestra fissa (il piano proponeva 12000)
# tronca la lista reale (che arriva a ~13KB) e un tetto sulla lunghezza del
# singolo elemento (il piano ne proponeva 80) scarta silenziosamente le voci
# piu' lunghe, es. "sistema anticollisione che attiva luci di arresto con
# frenata automatica..." che supera i 200 caratteri. `[^<]+?` non ha bisogno
# di un tetto: non puo' mai attraversare un altro tag, quindi resta lineare.
_DOTAZIONI = re.compile(r'<li class="equipment-item">\s*([^<]+?)\s*</li>', re.S)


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
    # Le coordinate del punto vendita, dallo stesso blocco Drupal da cui si
    # legge voRefbase. C'erano da sempre e nessuno le leggeva: fino al
    # 05/09/2026 il giro apriva una pagina di concessionario apposta per
    # prenderle, e la docstring di aggiorna_rete dichiarava che erano l'unica
    # cosa persa rinunciando a quelle pagine. Era falso contro il fixture di
    # questo stesso progetto (tests/fixtures/spoticar/dettaglio.html, dove
    # field_pdv_coord_x/_y stanno accanto a voRefbase).
    dealer_latitude: float | None = None
    dealer_longitude: float | None = None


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


def _reale(valore) -> float | None:
    try:
        return float(valore)
    except (TypeError, ValueError):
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

    dotazioni: list[str] = []
    for voce in _DOTAZIONI.findall(html):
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
        # x = longitudine, y = latitudine: l'ordine OPPOSTO a quello in cui si
        # scrivono di solito. Verificato sul fixture reale (Sesto San
        # Giovanni, MI): field_pdv_coord_x = 9.220013 e field_pdv_coord_y =
        # 45.5319031, che sono rispettivamente longitudine e latitudine di
        # quella zona. Invertirle metterebbe i concessionari italiani in
        # Somalia. Stessa convenzione, e stesso avvertimento, in rete.py.
        dealer_latitude=_reale(drupal.get("field_pdv_coord_y")),
        dealer_longitude=_reale(drupal.get("field_pdv_coord_x")),
    )
