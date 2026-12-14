"""La marca che il sito scrive puo' cambiare grafia senza cambiare auto.

Dalla notte del 30/10/2026 AutoScout scrive «Citroën» dove prima scriveva
«Citroen»: lo scraper salvava la grafia del sito e poi cercava quella seguita,
e le Citroën nuove sparivano dalla vista (8.742 ferme senza scheda al 09/12).
"""
from autosmart24.marca import marca_da_salvare, stessa_marca


def test_accenti_e_maiuscole_non_cambiano_la_marca():
    assert stessa_marca("Citroën", "Citroen")
    assert stessa_marca("citroen", "CITROËN")
    assert stessa_marca(" Škoda ", "Skoda")


def test_marche_diverse_restano_diverse():
    assert not stessa_marca("Audi", "Mercedes-Benz")
    assert not stessa_marca("Citroen", "DS")


def test_si_salva_la_grafia_della_marca_seguita():
    assert marca_da_salvare("Citroën", "Citroen") == "Citroen"


def test_una_marca_davvero_diversa_si_salva_com_e():
    # Il controllo del riuso di id deve poterla vedere diversa.
    assert marca_da_salvare("DS", "Citroen") == "DS"


def test_senza_marca_dal_sito_vale_quella_seguita():
    assert marca_da_salvare(None, "Citroen") == "Citroen"
    assert marca_da_salvare("", "Citroen") == "Citroen"
