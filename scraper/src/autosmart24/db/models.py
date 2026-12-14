from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    Boolean, Date, DateTime, Float, ForeignKey, Integer, SmallInteger, String, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON


class Base(DeclarativeBase):
    pass


JSONVariant = JSONB().with_variant(JSON(), "sqlite")


class Dealer(Base):
    __tablename__ = "dealers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    ratings_stars: Mapped[float | None] = mapped_column(Float, nullable=True)
    ratings_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recommend_percentage: Mapped[int | None] = mapped_column(Integer, nullable=True)
    synced_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)


class Listing(Base):
    __tablename__ = "listings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    cross_reference_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    brand: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    model_group: Mapped[str | None] = mapped_column(String(128), nullable=True)
    variant: Mapped[str | None] = mapped_column(String(128), nullable=True)
    motor_type_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version_input: Mapped[str | None] = mapped_column(String(256), nullable=True)
    transmission: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fuel: Mapped[str | None] = mapped_column(String(64), nullable=True)

    first_registration: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    # Dalla scheda di dettaglio, quando il venditore li dichiara (circa un
    # annuncio su quattro): un'auto importata puo' essere costruita anni prima
    # della prima immatricolazione italiana. NULL vuol dire "non detto", non
    # "uguale all'immatricolazione".
    production_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    original_market: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mileage_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    power_kw: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # La BI riconosce le versioni sportive (i20 N, GR Yaris, Fiesta ST...) dalla
    # potenza: cambiare fonte o unita' di questo campo va concordato con loro
    # prima (messaggio BI del 19/10/2026).
    power_cv: Mapped[int | None] = mapped_column(Integer, nullable=True)
    displacement_ccm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    body_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    body_color: Mapped[str | None] = mapped_column(String(64), nullable=True)
    num_seats: Mapped[int | None] = mapped_column(Integer, nullable=True)
    num_doors: Mapped[int | None] = mapped_column(Integer, nullable=True)
    num_previous_owners: Mapped[int | None] = mapped_column(Integer, nullable=True)

    had_accident: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_full_service_history: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    gears: Mapped[int | None] = mapped_column(Integer, nullable=True)
    drive_train: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cylinders: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weight_kg: Mapped[int | None] = mapped_column(Integer, nullable=True)
    co2_emissions_g_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    fuel_consumption_combined: Mapped[float | None] = mapped_column(Float, nullable=True)
    fuel_consumption_urban: Mapped[float | None] = mapped_column(Float, nullable=True)
    fuel_consumption_extra_urban: Mapped[float | None] = mapped_column(Float, nullable=True)
    emission_class: Mapped[str | None] = mapped_column(String(32), nullable=True)
    upholstery: Mapped[str | None] = mapped_column(String(64), nullable=True)
    upholstery_color: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Paint: body_color holds the generic English name, these two the finish
    # and the manufacturer's own name for it.
    paint_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    body_color_original: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # The full option list as published, plus the nine an expert picked as
    # moving price. NULL everywhere means the detail page was never read --
    # unknown, not unequipped. See autosmart24.equipment.
    equipment: Mapped[list | None] = mapped_column(JSONVariant, nullable=True)
    has_sunroof: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_panoramic_roof: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_leather_interior: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_heated_seats: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_electric_seats: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_parking_camera: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_full_led_headlights: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_led_headlights: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_alloy_wheels: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_conditional_price: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    interaction_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    favorites_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_driver_suitable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    dealer_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("dealers.id"), nullable=True)

    seller_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seller_company_name: Mapped[str | None] = mapped_column(String(256), nullable=True)

    city: Mapped[str | None] = mapped_column(String(256), nullable=True)
    province: Mapped[str | None] = mapped_column(String(64), nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)

    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vat_exposed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    price_evaluation_category: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_evaluation_median: Mapped[int | None] = mapped_column(Integer, nullable=True)

    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    created_at_source: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)

    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_checked_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    # Chi ha cambiato lo stato, solo per il registro dei cambi di stato: il
    # trigger della migrazione 0019 lo copia in listing_status_history e lo
    # riporta a NULL. Si scrive con autosmart24.stato.cambia_stato.
    status_origin: Mapped[str | None] = mapped_column(String(48), nullable=True)
    # Why a listing left, when it left for a reason other than being sold.
    # NULL on everything else, so "sold" keeps meaning sold without a caller
    # having to remember a second condition.
    removal_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # When several seller identities publish the same car, the copies point at
    # one canonical listing. NULL means "this is the one to count".
    duplicate_of: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Per le vendite tolte perche' ripubblicate (removal_reason republished o
    # republished_late): l'id dell'annuncio che continua la stessa auto. La BI
    # ci fa partire il tempo di vendita dal primo annuncio della catena.
    republished_as: Mapped[str | None] = mapped_column(String(36), nullable=True)

    # Dove il sito ci ha mandati invece di rispondere: pagina di lista del
    # modello, o l'annuncio di un'altra auto sul nostro id riusato. Raccolto
    # per capire se predice "ritirato" invece di "venduto"; non ancora usato
    # per classificare.
    redirect_to: Mapped[str | None] = mapped_column(String(512), nullable=True)
    sold_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)

    detail_scraped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PriceHistory(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[str] = mapped_column(String(36), ForeignKey("listings.id"), nullable=False, index=True)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    # Il flag «Prezzo con condizioni» nel momento in cui questo prezzo e' stato
    # visto: distingue un ribasso vero da un prezzo diventato condizionato.
    # NULL sulle righe scritte prima del 08/10/2026 (migrazione 0016).
    is_conditional_price: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class ScrapeRun(Base):
    __tablename__ = "scrape_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    brand: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")

    listings_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_listings: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    price_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sold_detected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    phase: Mapped[str | None] = mapped_column(String(16), nullable=True)
    search_finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    search_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail_enriched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ScrapeEvent(Base):
    __tablename__ = "scrape_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("scrape_runs.id"), nullable=True, index=True)
    brand: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(String(2048), nullable=False)
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)


class BrandCatalog(Base):
    __tablename__ = "brand_catalog"

    make_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    synced_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)


class TrackedBrand(Base):
    __tablename__ = "tracked_brands"

    make_id: Mapped[int] = mapped_column(Integer, ForeignKey("brand_catalog.make_id"), primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    year_from_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule_day_of_week: Mapped[str | None] = mapped_column(String(3), nullable=True)
    schedule_hour: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    schedule_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)


class SpoticarDealer(Base):
    """Un punto vendita della rete Spoticar.

    La chiave e' il codice geografico che compare nell'URL
    (`/concessionari/sesto-san-giovanni-0000114856`) ed e' lo stesso che
    filtra la lista: `/trova-veicoli-usati/0000114856`. E' l'unico
    identificativo stabile che il sito espone.
    """

    __tablename__ = "spoticar_dealers"

    geo_code: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Quando le pagine di lista di QUESTO concessionario sono state lette
    # l'ultima volta (non quando il concessionario e' comparso o ricomparso
    # nella sitemap, che e' last_seen_at sopra). NULL per un concessionario
    # mai ancora visitato dal ciclo delle liste. Regge il round-robin del
    # tetto per giro (vedi TETTO_CONCESSIONARI_PER_GIRO in run_manager.py):
    # ordinare per questo campo, NULL prima di tutto, fa si' che ogni giro
    # riprenda da dove il precedente si era fermato senza un cursore a file
    # -- un cursore a file ha gia' causato un incidente vero in questo
    # progetto (2.356 auto saltate in silenzio), un timestamp non puo'
    # sviluppare lo stesso guasto.
    last_listed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class SpoticarListing(Base):
    """Un annuncio sul sito Spoticar.

    La chiave e' la referenza in coda all'URL (`...-1202504156`), non
    l'identificativo interno `vo_id`: la referenza compare anche nella scheda
    di dettaglio e nel codice annuncio (`IT_IT00EJS_1202504156`), quindi e'
    quella che regge il confronto fra pagine diverse.
    """

    __tablename__ = "spoticar_listings"

    ref: Mapped[str] = mapped_column(String(24), primary_key=True)
    vo_id: Mapped[str | None] = mapped_column(String(24), nullable=True)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    dealer_geo_code: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("spoticar_dealers.geo_code"), nullable=True, index=True
    )

    brand: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[str | None] = mapped_column(String(256), nullable=True)
    first_registration: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    mileage_km: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fuel: Mapped[str | None] = mapped_column(String(64), nullable=True)
    gearbox: Mapped[str | None] = mapped_column(String(64), nullable=True)
    warranty: Mapped[str | None] = mapped_column(String(128), nullable=True)
    monthly_payment: Mapped[int | None] = mapped_column(Integer, nullable=True)

    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_checked_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active", index=True)
    disappeared_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    detail_scraped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # 32 e non 16: misurato il 05/09/2026, per alcune auto il sito non mette
    # una targa in questo campo ma un codice interno di stock da 17 caratteri
    # (es. "A1000000002403616", replicato anche nel telaio). Con varchar(16)
    # l'intero giro moriva sul commit della coda di dettaglio, portandosi
    # dietro anche l'accoppiamento che non c'entrava nulla.
    plate: Mapped[str | None] = mapped_column(String(32), nullable=True)
    vin_partial: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Non e' un doppione di `first_registration` qui sopra: quella e' il mese
    # dichiarato nella scheda di lista ("05-2024"), normalizzato al primo del
    # mese perche' il giorno il sito non lo pubblica li'. Questa e' la data
    # esatta, giorno compreso, che compare solo nella scheda di dettaglio. Il
    # confronto con AutoScout24 usa `first_registration` (l'altro sito da'
    # anch'esso il mese); `registration_date` serve a distinguere due auto
    # altrimenti identiche, non a fare da chiave.
    registration_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    body_color: Mapped[str | None] = mapped_column(String(64), nullable=True)
    co2_emissions_g_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    origin: Mapped[str | None] = mapped_column(String(64), nullable=True)
    equipment: Mapped[list | None] = mapped_column(JSONVariant, nullable=True)


class SpoticarPriceHistory(Base):
    """Una riga alla prima comparsa e una a ogni variazione.

    Tenuta separata da `price_history`, che e' quella di AutoScout24: i due
    siti vanno confrontati, quindi i loro storici non si mescolano.
    """

    __tablename__ = "spoticar_price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ref: Mapped[str] = mapped_column(
        String(24), ForeignKey("spoticar_listings.ref"), nullable=False, index=True
    )
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)


class SpoticarMatch(Base):
    """L'accoppiamento fra un annuncio Spoticar e uno AutoScout24.

    `method` dice quale passata l'ha prodotto e `confidence` quanto vale, cosi'
    l'analisi puo' misurare se la passata stretta serve davvero invece di
    doverlo decidere a priori.
    """

    __tablename__ = "spoticar_matches"
    # Una coppia (annuncio Spoticar, annuncio AutoScout24) puo' comparire una
    # volta sola. Non basta a garantire l'invariante vero -- "al massimo un
    # accoppiamento in corso per ogni ref e per ogni listing_id", che vive nel
    # codice di accoppiamento.py perche' dipende da broken_at e superseded_at -- ma chiude per
    # sempre la classe di difetti in cui la stessa coppia viene scritta due
    # volte: se un domani ricapita, il commit esplode invece di raddoppiare in
    # silenzio ogni differenza di prezzo che riguarda quell'auto.
    __table_args__ = (
        UniqueConstraint("spoticar_ref", "listing_id", name="uq_spoticar_matches_coppia"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    spoticar_ref: Mapped[str] = mapped_column(
        String(24), ForeignKey("spoticar_listings.ref"), nullable=False, index=True
    )
    listing_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("listings.id"), nullable=False, index=True
    )
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    first_matched_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    last_confirmed_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
    # Smentita: l'evidenza dice che non erano la stessa auto. Da escludere.
    broken_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    # Conclusa: erano la stessa auto, poi uno dei due annunci e' finito e un
    # altro ne ha preso il posto. E' un dato, non un errore -- vedi 0015.
    superseded_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class SpoticarDealerMap(Base):
    """Quale concessionario Spoticar corrisponde a quale venditore AutoScout24.

    Dedotta dagli accoppiamenti, non dichiarata: i nomi non coincidono sempre,
    e i concessionari che su AutoScout24 non citano Spoticar sono proprio
    quelli che vogliamo scoprire.
    """

    __tablename__ = "spoticar_dealer_map"

    geo_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("spoticar_dealers.geo_code"), primary_key=True
    )
    dealer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dealers.id"), primary_key=True
    )
    match_count: Mapped[int] = mapped_column(Integer, nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    derived_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False)
