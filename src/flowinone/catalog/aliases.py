"""Explicit, reversible tag/person equivalence; original text stays untouched."""
import json
from dataclasses import replace
from sqlalchemy import text
from .query import _normalize_tag, CatalogQuery
from src.flowinone.resource_library.models import utc_now_text
PEOPLE_FIELDS=('people','author','artist')


def normalized(value):
    return ' '.join(str(value or '').strip().casefold().split())


def person_sql(expression):
    return f'''COALESCE((SELECT ca.canonical_normalized FROM catalog_aliases ca
        WHERE ca.kind='people' AND (ca.alias_normalized=flowinone_label({expression})
            OR ca.canonical_normalized=flowinone_label({expression}))
        LIMIT 1),{expression})'''


def tag_display_sql(expression):
    return alias_display_sql('tag', expression)


def alias_display_sql(kind, expression):
    return f'''COALESCE((SELECT ca.canonical_label FROM catalog_aliases ca WHERE ca.kind='{kind}'
        AND (ca.alias_normalized=flowinone_label({expression}) OR ca.canonical_normalized=flowinone_label({expression}))
        LIMIT 1),{expression})'''


class AliasMap:
    def __init__(self,conn):
        self.rows=[dict(r) for r in conn.execute(text('SELECT * FROM catalog_aliases ORDER BY kind,canonical_normalized,alias_normalized')).mappings()]
        self.lookup={(r['kind'],r['alias_normalized']):r for r in self.rows}
        self.names={(r['kind'],r['canonical_normalized']):r['canonical_label'] for r in self.rows}

    def canonical(self,kind,value):
        name=normalized(value)
        row=self.lookup.get((kind,name))
        return row['canonical_label'] if row else self.names.get((kind,name),str(value).strip())

    def known(self,kind,value):
        key=(kind,normalized(value))
        return key in self.lookup or key in self.names

    def variants(self,kind,value):
        target=normalized(self.canonical(kind,value))
        return list(dict.fromkeys([target,*[r['alias_normalized'] for r in self.rows
            if r['kind']==kind and r['canonical_normalized']==target]]))

    def rule_key(self,rules):
        if rules is None:
            return ''
        rules={**rules,'tags':sorted({normalized(self.canonical('tag',v)) for v in rules.get('tags',[])})}
        filters=dict(rules.get('filters',{}))
        if filters.get('attribute'):
            filters['attribute']=sorted({(v.split('=',1)[0]+'='+normalized(self.canonical('people',v.split('=',1)[1]))
                if v.split('=',1)[0] in PEOPLE_FIELDS and self.known('people',v.split('=',1)[1]) else v)
                for v in filters['attribute']})
        rules['filters']=filters
        return json.dumps(rules,sort_keys=True,ensure_ascii=False)


class AliasService:
    def __init__(self,database):
        self.database=database

    def mapping(self):
        with self.database.engine.connect() as conn:
            return AliasMap(conn)

    def choices(self,query):
        from .browse import CatalogService
        sql,params=CatalogService(self.database).membership_query(query)
        with self.database.engine.connect() as conn:
            tags=conn.execute(text(f'''WITH visible AS ({sql}) SELECT DISTINCT t.name FROM catalog_tags t
                JOIN catalog_item_tags it ON it.tag_id=t.id JOIN visible v ON v.id=it.catalog_item_id
                ORDER BY t.name LIMIT 500'''),params).scalars().all()
            people=conn.execute(text(f'''WITH visible AS ({sql}) SELECT DISTINCT j.value name FROM catalog_field_values f,
                json_each(f.values_json) j JOIN visible v ON v.id=f.catalog_item_id
                WHERE f.field_key IN ('people','author','artist')
                UNION SELECT p.display_name FROM people p JOIN item_people ip ON ip.person_id=p.id
                JOIN visible v ON v.id=ip.catalog_item_id WHERE p.display_name IS NOT NULL ORDER BY name LIMIT 500'''),params).scalars().all()
        return {'tag':tags,'people':people}

    @staticmethod
    def clean(kind,alias,canonical):
        if kind not in {'tag','people'}:
            raise ValueError('請選擇標籤或人物別名。')
        alias,canonical=' '.join(str(alias).split()),' '.join(str(canonical).split())
        if not alias or not canonical or max(len(alias),len(canonical))>160:
            raise ValueError('別名與正式名稱都需要填寫，最多 160 字。')
        return alias,canonical

    def save(self,kind,alias,canonical):
        alias,canonical=self.clean(kind,alias,canonical)
        a,c=normalized(alias),normalized(canonical)
        with self.database.write_transaction() as conn:
            mapping=AliasMap(conn)
            target=mapping.lookup.get((kind,c))
            if target and target['canonical_normalized']!=c:
                raise ValueError('正式名稱本身已是其他名稱的別名，請使用最終正式名稱，避免別名鏈與循環。')
            if a!=c and any(r['kind']==kind and r['canonical_normalized']==a for r in mapping.rows):
                raise ValueError('這個名稱已是其他別名的正式名稱，請先整理原有對應再合併。')
            existing=mapping.lookup.get((kind,a))
            if existing and existing['canonical_normalized']!=c:
                raise ValueError('這個別名已有不同對應，請先移除原對應再重新設定。')
            conn.execute(text('''INSERT INTO catalog_aliases VALUES(:kind,:a,:alias,:c,:canonical,:now)
                ON CONFLICT(kind,alias_normalized) DO UPDATE SET canonical_label=excluded.canonical_label,
                alias_label=excluded.alias_label,updated_at=excluded.updated_at'''),
                {'kind':kind,'a':a,'alias':alias,'c':c,'canonical':canonical,'now':utc_now_text()})
            # One spelling for a group's displayed canonical name.
            conn.execute(text('UPDATE catalog_aliases SET canonical_label=:label WHERE kind=:kind AND canonical_normalized=:c'),
                         {'label':canonical,'kind':kind,'c':c})
            from .browse import CatalogService
            CatalogService.mark_browse_data_changed(self.database,connection=conn)

    def delete(self,kind,alias):
        if kind not in {'tag','people'}:
            raise ValueError('不支援的別名類型。')
        with self.database.write_transaction() as conn:
            conn.execute(text('DELETE FROM catalog_aliases WHERE kind=:kind AND alias_normalized=:alias'),
                         {'kind':kind,'alias':normalized(alias)})
            from .browse import CatalogService
            CatalogService.mark_browse_data_changed(self.database,connection=conn)

    def preview(self,kind,alias,canonical,query):
        alias,canonical=self.clean(kind,alias,canonical)
        from .browse import CatalogService
        service=CatalogService(self.database)
        sets=[]
        for value in (alias,canonical):
            matches=set()
            for field in PEOPLE_FIELDS if kind=='people' else (None,):
                selected=replace(query,presentation='works',tags=(_normalize_tag(value),) if kind=='tag' else (),
                    attribute=(field+'='+value,) if field else ())
                sql,params=service.membership_query(selected)
                with self.database.engine.connect() as conn:
                    matches.update(conn.execute(text(sql),params).scalars())
            if kind=='people':
                sql,params=service.membership_query(replace(query,presentation='works',tags=(),attribute=()))
                with self.database.engine.connect() as conn:
                    variants=AliasMap(conn).variants('people',value)
                    matches.update(conn.execute(text(f'''SELECT v.id FROM ({sql}) v
                        JOIN item_people ip ON ip.catalog_item_id=v.id JOIN people p ON p.id=ip.person_id
                        WHERE p.display_name IS NOT NULL AND flowinone_label(p.display_name)
                        IN (SELECT value FROM json_each(:preview_names))'''),
                        {**params,'preview_names':json.dumps(variants)}).scalars())
            sets.append(matches)
        return {'alias':alias,'canonical':canonical,'alias_count':len(sets[0]),
                'canonical_count':len(sets[1]),'combined_count':len(sets[0]|sets[1])}
