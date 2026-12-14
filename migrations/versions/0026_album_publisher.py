"""Add the publisher classification field for works."""

from alembic import op

revision = '0026_album_publisher'
down_revision = '0025_catalog_aliases'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("INSERT OR IGNORE INTO catalog_fields VALUES ('publisher','發布商','multi','[]')")


def downgrade():
    # The field is editable data, and may have been defined before this revision.
    pass
