"""Add a source-preserving, single-valued manual browse mode field."""
from alembic import op

revision = '0017_browse_modes'
down_revision = '0016_catalog_classification'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''INSERT INTO catalog_fields VALUES
        ('browse_mode','瀏覽模式','select','["music","H","non-H"]')''')
    op.execute("""INSERT INTO catalog_field_mappings VALUES
        ('*','瀏覽模式','browse_mode'), ('*','browse_mode','browse_mode'),
        ('*','metadata.browse_mode','browse_mode')""")


def downgrade():
    op.execute("DELETE FROM catalog_fields WHERE key='browse_mode'")
