import datetime as dt
from pathlib import Path

from autosmart24.spoticar.lista import (
    SchedaLista,
    estrai_conteggio,
    estrai_marche,
    estrai_schede,
    separa_marca_modello,
)

FIXTURES = Path(__file__).parent / "fixtures" / "spoticar"


def _lista() -> str:
    return (FIXTURES / "lista_globale.html").read_text(encoding="utf-8")


def test_estrae_dodici_schede_per_pagina():
    schede = estrai_schede(_lista())
    assert len(schede) == 12
    assert all(isinstance(s, SchedaLista) for s in schede)


def test_ogni_scheda_ha_referenza_e_url():
    for s in estrai_schede(_lista()):
        assert s.ref.isdigit(), s.ref
        assert len(s.ref) >= 9
        assert s.url.startswith("/trova-veicoli-usati/")
        assert s.url.endswith(s.ref)


def test_i_campi_numerici_sono_numeri():
    # "63 436 km" e "12 900 EUR" arrivano con lo spazio come separatore delle
    # migliaia; se restassero stringhe nessuna somma funzionerebbe.
    schede = [s for s in estrai_schede(_lista()) if s.mileage_km is not None]
    assert schede, "nessuna scheda con chilometraggio: il parser non ha letto i tag"
    for s in schede:
        assert isinstance(s.mileage_km, int)
        assert 0 <= s.mileage_km < 1_000_000
    prezzi = [s.price for s in estrai_schede(_lista()) if s.price is not None]
    assert prezzi and all(isinstance(p, int) and 100 < p < 500_000 for p in prezzi)


def test_la_data_di_immatricolazione_e_il_primo_del_mese():
    # Il sito dichiara solo mese e anno ("05-2024"). Si normalizza al primo
    # giorno per poter confrontare con `first_registration` di AutoScout24,
    # che e' una data.
    date = [s.first_registration for s in estrai_schede(_lista()) if s.first_registration]
    assert date, "nessuna data letta"
    for d in date:
        assert isinstance(d, dt.date)
        assert d.day == 1
        assert 1990 <= d.year <= dt.date.today().year + 1


def test_il_conteggio_totale_e_un_numero_plausibile():
    n = estrai_conteggio(_lista())
    assert isinstance(n, int)
    assert n > 1000


def test_le_faccette_marca_hanno_i_conteggi():
    marche = estrai_marche(_lista())
    assert len(marche) > 20
    assert "FIAT" in marche
    assert marche["FIAT"] > 100


def test_separa_marca_modello_sui_nomi_composti():
    marche = ["RENAULT", "ALFA ROMEO", "LAND ROVER", "MERCEDES"]
    assert separa_marca_modello("Renault Clio", marche) == ("Renault", "Clio")
    assert separa_marca_modello("Alfa Romeo Giulia", marche) == ("Alfa Romeo", "Giulia")
    # Il prefisso piu' lungo vince: "Land" da solo non e' una marca, e senza
    # questa regola "Land Rover Range Rover Velar" darebbe modello "Rover ...".
    assert separa_marca_modello("Land Rover Range Rover Velar", marche) == (
        "Land Rover",
        "Range Rover Velar",
    )


def test_separa_marca_modello_con_marca_sconosciuta():
    # Una marca nuova non deve far esplodere il giro: si tiene tutto come
    # marca e modello vuoto, e l'anomalia resta visibile nei dati.
    assert separa_marca_modello("Fantasia XY", ["RENAULT"]) == ("Fantasia XY", "")


def test_etichetta_duplicata_tiene_il_conteggio_maggiore():
    # "2008" compare due volte nella fixture: 802 come modello Peugeot, 37
    # come conteggio di un sotto-filtro che ripete la stessa etichetta. Con
    # un dict comprehension "ultimo vince" (il bug corretto in questo round)
    # il risultato dipenderebbe dall'ordine di rendering della pagina e qui
    # varrebbe 37; il conteggio maggiore e' quello del gruppo piu' inclusivo
    # e va preservato.
    marche = estrai_marche(_lista())
    assert marche["2008"] == 802
    assert marche["MINI"] == 57
