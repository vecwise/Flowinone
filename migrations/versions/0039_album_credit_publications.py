"""Record the person and the evidence approved for each published album credit."""

from alembic import op

revision = "0039_album_credit_publications"
down_revision = "0038_album_credit_review"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_album_credit_publications (
        review_id TEXT PRIMARY KEY NOT NULL REFERENCES catalog_album_credit_reviews(id) ON DELETE CASCADE,
        person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
        evidence_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")


def downgrade():
    op.drop_table("catalog_album_credit_publications")
