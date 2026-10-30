"""Quando due annunci con gli stessi dati di base NON possono essere la stessa auto.

Marca, modello, immatricolazione, alimentazione e km vicini non bastano: un
concessionario che compra una flotta ha piu' auto quasi uguali. Il 30/10/2026
l'utente ha trovato una T-Roc 2.0 TDI 115 CV manuale venduta ad agosto e tolta
dalle vendite perche' scambiata per la 150 CV DSG della stessa flotta,
ripubblicata sull'altro account di Sva: stesso colore, 26.491 contro 26.822 km.

Misurato quel giorno sulle copie sicure (stessi km e stesso prezzo su due
account di una rete, 65.000 coppie): il cambio dichiarato e' diverso 18 volte,
contando il semiautomatico come automatico; la potenza delle auto termiche 44
volte su 44.500. Quella delle ibride e delle elettriche invece il 4% delle volte,
perche' un account indica la potenza di sistema e l'altro quella del solo
motore termico: li' la potenza non si confronta.
"""
from __future__ import annotations

TOLLERANZA_CV = 2


def _cambio(valore: str | None) -> str | None:
    return "Automatico" if valore == "Semiautomatico" else valore


def stessa_meccanica(fuel: str | None, cv_a: int | None, cambio_a: str | None,
                     cv_b: int | None, cambio_b: str | None) -> bool:
    """False se potenza o cambio, dichiarati su entrambi, dicono auto diverse."""
    if cambio_a and cambio_b and _cambio(cambio_a) != _cambio(cambio_b):
        return False
    elettrificata = bool(fuel) and fuel.startswith("Elettrica")
    if not elettrificata and cv_a and cv_b and abs(cv_a - cv_b) > TOLLERANZA_CV:
        return False
    return True
