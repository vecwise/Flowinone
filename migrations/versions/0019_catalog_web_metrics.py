"""Cache source website metrics separately from personal viewing history."""
from alembic import op

revision = '0019_catalog_web_metrics'
down_revision = '0018_smart_collections'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE catalog_web_metrics (
        metric_key TEXT PRIMARY KEY, platform TEXT NOT NULL, source_url TEXT NOT NULL,
        view_count INTEGER CHECK(view_count >= 0), provenance TEXT,
        observed_at TEXT, imported_at TEXT NOT NULL, attempted_at TEXT,
        status TEXT NOT NULL DEFAULT 'unknown'
            CHECK(status IN ('unknown','ready','unsupported','error')),
        error_message TEXT)''')
    op.execute('''CREATE TABLE catalog_metric_links (
        origin_id TEXT PRIMARY KEY REFERENCES catalog_origins(id) ON DELETE CASCADE,
        metric_key TEXT NOT NULL REFERENCES catalog_web_metrics(metric_key) ON DELETE CASCADE)''')
    op.execute('CREATE INDEX idx_metric_links_key ON catalog_metric_links(metric_key)')


def downgrade():
    op.execute('DROP TABLE catalog_metric_links')
    op.execute('DROP TABLE catalog_web_metrics')
