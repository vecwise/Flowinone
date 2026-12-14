"""Store explicitly confirmed series and their numbered works."""

from alembic import op


revision = "0031_confirmed_series"
down_revision = "0030_stored_browse_modes"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_series (
        id TEXT PRIMARY KEY NOT NULL,
        label TEXT NOT NULL,
        media TEXT NOT NULL CHECK(media IN ('video','album')),
        numbering TEXT NOT NULL CHECK(numbering IN ('season','episode','volume','chapter','part')),
        created_at TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE catalog_series_members (
        catalog_item_id TEXT PRIMARY KEY NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        series_id TEXT NOT NULL REFERENCES catalog_series(id) ON DELETE CASCADE,
        season INTEGER NOT NULL CHECK(season BETWEEN 0 AND 999),
        episode INTEGER NOT NULL CHECK(episode BETWEEN 0 AND 9999)
    )""")
    op.execute("""CREATE INDEX idx_catalog_series_members_order
        ON catalog_series_members(series_id,season,episode,catalog_item_id)""")


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT 1 FROM catalog_series LIMIT 1").scalar():
        raise RuntimeError("Remove or export confirmed series before downgrading.")
    op.execute("DROP TABLE catalog_series_members")
    op.execute("DROP TABLE catalog_series")
