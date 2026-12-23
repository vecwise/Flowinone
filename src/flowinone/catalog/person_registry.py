"""Promote effective credits without renaming keys or creating user credits."""
from src.flowinone.identifiers import utc_now_text
from .aliases import AliasMap
from .person_suggestions import ensure_person


def register(conn, mode, target, label):
    prefix = f'dir-people-{mode}-'
    if not target.startswith(prefix):
        raise ValueError('人物與模式不符。')
    person = conn.exec_driver_sql('SELECT person_id FROM person_directory_keys WHERE target=?',
                                  (target,)).scalar()
    if not person:
        person = ensure_person(conn,dict(ref=target[len(prefix):],label=label),utc_now_text())
        conn.exec_driver_sql('INSERT INTO person_directory_keys VALUES(?,?,?)',(target,mode,person))
    return person


def refresh(conn, mode=None):
    from .directories import _links
    if mode:
        conn.exec_driver_sql("INSERT OR IGNORE INTO person_registry_modes VALUES(?)",(mode,))
    modes = set(conn.exec_driver_sql("SELECT mode FROM person_registry_modes").scalars())
    if not modes:
        return 0
    aliases = AliasMap(conn)
    result = {}
    for current in modes:
        credits = list(_links(conn,'people',current,aliases))
        items = set(conn.exec_driver_sql("""SELECT i.id FROM catalog_items i
            JOIN catalog_origins o ON i.id=o.catalog_item_id
            WHERE i.browse_mode=? AND i.is_deleted=0 AND o.source_kind='eagle' AND o.stale=0""",
            (current,)).scalars())
        for ref,label,item in credits:
            if item in items:
                result[(current,f'dir-people-{current}-{ref}')] = label
    for (current,target),label in result.items():
        register(conn,current,target,label)
    return len(result)
