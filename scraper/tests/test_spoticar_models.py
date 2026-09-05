import datetime as dt

from autosmart24.db.models import (
    SpoticarDealer,
    SpoticarDealerMap,
    SpoticarListing,
    SpoticarMatch,
    SpoticarPriceHistory,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def test_un_concessionario_e_le_sue_auto_sopravvivono_al_giro(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856",
            name="Spoticar Stellantis &You Sesto San Giovanni",
            city="sesto san giovanni",
            zip_code="20099",
            latitude=45.5319031,
            longitude=9.220013,
            url="/concessionari/sesto-san-giovanni-0000114856",
            first_seen_at=ORA,
            last_seen_at=ORA,
            active=True,
        )
    )
    db_session.add(
        SpoticarListing(
            ref="1202504156",
            vo_id="1893795",
            url="/trova-veicoli-usati/renault-clio-1202504156",
            dealer_geo_code="0000114856",
            brand="Renault",
            model="Clio",
            version="1.0 SCE 49KW EVOLUTION",
            first_registration=dt.date(2024, 5, 1),
            mileage_km=63436,
            price=12900,
            fuel="Benzina",
            gearbox="Manuale",
            first_seen_at=ORA,
            last_seen_at=ORA,
            last_checked_at=ORA,
            status="active",
            detail_scraped=False,
        )
    )
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.mileage_km == 63436
    assert riga.dealer_geo_code == "0000114856"
    assert riga.status == "active"
    assert riga.detail_scraped is False
    assert riga.plate is None


def test_lo_storico_prezzi_accetta_piu_righe_per_annuncio(db_session):
    db_session.add(
        SpoticarListing(
            ref="1202504156", url="/x", brand="Renault",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    db_session.add(SpoticarPriceHistory(ref="1202504156", price=12900, recorded_at=ORA))
    db_session.add(
        SpoticarPriceHistory(
            ref="1202504156", price=12400,
            recorded_at=ORA + dt.timedelta(days=7),
        )
    )
    db_session.commit()

    righe = (
        db_session.query(SpoticarPriceHistory)
        .filter_by(ref="1202504156")
        .order_by(SpoticarPriceHistory.recorded_at)
        .all()
    )
    assert [r.price for r in righe] == [12900, 12400]


def test_un_accoppiamento_registra_metodo_e_confidenza(db_session):
    db_session.add(
        SpoticarMatch(
            spoticar_ref="1202504156",
            listing_id="0f4e2d1c-0000-0000-0000-000000000001",
            method="larga",
            confidence=0.9,
            first_matched_at=ORA,
            last_confirmed_at=ORA,
        )
    )
    db_session.add(
        SpoticarDealerMap(
            geo_code="0000114856", dealer_id=13456158,
            match_count=7, confirmed=True, derived_at=ORA,
        )
    )
    db_session.commit()

    m = db_session.query(SpoticarMatch).one()
    assert m.method == "larga"
    assert m.broken_at is None
    mappa = db_session.query(SpoticarDealerMap).one()
    assert mappa.match_count == 7


def test_la_targa_accetta_i_codici_interni_del_sito(db_session):
    # Misurato il 05/09/2026: per alcune auto il campo "Targa" della scheda non
    # contiene una targa (7 caratteri) ma un codice interno di stock da 17,
    # "A1000000002403616", che il sito replica anche nel numero di telaio.
    #
    # Con varchar(16) il commit della coda di dettaglio falliva e il giro
    # moriva per intero, portandosi dietro anche l'accoppiamento -- che e' solo
    # SQL e avrebbe lavorato benissimo sui 2.507 annunci gia' raccolti.
    #
    # Non si filtra il valore: quello che il sito scrive li' e' un dato, e
    # scartarlo perche' non somiglia a una targa nasconderebbe che esistono
    # schede fatte cosi'.
    db_session.add(
        SpoticarListing(
            ref="1002463032", url="/x", brand="Fiat",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
            plate="A1000000002403616", vin_partial="A10......02403616",
        )
    )
    db_session.commit()

    assert db_session.get(SpoticarListing, "1002463032").plate == "A1000000002403616"
