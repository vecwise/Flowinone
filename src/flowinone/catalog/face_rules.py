"""Shared guards for human decisions. A work credit never identifies a specific face."""
import json
from src.flowinone.identifiers import utc_now_text


def record(conn,mode,action,**details):
    conn.exec_driver_sql('INSERT INTO face_decision_log(mode,action,details,created_at) VALUES(?,?,?,?)',
                         (mode,action,json.dumps(details,ensure_ascii=False),utc_now_text()))


class Dispute(ValueError):
    def __init__(self,mode,cluster,target,face,reason):
        super().__init__(reason)
        self.values = (mode,cluster,target,face,reason)

    def save(self,db):
        with db.write_transaction() as conn:
            conn.exec_driver_sql("""INSERT OR REPLACE INTO face_disputes
                SELECT ?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM face_clusters WHERE mode=? AND id=?)""",
                (*self.values,utc_now_text(),*self.values[:2]))
            record(conn,self.values[0],'conflict',cluster=self.values[1],
                   target=self.values[2],face=self.values[3],reason=self.values[4])


def guard(conn,mode,cluster,target,face=''):
    if not target:
        return
    if not cluster:
        cluster = conn.exec_driver_sql('SELECT cluster FROM face_members WHERE mode=? AND face=?',
                                       (mode,face)).scalar()
    prefix = f'dir-people-{mode}-'
    current = conn.exec_driver_sql('SELECT target FROM face_clusters WHERE mode=? AND id=?',
                                  (mode,cluster)).scalar()
    refs = conn.exec_driver_sql("""SELECT r.face_id,r.target FROM person_face_references r
        LEFT JOIN face_members m ON m.face=r.face_id AND m.mode=?
        WHERE (r.face_id=? OR m.cluster=?) AND r.target<>? AND r.target LIKE ?""",
        (mode,face,cluster,target,prefix+'%')).first()
    if refs or (current and current!=target):
        if not cluster:
            raise ValueError('已有其他人物指定這張參考臉。')
        raise Dispute(mode,cluster,target,face or (refs[0] if refs else ''),'已有不同的人工身分判定')
    if conn.exec_driver_sql("""SELECT 1 FROM face_identity_decisions WHERE mode=? AND cluster=?
            AND target=? AND decision='rejected'""",(mode,cluster,target)).first():
        raise Dispute(mode,cluster,target,face,'曾排除此人物')


def separations(conn,mode):
    return {frozenset(r) for r in conn.exec_driver_sql(
        'SELECT a,b FROM face_separations WHERE mode=?',(mode,))}


def inherit(conn,mode,source,dest,split):
    # Moving a branch must not discard previous splits against third parties.
    for edge in separations(conn,mode):
        if source not in edge:
            continue
        other, = edge-{source}
        if other!=dest:
            conn.exec_driver_sql('INSERT OR IGNORE INTO face_separations VALUES(?,?,?)',
                                 (mode,*sorted((dest,other))))
    if split:
        conn.exec_driver_sql('INSERT OR IGNORE INTO face_separations VALUES(?,?,?)',
                             (mode,*sorted((source,dest))))
