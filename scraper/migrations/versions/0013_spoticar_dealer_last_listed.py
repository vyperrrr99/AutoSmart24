from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_spoticar_dealer_last_listed"
down_revision = "0012_spoticar"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable, senza server_default: un concessionario esistente non ha mai
    # avuto le sue pagine di lista "appena lette" da questa colonna, quindi
    # NULL (mai visitato dal ciclo delle liste, mandato per primo dal
    # round-robin) e' il valore corretto per ogni riga gia' a database, non
    # un placeholder da riempire in un secondo momento.
    op.add_column(
        "spoticar_dealers",
        sa.Column("last_listed_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("spoticar_dealers", "last_listed_at")
