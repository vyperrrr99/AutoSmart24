import datetime as dt
from pathlib import Path

from autosmart24.spoticar.lista import (
    SchedaLista,
    estrai_conteggio,
    estrai_marche,
    estrai_marche_dichiarate,
    estrai_schede,
    separa_marca_modello,
)

FIXTURES = Path(__file__).parent / "fixtures" / "spoticar"


def _lista() -> str:
    return (FIXTURES / "lista_globale.html").read_text(encoding="utf-8")


def _concessionario() -> str:
    return (FIXTURES / "lista_concessionario.html").read_text(encoding="utf-8")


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


def test_le_faccette_marca_sono_quelle_dichiarate_dal_sito():
    # Il gruppo delle marche si riconosce dal name="brand" dell'input, non
    # dall'etichetta in maiuscolo: sul fixture globale reale il filtro
    # `isupper()` lascia passare 387 etichette (49 marche + 320 modelli + le
    # faccette di servizio), fra cui "AUTOMATICO", "SUV" e "PRIMA RATA A
    # DICEMBRE 2026".
    marche = estrai_marche_dichiarate(_lista())
    assert len(marche) == 49
    assert "CITROËN" in marche
    assert "DS" in marche
    for intruso in ("DS 3", "DS 7 CROSSBACK", "AUTOMATICO", "SUV", "2008",
                    "PRIMA RATA A DICEMBRE 2026", "LYNK CO 01"):
        assert intruso not in marche, intruso


def test_la_pagina_di_un_concessionario_dichiara_molte_meno_marche():
    # La misura che rende sbagliato prendere l'elenco dalla prima pagina di
    # concessionario del giro: quel concessionario dichiara solo le marche che
    # tiene in stock, e ogni altra marca resterebbe senza separazione.
    assert len(estrai_marche_dichiarate(_concessionario())) < len(
        estrai_marche_dichiarate(_lista())
    )


def test_separa_marca_modello_col_prefisso_batte_luguaglianza():
    # Il ramo dell'uguaglianza veniva provato marca per marca, quindi la prima
    # etichetta piu' lunga che coincideva col titolo vinceva prima che
    # qualunque prefisso fosse stato provato: "DS 3 Crossback" diventava tutto
    # quanto la marca, con il modello vuoto. Cercando prima tutti i prefissi
    # su tutto l'elenco, il modello non si perde.
    #
    # Che in elenco ci finiscano etichette di modello e' il difetto a monte, e
    # lo chiude estrai_marche_dichiarate (vedi il test sulle faccette reali,
    # dove la stessa auto si divide in "DS" + "3 Crossback"). Qui si copre la
    # ricaduta: l'ordine dei due rami non deve costare il modello nemmeno se
    # l'elenco e' sporco.
    marche = ["DS", "DS 3", "DS 3 CROSSBACK"]
    assert separa_marca_modello("DS 3 Crossback", marche) == ("DS 3", "Crossback")


def test_separa_marca_modello_sulle_faccette_reali():
    marche = estrai_marche_dichiarate(_lista())
    assert separa_marca_modello("DS 3 Crossback", marche) == ("DS", "3 Crossback")
    assert separa_marca_modello("DS 7 Crossback", marche) == ("DS", "7 Crossback")
    assert separa_marca_modello("Citroën C3 Aircross", marche) == (
        "Citroën", "C3 Aircross",
    )
    assert separa_marca_modello("Land Rover Range Rover Velar", marche) == (
        "Land Rover", "Range Rover Velar",
    )
    # Sul sito la marca e' scritta "LYNC CO" (refuso loro), quindi nessun
    # prefisso combacia: il titolo resta intero e non si indovina uno split.
    assert separa_marca_modello("Lynk Co 01", marche) == ("Lynk Co 01", "")


def test_separa_marca_modello_con_la_cifra_attaccata():
    # Misurato l'11/09/2026: 13 auto avevano marca "DS7" e modello vuoto.
    # Erano DS 7 Crossback -- lo dicono l'URL della scheda
    # (/trova-veicoli-usati/ds-7-crossback-...) e la versione, che comincia
    # con "7". Il sito scrive il titolo senza spazio, quindi il prefisso non
    # scattava e ne usciva una marca inesistente, esclusa da ogni confronto.
    marche = ["DS", "MG", "RENAULT", "ALFA ROMEO"]
    assert separa_marca_modello("DS7", marche) == ("DS", "7")
    assert separa_marca_modello("MG3", marche) == ("MG", "3")

    # Lo spazio, quando c'e', continua a vincere: la regola nuova e' una
    # ricaduta, non una scorciatoia che scavalca il prefisso.
    assert separa_marca_modello("DS 3 Crossback", marche) == ("DS", "3 Crossback")

    # E si divide SOLO davanti a una cifra. Senza questo vincolo qualunque
    # titolo che comincia con le lettere di una marca verrebbe spezzato:
    # "DSomething" non e' una DS.
    assert separa_marca_modello("DSomething Strano", marche) == ("DSomething Strano", "")
