import datetime as dt

from autosmart24.db.models import SpoticarDealer, SpoticarListing
from autosmart24.spoticar.dettaglio import SchedaDettaglio
from autosmart24.spoticar.run_manager import annunci_da_arricchire, applica_dettaglio

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _annuncio(session, ref, *, detail_scraped=False, status="active"):
    session.add(
        SpoticarListing(
            ref=ref, url=f"/x/{ref}", brand="Renault",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status=status, detail_scraped=detail_scraped,
        )
    )


def test_la_coda_contiene_solo_i_mai_arricchiti_e_attivi(db_session):
    _annuncio(db_session, "1")
    _annuncio(db_session, "2", detail_scraped=True)
    _annuncio(db_session, "3", status="disappeared")
    db_session.commit()

    assert annunci_da_arricchire(db_session) == ["1"]


def test_il_tetto_limita_la_coda(db_session):
    for i in range(10):
        _annuncio(db_session, f"ref{i:02d}")
    db_session.commit()

    assert len(annunci_da_arricchire(db_session, tetto=4)) == 4


def test_applicare_il_dettaglio_riempie_i_campi_e_chiude_la_coda(db_session):
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(
            ref="1202504156", plate="GV657CT", vin_partial="VF1......72646226",
            registration_date=dt.date(2024, 5, 7), body_color="arancione",
            co2_emissions_g_km=121, origin="Aziendale",
            equipment=["climatizzatore", "abs"],
            dealer_geo_code="0000114856", dealer_name="Spoticar Sesto",
            dealer_city="sesto san giovanni", dealer_zip="20099",
        ),
        ora=ORA,
    )
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.plate == "GV657CT"
    assert riga.registration_date == dt.date(2024, 5, 7)
    assert riga.equipment == ["climatizzatore", "abs"]
    assert riga.detail_scraped is True
    # Fuori dalla coda al giro successivo: e' cio' che rende il costo a regime
    # pari ai soli arrivi nuovi.
    assert annunci_da_arricchire(db_session) == []


def test_un_dettaglio_vuoto_non_marca_larricchimento_come_fatto(db_session):
    # Se la pagina non risponde come previsto, segnare `detail_scraped` la
    # toglierebbe dalla coda per sempre lasciando i campi vuoti: e' il modo in
    # cui un buco diventa permanente e invisibile.
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(db_session, "1202504156", SchedaDettaglio(), ora=ORA)
    db_session.commit()

    assert db_session.get(SpoticarListing, "1202504156").detail_scraped is False
    assert annunci_da_arricchire(db_session) == ["1202504156"]


def test_un_dettaglio_parziale_con_co2_zero_viene_comunque_applicato(db_session):
    # Le elettriche hanno vehicleCO2 = 0, un valore falsy in Python. Un
    # controllo scritto con `or` (0 or vecchio_valore) lo scarterebbe in
    # silenzio: il guardiano dei dettagli vuoti non deve confondersi con
    # questo caso, ne' la scrittura del campo deve perdere lo zero.
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(ref="1202504156", plate="AB123CD", co2_emissions_g_km=0),
        ora=ORA,
    )
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.detail_scraped is True
    assert riga.co2_emissions_g_km == 0


def test_solo_lidentita_del_concessionario_non_marca_larricchimento_come_fatto(db_session):
    # dealer_name/dealer_city/dealer_zip non sono colonne di SpoticarListing
    # (solo dealer_geo_code lo e'): se il guardiano li conta come "dato vero"
    # mentre applica_dettaglio non li scrive da nessuna parte, una pagina che
    # restituisce solo l'identita' del concessionario chiude la coda con
    # tutti i campi veicolo ancora vuoti -- lo stesso buco per cui questo
    # task esiste, solo piu' stretto.
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(
            dealer_name="Spoticar Sesto",
            dealer_city="sesto san giovanni",
            dealer_zip="20099",
        ),
        ora=ORA,
    )
    db_session.commit()

    assert db_session.get(SpoticarListing, "1202504156").detail_scraped is False
    assert annunci_da_arricchire(db_session) == ["1202504156"]


def test_un_geo_code_sconosciuto_non_viene_scritto(db_session):
    # dealer_geo_code e' una chiave esterna verso spoticar_dealers. Su
    # Postgres un codice sconosciuto fa fallire l'INSERT e si porta dietro
    # l'intero batch di dettagli del giro; su SQLite le chiavi esterne non
    # sono applicate, quindi nessun test potrebbe accorgersene guardando il
    # database. Il controllo deve stare nel codice, non nello schema.
    _annuncio(db_session, "1202504156")
    db_session.commit()

    arricchito = applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(plate="AB123CD", dealer_geo_code="0000000000"),
        ora=ORA,
    )
    db_session.commit()

    riga = db_session.get(SpoticarListing, "1202504156")
    assert arricchito is True
    assert riga.plate == "AB123CD"
    assert riga.dealer_geo_code is None, "un geo code inesistente e' stato scritto"


def test_un_geo_code_noto_viene_scritto(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856", name="Spoticar Sesto", url="/c/x",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(plate="AB123CD", dealer_geo_code="0000114856"),
        ora=ORA,
    )
    db_session.commit()

    assert db_session.get(SpoticarListing, "1202504156").dealer_geo_code == "0000114856"


def test_il_dettaglio_riempie_il_concessionario_ancora_privo_di_anagrafica(db_session):
    # Nome, citta' e CAP arrivano gratis dal dataLayer di qualunque scheda di
    # dettaglio (edealerName/City/PostalCode): con il roster che ora viene
    # dalla sola sitemap (vedi aggiorna_rete), un concessionario nasce senza
    # questi tre campi e li riceve dalla prima scheda di dettaglio che lo
    # nomina, invece che da una richiesta dedicata alla sua pagina.
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856", url="/concessionari/x-0000114856",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(
            plate="AB123CD", dealer_geo_code="0000114856",
            dealer_name="Spoticar Sesto", dealer_city="sesto san giovanni",
            dealer_zip="20099",
        ),
        ora=ORA,
    )
    db_session.commit()

    concessionario = db_session.get(SpoticarDealer, "0000114856")
    assert concessionario.name == "Spoticar Sesto"
    assert concessionario.city == "sesto san giovanni"
    assert concessionario.zip_code == "20099"


def test_il_dettaglio_non_sovrascrive_lanagrafica_gia_nota(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856", name="Nome Originale",
            url="/concessionari/x-0000114856",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(
            plate="AB123CD", dealer_geo_code="0000114856",
            dealer_name="Nome Diverso",
        ),
        ora=ORA,
    )
    db_session.commit()

    assert db_session.get(SpoticarDealer, "0000114856").name == "Nome Originale"


def test_un_geo_code_sconosciuto_da_solo_non_e_una_prova(db_session):
    # Il guardiano del dettaglio vuoto e il percorso di scrittura devono
    # guardare gli stessi campi. dealer_geo_code si scrive solo se il codice
    # esiste in spoticar_dealers: un codice sconosciuto e' quindi un campo che
    # la scrittura scarta, e accettarlo come prova chiuderebbe la coda su un
    # annuncio con ogni campo veicolo vuoto -- per sempre, e in silenzio.
    _annuncio(db_session, "1202504156")
    db_session.commit()

    arricchito = applica_dettaglio(
        db_session,
        "1202504156",
        SchedaDettaglio(dealer_geo_code="0000000000"),
        ora=ORA,
    )
    db_session.commit()

    assert arricchito is False
    assert db_session.get(SpoticarListing, "1202504156").detail_scraped is False
    assert annunci_da_arricchire(db_session) == ["1202504156"]


def test_il_dettaglio_riempie_anche_le_coordinate_del_concessionario(db_session):
    # Il "rivolo" di venti pagine di concessionario a giro esisteva solo per
    # queste due colonne. Le coordinate stanno nella scheda di dettaglio (nel
    # blocco Drupal da cui si legge gia' voRefbase), quindi arrivano dallo
    # stesso percorso di nome, citta' e CAP e quelle richieste non servono.
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856", url="/concessionari/x-0000114856",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session, "1202504156",
        SchedaDettaglio(
            plate="AB123CD", dealer_geo_code="0000114856",
            dealer_latitude=45.5319031, dealer_longitude=9.220013,
        ),
        ora=ORA,
    )
    db_session.commit()

    concessionario = db_session.get(SpoticarDealer, "0000114856")
    assert concessionario.latitude == 45.5319031
    assert concessionario.longitude == 9.220013


def test_una_coordinata_assente_non_azzera_ne_conta_come_geolocalizzazione(db_session):
    # Il difetto vero del rivolo che questo percorso sostituisce: assegnava
    # `latitude` incondizionatamente e contava il concessionario come
    # geolocalizzato anche quando il valore era None. Un concessionario la cui
    # pagina non si leggeva restava senza coordinate, quindi tornava in testa
    # alla coda al giro dopo, all'infinito, mentre il giro riferiva di averlo
    # sistemato. Qui non si scrive nulla se manca anche una sola delle due:
    # mezza coppia e' un punto sbagliato sulla mappa, non un dato parziale.
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856", url="/concessionari/x-0000114856",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
        )
    )
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session, "1202504156",
        SchedaDettaglio(
            plate="AB123CD", dealer_geo_code="0000114856",
            dealer_latitude=45.53, dealer_longitude=None,
        ),
        ora=ORA,
    )
    db_session.commit()

    concessionario = db_session.get(SpoticarDealer, "0000114856")
    assert concessionario.latitude is None
    assert concessionario.longitude is None


def test_il_dettaglio_non_sovrascrive_coordinate_gia_note(db_session):
    db_session.add(
        SpoticarDealer(
            geo_code="0000114856", url="/concessionari/x-0000114856",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
            latitude=45.0, longitude=9.0,
        )
    )
    _annuncio(db_session, "1202504156")
    db_session.commit()

    applica_dettaglio(
        db_session, "1202504156",
        SchedaDettaglio(
            plate="AB123CD", dealer_geo_code="0000114856",
            dealer_latitude=1.0, dealer_longitude=2.0,
        ),
        ora=ORA,
    )
    db_session.commit()

    concessionario = db_session.get(SpoticarDealer, "0000114856")
    assert concessionario.latitude == 45.0
    assert concessionario.longitude == 9.0
