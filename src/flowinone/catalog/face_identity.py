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
