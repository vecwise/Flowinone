"""Per-person identity decisions, invalidated by changes in evidence."""
from alembic import op

revision = '0056_face_identity'
down_revision = '0055_face_reviews'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE face_identity_decisions(
        mode TEXT NOT NULL, cluster TEXT NOT NULL, target TEXT NOT NULL,
        signature TEXT NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('rejected','later')),
        updated_at TEXT NOT NULL, PRIMARY KEY(mode,cluster,target),
        FOREIGN KEY(mode,cluster) REFERENCES face_clusters(mode,id) ON DELETE CASCADE)""")


def downgrade():
    if op.get_bind().exec_driver_sql('SELECT 1 FROM face_identity_decisions LIMIT 1').first():
        raise RuntimeError('Export identity decisions before downgrading.')
    op.execute('DROP TABLE face_identity_decisions')
