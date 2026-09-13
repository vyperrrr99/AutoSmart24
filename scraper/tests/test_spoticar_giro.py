import datetime as dt

import httpx
import respx

from autosmart24.db.models import SpoticarDealer, SpoticarListing
from autosmart24.spoticar.client import BASE_URL, make_spoticar_client
from autosmart24.spoticar import run_manager
from autosmart24.spoticar.run_manager import (
    DETTAGLIO_PER_GIRO, tetto_da_ambiente, MARCHE_MINIME, PAUSA_DOPO_BLOCCO_SECONDI,
    PERCORSO_RICERCA, TETTO_CONCESSIONARI_PER_GIRO, InterruttoreBlocchi,
    esegui_giro,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)

# La pagina di un concessionario NON porta il pannello marche che serve a
# separare marca e modello: quello si legge una volta a giro dalla ricerca
# globale (vedi FACCETTE). Il pannello di un concessionario elenca solo le
# marche che quel concessionario tiene in stock -- 17 contro 49 sul fixture
# reale -- quindi prenderlo da qui lascerebbe senza separazione ogni marca
# che il primo concessionario del giro non vende.
PAGINA = """
<html><body>
<script>{"count":2}</script>
<div class="vehicle-card   " data-vo-id="900001">
  <a href="/trova-veicoli-usati/renault-clio-1202504156"></a>
  <h3>Renault Clio<span class="car-version"> 1.0 SCE </span></h3>
  <span class="tag">63 436 km</span><span class="tag">Benzina</span>
  <span class="tag">05-2024</span><span class="tag">Manuale</span>
  <span class="price-value">12 900 EUR</span>
</div>
</body></html>
"""

# Una scheda di una marca che il pannello mutilato NON dichiara: serve a
# rendere visibile il danno se quel pannello viene accettato.
PAGINA_GOLF = """
<html><body>
<script>{"count":1}</script>
<div class="vehicle-card   " data-vo-id="900002">
  <a href="/trova-veicoli-usati/volkswagen-golf-1202504157"></a>
  <h3>Volkswagen Golf<span class="car-version"> 1.5 TSI </span></h3>
  <span class="tag">10 000 km</span><span class="tag">Benzina</span>
  <span class="tag">05-2024</span><span class="tag">Manuale</span>
  <span class="price-value">22 900 EUR</span>
</div>
</body></html>
"""

VUOTA = '<html><body><script>{"count":2}</script></body></html>'

def _faccetta(etichetta, gruppo="brand"):
    """Una faccetta nella forma reale del sito: il gruppo si riconosce dal
    name dell'input, non dall'etichetta in maiuscolo (lo sono anche i modelli,
    e anche "AUTOMATICO" e "SUV")."""
    return (
        f'<label class="filter-option {gruppo}-container-filter">'
        f'<input type="checkbox" name="{gruppo}" value="{etichetta.lower()}" '
        f'class="checkbox-filter">'
        f'<div class="new-checkbox-filter">'
        f'<span class="option-label">{etichetta}</span>'
        f'<span class="option-new-count">(1)</span></div></label>'
    )


def _pannello(marche, totale=16198):
    # Il pannello vero dichiara anche il totale del sito (misurato il
    # 05/09/2026: 16.198). Serve alla guardia sulle pagine non filtrate: senza
    # totale quella guardia si disattiva, prudentemente, e un test che non lo
    # dichiarasse la lascerebbe non verificata.
    return (
        "<html><body>"
        + f'<script>{{"count":{totale}}}</script>'
        + "".join(_faccetta(m) for m in marche)
        + _faccetta("CLIO", "model")
        + "</body></html>"
    )


# Il pannello della ricerca globale. Deve dichiarare almeno MARCHE_MINIME
# marche per essere creduto: la ricerca globale vera ne dichiara 49, e un
# pannello molto piu' corto e' rotto, non piu' piccolo.
FACCETTE = _pannello(["RENAULT"] + [f"MARCA{i:02d}" for i in range(1, MARCHE_MINIME)])

# Un pannello mutilato: un 200 che passa i controlli ma porta cinque marche su
# quarantanove.
FACCETTE_CORTE = _pannello(["RENAULT", "FIAT", "OPEL", "JEEP", "PEUGEOT"])

# Una scheda di dettaglio riconoscibile: basta il CO2 nel dataLayer perche'
# _dettaglio_vuoto la accetti.
DETTAGLIO = (
    '<html><body><script>var dataLayer = [{"vehicleCO2":"121"}];</script>'
    "</body></html>"
)


def _rotta_faccette():
    """Va registrata in ogni test che chiama esegui_giro: senza pannello,
    la fase delle liste viene saltata apposta (riscriverebbe marca e modello
    di tutto l'archivio con il titolo intero)."""
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(200, text=FACCETTE)
    )


def _istantaneo():
    return make_spoticar_client(min_delay_seconds=0, max_delay_seconds=0, sleep_fn=lambda _: None)


def _concessionario(session, geo="0000114856", *, last_listed_at=None):
    session.add(
        SpoticarDealer(
            geo_code=geo, name="Spoticar Sesto", url=f"/concessionari/x-{geo}",
            first_seen_at=ORA, last_seen_at=ORA, active=True,
            last_listed_at=last_listed_at,
        )
    )


def _annuncio_preesistente(session, ref, geo):
    """Un annuncio gia' attivo, non toccato dai mock di lista di questo
    concessionario. Serve a verificare che un concessionario non raggiunto
    (bloccato o in errore) non trascini nella sparizione cio' che era attivo
    prima del giro: non guardarlo non e' una prova che non ci sia piu'."""
    session.add(
        SpoticarListing(
            ref=ref, url=f"/trova-veicoli-usati/vecchio-annuncio-{ref}",
            dealer_geo_code=geo, status="active",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            detail_scraped=True,
        )
    )


@respx.mock
def test_il_giro_legge_le_liste_e_si_ferma_al_conteggio_dichiarato(db_session):
    _concessionario(db_session)
    db_session.commit()
    _rotta_faccette()
    # La rotta con query va registrata PRIMA di quella senza: respx sceglie la
    # prima rotta che accetta la richiesta, e una rotta senza vincoli sulla
    # query ne accetta qualunque, query compresa. Registrata dopo, non
    # interferisce mai; registrata prima, inghiotte anche le richieste con
    # ?page=2 e il giro rilegge la pagina 1 all'infinito (fino al tetto pagine,
    # che sembra un blocco del codice ma e' un difetto del test).
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.concessionari == 1
    # Una pagina sola: la prima dichiara il conteggio, e con una manciata di
    # auto non c'e' una seconda pagina da chiedere. Non si aspetta piu' una
    # pagina vuota per fermarsi -- misurato il 05/09/2026, il sito non ne
    # manda: oltre l'ultima pagina rende di nuovo l'ultima disponibile.
    assert esito.pagine == 1
    assert esito.nuovi == 1
    riga = db_session.get(SpoticarListing, "1202504156")
    # La separazione viene dal pannello globale: la pagina del concessionario
    # non ne porta uno. Prendendo le marche dalle pagine dei concessionari,
    # qui brand sarebbe "Renault Clio" e model None.
    assert riga.brand == "Renault"
    assert riga.model == "Clio"


@respx.mock
def test_una_pagina_ripetuta_non_fa_macinare_il_ciclo(db_session):
    # Il difetto vero del 05/09/2026, che nessun test coglieva perche' tutti
    # simulavano una pagina vuota che il sito non manda mai. Su un
    # concessionario con poche auto, ?page=2, ?page=3 e perfino ?page=30
    # restituiscono le stesse identiche schede della prima. Senza una guardia
    # il ciclo arriva al tetto di 60 pagine: dieci minuti per concessionario,
    # rileggendo sempre le stesse auto.
    #
    # Qui il conteggio dichiarato e' tolto apposta, cosi' il test verifica la
    # SECONDA rete di sicurezza -- "nessuna referenza nuova" -- e non la prima.
    _concessionario(db_session)
    db_session.commit()
    _rotta_faccette()
    senza_conteggio = PAGINA.replace('"count":2', '"conteggio_assente":0')
    respx.get(url__regex=rf"{BASE_URL}/trova-veicoli-usati/0000114856.*").mock(
        return_value=httpx.Response(200, text=senza_conteggio)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    # Due: la prima porta le schede, la seconda le ripete e fa uscire. Non 60.
    assert esito.pagine == 2, "il ciclo deve accorgersi che la pagina si ripete"
    assert esito.nuovi == 1


@respx.mock
def test_una_pagina_non_filtrata_viene_saltata(db_session):
    # Misurato il 05/09/2026: la pagina di DS STORE AREZZO (0000060183) porta
    # il nome del concessionario ma dichiara 16.462 auto -- il catalogo
    # nazionale -- mentre DS STORE BRESCIA ne dichiara 5. Verosimilmente
    # succede ai concessionari senza stock proprio.
    #
    # Senza guardia leggevamo 60 pagine (il tetto) e attribuivamo 712 auto
    # altrui a quel venditore: non lentezza, dati sbagliati. Il confronto e'
    # con il totale del sito e non con una soglia inventata -- il
    # concessionario piu' grande della rete ha 66 auto, lo 0,4% del totale.
    _concessionario(db_session)
    db_session.commit()
    _rotta_faccette()
    non_filtrata = PAGINA.replace('"count":2', '"count":16462')
    respx.get(url__regex=rf"{BASE_URL}/trova-veicoli-usati/0000114856.*").mock(
        return_value=httpx.Response(200, text=non_filtrata)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.senza_filtro == 1
    assert esito.nuovi == 0, "nessuna auto altrui attribuita a questo concessionario"
    assert esito.pagine == 1, "una pagina sola: ci si accorge subito e si passa oltre"
    assert db_session.query(SpoticarListing).count() == 0


@respx.mock
def test_un_concessionario_bloccato_non_ferma_gli_altri(db_session):
    # La lezione del pool che svuota la coda: un guasto su un elemento non
    # deve costare l'intero giro.
    _concessionario(db_session, "0000000001")
    _concessionario(db_session, "0000114856")
    # Un annuncio gia' presente per il concessionario bloccato: il giro non
    # lo vede nemmeno una volta (la prima richiesta e' gia' un 403), quindi
    # non deve finire fra gli spariti -- non averlo guardato non e' una prova
    # che non ci sia piu'.
    _annuncio_preesistente(db_session, "800001", "0000000001")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    pause = []
    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        sleep_fn=lambda secondi: pause.append(secondi),
    )
    db_session.commit()

    assert esito.bloccati == 1
    assert esito.falliti == 0
    assert esito.concessionari == 1
    assert esito.nuovi == 1
    # Un blocco isolato (sotto la soglia di default) non deve fermare il
    # giro: attende e prosegue con gli altri concessionari.
    assert esito.interrotto_da_blocchi is False
    assert pause == [PAUSA_DOPO_BLOCCO_SECONDI], (
        "un blocco isolato deve passare per il punto di attesa una volta sola: "
        "il valore oggi e' zero (il ricambio del client scioglie il blocco "
        "all'istante, misurato il 05/09/2026) ma il percorso deve restare, "
        "perche' e' li' che si rimetterebbe un'attesa se servisse"
    )
    # Il concessionario bloccato non deve comparire come se fosse stato letto
    # con successo: solo quello raggiungibile conta come "visto".
    assert db_session.get(SpoticarListing, "1202504156") is not None
    # L'annuncio del concessionario bloccato resta attivo: il blocco non e'
    # una prova di sparizione.
    vecchio = db_session.get(SpoticarListing, "800001")
    assert vecchio.status == "active"
    assert vecchio.disappeared_at is None


@respx.mock
def test_linterruttore_si_apre_dopo_blocchi_consecutivi_sul_ciclo_di_lista(db_session):
    # L'incidente del 05/09/2026: un blocco presto nel ciclo, poi altri 685
    # concessionari tentati e falliti uno per uno per 66 minuti. Con
    # l'interruttore, il giro deve fermarsi da solo dopo pochi blocchi di
    # fila invece di arrivare in fondo alla lista.
    _concessionario(db_session, "0000000001")
    _concessionario(db_session, "0000000002")
    _concessionario(db_session, "0000000003")
    db_session.commit()
    _rotta_faccette()
    for geo in ("0000000001", "0000000002"):
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}").mock(
            return_value=httpx.Response(403, text="Access Denied")
        )
    terza_rotta = respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000003").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    pause = []

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        breaker=InterruttoreBlocchi(soglia=2),
        sleep_fn=lambda secondi: pause.append(secondi),
    )
    db_session.commit()

    assert esito.bloccati == 2
    assert esito.concessionari == 0
    assert esito.interrotto_da_blocchi is True
    assert terza_rotta.called is False, "il terzo concessionario non doveva essere contattato"
    # Il primo blocco (sotto soglia) guadagna una pausa; il secondo e' la
    # transizione che apre l'interruttore e ferma tutto subito, senza pausa.
    # Una sola attesa, non una per richiesta fallita. Vedi il commento sopra
    # sul perche' il valore sia zero.
    assert pause == [PAUSA_DOPO_BLOCCO_SECONDI]


@respx.mock
def test_linterruttore_aperto_salta_anche_la_coda_di_dettaglio(db_session):
    # "Fermare la fase corrente" per il giro Spoticar vuol dire fermare TUTTA
    # la rete di esegui_giro, non solo il ciclo che ha incontrato il blocco:
    # se la coda di dettaglio partisse comunque, macinerebbe le stesse
    # richieste bloccate che l'interruttore esiste per evitare.
    _concessionario(db_session, "0000000001")
    _concessionario(db_session, "0000000002")
    db_session.add(
        SpoticarListing(
            ref="900000", url="/trova-veicoli-usati/auto-900000",
            status="active", detail_scraped=False,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
        )
    )
    db_session.commit()
    _rotta_faccette()
    for geo in ("0000000001", "0000000002"):
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}").mock(
            return_value=httpx.Response(403, text="Access Denied")
        )
    dettaglio_rotta = respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-900000").mock(
        return_value=httpx.Response(200, text=DETTAGLIO)
    )

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA,
        breaker=InterruttoreBlocchi(soglia=2), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert esito.arricchiti == 0
    assert dettaglio_rotta.called is False, "la coda di dettaglio non doveva partire"
    assert db_session.get(SpoticarListing, "900000").detail_scraped is False


@respx.mock
def test_linterruttore_si_apre_anche_nel_ciclo_delle_sparizioni(db_session):
    # conferma_sparizione assorbe da sola il BlockedError: senza passargli il
    # breaker condiviso, un blocco qui non fermerebbe mai il giro, anche se
    # sistemico -- vedi il commento su conferma_sparizione.
    _concessionario(db_session, "0000114856")
    _concessionario(db_session, "0000999999")
    _annuncio_preesistente(db_session, "800001", "0000114856")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/vecchio-annuncio-800001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    seconda_rotta = respx.get(f"{BASE_URL}/trova-veicoli-usati/0000999999").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        breaker=InterruttoreBlocchi(soglia=1), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert esito.concessionari == 1, "il primo concessionario e' stato comunque processato prima dello scatto"
    assert esito.spariti == 0
    assert seconda_rotta.called is False, "il secondo concessionario non doveva essere contattato"
    riga = db_session.get(SpoticarListing, "800001")
    assert riga.status == "active"


@respx.mock
def test_un_concessionario_con_errore_del_server_non_ferma_gli_altri(db_session):
    # client.get() alza BlockedError solo su 403/429: un 500 alza
    # httpx.HTTPStatusError, un'eccezione diversa che va contata a parte
    # (falliti, non bloccati) e che non deve fermare gli altri concessionari
    # -- lo stesso guasto che sul lato AutoScout24 e' costato sei scansioni
    # di marca perse in due giorni.
    _concessionario(db_session, "0000000002")
    _concessionario(db_session, "0000114856")
    _annuncio_preesistente(db_session, "800002", "0000000002")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000002").mock(
        return_value=httpx.Response(500, text="Internal Server Error")
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.falliti == 1
    assert esito.bloccati == 0
    # Il concessionario che ha risposto bene e' stato comunque processato:
    # un 500 sull'altro non deve avere fermato il giro.
    assert esito.concessionari == 1
    assert esito.nuovi == 1
    assert db_session.get(SpoticarListing, "1202504156") is not None
    # L'annuncio del concessionario in errore resta attivo, per lo stesso
    # motivo del caso bloccato.
    vecchio = db_session.get(SpoticarListing, "800002")
    assert vecchio.status == "active"
    assert vecchio.disappeared_at is None


@respx.mock
def test_senza_pannello_faccette_le_liste_non_si_toccano(db_session):
    # Se il pannello globale non si legge, aggiorna_annunci riscriverebbe
    # brand e model di OGNI annuncio che incontra usando un elenco vuoto:
    # brand = titolo intero, model = None. Non e' un giro incompleto, e' un
    # giro che distrugge la separazione gia' corretta di tutto l'archivio.
    # La fase delle liste va saltata, contata fra i falliti, e la coda di
    # dettaglio deve proseguire lo stesso perche' dalle marche non dipende.
    _concessionario(db_session)
    db_session.add(
        SpoticarListing(
            ref="1202504156", url="/trova-veicoli-usati/renault-clio-1202504156",
            dealer_geo_code="0000114856", brand="Renault", model="Clio",
            status="active", detail_scraped=False,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
        )
    )
    db_session.commit()
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(500, text="boom")
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/renault-clio-1202504156").mock(
        return_value=httpx.Response(200, text=DETTAGLIO)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA)
    db_session.commit()

    assert esito.falliti == 1
    assert esito.pagine == 0
    assert esito.concessionari == 0
    riga = db_session.get(SpoticarListing, "1202504156")
    assert riga.brand == "Renault"
    assert riga.model == "Clio"
    # La coda di dettaglio non dipende dalle marche e va avanti.
    assert esito.arricchiti == 1
    assert riga.co2_emissions_g_km == 121


@respx.mock
def test_il_giro_conferma_una_sparizione(db_session):
    # Nessun test guidava esegui_giro lungo il percorso delle sparizioni: si
    # fermavano tutti a `tetto_dettaglio=0` prima di arrivarci.
    _concessionario(db_session)
    _annuncio_preesistente(db_session, "800009", "0000114856")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )
    # L'annuncio vecchio non e' nella lista e la sua scheda rimanda alla
    # ricerca generica senza la referenza: il 307 misurato sul sito vero.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/vecchio-annuncio-800009").mock(
        return_value=httpx.Response(
            307, headers={"location": "https://www.spoticar.it/trova-veicoli-usati"}
        )
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.spariti == 1
    riga = db_session.get(SpoticarListing, "800009")
    assert riga.status == "disappeared"
    assert riga.disappeared_at == ORA


@respx.mock
def test_un_timeout_mentre_si_controlla_una_sparizione_non_ferma_il_giro(db_session):
    # Il terzo ciclo di esegui_giro stava fuori da entrambi gli except, e
    # conferma_sparizione non intercettava httpx.TransportError -- che e'
    # proprio cio' che il client rilancia quando ha esaurito i tentativi. Un
    # solo timeout qui fermava il giro intero: ogni concessionario successivo
    # mai visitato, la coda di dettaglio mai raggiunta.
    _concessionario(db_session, "0000114856")
    _concessionario(db_session, "0000999999")
    _annuncio_preesistente(db_session, "800009", "0000114856")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/vecchio-annuncio-800009").mock(
        side_effect=httpx.ConnectTimeout("timeout")
    )
    for geo in ("0000114856", "0000999999"):
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}?page=2").mock(
            return_value=httpx.Response(200, text=VUOTA)
        )
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}").mock(
            return_value=httpx.Response(200, text=PAGINA)
        )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    # Il secondo concessionario e' stato comunque visitato.
    assert esito.concessionari == 2
    # Non aver potuto guardare non e' una prova di assenza.
    assert esito.spariti == 0
    riga = db_session.get(SpoticarListing, "800009")
    assert riga.status == "active"
    assert riga.disappeared_at is None


@respx.mock
def test_un_errore_nel_ciclo_delle_sparizioni_non_ferma_il_giro(db_session, monkeypatch):
    # La rete difensiva attorno al terzo ciclo. Oggi conferma_sparizione
    # assorbe da sola blocchi ed errori di rete, quindi l'unico modo onesto di
    # verificare l'isolamento e' iniettare il guasto: se un domani quella
    # funzione smettesse di assorbire, il giro non deve tornare a morire.
    _concessionario(db_session, "0000114856")
    _concessionario(db_session, "0000999999")
    _annuncio_preesistente(db_session, "800009", "0000114856")
    db_session.commit()
    _rotta_faccette()
    for geo in ("0000114856", "0000999999"):
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}?page=2").mock(
            return_value=httpx.Response(200, text=VUOTA)
        )
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}").mock(
            return_value=httpx.Response(200, text=PAGINA)
        )

    def esplode(client, url, ref, *, breaker=None):
        raise httpx.ReadTimeout("guasto iniettato")

    monkeypatch.setattr(run_manager, "conferma_sparizione", esplode)

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.falliti == 1
    # Il concessionario successivo e' stato comunque visitato.
    assert esito.concessionari == 2
    assert db_session.get(SpoticarListing, "800009").status == "active"


@respx.mock
def test_la_coda_di_dettaglio_conta_solo_gli_arricchiti_e_committa_a_blocchi(
    db_session, monkeypatch
):
    # Due difetti nello stesso ciclo: `arricchiti` veniva incrementato anche
    # per una pagina scartata come vuota (l'annuncio resta in coda, quindi il
    # numero racconta un avanzamento che non c'e' stato), e il commit era uno
    # solo dopo fino a 2.000 schede -- da una a quattro ore e mezza di
    # transazione aperta, che su Postgres blocca l'orizzonte xmin dell'intero
    # database e che un'interruzione butta via per intero.
    monkeypatch.setattr(run_manager, "COMMIT_OGNI", 2)
    _concessionario(db_session)
    for i in range(5):
        db_session.add(
            SpoticarListing(
                ref=f"90000{i}", url=f"/trova-veicoli-usati/auto-90000{i}",
                dealer_geo_code="0000114856", status="active", detail_scraped=False,
                first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            )
        )
    db_session.commit()
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(500, text="salta la fase liste")
    )
    for i in range(5):
        # Una scheda su cinque non restituisce nulla di riconoscibile.
        testo = "<html><body>niente</body></html>" if i == 3 else DETTAGLIO
        respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-90000{i}").mock(
            return_value=httpx.Response(200, text=testo)
        )

    commit_fatti = []
    vero_commit = db_session.commit

    def spia():
        commit_fatti.append(1)
        vero_commit()

    monkeypatch.setattr(db_session, "commit", spia)

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA)

    assert esito.arricchiti == 4, "una pagina vuota non e' un annuncio arricchito"
    assert db_session.get(SpoticarListing, "900003").detail_scraped is False
    # Con COMMIT_OGNI=2 su cinque schede: due commit intermedi piu' quello
    # finale. Con un commit solo alla fine questo vale 1.
    assert len(commit_fatti) >= 3


@respx.mock
def test_un_pannello_faccette_mutilato_e_illeggibile_quanto_uno_assente(db_session):
    # La porta di servizio del controllo sul pannello vuoto: un 200 che porta
    # cinque marche invece di quarantanove passa il controllo "non vuoto", e
    # poi aggiorna_annunci riscrive marca e modello di ogni annuncio delle
    # quarantaquattro marche mancanti con il titolo intero. E' la stessa
    # distruzione dell'archivio, raggiunta da un'altra porta.
    _concessionario(db_session)
    # Una Volkswagen: VOLKSWAGEN e' fra le quarantaquattro marche che il
    # pannello mutilato non dichiara, quindi accettandolo il giro riscrive
    # questa riga con brand="Volkswagen Golf" e model=None.
    db_session.add(
        SpoticarListing(
            ref="1202504157", url="/trova-veicoli-usati/volkswagen-golf-1202504157",
            dealer_geo_code="0000114856", brand="Volkswagen", model="Golf",
            status="active", detail_scraped=True,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
        )
    )
    db_session.commit()
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(200, text=FACCETTE_CORTE)
    )
    # Le pagine di lista sono mockate apposta: se il pannello venisse
    # accettato, il giro le leggerebbe davvero e il danno sarebbe visibile
    # sull'annuncio qui sopra invece di nascondersi dietro una richiesta non
    # mockata.
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA_GOLF)
    )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert esito.falliti == 1
    assert esito.pagine == 0
    assert esito.concessionari == 0
    riga = db_session.get(SpoticarListing, "1202504157")
    assert riga.brand == "Volkswagen"
    assert riga.model == "Golf"


# --- Il tetto per giro e il round-robin sui concessionari -------------------


def test_il_tetto_di_default_e_115():
    # 690 concessionari (sitemap_35.xml, misurato il 04/09/2026) / 6 riprese
    # al giorno = 115: la cifra decisa con l'utente per spalmare un giro
    # completo sull'arco della giornata (docs/FOLLOW-UP.md, "Spalmare").
    assert TETTO_CONCESSIONARI_PER_GIRO == 115


@respx.mock
def test_il_tetto_seleziona_i_meno_visitati_di_recente_prima_degli_altri(db_session):
    # Mai visitato (last_listed_at NULL) viene prima di tutti; a parita' di
    # questo, il meno visitato di recente. Nessuna rotta e' registrata per il
    # terzo concessionario: se il tetto lo selezionasse per errore, respx
    # farebbe fallire il test alzando AllMockedAssertionError.
    _concessionario(db_session, "0000000001", last_listed_at=None)
    _concessionario(db_session, "0000000002", last_listed_at=ORA - dt.timedelta(days=2))
    _concessionario(db_session, "0000000003", last_listed_at=ORA - dt.timedelta(days=1))
    db_session.commit()
    _rotta_faccette()
    for geo in ("0000000001", "0000000002"):
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}?page=2").mock(
            return_value=httpx.Response(200, text=VUOTA)
        )
        respx.get(f"{BASE_URL}/trova-veicoli-usati/{geo}").mock(
            return_value=httpx.Response(200, text=VUOTA)
        )

    esito = esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0, tetto_concessionari=2)
    db_session.commit()

    assert esito.concessionari_totali_attivi == 3
    assert esito.concessionari_selezionati == 2
    assert esito.concessionari_rimanenti == 1
    assert esito.concessionari == 2


@respx.mock
def test_un_concessionario_processato_registra_quando_e_stato_letto(db_session):
    _concessionario(db_session, "0000114856", last_listed_at=None)
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )

    esegui_giro(db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0)
    db_session.commit()

    assert db_session.get(SpoticarDealer, "0000114856").last_listed_at == ORA


@respx.mock
def test_un_concessionario_bloccato_non_registra_di_essere_stato_letto(db_session):
    # Cosi' il giro successivo lo ritenta subito (resta in cima alla coda
    # round-robin) invece di aspettare che tutti gli altri concessionari
    # passino davanti a lui.
    _concessionario(db_session, "0000000001", last_listed_at=None)
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000001").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )

    esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert db_session.get(SpoticarDealer, "0000000001").last_listed_at is None


# --- L'interruttore condiviso, e i contatori che lo raccontano --------------


@respx.mock
def test_un_blocco_sul_pannello_faccette_conta_sullinterruttore(db_session):
    # Prima _marche_del_giro assorbiva il BlockedError in una lista vuota
    # senza toccare l'interruttore: la fase delle liste veniva saltata (per
    # non riscrivere marca e modello dell'archivio) e il giro cadeva sulla
    # coda di dettaglio con il contatore ancora a zero, cioe' riscopriva da
    # capo un sito che aveva appena detto di no. Il pannello e' la PRIMA
    # richiesta di questa funzione: e' li' che il blocco si vede per primo.
    _concessionario(db_session, "0000000001")
    db_session.commit()
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    breaker = InterruttoreBlocchi(soglia=5)

    esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        breaker=breaker, sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert breaker.consecutivi == 1, "il blocco sul pannello deve contare"


@respx.mock
def test_un_blocco_sul_pannello_puo_fermare_il_giro_subito(db_session):
    # Con l'interruttore gia' carico (un blocco sulla sitemap, in
    # aggiorna_rete, che condivide lo stesso oggetto) il pannello e' cio' che
    # lo fa scattare: il giro deve dirlo, non lasciare
    # `interrotto_da_blocchi` a falso solo perche' nessun ciclo ha girato.
    _concessionario(db_session, "0000000001")
    db_session.add(
        SpoticarListing(
            ref="900123", url="/trova-veicoli-usati/auto-900123",
            status="active", detail_scraped=False,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
        )
    )
    db_session.commit()
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    dettaglio_rotta = respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-900123").mock(
        return_value=httpx.Response(200, text=DETTAGLIO)
    )

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA,
        breaker=InterruttoreBlocchi(soglia=1), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert dettaglio_rotta.called is False, "la coda di dettaglio non doveva partire"


@respx.mock
def test_un_giro_fermato_dai_blocchi_dice_quanti_blocchi_ha_incassato(db_session):
    # `bloccati` veniva incrementato solo nel ciclo delle liste: un giro
    # fermato sulla coda di dettaglio riferiva
    # "giro_interrotto_da_blocchi: true, bloccati: 0". L'intestazione di
    # scripts/spoticar-giro.sh dice che quei contatori esistono proprio
    # perche' un operatore possa distinguere nel tempo un blocco del sito da
    # un errore del server: uno zero li' cancella la serie storica su cui
    # quella distinzione si legge.
    _concessionario(db_session)
    for i in range(3):
        db_session.add(
            SpoticarListing(
                ref=f"91000{i}", url=f"/trova-veicoli-usati/auto-91000{i}",
                dealer_geo_code="0000114856", status="active", detail_scraped=False,
                first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            )
        )
    db_session.commit()
    # Il pannello risponde 500 (non un blocco): la fase delle liste si salta
    # e il giro arriva alla coda di dettaglio con l'interruttore intatto.
    respx.get(f"{BASE_URL}{PERCORSO_RICERCA}").mock(
        return_value=httpx.Response(500, text="salta la fase liste")
    )
    for i in range(3):
        respx.get(f"{BASE_URL}/trova-veicoli-usati/auto-91000{i}").mock(
            return_value=httpx.Response(403, text="Access Denied")
        )

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA,
        breaker=InterruttoreBlocchi(soglia=2), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert esito.bloccati == 2, "i blocchi della coda di dettaglio devono contarsi"


@respx.mock
def test_un_blocco_nel_controllo_delle_sparizioni_finisce_nel_contatore(db_session):
    # conferma_sparizione assorbe da sola il BlockedError, quindi qui il
    # blocco non arriva come eccezione: senza guardare l'interruttore, questo
    # ciclo restava l'unico a non alimentare `bloccati`.
    _concessionario(db_session, "0000114856")
    _annuncio_preesistente(db_session, "800021", "0000114856")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000114856").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/vecchio-annuncio-800021").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        breaker=InterruttoreBlocchi(soglia=1), sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.bloccati == 1
    assert esito.spariti == 0, "un blocco non e' una sparizione"


@respx.mock
def test_un_giro_interrotto_dice_quanti_concessionari_restano_davvero(db_session):
    # `concessionari_rimanenti` era calcolato PRIMA del ciclo, come
    # totali - selezionati: un giro che ne sceglie 2 e viene fermato dopo il
    # primo riferiva 1 rimanente quando ne restavano 2 (il secondo, mai
    # contattato, torna in coda con last_listed_at ancora nullo). Un giro
    # parziale che si legge come un giro completo.
    _concessionario(db_session, "0000000001")
    _concessionario(db_session, "0000000002")
    _concessionario(db_session, "0000000003")
    db_session.commit()
    _rotta_faccette()
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000001?page=2").mock(
        return_value=httpx.Response(200, text=VUOTA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000001").mock(
        return_value=httpx.Response(200, text=PAGINA)
    )
    respx.get(f"{BASE_URL}/trova-veicoli-usati/0000000002").mock(
        return_value=httpx.Response(403, text="Access Denied")
    )
    # Nessuna rotta per il terzo: il tetto ne seleziona due.

    esito = esegui_giro(
        db_session, _istantaneo(), ora=ORA, tetto_dettaglio=0,
        tetto_concessionari=2, breaker=InterruttoreBlocchi(soglia=1),
        sleep_fn=lambda _: None,
    )
    db_session.commit()

    assert esito.interrotto_da_blocchi is True
    assert esito.concessionari == 1, "solo il primo e' stato completato"
    assert esito.concessionari_selezionati == 2
    assert esito.concessionari_totali_attivi == 3
    assert esito.concessionari_rimanenti == 2, (
        "restano il bloccato e il mai selezionato, non solo il mai selezionato"
    )


def test_il_tetto_di_dettaglio_di_default_e_300():
    # Il conto sta sul commento di DETTAGLIO_PER_GIRO: sei giri al giorno,
    # una finestra di 4 ore l'uno, un giro di ~1,5 ore = ~540 richieste a
    # 8-12 secondi l'una, meno ~232 gia' impegnate fra sitemap, pannello e
    # 230 pagine di lista. Il vecchio 2.000 era stato scelto a 3-8 secondi e
    # con un giro al giorno: a 8-12 secondi sono ~5,6 ore, e sei giri cosi'
    # non stanno in ventiquattro ore -- si accavallerebbero, raddoppiando la
    # frequenza di richieste da un solo IP.
    assert DETTAGLIO_PER_GIRO == 300


def test_un_tetto_vuoto_nellambiente_vale_come_assente(monkeypatch):
    # Il 13/09/2026 quattro giri di fila sono falliti con
    # ValueError: invalid literal for int() with base 10: ''
    # e i dati Spoticar sono rimasti fermi sei giorni. La riga di cron
    # valorizzava un solo tetto, e `-e NOME=` imposta l'altro a stringa vuota
    # invece di lasciarlo non impostato.
    monkeypatch.setenv("PROVA_TETTO", "")
    assert tetto_da_ambiente("PROVA_TETTO", 115) == 115

    # Lo zero deve passare: e' il modo in cui si spegne l'arricchimento.
    monkeypatch.setenv("PROVA_TETTO", "0")
    assert tetto_da_ambiente("PROVA_TETTO", 300) == 0

    monkeypatch.setenv("PROVA_TETTO", "690")
    assert tetto_da_ambiente("PROVA_TETTO", 115) == 690

    monkeypatch.delenv("PROVA_TETTO")
    assert tetto_da_ambiente("PROVA_TETTO", 115) == 115
