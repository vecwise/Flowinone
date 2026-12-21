"""Rebuildable image features, independent of person references and feedback."""
from alembic import op

revision = '0053_visual_index'
down_revision = '0052_face_observations'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE visual_index(
        item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        source TEXT NOT NULL, source_key TEXT NOT NULL, library TEXT NOT NULL,
        revision TEXT NOT NULL, signature TEXT NOT NULL, model TEXT NOT NULL,
        embedding BLOB NOT NULL, dhash TEXT NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(item_id, source))""")


def downgrade():
    op.execute("DROP TABLE visual_index")
