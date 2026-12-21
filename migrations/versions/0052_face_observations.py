"""Versioned local face index and explicit person references."""
from alembic import op

revision = '0052_face_observations'
down_revision = '0051_person_suggestions'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE face_scan_inputs(
        item_id TEXT PRIMARY KEY NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        library TEXT NOT NULL, source_key TEXT NOT NULL, source_revision TEXT NOT NULL,
        model_version TEXT NOT NULL, samples INTEGER NOT NULL)""")
    op.execute("""CREATE TABLE face_observations(
        id TEXT PRIMARY KEY NOT NULL,
        item_id TEXT NOT NULL REFERENCES face_scan_inputs(item_id) ON DELETE CASCADE,
        embedding BLOB NOT NULL, quality REAL NOT NULL, single_subject INTEGER NOT NULL,
        seconds REAL, bbox TEXT NOT NULL, jpeg BLOB NOT NULL)""")
    op.execute('CREATE INDEX idx_observation_item ON face_observations(item_id)')
    op.execute("""CREATE TABLE person_face_references(
        target TEXT NOT NULL, person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
        face_id TEXT NOT NULL REFERENCES face_observations(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL, PRIMARY KEY(target,face_id))""")
    op.execute('CREATE INDEX idx_person_reference_face ON person_face_references(face_id)')


def downgrade():
    if op.get_bind().exec_driver_sql('SELECT 1 FROM person_face_references LIMIT 1').first():
        raise RuntimeError('Export and remove face references before downgrading.')
    for table in ('person_face_references','face_observations','face_scan_inputs'):
        op.execute('DROP TABLE ' + table)
