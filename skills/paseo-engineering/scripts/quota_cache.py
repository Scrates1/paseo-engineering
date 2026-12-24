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
    # Hash the whole account descriptor. An opaque report ID can remain
    # constant when a different login uses the same provider directory.
    descriptor = entry.get("account")
    if descriptor is not None and not isinstance(descriptor, (str, dict)):
        raise ValueError("invalid account descriptor")
    parts = [key, descriptor, entry.get("accountId"), entry.get("accountKey")]
    for name in ("accountId", "accountKey", "loginId", "userId", "organizationId"):
        value = entry.get(name)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("invalid account identifier")
        if value and name not in ("accountId", "accountKey"):
            parts.append([name, value])
    return digest(parts)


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
        self.scope = digest(metadata(self.home / "server-id"))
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
            self.records = {s: row for s, row in doc["sources"].items() if s in self.keys
                            and (row.get("scope") == self.scope or
                                 ("scope" not in row and row["device"] == self.keys[s]))}
            self.original = doc["checksum"]
        except INVALID:
            self.records = {}

    def save(self, write):
        check_path(self.root, directory=True)
        check_path(self.path)
        if any(device_key(self.home, s) != stamp for s, stamp in self.login.items()):
            raise ValueError("login changed during quota read")
        for record in self.records.values():
            self.prune(record, now())
        checksum = digest(self.records)
        if checksum != self.original:
            write(self.path, json.dumps(dict(version=1, sources=self.records, checksum=checksum),
                                        sort_keys=True, allow_nan=False))

    def expires(self, observation):
        parse = self.ev._utc
        windows = observation.get("windows", [])
        if observation["state"] == "exhausted":
            limits = [parse(w["resetsAt"]) for w in windows if w["remainingPct"] == 0]
            if "resetsAt" in observation:
                limits.append(parse(observation["resetsAt"]))
            return max(limits)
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
            if fetched > at or expiry <= at:
                return empty
            if obs["state"] != "exhausted" and (pool in record["failed"] or record.get("ambiguous")):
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

    def retain_zeros(self, record, pool, sample, at):
        """An incomplete observation can add exclusions, never clear any or prove capacity."""
        parse = self.ev._utc
        previous = record["samples"].get(pool, {})
        limits = {}
        resets = []
        for obs in (previous, sample):
            if obs.get("resetsAt") and parse(obs["resetsAt"]) > at:
                resets.append(parse(obs["resetsAt"]))
            for w in obs.get("windows", []):
                if w["remainingPct"] == 0 and parse(w["resetsAt"]) > at:
                    prior = limits.get(w["id"])
                    if not prior or parse(w["resetsAt"]) > parse(prior["resetsAt"]):
                        limits[w["id"]] = w
        if not limits and not resets:
            return
        guard = dict(source=sample["source"], pool=pool, state="exhausted", fetchedAt=sample["fetchedAt"],
                     windows=list(limits.values()), maxAgeSeconds=self.ttl)
        if resets:
            guard["resetsAt"] = utc(max(resets))
        record["samples"][pool] = guard

    def exclusions(self, samples, at):
        # Inactive accounts never keep positive capacity, account descriptors,
        # disabled windows or expired limits.
        saved = {"samples": {}}
        for pool, sample in samples.items():
            if sample["state"] == "exhausted":
                self.retain_zeros(saved, pool, sample, at)
        return saved["samples"]

    def prune(self, record, at):
        guards = record.get("guards", {})
        for identity in list(guards):
            guards[identity] = self.exclusions(guards[identity], at)
            if not guards[identity]:
                del guards[identity]

    def suspend(self, record, at):
        identity = record.get("account")
        saved = self.exclusions(record["samples"], at)
        if identity and saved:
            record["guards"][identity] = saved
        record["samples"] = {}

    def observe(self, record, entry, pool, *, at, started):
        """Only the exact newly fetched pool can supply proof."""
        source = entry["sourceId"]
        parse = self.ev._utc
        sample = self.ev._observation(entry, prefix(source, pool), at, self.ttl)
        fetched = parse(sample["fetchedAt"])
        previous = record["samples"].get(pool)
        if started and (fetched < started or (previous and fetched <= parse(previous["fetchedAt"]))):
            raise ValueError("replayed refresh")
        proof = self.ev._pool(entry, prefix(source, pool), at, self.ttl)
        if previous and not self.ev.confirms_pool(previous, sample):
            if fetched > parse(previous["fetchedAt"]):
                self.retain_zeros(record, pool, sample, at)
            raise ValueError("incomplete or conflicting observation")
        if proof["state"] == "unknown":
            if previous or started:
                self.retain_zeros(record, pool, sample, at)
            else:
                # A cold expired sample schedules an exact refresh on this read.
                record["samples"][pool] = sample
            return None
        record["samples"][pool] = sample
        return proof

    def bind(self, record, entry, *, started, expected, at):
        source = entry["sourceId"]
        identity = account(entry)
        fetched = self.ev._utc(entry["fetchedAt"])
        if fetched > at or (started and fetched < started) or (expected and expected != identity):
            raise ValueError("unverified response")
        if (fetched.timestamp() * 1000 < self.login[source][1]
                or (record.get("floor") and fetched < self.ev._utc(record["floor"]))):
            record["retry"] = True
            raise ValueError("observation predates login or account")
        switched = record.get("account") and record["account"] != identity
        if switched:
            active = record["samples"] or record["guards"].get(record["account"], {})
            prior = [self.ev._utc(obs["fetchedAt"]) for obs in active.values()]
            if not started or (prior and fetched <= max(prior)):
                record["retry"] = True
                raise ValueError("account needs a newer forced response")
            # Validate every reported pool. The departing account's pool
            # inventory has no bearing on the incoming account.
            self.validate_switch(entry, at)
            self.suspend(record, at)
            record["floor"] = utc(fetched)
        if identity in record["guards"]:
            record["samples"] = record["guards"].pop(identity)
        record["account"] = identity
        return switched

    def validate_switch(self, entry, at):
        source = entry["sourceId"]
        report = entry["report"]
        needed = set()
        if source != "antigravity":
            needed.add(source)
        elif report["status"] == "error":
            needed.add(report["error"]["pool"])
        else:
            needed.update(w["id"].split("-", 1)[0] for w in report["windows"])
        if not needed or not needed.issubset(pools(source)):
            raise ValueError("unknown account pools")
        for pool in needed:
            proof = self.ev._pool(entry, prefix(source, pool), at, self.ttl)
            if proof["state"] == "unknown":
                raise ValueError("expired account change")

    def update(self, source, entries, *, started=None, expected=None):
        at = now()
        old = self.records.get(source, {})
        changed = bool(old and old["device"] != self.keys[source])
        record = dict(scope=self.scope, device=self.keys[source], checked=utc(at), failed=list(pools(source)),
                      samples=old.get("samples", {}), account=old.get("account"), guards=old.get("guards", {}),
                      floor=old.get("floor"), pending=old.get("pending", False))
        if changed:
            self.suspend(record, at)
            record.update(floor=utc(started or request_time()), pending=True)
        self.records[source] = record
        matches = [e for e in entries if isinstance(e, dict) and e.get("sourceId") == source]
        if len(matches) != 1:
            record["ambiguous"] = len(matches) > 1 or old.get("ambiguous", False)
            return {}
        if record["pending"] and not started:
            record["retry"] = True
            return {}
        entry = matches[0]
        try:
            switched = self.bind(record, entry, started=started, expected=expected, at=at)
        except INVALID:
            return {}
        proofs = {}
        for pool in pools(source):
            try:
                proof = self.observe(record, entry, pool, at=at, started=started)
                if proof:
                    proofs[pool] = proof
                if proof or self.view(source, pool, at)["state"] == "exhausted":
                    record["failed"].remove(pool)
            except INVALID:
                continue
        if not record["samples"]:
            record["account"] = old.get("account")
        if switched:
            # The first response on a new account can exclude a depleted pool,
            # but it cannot authorize fallback or establish usable capacity.
            record.update(pending=True, failed=list(pools(source)))
            return {}
        if started and proofs:
            record["pending"] = False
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
            if changed or expired or record.get("retry") or retry or cold:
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
        blocked.update(key for key in routes if self.view(*key, now())["state"] == "exhausted")
        return proofs if blocked.issubset(proofs) else {}


def request_time():
    # Daemon timestamps have millisecond precision.
    at = now()
    return at.replace(microsecond=(at.microsecond // 1000) * 1000)
