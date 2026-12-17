"""Read-only turn evidence for Paseo 0.20.2. Never select timeline payloads."""

from contextlib import closing
import sqlite3

if __package__:
    from . import watch_local as local
else:
    import watch_local as local


def connect():
    path = local.home() / "paseo.db"
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1))


def scope(db, agent):
    rows = db.execute("""
        SELECT id, epoch, next_seq, min_seq FROM timeline_scopes
        WHERE agent_id = ? AND subagent_id IS NULL
    """, (agent,)).fetchall()
    if len(rows) > 1:
        raise ValueError
    if not rows:
        return None
    key, epoch, end, start = rows[0]
    if not isinstance(epoch, str) or not epoch or not isinstance(end, int) or not isinstance(start, int):
        raise ValueError
    return key, local.digest(epoch), end, start


def boundaries(rows, parent):
    """Pin existing children before dispatch. A newly created child starts at seq 1."""
    result = {}
    try:
        with connect() as db:
            db.execute("BEGIN")
            for agent, row in rows.items():
                labels = row.get("labels")
                if isinstance(labels, dict) and labels.get("paseo.parent-agent-id") == parent:
                    entry = scope(db, agent)
                    if entry:
                        result[local.digest(agent)] = list(entry[1:3])
        return result
    except (sqlite3.Error, ValueError):
        return None


def verify(job):
    """Return proof for a terminal without a subscription, or defer if incomplete."""
    if job.get("boundary") is None:
        return False
    epoch, floor = job["boundary"]
    try:
        with connect() as db:
            db.execute("BEGIN")
            entry = scope(db, job["child"])
            if not entry:
                return False
            key, current, end, start = entry
            local.require(epoch in (None, current) and end >= job.get("watermark", floor),
                          "old-turn")
            # Include retired rows so a fast follow-up cannot disappear on rewind.
            turns = db.execute("""
                SELECT DISTINCT turn_id FROM timeline_rows
                WHERE scope_id = ? AND seq_start >= ? AND turn_id IS NOT NULL
                LIMIT 2
            """, (key, floor)).fetchall()
            local.require(len(turns) < 2, "old-turn")
            if not turns or not isinstance(turns[0][0], str) or not turns[0][0]:
                return False
            turn = turns[0][0]
            proof = local.digest(current, turn)
            local.require(job.get("proof", proof) == proof, "old-turn")
            if start > floor or end <= floor:
                return False
            if "proof" not in job and db.execute("""
                SELECT 1 FROM timeline_rows
                WHERE scope_id = ? AND seq_start < ? AND turn_id = ? LIMIT 1
            """, (key, floor, turn)).fetchone():
                return False
    except (sqlite3.Error, ValueError):
        return False
    job["proof"] = proof
    job["watermark"] = end
    return True
