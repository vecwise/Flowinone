"""Index relative paths for scoped Local Catalog synchronization."""

from alembic import op

revision = "0029_local_origin_paths"
down_revision = "0028_catalog_fts_rowids"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_catalog_origins_local_path ON catalog_origins(source_path)
        WHERE source_kind = 'local'
    """)


def downgrade():
    op.execute("DROP INDEX idx_catalog_origins_local_path")
