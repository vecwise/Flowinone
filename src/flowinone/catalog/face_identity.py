"""Identity clues are scoped to visible works. Tags never create credits."""
from collections import defaultdict
from .aliases import AliasMap, normalized
from .directories import _links


def clues(conn, mode, visible, groups, people):
    aliases = AliasMap(conn)
    names = defaultdict(set)
    credits = defaultdict(set)
    tags = defaultdict(set)
    for key, label in people.items():
        names[normalized(label)].add(key)
    for ref, _, item in _links(conn, 'people', mode, aliases):
        if item in visible:
            credits[item].add(f'dir-people-{mode}-{ref}')
    for item, tag in conn.exec_driver_sql("""SELECT m.catalog_item_id,t.name
            FROM catalog_item_tags m JOIN catalog_tags t ON t.id=m.tag_id"""):
        if item in visible:
            name = normalized(aliases.canonical('people', aliases.canonical('tag', tag)))
            if len(names.get(name, ())) == 1:
                tags[item].update(names[name])
    for group in groups:
        signed, tagged = defaultdict(dict), defaultdict(set)
        for work, faces in group['works'].items():
            for face in faces:
                for key in credits.get(face.item_id) or credits.get(work, ()):
                    signed[key].setdefault(work, face)
                for item in {work, face.item_id}:
                    for key in tags.get(item, ()):
                        tagged[key].add(work)
        group['clues'] = sorted([
            dict(key=k, name=people[k], signed=len(signed[k]), tags=len(tagged[k]),
                 samples=list(signed[k].values()))
            for k in signed.keys() | tagged.keys() if k in people
        ], key=lambda h: (-h['signed'], -h['tags'], h['name'], h['key']))


def candidates(conn, mode, groups, key):
    """Count distinct works, even for repeated frames or multiple album pages."""
    from hashlib import sha256
    from .face_review import membership

    decisions = {cluster:(signature,decision) for cluster,signature,decision in
                 conn.exec_driver_sql("""SELECT cluster,signature,decision FROM face_identity_decisions
                    WHERE mode=? AND target=?""", (mode,key))}
    results = []
    for group in groups:
        if group['target'] and group['target'] != key:
            continue
        linked = group['target'] == key
        clue = next((h for h in group['clues'] if h['key']==key), None)
        if not linked and not clue:
            continue
        samples = clue['samples'] if clue else []
        signed = len(samples)
        other = {f.item_id for h in group['clues'] if h['key'] != key for f in h['samples']}
        fingerprint = (membership(group), key, group['target'], [r.id for r in samples])
        signature = sha256(repr(fingerprint).encode()).hexdigest()
        old, decision = decisions.get(group['id'], (None,None))
        results.append(dict(id=group['id'], linked=linked, signed=signed, other=len(other),
                            count=group['count'], tags=clue['tags'] if clue else 0,
                            signature=signature, status='linked' if linked else
                            decision if old == signature else 'pending',
                            samples=[r.id for r in samples[:3]], cover=group['cover']))
    return sorted(results,key=lambda r:(-r['signed'], r['other'], -r['tags'], r['id']))


def assignments(conn, mode, visible):
    """Manual splits, exclusions and linked identities take priority over vector scores."""
    return {r.face:r for r in conn.exec_driver_sql("""SELECT m.face,m.cluster,m.excluded,m.pinned,
               c.target,c.label,f.item_id FROM face_members m JOIN face_clusters c
               ON c.id=m.cluster AND c.mode=m.mode JOIN face_observations f ON f.id=m.face
               WHERE m.mode=?""",(mode,)) if r.item_id in visible}


def rejected_pairs(conn, mode, visible, edges, rows):
    from .face_clusters import groups, observations
    keys = {r[0] for r in conn.exec_driver_sql("""SELECT DISTINCT target FROM face_identity_decisions
            WHERE mode=? AND decision='rejected'""",(mode,)) if r[0] in rows}
    if not keys:
        return set()
    people = {k:r['label'] for k,r in rows.items()}
    faces = [r for r in observations(conn,mode,visible) if r.cluster and not r.excluded]
    data = groups(faces,visible,edges,people)
    clues(conn,mode,visible,data.values(),people)
    return {(key,r['id']) for key in keys for r in candidates(conn,mode,data.values(),key)
            if r['status']=='rejected'}


def identity_queue(db, mode, keys):
    """Project the same review evidence for one person or a directory filter."""
    from .face_clusters import groups, observations
    from .home_scope import browse_scope

    visible, edges = browse_scope(db,mode,('eagle',))
    by_person = defaultdict(list)
    with db.engine.connect() as conn:
        people = {f'dir-people-{mode}-{ref}': label for ref,label,item in
                  _links(conn,'people',mode,AliasMap(conn)) if item in visible}
        faces = [r for r in observations(conn,mode,visible) if r.cluster and not r.excluded]
        data = groups(faces,visible,edges,people)
        clues(conn,mode,visible,data.values(),people)
        for group in data.values():
            for key in {group['target'], *(h['key'] for h in group['clues'])}:
                if key in keys:
                    by_person[key].append(group)
        return {key:candidates(conn,mode,by_person[key],key) for key in keys}
