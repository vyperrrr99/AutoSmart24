from __future__ import annotations

import datetime as dt
import logging
import re
import unicodedata
from collections import defaultdict
from typing import Container, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from autosmart24.db.models import (
    Listing, SpoticarDealerMap, SpoticarListing, SpoticarMatch,
)

logger = logging.getLogger(__name__)

_NON_ALFANUM = re.compile(r"[^a-z0-9]+")

# La passata larga accoppia su una chiave esatta, quindi la confidenza e' alta
# ma non massima: resta il caso di due auto identiche nello stesso stato.
CONFIDENZA_LARGA = 0.9


def normalizza(testo: str | None) -> str:
    """Minuscolo, senza accenti, senza punteggiatura, spazi ridotti a uno solo.

    La garanzia e' solo questa: "Citroën" e "CITROEN" diventano la stessa
    stringa. La funzione non inserisce ne' toglie separatori, quindi non
    unifica una grafia spaziata da una attaccata: "DS 3" e "DS3" restano
    diversi apposta -- vedi il commento sotto.
    """
    if not testo:
        return ""
    piatto = unicodedata.normalize("NFKD", testo)
    piatto = "".join(c for c in piatto if not unicodedata.combining(c))
    return " ".join(_NON_ALFANUM.sub(" ", piatto.lower()).split())


# Misurato sui dati reali, non ipotizzato: i marchi Stellantis (Fiat,
# Peugeot, Citroen, Jeep, Opel -- circa 10.500 delle 16.198 auto Spoticar)
# nominano i modelli allo stesso modo sui due siti, percio' la passata larga
# funziona per il grosso del parco senza bisogno di altro. I marchi con
# tassonomie divergenti non passeranno mai da qui, e allargare la regex non
# li salverebbe: AutoScout24 chiama una Mercedes "200"/"220"/"250" dove
# Spoticar scrive "classe-a"/"cla"/"glb"/"glc", e DS e' incoerente perfino al
# suo interno ("ds-3", "ds7", "ds-ndeg4"). Nessuna normalizzazione di
# punteggiatura o spazi collega "220" a "classe-a". Recuperare questi casi e'
# compito della passata stretta dentro un concessionario gia' mappato, non
# di questa funzione.


def _chiave(brand, model, first_registration, mileage_km):
    if first_registration is None or mileage_km is None:
        return None
    return (
        normalizza(brand),
        normalizza(model),
        first_registration.year,
        first_registration.month,
        mileage_km,
    )


# L'invariante che tiene in piedi tutto il confronto dei prezzi: al massimo un
# accoppiamento non rotto per ogni `spoticar_ref` e al massimo uno per ogni
# `listing_id`. Se un'auto Spoticar resta legata a due auto AutoScout24 diverse,
# ogni query sui differenziali la conta due volte e riporta uno scarto contro
# un'auto che non e' quella -- cioe' inventa una differenza di prezzo che non
# esiste, il difetto peggiore possibile per questo sottosistema.
#
# I due indici si costruiscono una volta sola dagli accoppiamenti gia' a
# database e si aggiornano in memoria: cosi' il controllo costa nulla per
# coppia, invece di una SELECT per ogni inserimento.


def _indicizza_attivi(
    matches: Iterable[SpoticarMatch],
) -> tuple[dict[str, list[SpoticarMatch]], dict[str, list[SpoticarMatch]]]:
    per_ref: dict[str, list[SpoticarMatch]] = defaultdict(list)
    per_listing: dict[str, list[SpoticarMatch]] = defaultdict(list)
    for m in matches:
        if m.broken_at is None and m.superseded_at is None:
            per_ref[m.spoticar_ref].append(m)
            per_listing[m.listing_id].append(m)
    return per_ref, per_listing


def _registra_attivo(per_ref, per_listing, match: SpoticarMatch) -> None:
    if match not in per_ref[match.spoticar_ref]:
        per_ref[match.spoticar_ref].append(match)
    if match not in per_listing[match.listing_id]:
        per_listing[match.listing_id].append(match)


class _StatoAttivo:
    """Risponde a `id in stato` guardando lo status dell'annuncio.

    Le contraddizioni sono poche per giro: interrogare solo quelle costa meno
    che caricare in memoria gli id di tutti i 300.000 annunci attivi.
    """

    def __init__(self, session: Session, modello) -> None:
        self._session = session
        self._modello = modello

    def __contains__(self, chiave: str) -> bool:
        riga = self._session.get(self._modello, chiave)
        return riga is not None and riga.status == "active"


def _rompi_contraddizioni(
    per_ref, per_listing, *, spoticar_ref: str, listing_id: str, ora: dt.datetime,
    as_attivi: Container[str], sp_attivi: Container[str],
) -> int:
    """Libera i lati di questa coppia da ogni accoppiamento in corso che li occupa.

    Contraddice chi tiene occupato uno dei due lati puntando a un partner
    diverso, e la coppia nuova vince perche' e' quella che l'evidenza appena
    raccolta sostiene. Ma come si chiude la vecchia dipende dal suo partner:

    - se il partner e' ancora in vendita, le due coppie erano in competizione
      nello stesso momento e la vecchia era sbagliata: `broken_at` (smentita);
    - se il partner non e' piu' attivo, la vecchia coppia era vera ed e'
      finita -- tipicamente un annuncio venduto e l'auto ripubblicata con un
      id nuovo: `superseded_at` (conclusa). E' la riga che porta la data di
      sparizione, e la BI la usa per distinguere vendite da ritiri.

    Restituisce quante righe ha chiuso, nell'uno o nell'altro modo.
    """
    chiusi = 0
    # Una stessa riga puo' comparire in tutte e due le liste (stesso ref e
    # stesso listing_id): il controllo sulle due date la salta la seconda volta.
    for m in list(per_ref.get(spoticar_ref, ())) + list(per_listing.get(listing_id, ())):
        if m.broken_at is not None or m.superseded_at is not None:
            continue
        if m.spoticar_ref == spoticar_ref and m.listing_id == listing_id:
            continue
        # Il lato che m condivide con la coppia nuova e' conteso; l'altro e' il
        # vecchio partner, ed e' il suo stato a decidere.
        if m.spoticar_ref == spoticar_ref:
            partner_finito = m.listing_id not in as_attivi
        else:
            partner_finito = m.spoticar_ref not in sp_attivi
        if partner_finito:
            m.superseded_at = ora
            logger.info(
                "Spoticar: concluso l'accoppiamento %s<->%s (partner non piu' attivo),"
                " sostituito da %s<->%s",
                m.spoticar_ref, m.listing_id, spoticar_ref, listing_id,
            )
            chiusi += 1
            continue
        m.broken_at = ora
        # Un accoppiamento rotto e' un evento vero, non rumore: chi guarda i
        # differenziali deve poter risalire a quale coppia e' stata sostituita
        # e da cosa.
        logger.warning(
            "Spoticar: rotto l'accoppiamento %s<->%s (metodo %s), sostituito da %s<->%s",
            m.spoticar_ref, m.listing_id, m.method, spoticar_ref, listing_id,
        )
        chiusi += 1
    return chiusi


def passata_larga(session: Session, *, ora: dt.datetime) -> int:
    """Accoppia ignorando il venditore, su marca+modello+mese+km esatto.

    Dove la chiave individua piu' di un'auto da un lato o dall'altro il match
    resta *sospeso*: scegliere a caso produrrebbe un dato plausibile e falso,
    che e' peggio di un dato mancante.
    """
    per_chiave_as24: dict[tuple, list[str]] = defaultdict(list)
    for riga in session.execute(
        select(
            Listing.id, Listing.brand, Listing.model,
            Listing.first_registration, Listing.mileage_km,
        ).where(Listing.status == "active", Listing.duplicate_of.is_(None))
    ):
        k = _chiave(riga.brand, riga.model, riga.first_registration, riga.mileage_km)
        if k:
            per_chiave_as24[k].append(riga.id)

    per_chiave_sp: dict[tuple, list[str]] = defaultdict(list)
    for riga in session.execute(
        select(
            SpoticarListing.ref, SpoticarListing.brand, SpoticarListing.model,
            SpoticarListing.first_registration, SpoticarListing.mileage_km,
        ).where(SpoticarListing.status == "active")
    ):
        k = _chiave(riga.brand, riga.model, riga.first_registration, riga.mileage_km)
        if k:
            per_chiave_sp[k].append(riga.ref)

    # Indicizzato su tutti i method, non solo "larga": la passata stretta
    # (task 10) puo' aver gia' accoppiato la stessa coppia con una tolleranza
    # sul km. Filtrare qui su method=="larga" farebbe nascere una seconda riga
    # per la stessa coppia non appena i due km tornassero in accordo esatto:
    # oggi il vincolo di unicita' su (spoticar_ref, listing_id) lo farebbe
    # esplodere al commit, il che e' meglio di scriverlo ma resta un giro
    # perso -- il posto dove non farlo succedere e' qui.
    tutti = list(session.execute(select(SpoticarMatch)).scalars())
    esistenti = {(m.spoticar_ref, m.listing_id): m for m in tutti}
    # Indicizzare per lato, e non solo per coppia, e' cio' che chiude il buco:
    # la chiave (spoticar_ref, listing_id) da sola non si accorge che quel ref
    # -- o quel listing_id -- e' gia' legato a un partner *diverso*. Senza
    # questo, una passata larga che trova per sp1 la chiave esatta di as2
    # mentre sp1 era gia' accoppiato ad as1 lascia due righe attive per sp1.
    attivi_per_ref, attivi_per_listing = _indicizza_attivi(tutti)
    as_attivi = _StatoAttivo(session, Listing)
    sp_attivi = _StatoAttivo(session, SpoticarListing)

    nuovi = 0
    for k, ref_list in per_chiave_sp.items():
        id_list = per_chiave_as24.get(k, [])
        # Uno e uno soltanto da ciascun lato: altrimenti e' ambiguo.
        if len(ref_list) != 1 or len(id_list) != 1:
            continue
        ref, listing_id = ref_list[0], id_list[0]
        _rompi_contraddizioni(
            attivi_per_ref, attivi_per_listing,
            spoticar_ref=ref, listing_id=listing_id, ora=ora,
            as_attivi=as_attivi, sp_attivi=sp_attivi,
        )
        esistente = esistenti.get((ref, listing_id))
        if esistente is not None:
            esistente.last_confirmed_at = ora
            esistente.broken_at = None
            esistente.superseded_at = None
            if esistente.method == "stretta":
                # Una chiave esatta e' un'evidenza piu' forte di una
                # tolleranza sul km: la coppia sale di metodo invece di
                # restare marcata come stretta, e non genera una riga in piu'.
                esistente.method = "larga"
                esistente.confidence = CONFIDENZA_LARGA
            _registra_attivo(attivi_per_ref, attivi_per_listing, esistente)
            continue
        nuovo = SpoticarMatch(
            spoticar_ref=ref, listing_id=listing_id,
            method="larga", confidence=CONFIDENZA_LARGA,
            first_matched_at=ora, last_confirmed_at=ora,
        )
        session.add(nuovo)
        _registra_attivo(attivi_per_ref, attivi_per_listing, nuovo)
        nuovi += 1

    # La sessione e' costruita con autoflush=False (vedi db/session.py):
    # senza un flush esplicito i nuovi SpoticarMatch restano pending e una
    # query fatta subito dopo da chi chiama non li vedrebbe.
    session.flush()
    return nuovi


# Quanti accoppiamenti servono per credere che due venditori siano lo stesso.
#
# Tre e' un punto di partenza, non una misura: va rivisto guardando la
# distribuzione reale dei conteggi dopo i primi giri. Troppo basso e due
# concessionari vicini che vendono le stesse utilitarie si fondono; troppo
# alto e i piccoli non entrano mai in mappa.
SOGLIA_MAPPA = 3

# Di quanto puo' differire il chilometraggio nella passata stretta. Dentro un
# concessionario mappato lo spazio e' di poche decine di auto, quindi allentare
# il criterio costa poco; fuori sarebbe pericoloso. Punto di partenza, non
# misura: va rivisto insieme a SOGLIA_MAPPA.
TOLLERANZA_KM = 500

# Piu' bassa della larga: il criterio e' approssimato, e l'analisi deve poter
# distinguere i due gruppi per decidere se questa passata serve davvero.
# Anche questa e' un punto di partenza, non una misura.
CONFIDENZA_STRETTA = 0.7


def deduci_mappa_concessionari(
    session: Session, *, soglia: int = SOGLIA_MAPPA, ora: dt.datetime
) -> int:
    """Conta le coppie (concessionario Spoticar, venditore AutoScout24)
    emerse dagli accoppiamenti, e promuove quelle sopra soglia.

    La mappa e' dedotta, non dichiarata: i nomi non sempre coincidono (un
    concessionario reale in rete si chiama "GUADAGNI S.P.A." senza menzionare
    Spoticar da nessuna parte), quindi l'unico segnale affidabile e' quante
    volte gli accoppiamenti gia' trovati dalla passata larga collegano lo
    stesso paio di venditori.
    """
    conteggi: dict[tuple[str, int], int] = defaultdict(int)
    righe = session.execute(
        select(SpoticarListing.dealer_geo_code, Listing.dealer_id)
        .select_from(SpoticarMatch)
        .join(SpoticarListing, SpoticarListing.ref == SpoticarMatch.spoticar_ref)
        .join(Listing, Listing.id == SpoticarMatch.listing_id)
        .where(
            SpoticarMatch.broken_at.is_(None),
            SpoticarListing.dealer_geo_code.is_not(None),
            Listing.dealer_id.is_not(None),
        )
    )
    for geo_code, dealer_id in righe:
        conteggi[(geo_code, dealer_id)] += 1

    nuove = 0
    for (geo_code, dealer_id), n in conteggi.items():
        if n < soglia:
            continue
        riga = session.get(SpoticarDealerMap, (geo_code, dealer_id))
        if riga is None:
            session.add(
                SpoticarDealerMap(
                    geo_code=geo_code, dealer_id=dealer_id,
                    match_count=n, confirmed=True, derived_at=ora,
                )
            )
            nuove += 1
        else:
            riga.match_count = n
            riga.derived_at = ora

    # Stesso motivo di passata_larga: senza flush, una passata_stretta
    # chiamata subito dopo nella stessa sessione (senza un commit in mezzo)
    # interrogherebbe SpoticarDealerMap e non vedrebbe le righe appena
    # aggiunte -- l'autoflush e' disattivato (vedi db/session.py).
    session.flush()
    return nuove


def passata_stretta(
    session: Session, *, tolleranza_km: int = TOLLERANZA_KM, ora: dt.datetime
) -> int:
    """Riaccoppia con criteri piu' larghi, ma solo dentro una coppia mappata.

    Recupera i casi che la passata larga perde -- chilometraggio aggiornato su
    un lato solo, versione scritta diversamente -- senza pagarli in falsi
    positivi, perche' lo spazio di ricerca sono le poche decine di auto di quel
    concessionario.

    A differenza della larga, qui NON si richiede che marca+modello siano
    uguali dopo normalizza(): si richiede solo la marca. Misurato sui dati
    reali del 04/09/2026: i due siti non si limitano a scrivere i modelli in
    modo diverso, usano tassonomie incompatibili. AutoScout24 chiama una
    Mercedes "180"/"200"/"220"/"250" dove Spoticar scrive
    "classe-a"/"cla"/"glb"/"glc", e la sigla DS e' incoerente perfino con se
    stessa su Spoticar ("ds-3", "ds7", "ds-ndeg4"). Pretendere l'uguaglianza
    del modello vorrebbe dire che questa passata non recupera mai proprio le
    auto per cui esiste.
    Il motivo per cui e' sicuro toglierlo e' che la regola "uno e uno
    soltanto" resta: se allentare il criterio rende compatibili due
    candidati, la coppia resta sospesa, non indovinata. Dentro un
    concessionario gia' mappato, marca + mese di immatricolazione esatto +
    chilometraggio entro tolleranza e' gia' un'impronta forte da sola. Chi
    volesse rimettere il controllo sul modello deve prima rimisurare, non
    fidarsi di questo commento.
    """
    # Si caricano *tutti* gli accoppiamenti, rotti compresi: i rotti non
    # occupano piu' un lato (quindi non filtrano i candidati) ma la loro riga
    # esiste ancora, e il vincolo di unicita' su (spoticar_ref, listing_id)
    # impedisce di scriverne una seconda per la stessa coppia. Se la coppia
    # torna a essere l'unica compatibile, si riattiva la riga che c'e' invece
    # di aggiungerne una gemella.
    tutti = list(session.execute(select(SpoticarMatch)).scalars())
    esistenti = {(m.spoticar_ref, m.listing_id): m for m in tutti}
    in_corso = [m for m in tutti if m.broken_at is None and m.superseded_at is None]
    gia_accoppiati_sp = {m.spoticar_ref for m in in_corso}
    gia_accoppiati_as = {m.listing_id for m in in_corso}
    attivi_per_ref, attivi_per_listing = _indicizza_attivi(tutti)
    as_attivi = _StatoAttivo(session, Listing)
    sp_attivi = _StatoAttivo(session, SpoticarListing)

    coppie = session.execute(
        select(SpoticarDealerMap.geo_code, SpoticarDealerMap.dealer_id)
        .where(SpoticarDealerMap.confirmed.is_(True))
        .order_by(SpoticarDealerMap.geo_code, SpoticarDealerMap.dealer_id)
    ).all()
    if not coppie:
        session.flush()
        return 0

    # Lo spazio di ricerca e' TUTTA la passata, non la singola coppia
    # (geo_code, dealer_id). La chiave primaria di SpoticarDealerMap e' la
    # coppia, e deduci_mappa_concessionari promuove ogni coppia sopra soglia
    # senza regola "un solo geo per venditore": piu' codici geografici
    # Spoticar possono quindi mappare legittimamente sullo stesso venditore
    # AutoScout24 -- e' la forma normale di una rete (piu' punti vendita
    # della stessa ragione sociale), non un caso limite. Calcolando la
    # compatibilita' dentro il ciclo sulle coppie, un'auto AutoScout24
    # contesa fra due annunci Spoticar di due geo diversi ma dello stesso
    # venditore sembrerebbe unica a entrambe le iterazioni e finirebbe
    # accoppiata alla prima capitata: la scelta dipenderebbe dall'ordine di
    # iterazione, cioe' proprio il falso positivo che la regola "uno e uno
    # soltanto" esiste per impedire.
    geo_codes = sorted({g for g, _ in coppie})
    dealer_ids = sorted({d for _, d in coppie})
    dealer_per_geo: dict[str, list[int]] = defaultdict(list)
    for g, d in coppie:
        dealer_per_geo[g].append(d)

    candidati_sp = [
        r for r in session.execute(
            select(SpoticarListing)
            .where(
                SpoticarListing.dealer_geo_code.in_(geo_codes),
                SpoticarListing.status == "active",
            )
            .order_by(SpoticarListing.ref)
        ).scalars()
        if r.ref not in gia_accoppiati_sp
    ]
    candidati_as = [
        r for r in session.execute(
            select(Listing)
            .where(
                Listing.dealer_id.in_(dealer_ids), Listing.status == "active",
                Listing.duplicate_of.is_(None),
            )
            .order_by(Listing.id)
        ).scalars()
        if r.id not in gia_accoppiati_as
    ]

    # Le auto AutoScout24 si raggruppano su (venditore, immatricolazione,
    # marca normalizzata): senza questo indice il confronto sarebbe di tutti
    # contro tutti, e su una rete mappata per intero sono ~16.000 annunci per
    # lato, cioe' centinaia di milioni di confronti a giro.
    as_per_chiave: dict[tuple[int, dt.date, str], list[Listing]] = defaultdict(list)
    for a in candidati_as:
        if a.dealer_id is None or a.first_registration is None or a.mileage_km is None:
            continue
        as_per_chiave[(a.dealer_id, a.first_registration, normalizza(a.brand))].append(a)

    # La compatibilita' si calcola tutta in anticipo, non si aggiorna via via
    # che si accoppia: se lo si facesse in corsa, l'esito dipenderebbe
    # dall'ordine di iterazione. Un'auto AutoScout24 davvero ambigua fra due
    # annunci Spoticar (ciascuno con un solo candidato dal proprio lato)
    # finirebbe accoppiata al primo capitato invece di restare sospesa -- ed
    # e' esattamente il tipo di falso positivo che il criterio allentato non
    # deve produrre.
    compatibili_per_sp: dict[str, list[Listing]] = {}
    compatibili_per_as: dict[str, list[SpoticarListing]] = defaultdict(list)
    for sp in candidati_sp:
        if sp.first_registration is None or sp.mileage_km is None:
            continue
        marca = normalizza(sp.brand)
        compatibili: list[Listing] = []
        # Un annuncio ha un solo dealer_id, e la chiave primaria della mappa
        # impedisce che lo stesso venditore compaia due volte sotto lo stesso
        # geo: nessun annuncio puo' quindi finire due volte in questa lista.
        for dealer_id in dealer_per_geo.get(sp.dealer_geo_code, ()):
            for a in as_per_chiave.get((dealer_id, sp.first_registration, marca), ()):
                if abs(a.mileage_km - sp.mileage_km) <= tolleranza_km:
                    compatibili.append(a)
        compatibili_per_sp[sp.ref] = compatibili
        for a in compatibili:
            compatibili_per_as[a.id].append(sp)

    nuovi = 0
    for sp in candidati_sp:
        compatibili = compatibili_per_sp.get(sp.ref, [])
        # Uno e uno soltanto dal lato Spoticar: altrimenti e' ambiguo.
        if len(compatibili) != 1:
            continue
        scelto = compatibili[0]
        # ...e simmetricamente uno e uno soltanto dal lato AutoScout24:
        # l'auto scelta non deve essere il candidato anche di un altro
        # annuncio Spoticar rimasto in lista.
        if len(compatibili_per_as[scelto.id]) != 1:
            continue
        # Difensivo: il filtro sui candidati dovrebbe gia' escludere chi e'
        # gia' accoppiato, quindi qui non dovrebbe esserci niente da rompere.
        # Ma l'invariante "al massimo un accoppiamento attivo per ref e per
        # listing_id" deve valere qualunque sia la passata che scrive, non
        # solo finche' il filtro a monte resta com'e' oggi.
        _rompi_contraddizioni(
            attivi_per_ref, attivi_per_listing,
            spoticar_ref=sp.ref, listing_id=scelto.id, ora=ora,
            as_attivi=as_attivi, sp_attivi=sp_attivi,
        )
        esistente = esistenti.get((sp.ref, scelto.id))
        if esistente is not None:
            # Coppia gia' vista e poi rotta, che ora torna a essere l'unica
            # compatibile: si riattiva la riga esistente. `method` diventa
            # "stretta" perche' e' questo il criterio che la sostiene adesso
            # -- se la reggesse ancora la chiave esatta, passata_larga (che
            # gira prima) l'avrebbe gia' riattivata e questo ref non sarebbe
            # nemmeno fra i candidati. `first_matched_at` non si tocca: e' la
            # prima volta che la coppia e' stata vista, non l'ultima.
            esistente.broken_at = None
            esistente.superseded_at = None
            esistente.last_confirmed_at = ora
            esistente.method = "stretta"
            esistente.confidence = CONFIDENZA_STRETTA
            _registra_attivo(attivi_per_ref, attivi_per_listing, esistente)
        else:
            nuovo = SpoticarMatch(
                spoticar_ref=sp.ref, listing_id=scelto.id,
                method="stretta", confidence=CONFIDENZA_STRETTA,
                first_matched_at=ora, last_confirmed_at=ora,
            )
            session.add(nuovo)
            _registra_attivo(attivi_per_ref, attivi_per_listing, nuovo)
            # Contato solo qui: come in passata_larga, il valore restituito
            # sono le righe *nuove*, non le riattivazioni.
            nuovi += 1
        gia_accoppiati_sp.add(sp.ref)
        gia_accoppiati_as.add(scelto.id)

    # Stesso motivo di passata_larga: senza flush, chi chiama subito dopo
    # nella stessa sessione (senza un commit in mezzo) non vedrebbe i nuovi
    # SpoticarMatch -- l'autoflush e' disattivato (vedi db/session.py).
    session.flush()
    return nuovi
