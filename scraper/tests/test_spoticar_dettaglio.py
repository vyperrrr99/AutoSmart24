import datetime as dt
from pathlib import Path

from autosmart24.spoticar.dettaglio import SchedaDettaglio, estrai_dettaglio

FIXTURES = Path(__file__).parent / "fixtures" / "spoticar"


def _dettaglio() -> SchedaDettaglio:
    return estrai_dettaglio((FIXTURES / "dettaglio.html").read_text(encoding="utf-8"))


def test_legge_il_concessionario_dal_datalayer():
    d = _dettaglio()
    assert d.dealer_geo_code and d.dealer_geo_code.isdigit()
    assert d.dealer_name
    assert d.dealer_zip and len(d.dealer_zip) == 5
    assert d.dealer_city


def test_legge_la_data_di_immatricolazione_al_giorno():
    d = _dettaglio()
    assert isinstance(d.registration_date, dt.date)
    # E' il valore che la lista non da': li' c'e' solo il mese.
    assert 1990 <= d.registration_date.year <= dt.date.today().year + 1


def test_legge_targa_e_telaio_parziale():
    d = _dettaglio()
    assert d.plate and 6 <= len(d.plate) <= 8
    assert d.vin_partial and "." in d.vin_partial


def test_legge_le_dotazioni():
    d = _dettaglio()
    assert len(d.equipment) >= 10
    assert all(isinstance(v, str) and v.strip() for v in d.equipment)
    # Le entita' HTML vanno sciolte: "start&amp;stop" a database sarebbe
    # un valore che nessuna ricerca testuale trova.
    assert not any("&amp;" in v for v in d.equipment)
    # Blocca la finestra fissa di 12.000 caratteri che il piano usava per
    # ritagliare il modale: su questo fixture le dotazioni reali sono 67,
    # la finestra ne dava solo 48. Soglia larga (60) invece di == 67 perche'
    # il fixture puo' essere riscaricato se l'auto viene venduta.
    assert len(d.equipment) >= 60
    # Blocca il tetto di 80 caratteri per singola voce che il piano usava:
    # la voce piu' lunga sul fixture reale e' una descrizione ADAS di 249
    # caratteri, che un tetto a 80 scarterebbe silenziosamente.
    assert any(len(v) > 80 for v in d.equipment)


def test_una_pagina_senza_datalayer_non_esplode():
    # Una 404 o una pagina di manutenzione non deve far cadere il giro:
    # restituisce campi vuoti, e chi chiama decide.
    d = estrai_dettaglio("<html><body>niente</body></html>")
    assert d.dealer_geo_code is None
    assert d.plate is None
    assert d.equipment == []


def test_legge_le_coordinate_del_concessionario_dal_blocco_drupal():
    # Erano nel fixture di questo progetto da sempre, nello stesso blocco
    # drupal-settings-json da cui estrai_dettaglio legge gia' voRefbase.
    # Fino al 05/09/2026 il giro apriva una pagina di concessionario apposta
    # per prenderle, credendole l'unica cosa persa rinunciando a quelle
    # pagine: non era vero, e questo test lo blocca.
    d = _dettaglio()
    assert d.dealer_latitude is not None
    assert d.dealer_longitude is not None
    # Sesto San Giovanni (MI). Gli intervalli sono quelli dell'Italia: sono
    # loro a rendere il test capace di fallire se qualcuno scambia gli assi.
    # field_pdv_coord_x = 9.22 e' la LONGITUDINE, _y = 45.53 la LATITUDINE --
    # l'ordine opposto a quello che si scrive di solito. Invertirli metterebbe
    # questo concessionario a 9 gradi di latitudine e 45 di longitudine, cioe'
    # in Somalia.
    assert 45.0 < d.dealer_latitude < 46.0
    assert 9.0 < d.dealer_longitude < 10.0


def test_una_pagina_senza_blocco_drupal_non_inventa_coordinate():
    d = estrai_dettaglio("<html><body>niente</body></html>")
    assert d.dealer_latitude is None
    assert d.dealer_longitude is None
