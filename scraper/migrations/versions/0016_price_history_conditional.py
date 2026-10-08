from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_price_history_conditional"
down_revision = "0015_spoticar_match_superseded"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Il flag «Prezzo con condizioni» accanto a ogni prezzo registrato: senza,
    # un ribasso da 15.000 a 13.500 EUR e lo stesso prezzo diventato valido solo
    # con finanziamento sono indistinguibili. Le righe gia' scritte restano
    # NULL: non sappiamo cosa valesse allora, e non lo scriviamo come False.
    op.add_column(
        "price_history", sa.Column("is_conditional_price", sa.Boolean(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("price_history", "is_conditional_price")
