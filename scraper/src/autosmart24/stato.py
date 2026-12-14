"""Chi cambia lo stato di un annuncio, per il registro dei cambi di stato.

`listings` tiene solo lo stato di oggi: una vendita poi smentita non lascia
traccia. Il registro `listing_status_history` (migrazione 0019) ne tiene una
riga per ogni cambio, scritta da un trigger di PostgreSQL nella stessa
transazione: copre per costruzione ogni percorso, compresi gli script una
tantum e l'SQL scritto a mano.

Il trigger legge l'origine da `listings.status_origin` e poi la azzera: ogni
percorso la dichiara insieme allo stato, con `cambia_stato`. Un cambio che non
la dichiara finisce nel registro come `non_dichiarata`, e si vede.

Chiesto dalla BI il 09/12/2026: dopo una settimana di confronto con
`bi.listing_snapshot_daily`, la fotografia giornaliera (15 GB) si cancella.
"""
from sqlalchemy.orm.attributes import flag_modified

from autosmart24.db.models import Listing

# Il giro di ricerca
RICERCA_NUOVO = "ricerca_nuovo"                  # annuncio mai visto: nasce attivo
RICERCA_RITORNO = "ricerca_ritorno"              # di nuovo nella ricerca dopo venduto/quarantena/ritirato
CONFERMA_VENDITA = "conferma_vendita"            # sparito e confermato dalla doppia verifica

# La riclassificazione notturna (scripts/riclassifica.py)
RICLASSIFICAZIONE_SPARIZIONI = "riclassificazione_sparizioni"
RICLASSIFICAZIONE_REDIRECT = "riclassificazione_redirect"
RICLASSIFICAZIONE_QUARANTENA = "riclassificazione_quarantena"
RICLASSIFICAZIONE_RIPUBBLICAZIONI = "riclassificazione_ripubblicazioni_tardive"
RETI_GEMELLE = "reti_gemelle_vendute_insieme"
RETI_VENDITE_DUPLICATE = "reti_vendite_duplicate"


def cambia_stato(row: Listing, stato: str, origine: str) -> None:
    """Cambia lo stato e dichiara chi l'ha cambiato.

    `flag_modified` obbliga l'ORM a mandare `status_origin` nell'UPDATE anche
    quando il valore in memoria e' uguale a quello di un cambio precedente: nel
    database il trigger l'ha gia' azzerato, e senza l'origine il cambio
    risulterebbe non dichiarato.
    """
    row.status = stato
    row.status_origin = origine
    flag_modified(row, "status_origin")
