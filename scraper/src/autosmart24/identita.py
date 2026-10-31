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


def stesso_formato(codice_a: str, codice_b: str) -> bool:
    """Se due codici di magazzino vengono dallo stesso gestionale, e solo
    allora due codici diversi dicono due auto diverse.

    Il 31/10/2026 l'utente ha riconosciuto come la stessa auto una Kia Sportage
    di Ceccato con il codice 1000393068 su un account e 10756057 sull'altro:
    Ceccato usa una serie da 10 cifre e una da 8, Gruppo Carmeli scrive
    U_1091679_5 dove l'altro account ha 1091679. Fra le copie sicure (stessi km
    e prezzo su due account, 2.513 con il codice su entrambi) i codici sono
    diversi 6 volte; fra le 183 vendite che il codice diverso teneva distinte,
    86 avevano due formati diversi, e di queste 54 lo stesso prezzo.
    """
    return len(codice_a) == len(codice_b) and codice_a.isdigit() == codice_b.isdigit()


def gemelli_esatti(km_a: int | None, prezzo_a: int | None,
                   km_b: int | None, prezzo_b: int | None) -> bool:
    """Stessi km al chilometro e stesso prezzo: la stessa auto anche se potenza
    o cambio dicono altro, cioe' un dato sbagliato su uno dei due annunci.

    Una Kia Picanto a 50.906 km e 10.500 EUR, automatica su un account e
    manuale sull'altro: l'utente l'ha riconosciuta come la stessa auto il
    31/10/2026. I km tondi (46.000) sono una stima del venditore e due auto
    diverse li condividono, quindi non bastano.
    """
    return (
        km_a is not None and km_a == km_b and km_a % 1000 != 0
        and prezzo_a is not None and prezzo_a == prezzo_b
    )


def codici_discordi(codice_a: str, codice_b: str, km_a: int | None, prezzo_a: int | None,
                    km_b: int | None, prezzo_b: int | None) -> bool:
    """Se due codici di magazzino dicono due auto diverse.

    Due codici dello stesso formato diversi, si'. Di due formati diversi
    possono essere la stessa auto passata da una serie all'altra, ma solo se
    i km o il prezzo sono identici: decisione dell'utente del 31/10/2026, su
    478 coppie di cui 55 con km e prezzo diversi, come un'Audi A4 allroad a
    50.000 km e 38.900 EUR contro una a 49.000 km e 20.900 EUR.
    """
    if codice_a == codice_b:
        return False
    if stesso_formato(codice_a, codice_b):
        return True
    return km_a != km_b and prezzo_a != prezzo_b
