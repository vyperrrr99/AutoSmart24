"""Una vendita che il concessionario ripubblica nei 30 giorni dopo non era una vendita.

La regola notturna (reclassify_removals) confronta una sparizione solo con gli
annunci attivi la notte in cui viene dichiarata: una ripubblicazione che arriva
il giorno dopo non la vede mai. Segnalato dalla BI il 28/09/2026 (a Roma un
concessionario "vendeva" in 17 giorni, ma meta' erano ripubblicazioni) e
misurato il 05/10: il 21% delle vendite dei concessionari dal 01/07.

Criterio deciso dall'utente l'11/10/2026: stesso concessionario, marca,
modello, immatricolazione, alimentazione e colore, km entro +-2%, comparsa da 2
giorni prima a 30 giorni dopo la vendita. Il codice di magazzino del
concessionario (cross_reference_id) conferma quando e' uguale; se e' presente su
entrambi e diverso, le due auto sono distinte. Il primo criterio (10/10, senza
colore e senza codice) ha tolto 1.504 vendite che con km solo "vicini" erano per
meta' auto diverse: per questo il colore e il codice.
"""
from __future__ import annotations

import datetime as dt

from autosmart24.db.models import Listing
from autosmart24.networks import SellerNetworks
from autosmart24.removal import (
    RemovalReason, fill_republished_as, fill_republished_as_nightly, reclassify_late_republications,
)

VENDUTA_IL = dt.datetime(2026, 9, 10, 12, 0)
ORA = dt.datetime(2026, 10, 10, 12, 0)


def _auto(session, listing_id, *, dealer=1, km=80000, fuel="Benzina", model="Panda",
          year=2019, status="active", sold_at=None, visto=None, duplicate_of=None,
          colore="Bianco", rif=None, cv=None, cambio=None, prezzo=10000):
    visto = visto or VENDUTA_IL - dt.timedelta(days=40)
    session.add(Listing(
        id=listing_id, brand="Fiat", model=model, fuel=fuel,
        first_registration=dt.date(year, 1, 1), mileage_km=km, price=prezzo,
        url=f"https://x/{listing_id}", dealer_id=dealer, duplicate_of=duplicate_of,
        body_color=colore, cross_reference_id=rif, power_cv=cv, transmission=cambio,
        first_seen_at=visto, last_seen_at=visto, last_checked_at=visto,
        status=status, sold_at=sold_at, detail_scraped=True,
    ))


def _venduta(session, listing_id="v", **kw):
    _auto(session, listing_id, status="sold", sold_at=VENDUTA_IL, **kw)


def _giorni(n):
    return VENDUTA_IL + dt.timedelta(days=n)


def test_una_ripubblicazione_tre_giorni_dopo_toglie_la_vendita(db_session):
    _venduta(db_session)
    _auto(db_session, "nuova", visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1
    v = db_session.get(Listing, "v")
    assert v.status == "removed"
    assert v.status_origin == "riclassificazione_ripubblicazioni_tardive"
    assert v.removal_reason == RemovalReason.REPUBLISHED_LATE
    assert v.sold_at is None, "la data di vendita va con la vendita"


def test_i_km_entro_il_due_per_cento_bastano(db_session):
    _venduta(db_session, km=80000)
    _auto(db_session, "nuova", km=81500, visto=_giorni(5))   # +1,9%
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_oltre_il_due_per_cento_non_e_la_stessa_auto(db_session):
    _venduta(db_session, km=80000)
    _auto(db_session, "nuova", km=81700, visto=_giorni(5))   # +2,1%
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 0
    assert db_session.get(Listing, "v").status == "sold"


def test_fino_a_sessanta_giorni_e_una_ripubblicazione(db_session):
    # Finestra portata da 30 a 60 giorni dall'utente il 16/10/2026.
    _venduta(db_session)
    _auto(db_session, "nuova", visto=_giorni(59))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=_giorni(70)) == 1


def test_oltre_sessanta_giorni_la_vendita_resta(db_session):
    _venduta(db_session)
    _auto(db_session, "nuova", visto=_giorni(61))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=_giorni(70)) == 0


def test_un_annuncio_gia_visto_prima_dell_auto_venduta_non_e_una_ripubblicazione(db_session):
    # Un gemello piu' vecchio dell'auto venduta e' un'altra auto, gia' gestita
    # (o no) dalla regola notturna: questa regola cerca chi compare DOPO.
    # La gemella sta dentro la finestra (meno di 2 giorni prima della vendita)
    # ma e' comparsa prima dell'auto venduta: e' solo il controllo sul primo
    # avvistamento a escluderla.
    _venduta(db_session, visto=_giorni(-1))
    _auto(db_session, "vecchia", visto=_giorni(-1.5))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_un_altro_concessionario_o_un_altro_modello_non_conta(db_session):
    _venduta(db_session)
    _auto(db_session, "altro-dealer", dealer=2, visto=_giorni(2))
    _auto(db_session, "altro-modello", model="Tipo", visto=_giorni(2))
    _auto(db_session, "altra-alimentazione", fuel="Diesel", visto=_giorni(2))
    _auto(db_session, "altro-anno", year=2020, visto=_giorni(2))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_conta_anche_se_la_ripubblicazione_e_poi_sparita_a_sua_volta(db_session):
    # Che la ripubblicazione si sia poi venduta non rende vera la prima vendita.
    _venduta(db_session)
    _auto(db_session, "nuova", visto=_giorni(2), status="sold",
          sold_at=_giorni(20))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1
    assert db_session.get(Listing, "nuova").status == "sold"


def test_anche_una_quarantena_ripubblicata_non_era_una_vendita(db_session):
    _auto(db_session, "q", status="quarantine", sold_at=VENDUTA_IL)
    _auto(db_session, "nuova", visto=_giorni(4))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1
    assert db_session.get(Listing, "q").status == "removed"


def test_ogni_notte_ricontrolla_gli_ultimi_sei_mesi(db_session):
    # Una ripubblicazione persa una notte (guasto, giro saltato, un difetto
    # come la finestra delle 12 marche) viene ripresa la notte dopo: ogni notte
    # si ricontrollano le vendite degli ultimi 6 mesi, non solo quelle con la
    # finestra ancora aperta. Deciso dall'utente il 16/10/2026.
    _auto(db_session, "di-cinque-mesi", status="sold", sold_at=ORA - dt.timedelta(days=150),
          visto=ORA - dt.timedelta(days=180))
    _auto(db_session, "sua-ripubblicazione", visto=ORA - dt.timedelta(days=148))
    _auto(db_session, "di-sette-mesi", status="sold", sold_at=ORA - dt.timedelta(days=210), km=50000,
          visto=ORA - dt.timedelta(days=240))
    _auto(db_session, "sua-ripubblicazione-2", visto=ORA - dt.timedelta(days=208), km=50000)
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1
    assert db_session.get(Listing, "di-cinque-mesi").status == "removed"
    assert db_session.get(Listing, "di-sette-mesi").status == "sold"
    assert reclassify_late_republications(
        db_session, now=ORA, since=ORA - dt.timedelta(days=365)) == 1


def test_le_copie_non_sono_vendite_da_giudicare(db_session):
    _venduta(db_session, "copia-venduta", duplicate_of="originale")
    _auto(db_session, "nuova", visto=_giorni(2))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_dry_run_conta_senza_scrivere(db_session):
    _venduta(db_session)
    _auto(db_session, "nuova", visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA, dry_run=True) == 1
    assert db_session.get(Listing, "v").status == "sold"


# --- colore e codice di magazzino (criterio dell'11/10/2026) ---------------


def test_un_colore_diverso_e_un_altra_auto(db_session):
    _venduta(db_session, colore="Bianco")
    _auto(db_session, "nuova", colore="Grigio", visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 0


# Decisione dell'utente del 29/10/2026: senza colore la stessa auto si
# riconosce dai km, entro l'1%; il colore serve per arrivare al 2%.


def test_senza_colore_bastano_i_km_entro_l_uno_per_cento(db_session):
    _venduta(db_session, km=80000)
    _auto(db_session, "nuova", km=80800, colore=None, visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_senza_colore_i_km_oltre_l_uno_per_cento_sono_un_altra_auto(db_session):
    _venduta(db_session, km=80000)
    _auto(db_session, "nuova", km=81200, colore=None, visto=_giorni(3))
    _auto(db_session, "con-colore", km=81200, visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1
    assert db_session.get(Listing, "v").republished_as == "con-colore"


def test_lo_stesso_codice_di_magazzino_conferma(db_session):
    _venduta(db_session, km=80000, rif="1000502326")
    _auto(db_session, "nuova", km=81500, rif="1000502326", visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_due_codici_di_magazzino_diversi_sono_due_auto_distinte(db_session):
    # Anche con i km identici: il concessionario stesso le tiene separate.
    _venduta(db_session, rif="1000502326")
    _auto(db_session, "nuova", rif="1000502999", visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_un_codice_su_un_solo_annuncio_non_basta_a_escludere(db_session):
    _venduta(db_session, rif="1000502326")
    _auto(db_session, "nuova", rif=None, visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_un_codice_uguale_all_id_dell_annuncio_non_e_un_codice_di_magazzino(db_session):
    # Lo 0,1% degli annunci porta come riferimento il proprio id: non dice nulla
    # sull'auto, quindi non puo' nemmeno smentire la coppia.
    _venduta(db_session, "v", rif="v")
    _auto(db_session, "nuova", rif="nuova", visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_due_annunci_senza_colore_si_riconoscono_dai_km(db_session):
    _venduta(db_session, colore=None)
    _auto(db_session, "nuova", colore=None, visto=_giorni(3))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA) == 1


# --- republished_as: quale annuncio continua la catena (richiesta BI 12/10) ----


def test_la_vendita_tolta_dice_quale_annuncio_la_continua(db_session):
    _venduta(db_session)
    _auto(db_session, "seconda", visto=_giorni(5))
    _auto(db_session, "prima", visto=_giorni(1))
    db_session.commit()

    reclassify_late_republications(db_session, now=ORA)
    # Il successore e' il primo comparso dopo la vendita: l'anello seguente.
    assert db_session.get(Listing, "v").republished_as == "prima"


def test_le_vendite_gia_tolte_ricevono_il_successore(db_session):
    # Tolte prima che la colonna esistesse: sold_at e' gia' stato cancellato,
    # quindi il riferimento temporale e' l'ultimo avvistamento.
    _auto(db_session, "tolta", status="removed", visto=_giorni(-40))
    db_session.flush()
    riga = db_session.get(Listing, "tolta")
    riga.removal_reason = RemovalReason.REPUBLISHED_LATE
    riga.last_seen_at = VENDUTA_IL
    _auto(db_session, "successore", visto=_giorni(3))
    db_session.commit()

    assert fill_republished_as(db_session) == 1
    riga = db_session.get(Listing, "tolta")
    assert riga.republished_as == "successore"
    assert riga.status == "removed"


def test_il_dry_run_non_scrive_nemmeno_il_successore(db_session):
    _venduta(db_session)
    _auto(db_session, "nuova", visto=_giorni(3))
    db_session.commit()
    reclassify_late_republications(db_session, now=ORA, dry_run=True)
    assert db_session.get(Listing, "v").republished_as is None


# --- republished_as per le republished della regola notturna (richiesta BI 26/10)


def _tolta_di_notte(session, listing_id="tolta", **kw):
    _auto(session, listing_id, status="removed", rif="R1", **kw)
    session.flush()
    session.get(Listing, listing_id).removal_reason = RemovalReason.REPUBLISHED


def test_le_republished_vecchie_ricevono_il_successore(db_session):
    _tolta_di_notte(db_session)
    _auto(db_session, "seconda", rif="R1", status="sold", visto=_giorni(5))
    _auto(db_session, "prima", rif="R1", status="removed", visto=_giorni(1))
    db_session.commit()

    # Qualunque stato abbia oggi: di notte era attivo. Il primo comparso
    # continua la catena.
    assert fill_republished_as_nightly(db_session) == 1
    assert db_session.get(Listing, "tolta").republished_as == "prima"
    assert fill_republished_as_nightly(db_session) == 0


def test_il_successore_notturno_vuole_codice_e_impronta(db_session):
    _tolta_di_notte(db_session)
    _auto(db_session, "altro-codice", rif="R2", visto=_giorni(1))
    _auto(db_session, "altri-km", rif="R1", km=80001, visto=_giorni(1))
    _auto(db_session, "altro-dealer", rif="R1", dealer=2, visto=_giorni(1))
    db_session.commit()

    assert fill_republished_as_nightly(db_session) == 0


def test_il_successore_notturno_compare_dopo_l_annuncio_tolto(db_session):
    _tolta_di_notte(db_session)
    _auto(db_session, "piu-vecchio", rif="R1", visto=_giorni(-50))
    db_session.commit()

    assert fill_republished_as_nightly(db_session) == 0


def test_il_dry_run_notturno_non_scrive(db_session):
    _tolta_di_notte(db_session)
    _auto(db_session, "prima", rif="R1", visto=_giorni(1))
    db_session.commit()

    assert fill_republished_as_nightly(db_session, dry_run=True) == 1
    assert db_session.get(Listing, "tolta").republished_as is None


# --- la stessa auto su un altro account della stessa rete (richiesta BI 28/10)

RETE = SellerNetworks(networks=[[1, 2]])
# Come Autohero: un codice di magazzino per account.
RETE_CODICI_PER_ACCOUNT = SellerNetworks(networks=[[1, 2]], codici_per_account={0})


def _ultimo_avvistamento(session, listing_id, quando):
    session.flush()
    session.get(Listing, listing_id).last_seen_at = quando


def test_la_ripubblicazione_su_un_altro_account_della_rete_toglie_la_vendita(db_session):
    # Autohero da' un codice di magazzino per account: fra account diversi due
    # codici diversi non dicono niente.
    _venduta(db_session, rif="A-1")
    _auto(db_session, "altro-account", dealer=2, rif="B-9", visto=_giorni(0))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0, "senza registro, due venditori"
    assert reclassify_late_republications(db_session, now=ORA, reti=RETE_CODICI_PER_ACCOUNT) == 1
    v = db_session.get(Listing, "v")
    assert v.removal_reason == RemovalReason.REPUBLISHED_LATE
    assert v.republished_as == "altro-account"


def test_nelle_reti_con_un_codice_solo_due_codici_diversi_sono_due_auto(db_session):
    # Sva, 30/10/2026: la 115 CV (codice 1090552) venduta ad agosto e la 150 CV
    # (1092396) ripubblicata sull'altro account. Sva usa lo stesso codice su
    # tutti e due gli account.
    _venduta(db_session, rif="1090552")
    _auto(db_session, "altro-account", dealer=2, rif="1092396", visto=_giorni(0))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 0
    _auto(db_session, "stesso-codice", dealer=2, rif="1090552", visto=_giorni(1))
    db_session.commit()
    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 1
    assert db_session.get(Listing, "v").republished_as == "stesso-codice"


def test_due_codici_di_formato_diverso_non_si_smentiscono(db_session):
    # Ceccato, 31/10/2026: una Kia Sportage con 1000393068 su un account e
    # 10756057 sull'altro, riconosciuta dall'utente come la stessa auto.
    _venduta(db_session, km=13220, rif="1000393068")
    _auto(db_session, "altro-account", dealer=2, km=13441, rif="10756057", visto=_giorni(0))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 1


def test_due_codici_di_formato_diverso_con_km_e_prezzo_diversi_sono_due_auto(db_session):
    # L'Audi A4 allroad del 31/10/2026: 50.000 km e 38.900 EUR contro 49.000 km
    # e 20.900 EUR, codici 9853909 e 24154614.
    _venduta(db_session, km=50000, rif="9853909", prezzo=38900)
    _auto(db_session, "nuova", km=49000, rif="24154614", prezzo=20900, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_km_e_prezzo_identici_prevalgono_sul_cambio(db_session):
    # Una Kia Picanto a 50.906 km e 10.500 EUR, automatica su un annuncio e
    # manuale sull'altro: per l'utente la stessa auto.
    _venduta(db_session, km=50906, cambio="Automatico", cv=67, prezzo=10500)
    _auto(db_session, "nuova", km=50906, cambio="Manuale", cv=84, prezzo=10500, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_km_identici_con_prezzo_diverso_non_prevalgono_sul_cambio(db_session):
    _venduta(db_session, km=50906, cambio="Automatico", prezzo=10500)
    _auto(db_session, "nuova", km=50906, cambio="Manuale", prezzo=9900, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_km_tondi_identici_non_prevalgono_sul_cambio(db_session):
    _venduta(db_session, km=46000, cambio="Manuale", prezzo=18200)
    _auto(db_session, "nuova", km=46000, cambio="Automatico", prezzo=18200, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_km_e_prezzo_identici_non_prevalgono_su_due_codici(db_session):
    _venduta(db_session, km=50906, rif="1090784")
    _auto(db_session, "nuova", km=50906, rif="1090783", visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_una_potenza_diversa_e_un_altra_auto(db_session):
    _venduta(db_session, fuel="Diesel", cv=116)
    _auto(db_session, "nuova", fuel="Diesel", cv=150, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_la_potenza_arrotondata_e_la_stessa(db_session):
    _venduta(db_session, fuel="Diesel", cv=115)
    _auto(db_session, "nuova", fuel="Diesel", cv=116, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_la_potenza_delle_ibride_non_si_confronta(db_session):
    # Un account indica la potenza di sistema, l'altro quella del motore termico.
    _venduta(db_session, fuel="Elettrica/Benzina", cv=462)
    _auto(db_session, "nuova", fuel="Elettrica/Benzina", cv=340, visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_un_cambio_diverso_e_un_altra_auto(db_session):
    _venduta(db_session, cambio="Manuale")
    _auto(db_session, "nuova", cambio="Automatico", visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 0


def test_semiautomatico_e_automatico_sono_lo_stesso_cambio(db_session):
    _venduta(db_session, cambio="Semiautomatico")
    _auto(db_session, "nuova", cambio="Automatico", visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_con_lo_stesso_codice_potenza_e_cambio_diversi_sono_un_dato_corretto(db_session):
    # La GLC 220 d ripubblicata come 250 d: stessi km, prezzo e codice.
    _venduta(db_session, fuel="Diesel", cv=170, cambio="Manuale", rif="1000443968")
    _auto(db_session, "nuova", fuel="Diesel", cv=204, cambio="Automatico", rif="1000443968",
          visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_potenza_e_cambio_mancanti_non_escludono(db_session):
    _venduta(db_session, cv=116, cambio="Manuale")
    _auto(db_session, "nuova", visto=_giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA) == 1


def test_un_venditore_fuori_dalla_rete_resta_un_altro_venditore(db_session):
    _venduta(db_session)
    _auto(db_session, "estraneo", dealer=3, visto=_giorni(0))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 0


def test_un_gemello_ancora_in_vendita_su_un_altro_account_toglie_la_vendita(db_session):
    _venduta(db_session, visto=_giorni(-30))
    _auto(db_session, "gemello", dealer=2, visto=_giorni(-20))
    _ultimo_avvistamento(db_session, "gemello", _giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 1
    v = db_session.get(Listing, "v")
    assert v.removal_reason == RemovalReason.TWIN_ON_SALE
    assert v.republished_as == "gemello"


def test_un_gemello_sparito_nello_stesso_giro_non_e_ancora_in_vendita(db_session):
    # Gli account si leggono a minuti di distanza: rivisto un'ora dopo vuol
    # dire sparito insieme, non sopravvissuto.
    _venduta(db_session, visto=_giorni(-30))
    _auto(db_session, "gemello", dealer=2, visto=_giorni(-20))
    _ultimo_avvistamento(db_session, "gemello", _giorni(0) + dt.timedelta(hours=1))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 0


def test_il_gemello_gia_in_vendita_vale_solo_fra_account_diversi(db_session):
    # Sullo stesso concessionario due auto uguali in vendita insieme sono la
    # regola notturna (twin_on_sale a km esatti), non questa.
    _venduta(db_session, visto=_giorni(-30))
    _auto(db_session, "gemello", dealer=1, visto=_giorni(-20))
    _ultimo_avvistamento(db_session, "gemello", _giorni(3))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 0


def test_due_account_che_vendono_la_stessa_auto_fanno_una_vendita(db_session):
    # Il caso dello Stelvio del 26/10: comparso su due account a un minuto di
    # distanza, sparito da entrambi il giorno dopo.
    _venduta(db_session, visto=_giorni(-1))
    _auto(db_session, "w", dealer=2, status="sold", sold_at=VENDUTA_IL, visto=_giorni(-1) + dt.timedelta(minutes=1))
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 1
    assert db_session.get(Listing, "v").status == "removed"
    assert db_session.get(Listing, "w").status == "sold"


def test_due_copie_vendute_insieme_restano_una_vendita_con_tutte_e_due_le_regole(db_session):
    # L'ordine della notte: prima le copie vendute insieme, poi le
    # ripubblicazioni. La copia non deve fare da successore all'originale.
    from autosmart24.networks import collapse_twins_sold_together

    _venduta(db_session, visto=_giorni(-1))
    _auto(db_session, "w", dealer=2, status="sold", sold_at=VENDUTA_IL, visto=_giorni(-1) + dt.timedelta(minutes=1))
    _ultimo_avvistamento(db_session, "w", _giorni(-1) + dt.timedelta(hours=20))
    _ultimo_avvistamento(db_session, "v", _giorni(-1) + dt.timedelta(hours=20))
    db_session.commit()

    assert collapse_twins_sold_together(db_session, RETE, since=_giorni(-10)) == 1
    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 0
    vendute = [r.id for r in db_session.query(Listing).filter_by(status="sold")]
    assert vendute == ["v"]


def test_un_successore_che_riporta_alla_vendita_attraverso_una_copia_e_scartato(db_session):
    # BI, 01/11/2026: A -> B gia' scritto, C copia di A. B -> C si legge
    # B -> A, e con A -> B fa un ciclo.
    _auto(db_session, "A", dealer=1, status="removed", visto=_giorni(-10))
    _venduta(db_session, "B", dealer=2, visto=_giorni(-5))
    _auto(db_session, "C", dealer=1, status="removed", duplicate_of="A", visto=_giorni(1))
    db_session.flush()
    a = db_session.get(Listing, "A")
    a.removal_reason, a.republished_as = RemovalReason.REPUBLISHED_LATE, "B"
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 0
    assert db_session.get(Listing, "B").status == "sold"


def test_un_successore_senza_ciclo_resta(db_session):
    _auto(db_session, "A", dealer=1, status="removed", visto=_giorni(-10))
    _venduta(db_session, "B", dealer=2, visto=_giorni(-5))
    _auto(db_session, "C", dealer=1, visto=_giorni(1))
    db_session.flush()
    a = db_session.get(Listing, "A")
    a.removal_reason, a.republished_as = RemovalReason.REPUBLISHED_LATE, "B"
    db_session.commit()

    assert reclassify_late_republications(db_session, now=ORA, reti=RETE) == 1
    assert db_session.get(Listing, "B").republished_as == "C"
