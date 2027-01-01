"""Match a timeout window against the sync calls recorded by delay.c."""
import math
from collections import namedtuple

Sync = namedtuple("Sync", "role pid target start end injected_ms rc")


def parse(text):
    """Pair begin and end records. A sync that never returned has rc=None.

    Its process may have been killed, so it lasts at most until the same role
    syncs the same target again. Without such a retry its end is unknown (inf).
    """
    rows, pending = [], {}
    for line in text.splitlines():
        at, event, role, pid, target, ms, rc = line.split()
        key, at = (role, target), float(at)
        if event == "begin":
            if key in pending:
                lost = pending.pop(key)
                rows[lost] = rows[lost]._replace(end=at)
            pending[key] = len(rows)
            rows.append(Sync(role, int(pid), target, at, math.inf, int(ms), None))
        else:
            row = pending.pop(key)
            assert rows[row].pid == int(pid), line
            rows[row] = rows[row]._replace(end=at, rc=int(rc))
    return rows


def attribute(syncs, role, start, end, share=.9):
    """Blame storage only if role spent at least share of the window inside syncs.

    Only the role that owes the reply counts. Returns the covered share and the
    syncs involved, or None when the cause is not shown to be storage.
    """
    hit = [s for s in syncs if s.role == role and s.end > start and s.start < end]
    covered, at = 0.0, start
    for s in sorted(hit, key=lambda s: s.start):
        covered += max(0.0, min(s.end, end) - max(s.start, at))
        at = max(at, min(s.end, end))
    found = covered / (end - start)
    if found < share:
        return None
    return dict(share=round(found, 3), role=role, targets=sorted({s.target for s in hit}),
                syncs=len(hit), injected=sum(s.injected_ms > 0 for s in hit),
                unfinished=sum(s.rc is None for s in hit))
