"""Human decisions are fixed boundaries, independent of the auto grouping version."""
from dataclasses import dataclass
from hashlib import sha256
import json

from .album_policy import protected


@dataclass(frozen=True)
class Guards:
    frozen: frozenset = frozenset()
    rejected: frozenset = frozenset()

    @classmethod
    def read(cls,conn,mode):
        prefix = 'dir-people-'+mode+'-'
        denied = frozenset((a,t[len(prefix):]) for a,t in conn.exec_driver_sql(
            "SELECT item_id,target FROM person_work_suggestions WHERE status='rejected'")
            if t.startswith(prefix))
        return cls(frozenset(protected(conn,mode)),denied)

    def token(self):
        return sha256(json.dumps([sorted(self.frozen),sorted(self.rejected)]).encode()).hexdigest()

    def permits(self,d,a,b):
        return not any((item,name) in self.rejected for item,other in ((a,b),(b,a))
                       for name in d.credits.get(other,()))

    def changes(self,d,result,affected):
        """Check both ends of every change, including reuse of an old ID."""
        if result.keys()!=d.old.keys():
            raise ValueError('observation set changed')
        moves,added = [],{}
        for f,dest in result.items():
            src = d.old[f]
            if not dest:
                raise ValueError('missing group')
            if src==dest:
                continue
            if src in self.frozen or dest in self.frozen:
                raise ValueError('manual group protected')
            if src is None:
                added[f] = dest
            elif f not in affected:
                raise ValueError('outside affected albums')
            else:
                moves.append((f,src,dest))
        return sorted(moves),added
