from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Iterable

# Una scheda comincia con il div che porta l'identificativo interno. Si taglia
# l'HTML sui confini fra un `data-vo-id` e il successivo invece di cercare la
# chiusura del div: i div annidati renderebbero la chiusura ambigua, e a noi
# serve solo un blocco che contenga i campi della scheda.
_INIZIO_SCHEDA = re.compile(r'<div class="vehicle-card[^"]*"\s*\n?\s*data-vo-id="(\d+)"')
_URL_SCHEDA = re.compile(r'href="(/trova-veicoli-usati/[^"]*?-(\d{9,12}))"')
_TITOLO = re.compile(r"<h3>\s*(.*?)</h3>", re.S)
_VERSIONE = re.compile(r'<span class="car-version">\s*(.*?)\s*</span>', re.S)
_TAG = re.compile(r'<span class="tag">\s*(.*?)\s*</span>', re.S)
_PREZZO = re.compile(r'price-value">\s*(.*?)\s*</span>', re.S)
_CONTEGGIO = re.compile(r'"count":(\d+)')
# Fra la label e il conteggio nel markup reale c'e' solo spazio bianco, mai
# altri tag: il gruppo `(?:\s*<[^>]*>\s*)*` che il piano proponeva qui non
# serve a intercettare nessun caso reale ed e' catastrophic backtracking allo
# stato puro su un documento di questa taglia (816KB, centinaia di facet) --
# su `lista_globale.html` non ritornava piu'. Misurato: con questo pattern
# semplificato il parsing di tutte le facet e' istantaneo.
_FACCETTA = re.compile(
    r'option-label">\s*([^<]{2,60}?)\s*</span>\s*<span class="option-new-count">\((\d+)\)'
)
_MESE_ANNO = re.compile(r"^(\d{2})-(\d{4})$")
_SOLO_CIFRE = re.compile(r"\d+")

_ALIMENTAZIONI = {
    "benzina", "diesel", "ibrido", "elettrico", "elettrica",
    "ibrido plug-in", "gpl", "metano", "gpl/metano",
}
_CAMBI = {"manuale", "automatico", "automatica"}


@dataclass(frozen=True)
class SchedaLista:
    ref: str
    vo_id: str
    url: str
    titolo: str
    versione: str | None
    mileage_km: int | None
    fuel: str | None
    first_registration: dt.date | None
    gearbox: str | None
    price: int | None


def _testo(grezzo: str) -> str:
    """Toglie i tag interni e normalizza gli spazi, nbsp compreso."""
    senza_tag = re.sub(r"<[^>]+>", " ", grezzo)
    return " ".join(senza_tag.replace("\xa0", " ").split())


def _numero(grezzo: str) -> int | None:
    """"63 436 km" -> 63436. Il separatore delle migliaia e' uno spazio."""
    cifre = "".join(_SOLO_CIFRE.findall(grezzo.replace("\xa0", " ")))
    return int(cifre) if cifre else None


def _blocchi(html: str) -> Iterable[tuple[str, str]]:
    inizi = [(m.start(), m.group(1)) for m in _INIZIO_SCHEDA.finditer(html)]
    for i, (pos, vo_id) in enumerate(inizi):
        fine = inizi[i + 1][0] if i + 1 < len(inizi) else len(html)
        yield vo_id, html[pos:fine]


def estrai_schede(html: str) -> list[SchedaLista]:
    schede: list[SchedaLista] = []
    for vo_id, blocco in _blocchi(html):
        m_url = _URL_SCHEDA.search(blocco)
        if not m_url:
            # Senza URL non c'e' referenza, e senza referenza la scheda non e'
            # identificabile: si salta invece di inventare una chiave.
            continue
        url, ref = m_url.group(1), m_url.group(2)

        m_titolo = _TITOLO.search(blocco)
        titolo_grezzo = m_titolo.group(1) if m_titolo else ""
        m_versione = _VERSIONE.search(blocco)
        versione = _testo(m_versione.group(1)) if m_versione else None
        # Il titolo contiene anche lo span della versione: va tolto, altrimenti
        # "Renault Clio" diventerebbe "Renault Clio 1.0 SCE 49KW EVOLUTION".
        if m_versione:
            titolo_grezzo = titolo_grezzo.replace(m_versione.group(0), " ")
        titolo = _testo(titolo_grezzo)

        tag = [_testo(t) for t in _TAG.findall(blocco)]
        mileage_km = next((_numero(t) for t in tag if t.endswith("km")), None)
        first_registration = None
        for t in tag:
            m = _MESE_ANNO.match(t)
            if m:
                first_registration = dt.date(int(m.group(2)), int(m.group(1)), 1)
                break
        # I tag non sono etichettati: alimentazione e cambio si riconoscono
        # per appartenenza a un insieme chiuso, non per posizione, perche'
        # l'ordine cambia da scheda a scheda.
        fuel = next((t for t in tag if t.lower() in _ALIMENTAZIONI), None)
        gearbox = next((t for t in tag if t.lower() in _CAMBI), None)

        m_prezzo = _PREZZO.search(blocco)
        price = _numero(_testo(m_prezzo.group(1))) if m_prezzo else None

        schede.append(
            SchedaLista(
                ref=ref,
                vo_id=vo_id,
                url=url,
                titolo=titolo,
                versione=versione or None,
                mileage_km=mileage_km,
                fuel=fuel,
                first_registration=first_registration,
                gearbox=gearbox,
                price=price,
            )
        )
    return schede


def estrai_conteggio(html: str) -> int | None:
    m = _CONTEGGIO.search(html)
    return int(m.group(1)) if m else None


def estrai_marche(html: str) -> dict[str, int]:
    """Le faccette con il loro conteggio, marche e modelli insieme.

    Il sito le pubblica tutte nello stesso formato senza distinguere il gruppo
    di appartenenza; chi chiama filtra per cio' che gli serve.
    """
    marche: dict[str, int] = {}
    for etichetta, n in _FACCETTA.findall(html):
        conteggio = int(n)
        # La stessa etichetta puo' comparire in piu' gruppi di faccette: "2008"
        # e' sia la sigla del modello Peugeot 2008 sia, altrove nella pagina,
        # il conteggio di un sotto-filtro che la ripete con un numero minore;
        # "MINI" e' il brand (57) e anche un suo modello interno (34). Il
        # conteggio maggiore appartiene sempre al gruppo piu' inclusivo (il
        # totale), quello minore e' un suo sottoinsieme: si tiene il massimo
        # invece dell'ultimo trovato, che dipenderebbe solo dall'ordine
        # arbitrario con cui il sito rende i gruppi in pagina.
        if etichetta not in marche or conteggio > marche[etichetta]:
            marche[etichetta] = conteggio
    return marche


def separa_marca_modello(titolo: str, marche: Iterable[str]) -> tuple[str, str]:
    """Divide "Alfa Romeo Giulia" in ("Alfa Romeo", "Giulia").

    La scheda di lista non separa marca e modello. Si confronta con l'elenco
    delle marche noto dalle faccette, prendendo il prefisso piu' lungo: senza
    quella regola "Land Rover Range Rover Velar" darebbe marca "Land".
    """
    normalizzato = titolo.strip()
    candidati = sorted(marche, key=len, reverse=True)
    for marca in candidati:
        if normalizzato.lower().startswith(marca.lower() + " "):
            return normalizzato[: len(marca)], normalizzato[len(marca) :].strip()
        if normalizzato.lower() == marca.lower():
            return normalizzato, ""
    return normalizzato, ""
