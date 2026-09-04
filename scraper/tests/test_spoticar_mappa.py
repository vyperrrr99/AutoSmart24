import datetime as dt

from autosmart24.db.models import (
    Dealer, Listing, SpoticarDealer, SpoticarDealerMap, SpoticarListing, SpoticarMatch,
)
from autosmart24.spoticar.accoppiamento import (
    deduci_mappa_concessionari, passata_stretta,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _prepara(session):
    session.add(Dealer(id=13456158, company_name="Spoticar Sesto", synced_at=ORA))
    session.add(
        SpoticarDealer(
            geo_code="0000114856", name="Spoticar Sesto", url="/c/x",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )


def _coppia(session, n, *, km_as24, km_sp, brand="Jeep", model="Avenger", accoppia=True):
    session.add(
        Listing(
            id=f"as{n}", brand=brand, model=model, dealer_id=13456158,
            first_registration=dt.date(2024, 10, 1), mileage_km=km_as24, price=18490,
            url=f"https://autoscout24.it/as{n}",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    session.add(
        SpoticarListing(
            ref=f"sp{n}", url=f"/x/sp{n}", brand=brand, model=model,
            dealer_geo_code="0000114856",
            first_registration=dt.date(2024, 10, 1), mileage_km=km_sp, price=18490,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    if accoppia:
        session.add(
            SpoticarMatch(
                spoticar_ref=f"sp{n}", listing_id=f"as{n}", method="larga",
                confidence=0.9, first_matched_at=ORA, last_confirmed_at=ORA,
            )
        )


def test_la_mappa_nasce_dai_match_sopra_soglia(db_session):
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()

    assert deduci_mappa_concessionari(db_session, soglia=3, ora=ORA) == 1
    m = db_session.query(SpoticarDealerMap).one()
    assert (m.geo_code, m.dealer_id, m.match_count) == ("0000114856", 13456158, 3)


def test_sotto_soglia_non_si_mappa_nulla(db_session):
    _prepara(db_session)
    for n in range(2):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()

    assert deduci_mappa_concessionari(db_session, soglia=3, ora=ORA) == 0
    assert db_session.query(SpoticarDealerMap).count() == 0


def test_la_passata_stretta_recupera_un_km_disallineato(db_session):
    _prepara(db_session)
    # Tre coppie gia' accoppiate fondano la mappa...
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    # ...e una quarta auto ha il chilometraggio aggiornato su un solo sito,
    # quindi la passata larga non la vede.
    _coppia(db_session, 9, km_as24=20000, km_sp=20300, accoppia=False)
    db_session.commit()

    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).filter_by(method="stretta").one()
    assert (m.spoticar_ref, m.listing_id) == ("sp9", "as9")
    assert m.confidence < 0.9


def test_la_passata_stretta_recupera_tassonomie_di_modello_incompatibili(db_session):
    # Il vero motivo per cui il controllo sul modello e' stato tolto: se
    # qualcuno lo rimettesse, questo test smetterebbe di passare.
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    db_session.add(
        Listing(
            id="as-220", brand="Mercedes", model="220", dealer_id=13456158,
            first_registration=dt.date(2024, 11, 1), mileage_km=5000, price=25000,
            url="https://autoscout24.it/as-220",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    db_session.add(
        SpoticarListing(
            ref="sp-classea", url="/x/sp-classea", brand="Mercedes", model="classe-a",
            dealer_geo_code="0000114856",
            first_registration=dt.date(2024, 11, 1), mileage_km=5100, price=25500,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).filter_by(spoticar_ref="sp-classea").one()
    assert m.listing_id == "as-220"


def test_la_passata_stretta_sospende_se_due_candidati_diventano_ambigui(db_session):
    # Stessa marca, stessa data di immatricolazione, km entro tolleranza:
    # senza il controllo sul modello i due annunci AutoScout24 diventano
    # entrambi compatibili con l'unico annuncio Spoticar. La regola "uno e
    # uno soltanto" deve sospendere, non scegliere a caso.
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    db_session.add(
        Listing(
            id="as-classea", brand="Mercedes", model="200", dealer_id=13456158,
            first_registration=dt.date(2024, 11, 1), mileage_km=5000, price=25000,
            url="https://autoscout24.it/as-classea",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    db_session.add(
        Listing(
            id="as-cla", brand="Mercedes", model="220", dealer_id=13456158,
            first_registration=dt.date(2024, 11, 1), mileage_km=5200, price=26000,
            url="https://autoscout24.it/as-cla",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    db_session.add(
        SpoticarListing(
            ref="sp-glc", url="/x/sp-glc", brand="Mercedes", model="glc",
            dealer_geo_code="0000114856",
            first_registration=dt.date(2024, 11, 1), mileage_km=5100, price=25500,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0
    assert db_session.query(SpoticarMatch).filter_by(spoticar_ref="sp-glc").count() == 0


def test_la_passata_stretta_sospende_ambiguita_incrociata_su_un_solo_lato(db_session):
    # Un'unica auto AutoScout24 e' compatibile con due annunci Spoticar
    # distinti: visto dal lato Spoticar ciascuno ha un solo candidato, ma
    # scegliere in base all'ordine di iterazione accoppierebbe a caso.
    # Deve restare sospesa da entrambe le parti (vedi compatibili_per_as).
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    db_session.add(
        Listing(
            id="as-unica", brand="Jeep", model="Avenger", dealer_id=13456158,
            first_registration=dt.date(2024, 12, 1), mileage_km=10000, price=19000,
            url="https://autoscout24.it/as-unica",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    for suffix, km in (("a", 9800), ("b", 10200)):
        db_session.add(
            SpoticarListing(
                ref=f"sp-dup{suffix}", url=f"/x/sp-dup{suffix}",
                brand="Jeep", model="Avenger",
                dealer_geo_code="0000114856",
                first_registration=dt.date(2024, 12, 1), mileage_km=km, price=19000,
                first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
                status="active", detail_scraped=False,
            )
        )
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0
    assert (
        db_session.query(SpoticarMatch).filter_by(listing_id="as-unica").count() == 0
    )


def test_la_passata_stretta_non_esce_dal_concessionario_mappato(db_session):
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    # Un'auto compatibile ma di un venditore diverso non deve essere presa.
    db_session.add(
        Listing(
            id="altrove", brand="Jeep", model="Avenger", dealer_id=None,
            first_registration=dt.date(2024, 10, 1), mileage_km=30300, price=18490,
            url="https://autoscout24.it/altrove",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    db_session.add(
        SpoticarListing(
            ref="spx", url="/x/spx", brand="Jeep", model="Avenger",
            dealer_geo_code="0000114856",
            first_registration=dt.date(2024, 10, 1), mileage_km=30000, price=18490,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0


def test_la_passata_stretta_non_riaccoppia_cio_che_e_gia_accoppiato(db_session):
    _prepara(db_session)
    # Km distanziati apposta (non piu' i ravvicinati 1000+n): con quella
    # spaziatura le tre coppie fondanti sono ambigue fra loro comunque, e il
    # test tornerebbe 0 anche togliendo del tutto la protezione sul gia'
    # accoppiato -- non proverebbe nulla. Qui invece sp0/as0 (idem sp1/as1,
    # sp2/as2) sarebbe l'unico candidato compatibile per l'altro se la
    # protezione mancasse, quindi il test si accorge davvero se sparisce.
    for n, km in enumerate((1000, 5000, 9000)):
        _coppia(db_session, n, km_as24=km, km_sp=km)
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0
    # Nessuna riga in piu' per una coppia gia' accoppiata dalla passata larga.
    assert db_session.query(SpoticarMatch).filter_by(
        spoticar_ref="sp0", listing_id="as0"
    ).count() == 1
