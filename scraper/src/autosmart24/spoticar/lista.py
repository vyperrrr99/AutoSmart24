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
# Il sito dichiara da solo quali faccette sono marche: l'input del filtro
# porta name="brand" (le altre portano name="model" o name="generation").
# Sul fixture globale reale sono 49 contro 320 modelli. Si taglia l'HTML sui
# confini fra un name="brand" e il successivo e si prende la prima etichetta
# di ogni pezzo, invece di un'unica regex con un `.*?` in mezzo: su un
# documento da 816KB quel `.*?` e' backtracking gratuito, e qui non serve.
_MARCATORE_MARCA = 'name="brand"'
_ETICHETTA = re.compile(r'option-label">\s*([^<]{2,60}?)\s*</span>')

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


def estrai_marche_dichiarate(html: str) -> list[str]:
    """Le sole faccette che il sito dichiara come marca, in ordine di pagina.

    `estrai_marche` restituisce tutte le faccette insieme, marche e modelli:
    filtrarle con `isupper()` non separa i due gruppi, perche' anche i modelli
    sono in maiuscolo. Sul fixture globale quel filtro lascia passare 387
    etichette fra cui "DS 3", "DS 7 CROSSBACK", "AUTOMATICO", "SUV" e
    "PRIMA RATA A DICEMBRE 2026" -- e le prime due fanno diventare "DS 3"
    la *marca* di ogni DS 3, con il modello vuoto. Qui si usa invece il
    marcatore che il sito stesso mette nel filtro, quindi il gruppo e' esatto
    e non dedotto.
    """
    marche: list[str] = []
    for pezzo in html.split(_MARCATORE_MARCA)[1:]:
        m = _ETICHETTA.search(pezzo)
        if not m:
            continue
        etichetta = m.group(1)
        if etichetta not in marche:
            marche.append(etichetta)
    return marche


def separa_marca_modello(titolo: str, marche: Iterable[str]) -> tuple[str, str]:
    """Divide "Alfa Romeo Giulia" in ("Alfa Romeo", "Giulia").

    La scheda di lista non separa marca e modello. Si confronta con l'elenco
    delle marche noto dalle faccette, prendendo il prefisso piu' lungo: senza
    quella regola "Land Rover Range Rover Velar" darebbe marca "Land".

    Il prefisso vince sempre sull'uguaglianza, e non solo a parita' di
    lunghezza: l'uguaglianza divide male ogni titolo che coincide con
    un'etichetta, e finche' l'elenco puo' contenere anche etichette di
    modello ("DS 3", "DS 7 CROSSBACK") quel ramo trasforma un modello in una
    marca e lascia il modello vuoto. Cercando prima tutti i prefissi e
    ricadendo sull'uguaglianza solo se nessuno ha funzionato, "DS 3 Crossback"
    si divide in ("DS", "3 Crossback") anche se "DS 3" e' in elenco.

    Se nessuna marca fa da prefisso si restituisce il titolo intero come
    marca e il modello vuoto: dividere sul primo spazio sarebbe una
    supposizione ("Alfa Romeo Giulia" darebbe marca "Alfa"), e una marca
    sbagliata produce accoppiamenti sbagliati. Chi chiama deve pero'
    accorgersene -- vedi aggiorna_annunci in run_manager.py.
    """
    normalizzato = titolo.strip()
    minuscolo = normalizzato.lower()
    migliore: str | None = None
    for marca in marche:
        if minuscolo.startswith(marca.lower() + " "):
            if migliore is None or len(marca) > len(migliore):
                migliore = marca
    if migliore is not None:
        return normalizzato[: len(migliore)], normalizzato[len(migliore) :].strip()

    # Marca attaccata a un modello numerico: "DS7" invece di "DS 7".
    #
    # Misurato l'11/09/2026: 13 auto dell'archivio avevano marca "DS7" e
    # modello vuoto, ed erano DS 7 Crossback -- lo dice l'URL della scheda
    # (/trova-veicoli-usati/ds-7-crossback-...) e lo dice la versione, che
    # comincia con "7". Il sito scrive il titolo senza lo spazio, quindi ne'
    # il prefisso (che lo pretende) ne' l'uguaglianza (DS7 non e' in elenco)
    # riuscivano a separarli. Il risultato era una marca inesistente, esclusa
    # per costruzione da ogni confronto con AutoScout24.
    #
    # Si divide solo se subito dopo la marca c'e' una CIFRA: e' cio' che
    # distingue "DS7" da un titolo che comincia per caso con le lettere di
    # una marca. Vale anche per "MG3", "DR5", "Jaecoo7".
    for marca in sorted(marche, key=len, reverse=True):
        m = marca.lower()
        if minuscolo.startswith(m) and len(normalizzato) > len(marca) and normalizzato[len(marca)].isdigit():
            return normalizzato[: len(marca)], normalizzato[len(marca) :].strip()

    for marca in marche:
        if minuscolo == marca.lower():
            return normalizzato, ""
    return normalizzato, ""
