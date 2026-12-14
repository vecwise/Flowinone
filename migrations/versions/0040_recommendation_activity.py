"""Attribute observed ranking cards and media activity to a recommendation."""

from alembic import op

revision = '0040_recommendation_activity'
down_revision = '0039_album_credit_publications'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_recommendation_activity (
        batch_id TEXT NOT NULL,
        rank INTEGER NOT NULL,
        anchor_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        media TEXT NOT NULL CHECK(media IN ('video','album')),
        mode TEXT NOT NULL,
        sources_json TEXT NOT NULL,
        scope_key TEXT NOT NULL,
        ranking TEXT NOT NULL,
        session_id TEXT NOT NULL,
        impression_at TEXT,
        opened_at TEXT,
        observable INTEGER CHECK(observable IN (0,1)),
        video_seconds REAL,
        video_duration REAL,
        album_size INTEGER,
        PRIMARY KEY (batch_id,rank)
    )""")
    op.execute("""CREATE TABLE catalog_recommendation_pages (
        batch_id TEXT NOT NULL,
        rank INTEGER NOT NULL,
        member_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        viewed_at TEXT NOT NULL,
        PRIMARY KEY (batch_id,rank,member_id),
        FOREIGN KEY (batch_id,rank) REFERENCES catalog_recommendation_activity(batch_id,rank) ON DELETE CASCADE
    )""")
    op.execute('CREATE INDEX idx_recommendation_anchor ON catalog_recommendation_activity(anchor_id)')
    op.execute('CREATE INDEX idx_recommendation_item ON catalog_recommendation_activity(item_id)')
    op.execute('CREATE INDEX idx_recommendation_page ON catalog_recommendation_pages(member_id)')


def downgrade():
    op.drop_table('catalog_recommendation_pages')
    op.drop_table('catalog_recommendation_activity')
