"""Un guasto di rete deve fermare la coda, non consumarla.

Il 09/10/2026 e' saltata la corrente nella casa del PC, e con lei il Wi-Fi, dalle
05:30 alle 06:26. Ogni marca rimasta in coda e' partita, ha fallito in un istante
con "Temporary failure in name resolution", e' stata rimessa in fondo e ha
fallito di nuovo: 22 marche perse in 13 minuti, il ciclo incompleto, la
riclassificazione del giorno saltata e lo snapshot della BI perso per sempre.
"""
from __future__ import annotations

import socket

import httpx

from autosmart24.rete import attendi_rete, e_errore_di_rete


def test_un_nome_non_risolto_e_un_errore_di_rete():
    assert e_errore_di_rete(httpx.ConnectError("[Errno -3] Temporary failure in name resolution"))


def test_un_errore_di_connessione_o_di_attesa_della_connessione_e_di_rete():
    assert e_errore_di_rete(httpx.ConnectTimeout("timed out"))
    assert e_errore_di_rete(socket.gaierror(-3, "Temporary failure in name resolution"))


def test_conta_anche_quando_e_avvolto_in_un_altro_errore():
    try:
        try:
            raise socket.gaierror(-3, "Temporary failure in name resolution")
        except socket.gaierror as interno:
            raise RuntimeError("sweep fallito") from interno
    except RuntimeError as esterno:
        assert e_errore_di_rete(esterno)


def test_un_difetto_del_codice_non_e_un_errore_di_rete():
    # Aspettare la rete davanti a un bug fermerebbe il ciclo per tre ore.
    assert not e_errore_di_rete(RuntimeError("colonna troppo stretta"))
    assert not e_errore_di_rete(ValueError("x"))


class _Orologio:
    def __init__(self):
        self.dormito = 0.0

    def dormi(self, secondi):
        self.dormito += secondi


def test_aspetta_finche_la_rete_torna():
    risposte = iter([False, False, True])
    orologio = _Orologio()
    assert attendi_rete(lambda: next(risposte), orologio.dormi, intervallo_s=60, tetto_s=3600)
    assert orologio.dormito == 120


def test_non_aspetta_per_sempre():
    orologio = _Orologio()
    assert not attendi_rete(lambda: False, orologio.dormi, intervallo_s=60, tetto_s=3600)
    assert orologio.dormito == 3600


def test_se_la_rete_c_e_gia_non_aspetta():
    orologio = _Orologio()
    assert attendi_rete(lambda: True, orologio.dormi, intervallo_s=60, tetto_s=3600)
    assert orologio.dormito == 0
