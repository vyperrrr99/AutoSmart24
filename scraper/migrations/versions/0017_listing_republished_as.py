from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_listing_republished_as"
down_revision = "0016_price_history_conditional"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Quale annuncio continua una vendita tolta perche' ripubblicata. Chiesto
    # dalla BI il 12/10/2026: senza, il tempo di vendita partiva dall'ultimo
    # annuncio della catena, e la BI ricostruiva il legame con una copia della
    # nostra regola.
    op.add_column("listings", sa.Column("republished_as", sa.String(36), nullable=True))


def downgrade() -> None:
    op.drop_column("listings", "republished_as")
