from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# La colonna JSONB non e' raggiungibile in modo affidabile da un semplice
# `import sqlalchemy as sa` -- il sottomodulo dialects.postgresql non viene
# importato come effetto collaterale. Import esplicito, come in models.py.
from sqlalchemy.dialects import postgresql

revision = "0012_spoticar"
down_revision = "0011_redirect_to"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "spoticar_dealers",
        sa.Column("geo_code", sa.String(16), primary_key=True),
        sa.Column("name", sa.String(256), nullable=True),
        sa.Column("city", sa.String(128), nullable=True),
        sa.Column("zip_code", sa.String(16), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("url", sa.String(512), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "spoticar_listings",
        sa.Column("ref", sa.String(24), primary_key=True),
        sa.Column("vo_id", sa.String(24), nullable=True),
        sa.Column("url", sa.String(512), nullable=False),
        sa.Column(
            "dealer_geo_code", sa.String(16),
            sa.ForeignKey("spoticar_dealers.geo_code"), nullable=True,
        ),
        sa.Column("brand", sa.String(64), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("version", sa.String(256), nullable=True),
        sa.Column("first_registration", sa.Date(), nullable=True),
        sa.Column("mileage_km", sa.Integer(), nullable=True),
        sa.Column("price", sa.Integer(), nullable=True),
        sa.Column("fuel", sa.String(64), nullable=True),
        sa.Column("gearbox", sa.String(64), nullable=True),
        sa.Column("warranty", sa.String(128), nullable=True),
        sa.Column("monthly_payment", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("disappeared_at", sa.DateTime(), nullable=True),
        sa.Column("detail_scraped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("plate", sa.String(16), nullable=True),
        sa.Column("vin_partial", sa.String(32), nullable=True),
        sa.Column("registration_date", sa.Date(), nullable=True),
        sa.Column("body_color", sa.String(64), nullable=True),
        sa.Column("co2_emissions_g_km", sa.Integer(), nullable=True),
        sa.Column("origin", sa.String(64), nullable=True),
        sa.Column("equipment", postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_spoticar_listings_brand", "spoticar_listings", ["brand"])
    op.create_index("ix_spoticar_listings_status", "spoticar_listings", ["status"])
    op.create_index("ix_spoticar_listings_mileage_km", "spoticar_listings", ["mileage_km"])
    op.create_index(
        "ix_spoticar_listings_dealer_geo_code", "spoticar_listings", ["dealer_geo_code"]
    )
    # L'indice che regge la passata larga dell'accoppiamento: senza, ogni giro
    # farebbe una scansione completa di 16.000 righe per ognuna delle 289.000
    # di AutoScout24.
    op.create_index(
        "ix_spoticar_listings_chiave",
        "spoticar_listings",
        ["brand", "first_registration", "mileage_km"],
    )

    op.create_table(
        "spoticar_price_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ref", sa.String(24), sa.ForeignKey("spoticar_listings.ref"), nullable=False),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_spoticar_price_history_ref", "spoticar_price_history", ["ref"])

    op.create_table(
        "spoticar_matches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("spoticar_ref", sa.String(24), sa.ForeignKey("spoticar_listings.ref"), nullable=False),
        sa.Column("listing_id", sa.String(36), sa.ForeignKey("listings.id"), nullable=False),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("first_matched_at", sa.DateTime(), nullable=False),
        sa.Column("last_confirmed_at", sa.DateTime(), nullable=False),
        sa.Column("broken_at", sa.DateTime(), nullable=True),
        # Vedi models.py: non garantisce l'invariante "un solo accoppiamento
        # attivo per lato" (dipende da broken_at, quindi vive nel codice), ma
        # impedisce per sempre che la stessa coppia venga scritta due volte.
        # La tabella nasce vuota con questa migrazione: e' l'unico momento in
        # cui il vincolo si installa senza dover prima ripulire nulla.
        sa.UniqueConstraint(
            "spoticar_ref", "listing_id", name="uq_spoticar_matches_coppia"
        ),
    )
    op.create_index("ix_spoticar_matches_spoticar_ref", "spoticar_matches", ["spoticar_ref"])
    op.create_index("ix_spoticar_matches_listing_id", "spoticar_matches", ["listing_id"])

    op.create_table(
        "spoticar_dealer_map",
        sa.Column("geo_code", sa.String(16), sa.ForeignKey("spoticar_dealers.geo_code"), primary_key=True),
        sa.Column("dealer_id", sa.Integer(), sa.ForeignKey("dealers.id"), primary_key=True),
        sa.Column("match_count", sa.Integer(), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("derived_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("spoticar_dealer_map")
    op.drop_table("spoticar_matches")
    op.drop_table("spoticar_price_history")
    op.drop_table("spoticar_listings")
    op.drop_table("spoticar_dealers")
