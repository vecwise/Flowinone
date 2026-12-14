"""Keep offline album face-group assignments in the Flowinone catalog."""

from alembic import op


revision = '0043_album_face_groups'
down_revision = '0042_topic_collections'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_album_face_profiles (
        album_id TEXT PRIMARY KEY NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        library TEXT NOT NULL,
        group_id TEXT,
        status TEXT NOT NULL CHECK(status IN ('grouped','unmatched','uncertain','no_face','unreadable')),
        scanned INTEGER NOT NULL CHECK(scanned>=0),
        usable INTEGER NOT NULL CHECK(usable BETWEEN 0 AND scanned),
        dominant INTEGER NOT NULL CHECK(dominant BETWEEN 0 AND usable),
        errors INTEGER NOT NULL CHECK(errors BETWEEN 0 AND scanned),
        CHECK((status='grouped')=(group_id IS NOT NULL))
    )""")
    op.execute("""CREATE INDEX idx_album_face_profile_group
        ON catalog_album_face_profiles(library,group_id,album_id) WHERE group_id IS NOT NULL""")


def downgrade():
    op.execute('DROP TABLE catalog_album_face_profiles')
