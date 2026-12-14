"""Human-owned name equivalence without changing source facts."""
from alembic import op
import sqlalchemy as sa
revision='0025_catalog_aliases'
down_revision='0024_reading_progress'
branch_labels=None
depends_on=None


def upgrade():
    op.execute('''CREATE TABLE catalog_aliases (
        kind TEXT NOT NULL,alias_normalized TEXT NOT NULL,alias_label TEXT NOT NULL,
        canonical_normalized TEXT NOT NULL,canonical_label TEXT NOT NULL,updated_at TEXT NOT NULL,
        PRIMARY KEY(kind,alias_normalized))''')
    op.execute('CREATE INDEX idx_catalog_alias_canonical ON catalog_aliases(kind,canonical_normalized)')


def downgrade():
    if op.get_bind().execute(sa.text('SELECT count(*) FROM catalog_aliases')).scalar():
        raise RuntimeError('Alias choices exist; export them before downgrading.')
    op.execute('DROP TABLE catalog_aliases')
