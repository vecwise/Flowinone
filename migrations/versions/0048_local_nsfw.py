"""Apply the NSFW policy to existing active local origins."""
from alembic import op

revision = '0048_local_nsfw'
down_revision = '0047_general_nsfw'
branch_labels = None
depends_on = None

LOCAL_IDS = "SELECT catalog_item_id FROM catalog_origins WHERE source_kind='local' AND stale=0"


def upgrade():
    op.execute(f"""UPDATE catalog_items SET browse_mode='nsfw'
        WHERE browse_mode<>'nsfw' AND id IN ({LOCAL_IDS})""")
    op.execute("""UPDATE runtime_state SET metadata_json=json_object('revision',lower(hex(randomblob(16))))
        WHERE component='catalog_browse_cache'""")


def downgrade():
    # The previous release recomputes the derived mode from the preserved inputs.
    op.execute(f'INSERT OR IGNORE INTO catalog_browse_mode_dirty {LOCAL_IDS}')
