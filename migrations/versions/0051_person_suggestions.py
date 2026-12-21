"""Review decisions survive rebuilding disposable face groups."""
from alembic import op

revision = '0051_person_suggestions'
down_revision = '0050_collection_directories'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE person_work_suggestions(
        target TEXT NOT NULL,
        item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        person_id TEXT REFERENCES people(id) ON DELETE SET NULL,
        status TEXT NOT NULL CHECK(status IN ('accepted','deferred','rejected','pending')),
        evidence_json TEXT NOT NULL, reviewed_at TEXT NOT NULL,
        PRIMARY KEY(target,item_id))""")


def downgrade():
    if op.get_bind().exec_driver_sql('SELECT 1 FROM person_work_suggestions LIMIT 1').first():
        raise RuntimeError('Export and remove person review decisions before downgrading.')
    op.execute('DROP TABLE person_work_suggestions')
