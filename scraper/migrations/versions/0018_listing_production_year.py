from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_listing_production_year"
down_revision = "0017_listing_republished_as"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # L'anno di fabbricazione e il mercato d'origine, dalla scheda di
    # dettaglio. Un'auto importata puo' essere immatricolata in Italia anni
    # dopo essere stata costruita, e con la sola prima immatricolazione finisce
    # fra le auto dell'anno sbagliato (caso Auto1 TX23858 dell'01/11/2026: Q3
    # immatricolata nel 2023, fabbricata nel 2016). NULL quando la pagina non
    # li dice: mai l'anno di immatricolazione al loro posto.
    op.add_column("listings", sa.Column("production_year", sa.SmallInteger, nullable=True))
    op.add_column("listings", sa.Column("original_market", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("listings", "original_market")
    op.drop_column("listings", "production_year")
