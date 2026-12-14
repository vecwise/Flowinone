"""Store album credit evidence and review decisions before publishing credits."""

from alembic import op

revision = "0038_album_credit_review"
down_revision = "0037_scoped_resource_cleanup"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_album_credit_reviews (
        id TEXT PRIMARY KEY NOT NULL,
        album_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        library_signature TEXT NOT NULL,
        folder_id TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('model','author')),
        credited_name TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        decision TEXT NOT NULL DEFAULT 'pending'
            CHECK (decision IN ('pending','approved','skipped')),
        person_choice TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
    )""")
    op.create_index("idx_album_credit_review_album", "catalog_album_credit_reviews", ["album_id"])
    op.create_index("idx_album_credit_review_status", "catalog_album_credit_reviews",
                    ["library_signature", "active", "decision", "role"])


def downgrade():
    op.drop_table("catalog_album_credit_reviews")
