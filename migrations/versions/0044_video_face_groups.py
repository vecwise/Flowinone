"""Store offline video face scan results and timestamped candidate pairs."""

from alembic import op


revision = '0044_video_face_groups'
down_revision = '0043_album_face_groups'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_video_face_scans (
        video_id TEXT PRIMARY KEY NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        library TEXT NOT NULL,
        source_key TEXT NOT NULL,
        source_revision TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('ready','no_face','duplicate')),
        frames INTEGER NOT NULL CHECK(frames>=0),
        faces INTEGER NOT NULL CHECK(faces>=0)
    )""")
    op.execute("""CREATE TABLE catalog_video_face_matches (
        left_id TEXT NOT NULL REFERENCES catalog_video_face_scans(video_id) ON DELETE CASCADE,
        right_id TEXT NOT NULL REFERENCES catalog_video_face_scans(video_id) ON DELETE CASCADE,
        tier TEXT NOT NULL CHECK(tier IN ('strong','review')),
        evidence_json TEXT NOT NULL CHECK(json_valid(evidence_json)),
        PRIMARY KEY(left_id,right_id),
        CHECK(left_id < right_id)
    )""")
    op.execute("CREATE INDEX idx_video_face_matches_right ON catalog_video_face_matches(right_id)")


def downgrade():
    op.execute('DROP TABLE catalog_video_face_matches')
    op.execute('DROP TABLE catalog_video_face_scans')
