"""Index chosen portraits by face, preserving all original manual selections."""
import base64
from hashlib import sha256
import json
from alembic import op

revision = '0059_face_covers'
down_revision = '0058_face_rules'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE person_face_covers(
        target TEXT PRIMARY KEY, face_id TEXT NOT NULL REFERENCES face_observations(id) ON DELETE CASCADE,
        artifact_id TEXT UNIQUE NOT NULL REFERENCES catalog_artifacts(id) ON DELETE CASCADE)""")
    op.execute("CREATE INDEX idx_person_cover_face ON person_face_covers(face_id)")
    conn = op.get_bind()
    for target,face,item,jpeg in conn.exec_driver_sql("""SELECT r.target,f.id,f.item_id,f.jpeg
            FROM person_face_references r JOIN face_observations f ON f.id=r.face_id ORDER BY f.id"""):
        pick = sha256(f'person_pick:{target}'.encode()).hexdigest()[:32]
        saved = conn.exec_driver_sql("""SELECT content_json FROM catalog_artifacts WHERE id=?
            AND catalog_item_id=? AND artifact_type='person_pick'""",(pick,item)).scalar()
        if saved and json.loads(saved)==base64.b64encode(jpeg).decode('ascii'):
            conn.exec_driver_sql("INSERT OR IGNORE INTO person_face_covers VALUES(?,?,?)",(target,face,pick))


def downgrade():
    conn = op.get_bind()
    for pick,jpeg in conn.exec_driver_sql("""SELECT c.artifact_id,f.jpeg FROM person_face_covers c
            JOIN face_observations f ON f.id=c.face_id"""):
        conn.exec_driver_sql('UPDATE catalog_artifacts SET content_json=? WHERE id=?',
                             (json.dumps(base64.b64encode(jpeg).decode('ascii')),pick))
    op.execute("DROP TABLE person_face_covers")
