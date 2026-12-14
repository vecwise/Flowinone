"""Personal archive state for the Chrome origin of a canonical item."""
from alembic import op

revision = "0015_bookmark_archives"
down_revision = "0014_chrome_mirror"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_bookmark_archives (
        catalog_item_id VARCHAR(32) PRIMARY KEY REFERENCES catalog_items(id) ON DELETE CASCADE,
        archived_at VARCHAR(40) NOT NULL
    )""")


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT 1 FROM catalog_bookmark_archives LIMIT 1").scalar():
        raise RuntimeError("Restore archived bookmarks before downgrading")
    op.execute("DROP TABLE catalog_bookmark_archives")
