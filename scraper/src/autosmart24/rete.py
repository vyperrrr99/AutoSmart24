"""Distinguere un guasto di rete da un guasto della corsa, e aspettare il primo.

Il 09/10/2026 e' saltata la corrente nella casa del PC e con lei il Wi-Fi, dalle
05:30 alle 06:26. La coda delle marche ha un solo lavoratore: ogni marca rimasta
e' partita, ha fallito in un istante ("Temporary failure in name resolution"),
e' stata rimessa in fondo e ha fallito di nuovo. In 13 minuti la coda si e'
svuotata: 22 marche perse, ciclo incompleto, riclassificazione del giorno
saltata e lo snapshot della BI perso per sempre. Un'ora senza rete e' costata un
giorno di dati.

Davanti a un errore di rete la corsa non si chiude: si aspetta che la rete torni
e si riprende la stessa marca. Siccome il lavoratore e' uno solo, l'attesa ferma
l'intera coda invece di consumarla.
"""
from __future__ import annotations

import socket
from collections.abc import Callable
from urllib.parse import urlparse

import httpx

from autosmart24.config import BASE_URL

INTERVALLO_CONTROLLO_S = 60
# Oltre le tre ore non e' piu' un'interruzione, e' un guasto da far vedere: la
# marca si chiude come prima, e il ritentativo in fondo alla coda resta.
TETTO_ATTESA_S = 3 * 3600


def e_errore_di_rete(exc: BaseException) -> bool:
    """Vero se l'errore, o uno di quelli che l'hanno causato, dice che la
    macchina non raggiunge la rete. Un difetto del codice non lo e': aspettare
    davanti a un bug fermerebbe il ciclo per tre ore."""
    visti = set()
    corrente: BaseException | None = exc
    while corrente is not None and id(corrente) not in visti:
        visti.add(id(corrente))
        if isinstance(corrente, (httpx.ConnectError, httpx.ConnectTimeout, socket.gaierror)):
            return True
        corrente = corrente.__cause__ or corrente.__context__
    return False


def rete_disponibile(timeout_s: float = 10.0) -> bool:
    """Risolve il nome del sito e apre una connessione TCP, senza mandare
    nessuna richiesta HTTP: e' traffico che il sito non vede."""
    host = urlparse(BASE_URL).hostname or "www.autoscout24.it"
    try:
        with socket.create_connection((host, 443), timeout=timeout_s):
            return True
    except OSError:
        return False


def attendi_rete(
    controllo: Callable[[], bool], dormi: Callable[[float], None],
    intervallo_s: float = INTERVALLO_CONTROLLO_S, tetto_s: float = TETTO_ATTESA_S,
) -> bool:
    """Controlla la rete ogni `intervallo_s` fino a `tetto_s`. Vero appena torna."""
    atteso = 0.0
    while True:
        if controllo():
            return True
        if atteso >= tetto_s:
            return False
        dormi(intervallo_s)
        atteso += intervallo_s
