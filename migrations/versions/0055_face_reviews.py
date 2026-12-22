"""Keep explicit review decisions separate from names and credits."""
from alembic import op

revision = '0055_face_reviews'
down_revision = '0054_face_clusters'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE face_reviews(
        mode TEXT NOT NULL, cluster TEXT NOT NULL, membership TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('pending','reviewed')),
        updated_at TEXT NOT NULL, PRIMARY KEY(mode,cluster),
        FOREIGN KEY(mode,cluster) REFERENCES face_clusters(mode,id) ON DELETE CASCADE)""")


def downgrade():
    if op.get_bind().exec_driver_sql('SELECT 1 FROM face_reviews LIMIT 1').first():
        raise RuntimeError('Export and remove face reviews before downgrading.')
    op.execute('DROP TABLE face_reviews')
