from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_listing_status_history"
down_revision = "0018_listing_production_year"
branch_labels = None
depends_on = None


# Il registro dei cambi di stato, chiesto dalla BI il 09/12/2026.
#
# `listings` tiene solo lo stato di oggi: una vendita smentita, un ritorno in
# vendita, una quarantena risolta non lasciano traccia. La fotografia
# giornaliera della BI (bi.listing_snapshot_daily, 15 GB al 06/12) era l'unico
# posto dove il percorso degli stati sopravviveva; questo registro la
# sostituisce, e dopo una settimana di confronto la fotografia si cancella.
#
# Scritto da trigger e non dal codice: un trigger copre ogni percorso per
# costruzione -- il giro di ricerca, la riclassificazione notturna, gli script
# una tantum, l'SQL scritto a mano -- e scrive nella stessa transazione del
# cambio. L'origine la dichiara chi cambia lo stato, in listings.status_origin
# (autosmart24.stato.cambia_stato); il trigger la copia e la riporta a NULL.
# Un cambio senza origine dichiarata risulta `non_dichiarata`.
#
# Righe:
#   nascita       status_before NULL, status_after lo stato iniziale
#   cambio        status_before e status_after diversi
#   cancellazione status_after NULL (script di potatura); l'origine viene dalla
#                 variabile di sessione autosmart24.origine, se impostata
#
# recorded_at in UTC senza fuso, come ogni timestamp di questo database, e con
# clock_timestamp(): l'ora del cambio, non quella d'inizio della transazione,
# che nel giro notturno puo' precederla di parecchi minuti.
#
# Attenzione: il trigger d'inserimento e' BEFORE, quindi un futuro
# INSERT ... ON CONFLICT su listings registrerebbe una nascita anche quando
# finisce in UPDATE o in niente. Oggi su listings non ci sono upsert.
#
# Nessuna chiave esterna verso listings: la storia di un annuncio cancellato
# deve restare.

_FUNZIONI = """
CREATE FUNCTION registra_cambio_stato() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO listing_status_history
            (listing_id, status_before, status_after, recorded_at, origin)
        VALUES (NEW.id, NULL, NEW.status, timezone('UTC', clock_timestamp()),
                COALESCE(NEW.status_origin, 'non_dichiarata'));
    ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
        INSERT INTO listing_status_history
            (listing_id, status_before, status_after, recorded_at, origin)
        VALUES (NEW.id, OLD.status, NEW.status, timezone('UTC', clock_timestamp()),
                COALESCE(NEW.status_origin, 'non_dichiarata'));
    END IF;
    NEW.status_origin := NULL;
    RETURN NEW;
END
$$;

CREATE FUNCTION registra_cancellazione() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO listing_status_history
        (listing_id, status_before, status_after, recorded_at, origin)
    VALUES (OLD.id, OLD.status, NULL, timezone('UTC', clock_timestamp()),
            COALESCE(NULLIF(current_setting('autosmart24.origine', true), ''),
                     'non_dichiarata'));
    RETURN OLD;
END
$$;

CREATE TRIGGER listings_registro_inserimento
    BEFORE INSERT ON listings
    FOR EACH ROW EXECUTE FUNCTION registra_cambio_stato();

-- Il WHEN tiene fuori i milioni di UPDATE notturni che non toccano lo stato
-- (last_seen_at, prezzi, schede): per loro la funzione non parte nemmeno.
CREATE TRIGGER listings_registro_cambio
    BEFORE UPDATE ON listings
    FOR EACH ROW
    WHEN (OLD.status IS DISTINCT FROM NEW.status OR NEW.status_origin IS NOT NULL)
    EXECUTE FUNCTION registra_cambio_stato();

CREATE TRIGGER listings_registro_cancellazione
    AFTER DELETE ON listings
    FOR EACH ROW EXECUTE FUNCTION registra_cancellazione();
"""


def upgrade() -> None:
    # La migrazione gira all'avvio del container. ADD COLUMN senza default non
    # riscrive la tabella, ma vuole un lock esclusivo che si tiene fino alla
    # fine: se un lettore lungo e' aperto su listings, meglio fallire in 30 s
    # (il container riparte e riprova) che bloccare dietro di se' ogni query
    # di dashboard e BI.
    op.execute("SET LOCAL lock_timeout = '30s'")
    op.add_column("listings", sa.Column("status_origin", sa.String(48), nullable=True))
    op.create_table(
        "listing_status_history",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("listing_id", sa.String(36), nullable=False),
        sa.Column("status_before", sa.String(16), nullable=True),
        sa.Column("status_after", sa.String(16), nullable=True),
        sa.Column("recorded_at", sa.DateTime, nullable=False),
        sa.Column("origin", sa.String(48), nullable=False),
    )
    op.create_index(
        "ix_listing_status_history_listing", "listing_status_history",
        ["listing_id", "recorded_at"],
    )
    op.create_index(
        "ix_listing_status_history_recorded_at", "listing_status_history", ["recorded_at"],
    )
    op.execute(_FUNZIONI)
    # Una riga di partenza per ogni annuncio esistente: senza, lo stato di un
    # annuncio che non cambia mai non si ricostruisce dal registro. Scritta
    # sotto lo stesso lock dei trigger, quindi senza buchi fra le due. Non e'
    # un recupero del passato: dice solo lo stato al momento della migrazione.
    op.execute("""
        INSERT INTO listing_status_history
            (listing_id, status_before, status_after, recorded_at, origin)
        SELECT id, NULL, status, timezone('UTC', clock_timestamp()), 'stato_iniziale'
          FROM listings
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS listings_registro_cancellazione ON listings")
    op.execute("DROP TRIGGER IF EXISTS listings_registro_cambio ON listings")
    op.execute("DROP TRIGGER IF EXISTS listings_registro_inserimento ON listings")
    op.execute("DROP FUNCTION IF EXISTS registra_cancellazione()")
    op.execute("DROP FUNCTION IF EXISTS registra_cambio_stato()")
    # Il registro NON si cancella: dopo la cancellazione della fotografia
    # giornaliera della BI e' l'unica storia degli stati. Si mette da parte.
    # Si rinominano anche indici e sequenza, o una nuova upgrade li troverebbe occupati.
    op.execute("ALTER TABLE listing_status_history RENAME TO listing_status_history_archiviata")
    for vecchio in ("listing_status_history_pkey", "ix_listing_status_history_listing",
                    "ix_listing_status_history_recorded_at"):
        op.execute(f"ALTER INDEX {vecchio} RENAME TO {vecchio}_archiviato")
    op.execute("ALTER SEQUENCE listing_status_history_id_seq "
               "RENAME TO listing_status_history_id_seq_archiviata")
    op.drop_column("listings", "status_origin")
