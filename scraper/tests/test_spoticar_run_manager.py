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


def test_un_annuncio_nuovo_su_due_pagine_dello_stesso_giro_non_duplica_la_riga(db_session):
    # aggiorna_annunci si chiama una volta per pagina di lista, e il chiamante
    # fa commit() una volta per concessionario, dopo tutte le sue pagine: piu'
    # chiamate condividono quindi la stessa sessione senza commit fra loro. Se
    # lo stesso annuncio compare su due pagine del giro (instabilita' di
    # paginazione), la seconda chiamata deve vedere la riga che la prima ha
    # appena aggiunto, non provare a inserirla una seconda volta.
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    aggiorna_annunci(db_session, [_scheda()], "0000114856", MARCHE, ora=ORA)
    db_session.commit()  # non deve sollevare IntegrityError sulla chiave primaria

    assert db_session.query(SpoticarListing).count() == 1
    assert db_session.query(SpoticarPriceHistory).count() == 1


def test_un_prezzo_cambiato_su_due_pagine_dello_stesso_giro_non_duplica_la_storia(db_session):
    # Stesso scenario del test precedente ma sul prezzo: se l'annuncio con il
    # prezzo gia' cambiato compare su due pagine dello stesso giro, la seconda
    # chiamata deve vedere la riga di storico che la prima ha appena
    # aggiunto (non ancora committata) e non scriverne una seconda identica --
    # e' esattamente il difetto delle righe duplicate di AutoScout24, qui per
    # una via diversa da quella che il commento originale copriva.
    aggiorna_annunci(db_session, [_scheda(price=12900)], "0000114856", MARCHE, ora=ORA)
    db_session.commit()

    aggiorna_annunci(db_session, [_scheda(price=12400)], "0000114856", MARCHE, ora=POI)
    aggiorna_annunci(db_session, [_scheda(price=12400)], "0000114856", MARCHE, ora=POI)
    db_session.commit()

    prezzi = [r.price for r in db_session.query(SpoticarPriceHistory).order_by(SpoticarPriceHistory.id)]
    assert prezzi == [12900, 12400]


def test_una_marca_assente_dalle_faccette_non_sparisce_in_silenzio(db_session, caplog):
    # Il minor rimandato dal Task 6. "Lynk Co 01" ha chiaramente un modello,
    # ma sulle faccette reali il marchio e' scritto "LYNC CO" (refuso del
    # sito), quindi nessuna marca nota fa da prefisso.
    #
    # Cosa NON deve fare: indovinare uno split sul primo spazio. Darebbe marca
    # "Lynk", e su "Alfa Romeo Giulia" darebbe "Alfa": una marca sbagliata
    # produce accoppiamenti sbagliati, e un accoppiamento inventato e' molto
    # peggio di uno mancante.
    # Cosa DEVE fare: dirlo. In silenzio, una marca nuova sul sito uscirebbe
    # dal confronto senza che nessuno se ne accorga.
    scheda = SchedaLista(
        ref="1202599999", vo_id="1893999",
        url="/trova-veicoli-usati/lynk-co-01-1202599999",
        titolo="Lynk Co 01", versione="1.5 PHEV",
        mileage_km=12000, fuel="Ibrido",
        first_registration=dt.date(2024, 5, 1),
        gearbox="Automatico", price=29900,
    )
    with caplog.at_level("WARNING"):
        aggiorna_annunci(db_session, [scheda], "0000114856", MARCHE, ora=ORA)
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202599999")
    assert riga.brand == "Lynk Co 01"
    assert riga.model is None
    assert any(
        "non separabile" in r.getMessage() and "Lynk Co 01" in r.getMessage()
        for r in caplog.records
    ), "una marca sconosciuta e' passata in silenzio"
