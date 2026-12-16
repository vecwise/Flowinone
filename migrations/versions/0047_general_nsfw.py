"""Rename browse modes without rebuilding the parent of the Catalog FK graph."""
import json

from alembic import op

revision = '0047_general_nsfw'
down_revision = '0046_navigator_scope'
branch_labels = None
depends_on = None


def _migrate(old, new):
    conn = op.get_bind()
    sql = conn.exec_driver_sql
    if not conn.connection.driver_connection.in_transaction:
        sql('BEGIN IMMEDIATE')
    modes = dict(zip(old, new))
    labels = dict(zip(old, ('General', 'NSFW') if new[0] == 'general' else ('non-H', 'H')))

    def convert(column):
        return (f"CASE {column} WHEN '{old[0]}' THEN '{new[0]}' "
                f"WHEN '{old[1]}' THEN '{new[1]}' ELSE {column} END")

    # Drop only indexes referencing this column. Keep all foreign keys and triggers active.
    indexes = sql("""SELECT name,sql FROM sqlite_master WHERE type='index'
        AND tbl_name='catalog_items' AND sql LIKE '%browse_mode%'""").all()
    for name, _ in indexes:
        sql('DROP INDEX ' + conn.dialect.identifier_preparer.quote(name))
    sql(f"""ALTER TABLE catalog_items ADD COLUMN next_mode TEXT NOT NULL DEFAULT '{new[0]}'
        CHECK(next_mode IN ('{new[0]}','{new[1]}','music'))""")
    sql(f"UPDATE catalog_items SET next_mode={convert('browse_mode')} WHERE browse_mode<>?", (old[0],))
    sql('ALTER TABLE catalog_items DROP COLUMN browse_mode')
    sql('ALTER TABLE catalog_items RENAME COLUMN next_mode TO browse_mode')
    for _, ddl in indexes:
        sql(ddl)

    # Dropping smart_collections invokes ON DELETE SET NULL. Restore these links by key.
    sql("""CREATE TEMP TABLE saved_links AS SELECT entry_key,saved_collection_key
        FROM collection_home_preferences WHERE saved_collection_key IS NOT NULL""")
    for table in ('smart_collections', 'catalog_preference_feedback'):
        ddl = sql("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).scalar_one()
        indexes = sql("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                      (table,)).scalars().all()
        fields = [convert('mode') if row.name == 'mode' else row.name for row in sql(f'PRAGMA table_info({table})')]
        for key, value in modes.items():
            ddl = ddl.replace(f"'{key}'", f"'{value}'")
        sql(f"CREATE TEMP TABLE copied AS SELECT * FROM {table}")
        sql(f'DROP TABLE {table}')
        sql(ddl)
        sql(f"INSERT INTO {table} SELECT {','.join(fields)} FROM copied")
        sql('DROP TABLE copied')
        for index in indexes:
            sql(index)
    sql("""UPDATE collection_home_preferences AS p SET saved_collection_key=s.saved_collection_key
        FROM saved_links s WHERE p.entry_key=s.entry_key""")
    sql('DROP TABLE saved_links')
    for table in ('collection_home_preferences', 'catalog_recommendation_activity'):
        sql(f"UPDATE {table} SET mode={convert('mode')}")

    def collection(key):
        for before, after in modes.items():
            if key == before + '-all':
                return after + '-all'
            if key.startswith('auto-' + before + '-'):
                return 'auto-' + after + key[len('auto-' + before):]
        return key

    old_labels = ('non-H', 'H') if old[0] == 'non-h' else ('General', 'NSFW')
    attributes = {f'browse_mode={before}': f'browse_mode={after}'
                  for before, after in zip(old_labels, labels.values())}

    def query(data):
        if isinstance(data.get('attribute'), list):
            data['attribute'] = [attributes.get(item, item) for item in data['attribute']]
        for name in ('mode', 'channel', 'entry'):
            if name in data:
                data[name] = modes.get(data[name], data[name])
        target = data.get('target') or ''
        if target.startswith('collection:'):
            data['target'] = 'collection:' + collection(target.partition(':')[2])

    for key in sql('SELECT entry_key FROM collection_home_preferences').scalars().all():
        if collection(key) != key:
            sql('UPDATE collection_home_preferences SET entry_key=? WHERE entry_key=?', (collection(key), key))
    for table in ('saved_catalog_searches', 'browse_sessions'):
        for key, raw in sql(f'SELECT id,query_json FROM {table} WHERE json_valid(query_json)').all():
            data = json.loads(raw)
            if isinstance(data, dict):
                query(data)
                sql(f'UPDATE {table} SET query_json=? WHERE id=?', (json.dumps(data, ensure_ascii=False), key))

    for table, key_name in (('smart_collections', 'id'), ('collection_home_preferences', 'entry_key')):
        for key, raw in sql(f"""SELECT {key_name},rules_json FROM {table}
                WHERE json_valid(rules_json) AND rules_json LIKE '%browse_mode=%'""").all():
            rules = json.loads(raw)
            query(rules.get('filters', {}))
            sql(f'UPDATE {table} SET rules_json=? WHERE {key_name}=?', (json.dumps(rules), key))

    for component, raw in sql("""SELECT component,metadata_json FROM runtime_state WHERE component IN
            ('browse_mode_rules','navigator_folders','browse_mode_libraries','navigation_entries')""").all():
        data = json.loads(raw)
        if component == 'navigation_entries':
            for row in data:
                query(row)
                if row['key'] == old[0]:
                    row['key'] = new[0]
                    if row['name'] == old_labels[0]:
                        row['name'] = labels[old[0]]
        elif component == 'browse_mode_libraries':
            data = {key: modes.get(value, value) for key, value in data.items()}
        elif old[1] in data:
            data[new[1]] = data.pop(old[1])
        sql('UPDATE runtime_state SET metadata_json=? WHERE component=?', (json.dumps(data), component))

    sql("UPDATE catalog_fields SET options_json=? WHERE key='browse_mode'",
        (json.dumps(['music', labels[old[1]], labels[old[0]]]),))
    for before, label in labels.items():
        sql("""UPDATE catalog_field_values SET values_json=json_set(values_json,'$[0]',?)
            WHERE field_key='browse_mode' AND lower(json_extract(values_json,'$[0]'))=?""",
            (label, before))
    for table in ('catalog_items', 'catalog_origins'):
        source = "lower(json_extract(metadata_json,'$.browse_mode'))"
        sql(f"""UPDATE {table} SET metadata_json=json_set(metadata_json,'$.browse_mode',{convert(source)})
            WHERE CASE WHEN json_valid(metadata_json) THEN {source} END IN (?,?)""", old)
    sql("""UPDATE runtime_state SET metadata_json=json_object('revision',lower(hex(randomblob(16))))
        WHERE component='catalog_browse_cache'""")
    if sql('PRAGMA foreign_key_check').first():
        raise RuntimeError('Foreign key violation after browse mode migration')


def upgrade():
    _migrate(('non-h', 'h'), ('general', 'nsfw'))


def downgrade():
    _migrate(('general', 'nsfw'), ('non-h', 'h'))
