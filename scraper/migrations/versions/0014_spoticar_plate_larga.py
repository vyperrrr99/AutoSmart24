from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_spoticar_plate_larga"
down_revision = "0013_spoticar_dealer_last_listed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Misurato il 05/09/2026: per alcune auto il campo "Targa" della scheda non
    # contiene una targa ma un codice interno di stock da 17 caratteri
    # ("A1000000002403616"), che il sito replica anche nel numero di telaio.
    # Con varchar(16) il commit della coda di dettaglio falliva e il giro
    # moriva per intero, accoppiamento compreso.
    #
    # Allargare non riscrive la tabella: in PostgreSQL aumentare la lunghezza
    # di un varchar e' un'operazione solo sul catalogo.
    op.alter_column(
        "spoticar_listings", "plate",
        existing_type=sa.String(16), type_=sa.String(32), existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "spoticar_listings", "plate",
        existing_type=sa.String(32), type_=sa.String(16), existing_nullable=True,
    )
