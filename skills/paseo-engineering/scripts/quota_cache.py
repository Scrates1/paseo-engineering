#!/usr/bin/env python3
"""Device-local scheduling hints. Only this call's forced observations can be evidence."""

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path


INVALID = (KeyError, TypeError, AttributeError, ValueError, OverflowError, RecursionError)
BACKOFF = timedelta(seconds=30)


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def metadata(path):
    # Never open a credential. Include replacement, deletion and in-place login changes.
    try:
        info = path.stat()
    except FileNotFoundError:
        return [str(path), None]
    return [str(path), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size]


def device_key(home, source):
    user = Path.home()
    if source == "antigravity":
        base = Path(os.environ.get("ANTIGRAVITY_HOME") or user / ".gemini/antigravity-cli")
        files = [base / "antigravity-oauth-token"]
    elif source in ("openai", "codex"):
        files = [Path(os.environ.get("CODEX_HOME") or user / ".codex") / "auth.json"]
    else:
        base = Path(os.environ.get("GEMINI_CLI_HOME") or user) / ".gemini"
        files = [base / "oauth_creds.json", base / "google_accounts.json"]
    markers = list(map(metadata, files))
    modified = max((row[4] for row in markers if row[1] is not None), default=0)
    return digest([source, metadata(home / "server-id"), markers]), modified // 1000000


def check_path(path, directory=False):
    if path.resolve() != path:
        raise ValueError("redirected quota cache")
    if path.exists():
        info = path.lstat()
        valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if not valid or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
            raise ValueError("unsafe quota cache")


def pools(source):
    return ("gemini", "3p") if source == "antigravity" else (source,)


def prefix(source, pool):
    return pool + "-" if source == "antigravity" else ""


def account(entry):
    key = entry["id"]
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,255}", key):
        raise ValueError("invalid report ID")
    return digest([key, entry.get("account"), entry.get("accountId"), entry.get("accountKey")])


def unknown(source, pool):
    return dict(source=source, pool=pool, state="unknown")


def utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class Device:
    def __init__(self, home, evidence):
        self.ev = evidence
        self.ttl = evidence.policy()["max_age_seconds"]
        self.home = Path(home or os.environ.get("PASEO_HOME") or Path.home() / ".paseo").expanduser().absolute()
        self.root = self.home / "quota-v1"
        self.path = self.root / "state.json"
        if os.environ.get("PASEO_HOST") or not self.home.is_dir():
            raise ValueError("local service required")
        check_path(self.root, directory=True)
        check_path(self.root / ".lock")
        self.records = {}
        self.original = None
        self.login = {s: device_key(self.home, s) for s in evidence.SOURCES}
        self.keys = {s: key for s, (key, _) in self.login.items()}

    def load(self):
        check_path(self.path)
        if not self.path.exists():
            return
        try:
            doc = self.ev._read(self.path)
            if doc["version"] != 1 or doc["checksum"] != digest(doc["sources"]):
                return
            self.records = {s: row for s, row in doc["sources"].items() if s in self.keys}
            self.original = doc["checksum"]
        except INVALID:
            self.records = {}

    def save(self, write):
        check_path(self.root, directory=True)
        check_path(self.path)
        if any(device_key(self.home, s) != stamp for s, stamp in self.login.items()):
            raise ValueError("login changed during quota read")
        checksum = digest(self.records)
        if checksum != self.original:
            write(self.path, json.dumps(dict(version=1, sources=self.records, checksum=checksum),
                                        sort_keys=True, allow_nan=False))

    def expires(self, observation):
        parse = self.ev._utc
        windows = observation.get("windows", [])
        if observation["state"] == "exhausted":
            if "resetsAt" in observation:
                return parse(observation["resetsAt"])
            return max(parse(w["resetsAt"]) for w in windows if w["remainingPct"] == 0)
        expiry = parse(observation["fetchedAt"]) + timedelta(seconds=self.ttl)
        return min([expiry] + [parse(w["resetsAt"]) for w in windows if w["resetsAt"]])

    def view(self, source, pool, at):
        record = self.records.get(source, {})
        empty = unknown(source, pool)
        try:
            if record["device"] != self.keys[source] or self.ev._utc(record["checked"]) > at:
                return empty
            obs = record["samples"][pool]
            if (obs["state"] not in ("exhausted", "available") or obs["pool"] != pool
                    or obs["source"] != source):
                return empty
            expiry = self.expires(obs)
            fetched = self.ev._utc(obs["fetchedAt"])
            if fetched > at or expiry <= at or record.get("ambiguous"):
                return empty
            if pool in record["failed"] and obs["state"] != "exhausted":
                return empty
            return dict(obs, expiresAt=utc(expiry))
        except INVALID:
            return empty

    def public(self):
        at = now()
        rows = []
        for source in sorted(self.records):
            for pool in pools(source):
                row = self.view(source, pool, at)
                rows.append(dict(source=source, pool=pool, state=row["state"],
                                 fetchedAt=utc(self.ev._utc(row["fetchedAt"])) if "fetchedAt" in row else None,
                                 expiresAt=row.get("expiresAt")))
        return dict(version=1, pools=rows)

    def due(self, source, pool, at):
        record = self.records.get(source, {})
        if record.get("device") != self.keys[source]:
            return True
        elapsed = at - self.ev._utc(record["checked"])
        if pool in record["failed"] and elapsed < BACKOFF:
            return False
        return self.view(source, pool, at)["state"] == "unknown"

    def observe(self, record, entry, pool, *, at, started):
        """Retain every outstanding zero, including zeros in an incomplete newer sample."""
        source = entry["sourceId"]
        parse = self.ev._utc
        sample = self.ev._observation(entry, prefix(source, pool), at, self.ttl)
        fetched = parse(sample["fetchedAt"])
        if started and fetched < started:
            raise ValueError("not a new observation")
        previous = record["samples"].get(pool)
        proof = self.ev._pool(entry, prefix(source, pool), at, self.ttl)
        if started and (proof["state"] == "unknown" or
                        (previous and fetched <= parse(previous["fetchedAt"]))):
            raise ValueError("expired or replayed refresh")
        if previous and proof["state"] == "unknown" and sample["state"] != "exhausted":
            raise ValueError("stale recovery")
        if previous and not self.ev.confirms_pool(previous, sample):
            if fetched > parse(previous["fetchedAt"]):
                missing = [w for w in previous.get("windows", []) if w["remainingPct"] == 0
                           and parse(w["resetsAt"]) > fetched]
                if sample["state"] == "exhausted" and "windows" in sample:
                    missing += [w for w in sample["windows"] if w["remainingPct"] == 0]
                limits = {w["id"]: w for w in sorted(missing, key=lambda w: parse(w["resetsAt"]))}
                record["samples"][pool] = dict(source=source, pool=pool, state="exhausted",
                                               fetchedAt=sample["fetchedAt"], windows=list(limits.values()),
                                               maxAgeSeconds=self.ttl)
            raise ValueError("incomplete or conflicting observation")
        # Validate every timestamp before publication. A reset of a sibling
        # window cannot shorten an otherwise valid depletion interval.
        self.expires(sample)
        record["samples"][pool] = sample
        if proof["state"] == "unknown":
            return None
        return proof

    def update(self, source, entries, *, started=None, expected=None):
        at = now()
        old = self.records.get(source, {})
        changed = bool(old and old["device"] != self.keys[source])
        record = dict(device=self.keys[source], checked=utc(at), samples={}, failed=list(pools(source)))
        if not changed:
            record.update(samples=old.get("samples", {}), account=old.get("account"))
        self.records[source] = record
        matches = [e for e in entries if isinstance(e, dict) and e.get("sourceId") == source]
        if len(matches) != 1:
            record["ambiguous"] = len(matches) > 1 or old.get("ambiguous", False)
            return {}
        entry = matches[0]
        try:
            identity = account(entry)
            fetched = self.ev._utc(entry["fetchedAt"])
            if not started and fetched.timestamp() * 1000 < self.login[source][1]:
                record["ambiguous"] = True
                return {}
        except INVALID:
            record["ambiguous"] = True
            return {}
        if expected and expected != identity:
            record.update(ambiguous=True, account=expected)
            return {}
        if record.get("account") and record["account"] != identity:
            prior = [self.ev._utc(obs["fetchedAt"]) for obs in record["samples"].values()]
            if fetched > at or (started and fetched < started) or (prior and fetched <= max(prior)):
                return {}
            record.update(ambiguous=True, samples={}, account=identity)
            return {}
        record["account"] = identity
        proofs = {}
        for pool in pools(source):
            try:
                proof = self.observe(record, entry, pool, at=at, started=started)
                if proof:
                    proofs[pool] = proof
                if proof or (not started and self.view(source, pool, at)["state"] == "exhausted"):
                    record["failed"].remove(pool)
            except INVALID:
                continue
        return proofs

    def ordinary(self, read, routes):
        at = now()
        due = {s for s, p in routes if self.due(s, p, at)}
        if not due:
            return
        entries = read("usage")
        entries = entries if isinstance(entries, list) else []
        for source in sorted(due):
            prior = self.records.get(source)
            changed = prior and prior["device"] != self.keys[source]
            matches = [r for r in entries if isinstance(r, dict) and r.get("sourceId") == source]
            self.update(source, [] if changed else entries)
            if len(matches) != 1:
                continue
            try:
                identifier = account(matches[0])
            except INVALID:
                continue
            record = self.records.get(source, {})
            expired = any(s == source and p in record.get("samples", {})
                          and self.expires(record["samples"][p]) <= at for s, p in routes)
            retry = prior and any(s == source and p in prior["failed"] and p in record["failed"]
                                  for s, p in routes)
            cold = matches[0].get("report") == {"status": "not_fetched"}
            if changed or expired or record.get("ambiguous") or retry or cold:
                start = request_time()
                latest = read("usage", "inspect", matches[0]["id"], "--refresh")
                self.update(source, [latest], started=start, expected=identifier)

    def run(self, read, routes, *, refresh):
        self.load()
        at = now()
        if any(self.ev._utc(r["checked"]) > at for r in self.records.values()):
            raise ValueError("quota clock moved backwards")
        if not refresh:
            self.ordinary(read, routes)
            return {(s, p): self.view(s, p, now()) for s, p in routes}
        started = request_time()
        blocked = {key for key in routes if self.view(*key, at)["state"] == "exhausted"}
        entries = read("usage", "--refresh")
        entries = entries if isinstance(entries, list) else []
        sources = {s for s, _ in routes} | set(self.records)
        sources.update(e["sourceId"] for e in entries if isinstance(e, dict)
                       and isinstance(e.get("sourceId"), str) and e["sourceId"] in self.keys)
        proofs = {(s, p): value for s in sorted(sources)
                  for p, value in self.update(s, entries, started=started).items()}
        return proofs if blocked.issubset(proofs) else {}


def request_time():
    # Daemon timestamps have millisecond precision.
    at = now()
    return at.replace(microsecond=(at.microsecond // 1000) * 1000)
