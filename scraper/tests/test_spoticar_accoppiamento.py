import datetime as dt

from autosmart24.db.models import Listing, SpoticarListing, SpoticarMatch
from autosmart24.spoticar.accoppiamento import (
    CONFIDENZA_LARGA,
    _indicizza_attivi,
    _rompi_contraddizioni,
    normalizza,
    passata_larga,
)

ORA = dt.datetime(2026, 9, 4, 22, 0, 0)


def _as24(session, id_, brand, model, reg, km, price=10000):
    session.add(
        Listing(
            id=id_, brand=brand, model=model, first_registration=reg,
            mileage_km=km, price=price, url=f"https://autoscout24.it/{id_}",
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=True,
        )
    )


def _spoticar(session, ref, brand, model, reg, km, price=10000):
    session.add(
        SpoticarListing(
            ref=ref, url=f"/x/{ref}", brand=brand, model=model,
            first_registration=reg, mileage_km=km, price=price,
            first_seen_at=ORA, last_seen_at=ORA, last_checked_at=ORA,
            status="active", detail_scraped=False,
        )
    )


def test_normalizza_toglie_accenti_maiuscole_e_punteggiatura():
    assert normalizza("Citroën C3") == "citroen c3"
    assert normalizza("DS 3 Crossback") == "ds 3 crossback"
    assert normalizza("  Range   Rover  ") == "range rover"
    assert normalizza(None) == ""


def test_normalizza_unifica_solo_maiuscole_accenti_e_spazi():
    # La garanzia vera della funzione: stessa parola scritta con accenti,
    # maiuscole o spazi ripetuti diversi diventa la stessa chiave.
    assert normalizza("Citroën C3") == normalizza("CITROEN  c3")


def test_normalizza_non_unifica_grafie_diverse():
    # "DS 3" e "DS3" non sono una differenza di formattazione ma due
    # tassonomie diverse fra i siti (vedi il commento sopra normalizza()):
    # allargare la regex per collassarle produrrebbe falsi positivi altrove
    # (es. "200" contro "classe-a") senza risolvere il caso vero.
    assert normalizza("DS 3") != normalizza("DS3")


def test_accoppia_su_marca_modello_data_e_km(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865, price=13990)
    _spoticar(db_session, "111", "Citroën", "C3", dt.date(2025, 5, 1), 2865, price=13990)
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).one()
    assert (m.spoticar_ref, m.listing_id, m.method) == ("111", "aaa", "larga")


def test_un_km_diverso_non_accoppia(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2900)
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0


def test_due_auto_con_lo_stesso_km_restano_sospese(db_session):
    # Sul sito esistono davvero: una Jeep Avenger e una Peugeot 208 con
    # 9.298 km entrambe. Qui il caso e' piu' duro -- stessa marca e modello --
    # e senza un criterio in piu' sceglierne una sarebbe inventare.
    _as24(db_session, "aaa", "Jeep", "Avenger", dt.date(2024, 10, 1), 9298)
    _as24(db_session, "bbb", "Jeep", "Avenger", dt.date(2024, 10, 1), 9298)
    _spoticar(db_session, "111", "Jeep", "Avenger", dt.date(2024, 10, 1), 9298)
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0
    assert db_session.query(SpoticarMatch).count() == 0


def test_rieseguire_non_duplica_ma_conferma(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    db_session.commit()

    passata_larga(db_session, ora=ORA)
    db_session.commit()
    dopo = ORA + dt.timedelta(days=1)
    assert passata_larga(db_session, ora=dopo) == 0
    db_session.commit()

    m = db_session.query(SpoticarMatch).one()
    assert m.first_matched_at == ORA
    assert m.last_confirmed_at == dopo


def test_gli_annunci_non_attivi_non_si_accoppiano(db_session):
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    # La sessione e' autoflush=False: senza questo flush la query sotto non
    # vedrebbe ancora la riga appena aggiunta e "aaa" risulterebbe assente.
    db_session.flush()
    db_session.query(Listing).filter_by(id="aaa").one().status = "sold"
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0

def test_una_coppia_gia_stretta_viene_promossa_a_larga(db_session):
    # Se la passata stretta (task 10) ha gia' accoppiato la coppia con una
    # tolleranza sul km, e un giro successivo porta i due km in accordo
    # esatto, qui non deve nascere una seconda riga per la stessa coppia:
    # quella esistente va promossa a "larga", non duplicata.
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    prima = ORA - dt.timedelta(days=3)
    db_session.add(
        SpoticarMatch(
            spoticar_ref="111", listing_id="aaa",
            method="stretta", confidence=0.6,
            first_matched_at=prima, last_confirmed_at=prima,
        )
    )
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 0
    righe = db_session.query(SpoticarMatch).all()
    assert len(righe) == 1
    m = righe[0]
    assert m.method == "larga"
    assert m.confidence == CONFIDENZA_LARGA
    assert m.first_matched_at == prima
    assert m.last_confirmed_at == ORA



def test_la_larga_rompe_il_vecchio_accoppiamento_dello_stesso_annuncio_spoticar(db_session):
    # Il difetto che questo test copre: l'indice degli accoppiamenti esistenti
    # e' su (spoticar_ref, listing_id), quindi non si accorge che "111" e' gia'
    # legato a un'altra auto. Senza il controllo per lato, "111" resta attivo
    # verso "aaa" E verso "bbb": ogni query sui differenziali lo conta due
    # volte e riporta uno scarto contro un'auto che non e' quella.
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _as24(db_session, "bbb", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    prima = ORA - dt.timedelta(days=3)
    db_session.add(
        SpoticarMatch(
            spoticar_ref="111", listing_id="aaa", method="stretta", confidence=0.7,
            first_matched_at=prima, last_confirmed_at=prima,
        )
    )
    db_session.commit()

    # La chiave esatta di "111" individua "bbb", e uno soltanto per lato.
    assert passata_larga(db_session, ora=ORA) == 1
    db_session.commit()

    attivi = (
        db_session.query(SpoticarMatch)
        .filter_by(spoticar_ref="111", broken_at=None)
        .all()
    )
    assert len(attivi) == 1
    assert attivi[0].listing_id == "bbb"
    vecchio = (
        db_session.query(SpoticarMatch)
        .filter_by(spoticar_ref="111", listing_id="aaa")
        .one()
    )
    assert vecchio.broken_at == ORA


def test_la_larga_rompe_il_vecchio_accoppiamento_della_stessa_auto_autoscout(db_session):
    # Simmetrico del precedente, sull'altro lato: e' "aaa" a essere gia'
    # occupata, da un annuncio Spoticar che la chiave esatta non sostiene piu'.
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 9999)
    _spoticar(db_session, "222", "Citroen", "C3", dt.date(2025, 5, 1), 2865)
    prima = ORA - dt.timedelta(days=3)
    db_session.add(
        SpoticarMatch(
            spoticar_ref="111", listing_id="aaa", method="stretta", confidence=0.7,
            first_matched_at=prima, last_confirmed_at=prima,
        )
    )
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 1
    db_session.commit()

    attivi = (
        db_session.query(SpoticarMatch).filter_by(listing_id="aaa", broken_at=None).all()
    )
    assert len(attivi) == 1
    assert attivi[0].spoticar_ref == "222"
    assert (
        db_session.query(SpoticarMatch)
        .filter_by(spoticar_ref="111", listing_id="aaa")
        .one()
        .broken_at
        == ORA
    )


def test_rompi_contraddizioni_lascia_stare_la_coppia_che_sta_confermando(db_session):
    # Il guardiano dell'invariante preso da solo: rompe chi occupa uno dei due
    # lati con un partner diverso, e NON rompe la riga della coppia stessa --
    # altrimenti ogni conferma si spegnerebbe da sola. La passata stretta lo
    # chiama in un punto che il filtro sui candidati rende oggi irraggiungibile,
    # quindi l'unico modo onesto di coprirlo e' chiamarlo direttamente.
    stessa = SpoticarMatch(
        spoticar_ref="111", listing_id="aaa", method="larga", confidence=0.9,
        first_matched_at=ORA, last_confirmed_at=ORA,
    )
    altro_lato_sp = SpoticarMatch(
        spoticar_ref="111", listing_id="zzz", method="stretta", confidence=0.7,
        first_matched_at=ORA, last_confirmed_at=ORA,
    )
    altro_lato_as = SpoticarMatch(
        spoticar_ref="999", listing_id="aaa", method="stretta", confidence=0.7,
        first_matched_at=ORA, last_confirmed_at=ORA,
    )
    per_ref, per_listing = _indicizza_attivi([stessa, altro_lato_sp, altro_lato_as])

    # I due vecchi partner sono ancora in vendita: le coppie sono smentite.
    rotti = _rompi_contraddizioni(
        per_ref, per_listing, spoticar_ref="111", listing_id="aaa", ora=ORA,
        as_attivi={"zzz", "aaa"}, sp_attivi={"999", "111"},
    )

    assert rotti == 2
    assert stessa.broken_at is None
    assert altro_lato_sp.broken_at == ORA
    assert altro_lato_as.broken_at == ORA


# --- Coppie concluse e coppie smentite (segnalazione BI del 05/09/2026) ------
#
# Un accoppiamento che cede il posto a uno nuovo non e' sempre sbagliato. Se il
# vecchio partner non e' piu' attivo -- l'annuncio AutoScout24 si e' venduto e
# il concessionario ha ripubblicato la stessa auto -- la vecchia coppia era vera
# e si e' conclusa: e' proprio la riga che porta la data di vendita. Marcarla
# `broken_at` la faceva sparire da ogni analisi insieme agli errori veri.


def _match(session, ref, listing_id, giorni_fa=3):
    prima = ORA - dt.timedelta(days=giorni_fa)
    session.add(
        SpoticarMatch(
            spoticar_ref=ref, listing_id=listing_id, method="larga", confidence=0.9,
            first_matched_at=prima, last_confirmed_at=prima,
        )
    )


def test_la_larga_conclude_la_coppia_se_l_annuncio_autoscout_e_finito(db_session):
    # "aaa" si e' venduto, "bbb" e' la stessa auto ripubblicata.
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _as24(db_session, "bbb", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _match(db_session, "111", "aaa")
    db_session.flush()
    db_session.get(Listing, "aaa").status = "sold"
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 1
    db_session.commit()

    vecchia = db_session.query(SpoticarMatch).filter_by(listing_id="aaa").one()
    assert vecchia.superseded_at == ORA
    assert vecchia.broken_at is None, "una coppia conclusa non e' una coppia smentita"
    nuova = db_session.query(SpoticarMatch).filter_by(listing_id="bbb").one()
    assert (nuova.broken_at, nuova.superseded_at) == (None, None)


def test_la_larga_conclude_la_coppia_se_l_annuncio_spoticar_e_finito(db_session):
    # Simmetrico: e' il lato Spoticar ad aver ripubblicato.
    _as24(db_session, "aaa", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _spoticar(db_session, "222", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _match(db_session, "111", "aaa")
    db_session.flush()
    db_session.get(SpoticarListing, "111").status = "disappeared"
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 1
    db_session.commit()

    vecchia = db_session.query(SpoticarMatch).filter_by(spoticar_ref="111").one()
    assert vecchia.superseded_at == ORA
    assert vecchia.broken_at is None


def test_rompi_contraddizioni_distingue_concluse_da_smentite():
    # Il guardiano preso da solo: stesso lato occupato, ma un vecchio partner
    # e' ancora in vendita (smentita) e l'altro non lo e' piu' (conclusa).
    ancora_vivo = SpoticarMatch(
        spoticar_ref="111", listing_id="vivo", method="stretta", confidence=0.7,
        first_matched_at=ORA, last_confirmed_at=ORA,
    )
    finito = SpoticarMatch(
        spoticar_ref="999", listing_id="aaa", method="stretta", confidence=0.7,
        first_matched_at=ORA, last_confirmed_at=ORA,
    )
    per_ref, per_listing = _indicizza_attivi([ancora_vivo, finito])

    toccati = _rompi_contraddizioni(
        per_ref, per_listing, spoticar_ref="111", listing_id="aaa", ora=ORA,
        as_attivi={"vivo", "aaa"}, sp_attivi={"111"},
    )

    assert toccati == 2
    assert (ancora_vivo.broken_at, ancora_vivo.superseded_at) == (ORA, None)
    assert (finito.broken_at, finito.superseded_at) == (None, ORA)


def test_una_coppia_conclusa_non_occupa_piu_i_suoi_lati():
    conclusa = SpoticarMatch(
        spoticar_ref="111", listing_id="aaa", method="larga", confidence=0.9,
        first_matched_at=ORA, last_confirmed_at=ORA, superseded_at=ORA,
    )
    per_ref, per_listing = _indicizza_attivi([conclusa])
    assert not per_ref.get("111") and not per_listing.get("aaa")


# --- Le copie non partecipano (segnalazione BI del 05/09/2026) --------------
#
# Il 5% del parco AutoScout24 sono copie dello stesso annuncio (`duplicate_of`).
# Senza il filtro l'originale e la sua copia hanno la stessa chiave, la regola
# "uno e uno soltanto" sospende la coppia, e l'auto Spoticar risulta assente
# dall'altro canale proprio dai venditori che ripubblicano di piu'.


def test_la_larga_ignora_le_copie_autoscout(db_session):
    _as24(db_session, "orig", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _as24(db_session, "copia", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    _spoticar(db_session, "111", "Citroen", "C3", dt.date(2025, 5, 1), 3000)
    db_session.flush()
    db_session.get(Listing, "copia").duplicate_of = "orig"
    db_session.commit()

    assert passata_larga(db_session, ora=ORA) == 1
    m = db_session.query(SpoticarMatch).one()
    assert m.listing_id == "orig"
