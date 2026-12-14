"""Store feedback on a career recommendation in its search context."""

from alembic import op


revision = '0041_career_feedback'
down_revision = '0040_recommendation_activity'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_career_recommendation_feedback (
        anchor_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        search_key TEXT NOT NULL,
        feedback TEXT NOT NULL CHECK(feedback IN ('helpful', 'irrelevant')),
        updated_at TEXT NOT NULL,
        PRIMARY KEY (anchor_id, search_key, item_id)
    )""")
    op.execute('CREATE INDEX idx_career_feedback_item ON catalog_career_recommendation_feedback(item_id)')


def downgrade():
    op.drop_table('catalog_career_recommendation_feedback')
