"""Persistent, mode-scoped face exploration and opt-in Eagle indexing."""
from alembic import op

revision = '0054_face_clusters'
down_revision = '0053_visual_index'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE face_clusters(
        mode TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
        target TEXT NOT NULL DEFAULT '', cover TEXT REFERENCES face_observations(id) ON DELETE SET NULL,
        PRIMARY KEY(mode,id))""")
    op.execute("""CREATE TABLE face_members(
        mode TEXT NOT NULL, face TEXT NOT NULL REFERENCES face_observations(id) ON DELETE CASCADE,
        cluster TEXT NOT NULL, excluded INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(mode,face), FOREIGN KEY(mode,cluster) REFERENCES face_clusters(mode,id))""")
    op.execute('CREATE INDEX idx_face_cluster_members ON face_members(mode,cluster)')
    op.execute('CREATE INDEX idx_face_member_pin ON face_members(face,pinned)')
    op.execute("""CREATE TABLE face_auto_index(
        library TEXT NOT NULL, mode TEXT NOT NULL, PRIMARY KEY(library,mode))""")


def downgrade():
    if op.get_bind().exec_driver_sql('SELECT 1 FROM face_members WHERE pinned LIMIT 1').first():
        raise RuntimeError('Export and remove manual face decisions before downgrading.')
    for table in ('face_auto_index', 'face_members', 'face_clusters'):
        op.execute('DROP TABLE ' + table)
