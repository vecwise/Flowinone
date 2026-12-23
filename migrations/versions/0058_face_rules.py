"""Manual identity history, conflicts and symmetric split constraints."""
from alembic import op

revision = '0058_face_rules'
down_revision = '0057_person_registry'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE face_separations(
        mode TEXT, a TEXT, b TEXT, PRIMARY KEY(mode,a,b), CHECK(a<b),
        FOREIGN KEY(mode,a) REFERENCES face_clusters(mode,id) ON DELETE CASCADE,
        FOREIGN KEY(mode,b) REFERENCES face_clusters(mode,id) ON DELETE CASCADE)""")
    op.execute("""CREATE TABLE face_decision_log(
        id INTEGER PRIMARY KEY, mode TEXT NOT NULL, action TEXT NOT NULL,
        details TEXT NOT NULL, created_at TEXT NOT NULL)""")
    op.execute("""CREATE TABLE face_disputes(
        mode TEXT, cluster TEXT, target TEXT, face TEXT, reason TEXT, created_at TEXT,
        PRIMARY KEY(mode,cluster,target,face),
        FOREIGN KEY(mode,cluster) REFERENCES face_clusters(mode,id) ON DELETE CASCADE)""")


def downgrade():
    for table in ('face_disputes','face_decision_log','face_separations'):
        if op.get_bind().exec_driver_sql('SELECT 1 FROM '+table+' LIMIT 1').first():
            raise RuntimeError('Export manual decisions before downgrading.')
    for table in ('face_disputes','face_decision_log','face_separations'):
        op.execute('DROP TABLE '+table)
