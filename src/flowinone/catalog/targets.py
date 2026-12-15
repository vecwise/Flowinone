"""Typed browse destinations over existing Catalog relationships.

Targets identify a set; they do not persist another copy of its membership.
Eagle folder references include the indexed library signature to keep shared
links from silently changing meaning when the source library changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlencode

from flask import g, has_request_context, url_for
from sqlalchemy import text

from src.file_handler.eagle_integration import get_eagle_catalog_folders, _extract_folder_ids

from .query import _json


@dataclass(frozen=True)
class BrowseTarget:
    kind: str
    reference: str
    library: str = ""

    @classmethod
    def parse(cls, value: str) -> "BrowseTarget":
        kind, separator, reference = str(value).partition(":")
        if not separator or kind not in {"collection", "tag", "person", "performer", "eagle_folder", "eagle_tree", "local_folder", "face_group"} or not reference:
            raise ValueError("不支援的瀏覽入口。")
        if len(value) > 1000 or any(ord(char) < 32 for char in value):
            raise ValueError("瀏覽入口格式不正確。")
        if kind == 'face_group' and not re.fullmatch(r'[0-9a-f]{32}', reference):
            raise ValueError('同群相簿入口格式不正確。')
        if kind == 'local_folder':
            from .folders import local_reference
            root, path = local_reference(reference)
            return cls(kind, f'{root}:{path}')
        if kind in {"eagle_folder", "eagle_tree"}:
            library, separator, reference = reference.partition(":")
            if not separator or not reference or not re.fullmatch(r"[0-9a-f]{64}|legacy", library):
                raise ValueError("EAGLE 資料夾入口缺少有效的資源庫識別。")
            return cls(kind, reference, library)
        return cls(kind, reference)

    @property
    def key(self) -> str:
        reference = f"{self.library}:{self.reference}" if self.library else self.reference
        return f"{self.kind}:{reference}"


class BrowseTargetService:
    def __init__(self, database):
        self.database = database

    def eagle_library(self) -> str:
        from .eagle_library import EagleLibraryService

        primary = EagleLibraryService(self.database).primary()
        if primary:
            return primary["signature"]
        with self.database.engine.connect() as conn:
            return conn.execute(text(
                "SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'"
            )).scalar() or "legacy"

    def album_id(self, target):
        from .albums import album_source_key

        if has_request_context() and getattr(g, 'album_target', None) == (str(self.database.path), target.key):
            return g.album_item_id
        with self.database.engine.connect() as conn:
            return conn.execute(text("""
                SELECT catalog_item_id FROM catalog_origins
                WHERE source_kind='eagle' AND source_key=:key AND stale=0
            """), {'key': album_source_key(target.library, target.reference)}).scalar()

    def _folder_names(self) -> dict[str, str]:
        library = self.eagle_library()
        cache = g.setdefault("catalog_folder_names", {}) if has_request_context() else {}
        cache_key = (str(self.database.path), library)
        if cache_key in cache:
            return cache[cache_key]
        with self.database.engine.connect() as conn:
            names = {str(_json(row["metadata_json"], {}).get("folder_id")): row["title"]
                     for row in conn.execute(text(
                         "SELECT i.title,o.metadata_json FROM catalog_origins o "
                         "JOIN catalog_items i ON i.id=o.catalog_item_id WHERE o.source_kind='eagle' "
                         "AND o.source_key LIKE :prefix AND o.stale=0 AND i.is_deleted=0"
                     ), {"prefix": f"folder:{library}:%"}).mappings()}
        if names:
            cache[cache_key] = names
            return names
        # Names are optional display metadata. Membership always comes from the
        # indexed origins, so unavailable Eagle never breaks a Catalog query.
        try:
            observed, names = get_eagle_catalog_folders()
        except Exception:
            cache[cache_key] = {}
            return {}
        cache[cache_key] = names if observed == library else {}
        return cache[cache_key]

    @staticmethod
    def entry(target: BrowseTarget, label: str, sources=(), *, context=None) -> dict:
        pairs = [("scope", "all"), *(("source", source) for source in sources), ("target", target.key)]
        if context and context.channel:
            pairs.extend([('channel', context.channel), ('mode', context.mode)])
        return {"kind": target.kind, "target": target.key, "label": label,
                "url": url_for("catalog.navigator_page") + "?" + urlencode(pairs)}

    def describe(self, value: str, *, album_title=None) -> dict:
        target = BrowseTarget.parse(value)
        if target.kind == 'face_group':
            return {'kind': target.kind, 'target': target.key, 'label': '同一位主角候選', 'prefix': '同群相簿'}
        if target.kind == 'collection':
            from .collections import get_collection
            collection = get_collection(target.reference, self.database)
            return {'kind': target.kind, 'target': target.key, 'label': collection.label,
                    'prefix': 'Collection', 'mode': collection.mode,
                    'description': collection.description, 'terms': collection.terms, 'rules': collection.rules}
        if target.kind == 'local_folder':
            from .folders import local_reference, local_root
            root, path = local_reference(target.reference)
            base = local_root(root)
            if base is None:
                raise LookupError(value)
            return {'kind': target.kind, 'target': target.key, 'label': path.rsplit('/', 1)[-1] or base.name,
                    'prefix': '本機資料夾'}
        if target.kind in {"eagle_folder", "eagle_tree"}:
            if target.library != self.eagle_library():
                raise LookupError(value)
            if target.kind == 'eagle_tree':
                from .folders import eagle_folders
                _, folders = eagle_folders(self.database)
                return {'kind':target.kind,'target':target.key,'label':folders.get(target.reference, {}).get('name',target.reference),
                        'prefix':'Eagle 資料夾（含子層）'}
            return {"kind": target.kind, "target": target.key,
                    "label": album_title or self._folder_names().get(target.reference, target.reference),
                    "prefix": "EAGLE 資料夾"}
        table, column, prefix = (
            ("catalog_tags", "name", "標籤") if target.kind == "tag"
            else ("people", "display_name", "演員" if target.kind == "performer" else "人物")
        )
        with self.database.engine.connect() as conn:
            row = conn.execute(text(f"SELECT {column} AS label FROM {table} WHERE id=:id"),
                               {"id": target.reference}).mappings().first()
        if row is None:
            raise LookupError(value)
        from .aliases import AliasService
        label = row['label'] if target.kind == 'performer' else AliasService(self.database).mapping().canonical(
            'tag' if target.kind == 'tag' else 'people', row['label'] or '')
        return {"kind": target.kind, "target": target.key,
                "label": label or "未命名人物", "prefix": prefix}

    def predicate(self, value: str, *, sources, eagle_allowed: bool, archive="active", include_albums=False, album_reading=False) -> tuple[str, dict]:
        target = BrowseTarget.parse(value)
        if target.kind == 'collection':
            from .collections import collection_predicate
            return collection_predicate(target.reference, sources=sources,
                                        eagle_allowed=eagle_allowed, archive=archive, database=self.database)
        params = {"target_id": target.reference}
        if target.kind == 'face_group':
            if not eagle_allowed or 'eagle' not in sources:
                return '0=1', {}
            params['face_library'] = self.eagle_library()
            return ("""i.item_type='album' AND i.id IN (
                SELECT album_id FROM catalog_album_face_profiles
                WHERE library=:face_library AND group_id=:target_id)""", params)
        if target.kind == "performer":
            return ("""EXISTS (SELECT 1 FROM item_people ip WHERE ip.catalog_item_id=i.id
                AND ip.person_id=:target_id AND ip.source='user')""", params)
        if target.kind in {'tag','person'}:
            from .aliases import AliasMap
            import json
            table,column,kind=('catalog_tags','name','tag') if target.kind=='tag' else ('people','display_name','people')
            with self.database.engine.connect() as conn:
                label=conn.execute(text(f'SELECT {column} FROM {table} WHERE id=:id'),{'id':target.reference}).scalar()
                aliases=AliasMap(conn)
            if label and (kind=='tag' or aliases.known(kind,label)):
                params['target_aliases']=json.dumps(aliases.variants(kind,label))
                if kind=='tag':
                    return ('''i.id IN (SELECT it.catalog_item_id FROM catalog_item_tags it JOIN catalog_tags t ON t.id=it.tag_id
                        WHERE t.normalized_name IN (SELECT value FROM json_each(:target_aliases)))''',params)
                return ('''i.id IN (SELECT ip.catalog_item_id FROM item_people ip JOIN people p ON p.id=ip.person_id
                    WHERE flowinone_label(p.display_name) IN (SELECT value FROM json_each(:target_aliases)))''',params)
        if target.kind == 'local_folder':
            from .folders import local_reference, local_root
            root, path = local_reference(target.reference)
            base = local_root(root)
            if 'local' not in sources or base is None or not (base / path).resolve().is_relative_to(base):
                return '0=1', {}
            return ("""EXISTS (SELECT 1 FROM catalog_origins bo WHERE bo.catalog_item_id=i.id
                AND bo.source_kind='local' AND bo.stale=0
                AND ((:local_root='internal' AND instr(COALESCE(bo.detail_uri,''),'src=internal')>0)
                  OR (:local_root='external' AND instr(COALESCE(bo.detail_uri,''),'src=internal')=0))
                AND (:local_path='' OR substr(bo.source_path,1,length(:local_path)+1)=:local_path||'/'))""",
                {'local_root': root, 'local_path': path})
        if target.kind == "tag":
            return ("EXISTS (SELECT 1 FROM catalog_item_tags bt "
                    "WHERE bt.catalog_item_id=i.id AND bt.tag_id=:target_id)", params)
        if target.kind == "person":
            return ("EXISTS (SELECT 1 FROM item_people bp "
                    "WHERE bp.catalog_item_id=i.id AND bp.person_id=:target_id)", params)
        if not eagle_allowed or "eagle" not in sources or target.library != self.eagle_library():
            return "0=1", {}
        if album_reading and target.kind == 'eagle_folder':
            # Only synchronized image folders have an album. Keep the general
            # folder predicate for unprojected targets and tree browsing.
            album_id = self.album_id(target)
            if album_id:
                # SQLite can otherwise scan the entire browse_mode index for
                # i.id IN (...). Rowids let it seek within that index as well.
                return ("""i.rowid IN (SELECT member.rowid FROM catalog_album_members m
                    CROSS JOIN catalog_items member ON member.id=m.member_id WHERE m.album_id=:target_album)
                    AND EXISTS (SELECT 1 FROM catalog_origins bo WHERE bo.catalog_item_id=i.id
                                AND bo.source_kind='eagle' AND bo.stale=0)""", {'target_album': album_id})
        if target.kind == 'eagle_tree':
            import json
            from .folders import eagle_folders, descendants
            _, folders = eagle_folders(self.database)
            params['target_folders'] = json.dumps(descendants(folders, target.reference))
        membership = ('IN (SELECT value FROM json_each(:target_folders))'
                      if target.kind == 'eagle_tree' else '=:target_id')
        album_folder = ("WHEN json_extract(bo.metadata_json,'$.source_object')='folder' "
                        "THEN json_array(json_extract(bo.metadata_json,'$.folder_id')) " if include_albums or target.kind == 'eagle_tree' else '')
        return (f"""
            i.id IN (
                SELECT bo.catalog_item_id FROM catalog_origins bo,
                json_each(CASE WHEN json_valid(bo.metadata_json)
                          THEN CASE {album_folder} WHEN json_type(bo.metadata_json,'$.folders')='array'
                               THEN json_extract(bo.metadata_json,'$.folders') ELSE '[]' END
                          ELSE '[]' END) bf
                WHERE bo.source_kind='eagle' AND bo.stale=0
                  AND CASE WHEN bf.type='text' THEN bf.value
                           WHEN bf.type='object' THEN COALESCE(
                               json_extract(bf.value,'$.id'),json_extract(bf.value,'$.folderId'),
                               json_extract(bf.value,'$.folder_id')) END {membership}
            )
        """, params)

    def for_item(self, item_id: str, *, sources, eagle_allowed: bool, context=None) -> list[dict]:
        entries = []
        with self.database.engine.connect() as conn:
            from .aliases import AliasMap
            aliases=AliasMap(conn)
            tags = conn.execute(text(
                "SELECT DISTINCT t.id,t.name FROM catalog_tags t JOIN catalog_item_tags it "
                "ON it.tag_id=t.id WHERE it.catalog_item_id=:item ORDER BY t.name"
            ), {"item": item_id}).mappings()
            entries.extend(self.entry(BrowseTarget("tag", row["id"]), aliases.canonical('tag',row["name"]), sources, context=context) for row in tags)
            people = conn.execute(text(
                "SELECT p.id,p.display_name,MAX(ip.source='user') AS confirmed FROM people p "
                "JOIN item_people ip ON ip.person_id=p.id WHERE ip.catalog_item_id=:item "
                "GROUP BY p.id ORDER BY p.display_name,p.id"
            ), {"item": item_id}).mappings()
            for row in people:
                name = row["display_name"]
                exact = context and context.channel == "video" and row["confirmed"] and name
                target = BrowseTarget("performer" if exact else "person", row["id"])
                label = name if exact else aliases.canonical("people", name or "") or "未命名人物"
                entries.append({**self.entry(target, label, sources, context=context), "kind": "person"})
            origins = list(conn.execute(text(
                "SELECT metadata_json FROM catalog_origins WHERE catalog_item_id=:item "
                "AND source_kind='eagle' AND stale=0"
            ), {"item": item_id}).scalars()) if eagle_allowed and "eagle" in sources else []
        folder_ids = list(dict.fromkeys(folder_id for raw in origins
                         for folder_id in _extract_folder_ids(_json(raw, {}).get("folders"))))
        if folder_ids:
            library, names = self.eagle_library(), self._folder_names()
            entries.extend(self.entry(BrowseTarget("eagle_folder", folder_id, library),
                                      names.get(folder_id, folder_id), sources, context=context) for folder_id in folder_ids)
        unique={}
        for entry in entries:
            kind = {'tag': 'tag', 'person': 'people'}.get(entry['kind'])
            key = (entry['kind'], entry['label'] if kind and aliases.known(kind, entry['label']) else entry['target'])
            unique.setdefault(key,entry)
        return list(unique.values())

    def for_origin(self, source: str, key: str, *, sources, context=None) -> list[dict]:
        from .browse import CatalogService
        from .query import CatalogQuery

        if source not in sources:
            return []
        with self.database.engine.connect() as conn:
            item_id = conn.execute(text(
                "SELECT catalog_item_id FROM catalog_origins WHERE source_kind=:source "
                "AND (source_key=:key OR source_path=:key) AND stale=0 LIMIT 1"
            ), {"source": source, "key": key}).scalar()
        if not item_id:
            return []
        catalog = CatalogService(self.database)
        if not catalog.matching_ids(CatalogQuery.create(sources=sources), [item_id]):
            return []
        return self.for_item(item_id, sources=sources, eagle_allowed=catalog._eagle_allowed(), context=context)
