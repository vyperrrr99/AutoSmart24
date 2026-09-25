from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_spoticar_match_superseded"
down_revision = "0014_spoticar_plate_larga"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # `broken_at` diceva due cose diverse: "non erano la stessa auto" e "erano
    # la stessa auto, poi l'annuncio e' finito e la stessa auto e' stata
    # ripubblicata". La seconda e' il dato che serve alla BI (chi ritira prima
    # l'annuncio, quali sparizioni sono vendite), e finiva esclusa insieme agli
    # errori veri. Segnalato dalla BI il 05/09/2026.
    op.add_column(
        "spoticar_matches", sa.Column("superseded_at", sa.DateTime(), nullable=True)
    )
    # Riqualifica le righe gia' rotte il cui partner era gia' sparito quando
    # sono state rotte: la sparizione precede la rottura, quindi la coppia
    # non e' stata smentita ma sostituita. Misurato il 25/09/2026: 457 righe su
    # 472; le altre 15 restano smentite.
    op.execute(
        """
        UPDATE spoticar_matches m
           SET superseded_at = m.broken_at, broken_at = NULL
          FROM listings l, spoticar_listings s
         WHERE l.id = m.listing_id AND s.ref = m.spoticar_ref
           AND m.broken_at IS NOT NULL
           AND ((l.status <> 'active' AND l.last_seen_at <= m.broken_at)
             OR (s.status <> 'active' AND s.last_seen_at <= m.broken_at))
        """
    )


def downgrade() -> None:
    op.execute(
        "UPDATE spoticar_matches SET broken_at = superseded_at "
        "WHERE superseded_at IS NOT NULL AND broken_at IS NULL"
    )
    op.drop_column("spoticar_matches", "superseded_at")
