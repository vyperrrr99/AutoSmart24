import datetime as dt

from autosmart24.db.models import SpoticarListing, SpoticarPriceHistory
from autosmart24.spoticar.lista import SchedaLista
from autosmart24.spoticar.run_manager import aggiorna_annunci

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)
POI = ORA + dt.timedelta(days=1)
MARCHE = ["RENAULT", "ALFA ROMEO"]


def _scheda(ref="1202504156", price=12900, km=63436) -> SchedaLista:
    return SchedaLista(
        ref=ref, vo_id="1893795",
        url=f"/trova-veicoli-usati/renault-clio-{ref}",
        titolo="Renault Clio", versione="1.0 SCE 49KW EVOLUTION",
        mileage_km=km, fuel="Benzina",
        first_registration=dt.date(2024, 5, 1),
        gearbox="Manuale", price=price,
    )


def test_un_annuncio_nuovo_viene_inserito_con_marca_e_modello_separati(db_session):
    nuovi, cambiati = aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()

    assert (nuovi, cambiati) == (1, 0)
    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.brand == "Renault"
    assert riga.model == "Clio"
    assert riga.dealer_geo_code == "0000114856"
    assert riga.detail_scraped is False


def test_il_primo_prezzo_finisce_subito_nello_storico(db_session):
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()

    righe = db_session.query(SpoticarPriceHistory).all()
    assert [(r.price, r.recorded_at) for r in righe] == [(12900, ORA)]


def test_un_prezzo_invariato_non_scrive_una_seconda_riga(db_session):
    # Su AutoScout24 l'1,2% delle righe di price_history ripete il prezzo
    # precedente, perche' due percorsi registrano la stessa variazione nello
    # stesso giro. Qui la riga si scrive solo se il prezzo differisce
    # dall'ultimo registrato a database, non da quello in memoria.
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    assert db_session.query(SpoticarPriceHistory).count() == 1


def test_un_prezzo_cambiato_aggiunge_una_riga(db_session):
    aggiorna_annunci(db_session, [_scheda(price=12900)], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    nuovi, cambiati = aggiorna_annunci(
        db_session, [_scheda(price=12400)], "0000114856", MARCHE, ora=POI
    )
    db_session.commit()

    assert (nuovi, cambiati) == (0, 1)
    assert db_session.get(SpoticarListing, "1202504156").price == 12400
    prezzi = [r.price for r in db_session.query(SpoticarPriceHistory).order_by(SpoticarPriceHistory.id)]
    assert prezzi == [12900, 12400]


def test_rivedere_un_annuncio_ne_aggiorna_le_date_ma_non_la_prima(db_session):
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    aggiorna_annunci(db_session, [_scheda(km=64000)], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.first_seen_at == ORA
    assert riga.last_seen_at == POI
    assert riga.mileage_km == 64000


def test_un_annuncio_ricomparso_torna_attivo(db_session):
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()
    riga = db_session.get(SpoticarListing, "1202504156")
    riga.status = "disappeared"
    riga.disappeared_at = ORA
    db_session.commit()

    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.status == "active"
    assert riga.disappeared_at is None
