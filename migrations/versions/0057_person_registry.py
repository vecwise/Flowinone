"""Stable directory keys without converting text credits to manual decisions."""
from alembic import op

revision = '0057_person_registry'
down_revision = '0056_face_identity'
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE person_directory_keys(
        target TEXT PRIMARY KEY, mode TEXT NOT NULL,
        person_id TEXT NOT NULL REFERENCES people(id) ON DELETE RESTRICT)""")
    op.execute("CREATE INDEX idx_person_directory_id ON person_directory_keys(person_id)")
    op.execute("""CREATE TABLE person_registry_modes(mode TEXT PRIMARY KEY)""")


def downgrade():
    op.execute("DROP TABLE person_registry_modes")
    op.execute("DROP TABLE person_directory_keys")
