"""Read-only projections of current MAIDEN results. Never trust model prose as guidance."""
from __future__ import annotations

import json
import re
import time

ACTIONS = ("read", "accept", "dismiss", "defer", "reevaluate")


def current(root, *, ids=(), symbols=(), scoped=False, include_reviewed=False):
    from .. import maiden
    from .maiden_advice import projection
    from ..context.reading import implementation_ids
    from ..work.knowledge_inventory import project_records
    from .inference_benchmark import _excerpt, active_records
    path = str(root.resolve())
    if not (maiden.directory() / "queue.sqlite").is_file() or not maiden.selection(root):
        return []
    with maiden.read_database() as db:
        rows = db.execute("""SELECT r.key,r.a,r.b,r.verdict,d.reason,d.seen FROM results r
                           JOIN details d USING(root,key) WHERE root=? AND verdict!='distinct'
                           ORDER BY r.a,r.b""", (path,)).fetchall()
        if not rows:
            return []
        advice = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='actionable_v1'").fetchone():
            advice = dict(db.execute("SELECT key,payload FROM actionable_v1 WHERE root=?", (path,)))
        reviewed = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback'").fetchone():
            reviewed = {key:(action, stamp, reason) for key, action, stamp, reason in db.execute(
                "SELECT key,action,stamp,reason FROM feedback WHERE root=?", (path,))}
    route = maiden.provider(root)
    records = active_records(project_records(root))
    relevant = set(ids)
    if symbols:
        symbols = set(symbols)
        relevant.update(k for k, rec in records.items() if symbols.intersection(implementation_ids(rec)))
    results = []
    for key, a, b, verdict, reason, seen in rows:
        if scoped and not relevant.intersection((a,b)):
            continue
        if a not in records or b not in records or verdict not in maiden.VERDICTS:
            continue
        if maiden.pair_key(route, a, b, [_excerpt(records[a]), _excerpt(records[b])]) != key:
            continue
        action, stamp, note = reviewed.get(key, ("pending", 0, ""))
        if action == "defer" and stamp + 86400 <= time.time():
            action = "pending"
        if action != "pending" and not include_reviewed:
            continue
        results.append(dict(id="M-"+key[:16], records=[a,b], suggestion=verdict,
                            key=key, seen=bool(seen), disposition=action,
                            reviewNote=note, untrustedReason=reason,
                            advice=projection(
                                advice.get(key), [a,b], [_excerpt(records[a]), _excerpt(records[b])])))
    return sorted(results, key=lambda x: (x["seen"], x["suggestion"] != "conflict", x["id"]))


def attach(payload, root, ids=(), symbols=(), *, begin=False):
    if not begin and not ids and not symbols:
        return
    try:
        rows = current(root, ids=ids, symbols=symbols, scoped=not begin)
        if begin:
            count = sum(not row["seen"] for row in rows)
            if count:
                payload["maidenUnread"] = count
            rows = [r for r in rows if any(k in ids for k in r["records"])]
        if rows:
            payload["maidenFindings"] = [{k:row[k] for k in ("id","suggestion","records")} for row in rows[:3]]
    except Exception:
        return  # Diagnostics must not block source access or task completion.


def display(payload, *, file=None):
    for row in payload.get("maidenFindings", []):
        print(f"  MAIDEN: {row['suggestion']} · {' / '.join(row['records'])} · maiden read {row['id']}", file=file)


def command(root, args):
    from .. import maiden
    action = args.action
    ident = getattr(args, "finding", None)
    if action != "suggestions" and not ident:
        raise ValueError("expected finding ID from maiden suggestions")
    rows = select(root, ident)
    if action == "reevaluate":
        with maiden.database() as db:
            db.execute("INSERT OR IGNORE INTO reevaluate_v1 VALUES(?,?)", (str(root), rows[0]["key"]))
            db.execute("UPDATE projects SET pending=MAX(1,pending),retry=0 WHERE root=?", (str(root),))
        maiden.pulse(root)
        print(f"MAIDEN: {ident} · queued for reevaluation · previous result retained")
        return 0
    if action in ("accept","dismiss","defer"):
        note = args.reason or ""
        if len(note)>240 or not note.isprintable():
            raise ValueError("expected a short printable review reason")
        with maiden.database() as db:
            db.execute("INSERT OR REPLACE INTO feedback VALUES(?,?,?,?,?)",
                       (str(root),rows[0]["key"],action,time.time(),note))
        print(f"MAIDEN: {ident} · {action} · knowledge unchanged")
        return 0
    for row in rows:
        print(json.dumps({k:v for k,v in row.items() if k != "key"}))
    if args.mark_read and rows:
        with maiden.database() as db:
            db.executemany("UPDATE details SET seen=1 WHERE root=? AND key=?",
                           [(str(root),row["key"]) for row in rows])
    return 0


def select(root, ident=None):
    if ident is not None and not re.fullmatch(r"M-[0-9a-f]{16}", ident):
        raise ValueError("expected finding ID from maiden suggestions")
    rows = current(root, include_reviewed=bool(ident))
    if ident:
        rows = [r for r in rows if r["id"] == ident]
        if len(rows) != 1:
            raise ValueError("unknown, stale or ambiguous finding")
    return rows
