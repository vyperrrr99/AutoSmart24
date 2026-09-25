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


def _mappa_diretta(session, geo_code, dealer_id):
    """Una riga di mappa confermata, scritta a mano.

    Serve a costruire la forma "piu' geo sullo stesso venditore" senza dover
    prima fabbricare tre accoppiamenti per ciascun geo: la mappa e' un dato in
    ingresso della passata stretta, e qui e' quello che si vuole controllare.
    """
    session.add(
        SpoticarDealerMap(
            geo_code=geo_code, dealer_id=dealer_id,
            match_count=3, confirmed=True, derived_at=ORA,
        )
    )


def test_la_stretta_e_ambigua_fra_due_geo_dello_stesso_venditore(db_session):
    # La forma normale di una rete: due punti vendita Spoticar con codice
    # geografico diverso che su AutoScout24 pubblicano sotto la stessa ragione
    # sociale, cioe' lo stesso dealer_id. La chiave primaria di
    # SpoticarDealerMap e' (geo_code, dealer_id) e deduci_mappa_concessionari
    # non impone "un solo geo per venditore", quindi questa e' una mappa
    # legittima, non un caso limite.
    #
    # Un'unica auto AutoScout24 di quel venditore e' compatibile con un
    # annuncio in ciascuno dei due geo. Calcolando la compatibilita' dentro il
    # ciclo sulle coppie della mappa, ogni iterazione vede un solo candidato
    # per lato e accoppia: quale dei due vince dipende solo dall'ordine di
    # iterazione. Deve restare sospesa.
    db_session.add(Dealer(id=13456158, company_name="Rete Unica", synced_at=ORA))
    for geo in ("0000111111", "0000222222"):
        db_session.add(
            SpoticarDealer(
                geo_code=geo, name="Rete Unica", url=f"/c/{geo}",
                first_seen_at=ORA, last_seen_at=ORA, active=True,
            )
        )
        _mappa_diretta(db_session, geo, 13456158)
    db_session.add(
        Listing(
            id="as-conteso", brand="Jeep", model="Avenger", dealer_id=13456158,
            first_registration=dt.date(2024, 12, 1), mileage_km=10000, price=19000,
            url="https://autoscout24.it/as-conteso",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    for ref, geo, km in (("sp-uno", "0000111111", 9900), ("sp-due", "0000222222", 10100)):
        db_session.add(
            SpoticarListing(
                ref=ref, url=f"/x/{ref}", brand="Jeep", model="Avenger",
                dealer_geo_code=geo,
                first_registration=dt.date(2024, 12, 1), mileage_km=km, price=19000,
                first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
                status="active", detail_scraped=False,
            )
        )
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 0
    assert db_session.query(SpoticarMatch).count() == 0


def test_un_accoppiamento_rotto_non_conta_e_non_blocca(db_session):
    # Con la rottura degli accoppiamenti contraddittori, `broken_at` viene
    # finalmente scritto: la sua gestione smette di essere teorica. Una riga
    # rotta non deve contare nella mappa, non deve tenere occupato nessuno dei
    # due lati, e -- per via del vincolo di unicita' sulla coppia -- se torna
    # a essere l'unica compatibile va riattivata, non riscritta.
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    _coppia(db_session, 9, km_as24=20000, km_sp=20300, accoppia=False)
    db_session.add(
        SpoticarMatch(
            spoticar_ref="sp9", listing_id="as9", method="stretta", confidence=0.7,
            first_matched_at=ORA - dt.timedelta(days=5),
            last_confirmed_at=ORA - dt.timedelta(days=5),
            broken_at=ORA - dt.timedelta(days=1),
        )
    )
    db_session.commit()

    # Quattro righe a database, ma una e' rotta: la mappa ne conta tre.
    assert deduci_mappa_concessionari(db_session, soglia=4, ora=ORA) == 0
    assert deduci_mappa_concessionari(db_session, soglia=3, ora=ORA) == 1
    db_session.commit()

    # sp9/as9 tornano candidati: la riga rotta non li tiene occupati.
    passata_stretta(db_session, tolleranza_km=500, ora=ORA)
    db_session.commit()

    righe = db_session.query(SpoticarMatch).filter_by(
        spoticar_ref="sp9", listing_id="as9"
    ).all()
    assert len(righe) == 1, "la coppia rotta e' stata riscritta invece che riattivata"
    assert righe[0].broken_at is None
    assert righe[0].last_confirmed_at == ORA
    assert righe[0].first_matched_at == ORA - dt.timedelta(days=5)


def test_la_passata_stretta_ignora_le_copie_autoscout(db_session):
    # Senza il filtro su duplicate_of l'originale e la sua copia sono due
    # candidati compatibili, e la coppia resta sospesa per un'ambiguita' che
    # non esiste: e' la stessa auto pubblicata due volte dallo stesso venditore.
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    _coppia(db_session, 9, km_as24=20000, km_sp=20300, accoppia=False)
    db_session.add(
        Listing(
            id="as9-copia", brand="Jeep", model="Avenger", dealer_id=13456158,
            first_registration=dt.date(2024, 10, 1), mileage_km=20000, price=18490,
            url="https://autoscout24.it/as9-copia", duplicate_of="as9",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).filter_by(method="stretta").one()
    assert m.listing_id == "as9"


def test_una_coppia_conclusa_non_blocca_la_passata_stretta(db_session):
    # sp9 era accoppiata a un annuncio ormai venduto: la coppia e' conclusa,
    # quindi sp9 torna libera di accoppiarsi alla ripubblicazione.
    _prepara(db_session)
    for n in range(3):
        _coppia(db_session, n, km_as24=1000 + n, km_sp=1000 + n)
    _coppia(db_session, 9, km_as24=20000, km_sp=20300, accoppia=False)
    db_session.add(
        Listing(
            id="as9-venduta", brand="Jeep", model="Avenger", dealer_id=13456158,
            first_registration=dt.date(2024, 10, 1), mileage_km=20100, price=18490,
            url="https://autoscout24.it/as9-venduta",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="sold", detail_scraped=True,
        )
    )
    db_session.add(
        SpoticarMatch(
            spoticar_ref="sp9", listing_id="as9-venduta", method="larga",
            confidence=0.9, first_matched_at=ORA - dt.timedelta(days=9),
            last_confirmed_at=ORA - dt.timedelta(days=2),
            superseded_at=ORA - dt.timedelta(days=1),
        )
    )
    db_session.commit()
    deduci_mappa_concessionari(db_session, soglia=3, ora=ORA)
    db_session.commit()

    assert passata_stretta(db_session, tolleranza_km=500, ora=ORA) == 1
    nuova = db_session.query(SpoticarMatch).filter_by(listing_id="as9").one()
    assert nuova.spoticar_ref == "sp9"
