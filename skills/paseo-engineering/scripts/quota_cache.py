#!/usr/bin/env python3
"""Device-local scheduling hints. Only this call's forced observations can be evidence."""

import hashlib
import json
import os
import re
import stat
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path


INVALID = (KeyError, TypeError, AttributeError, ValueError, OverflowError, RecursionError)
BACKOFF = timedelta(seconds=30)
MAX_CACHE_POOLS = 63
SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}", re.ASCII)
FORBIDDEN_SOURCES = frozenset({"acp", "deepseek", "__proto__", "constructor", "prototype"})


def is_cache_source(source):
    return isinstance(source, str) and bool(SOURCE_ID.fullmatch(source)) and source not in FORBIDDEN_SOURCES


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
    elif source in ("gemini", "google"):
        base = Path(os.environ.get("GEMINI_CLI_HOME") or user) / ".gemini"
        files = [base / "oauth_creds.json", base / "google_accounts.json"]
    elif source in ("claude", "anthropic"):
        base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or user / ".claude")
        files = [base / ".credentials.json"]
    else:
        files = ()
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
        self.login = {}
        self.keys = {}

    def _admitted_pools(self):
        return sum(len(pools(s)) for s in self.records)

    def _ensure(self, source, *, admit=False):
        if not is_cache_source(source):
            return False
        if admit and source not in self.records:
            if self._admitted_pools() + len(pools(source)) > MAX_CACHE_POOLS:
                return False
        if source not in self.keys:
            stamp = device_key(self.home, source)
            self.login[source] = stamp
            self.keys[source] = stamp[0]
        return True

    def load(self):
        check_path(self.path)
        if not self.path.exists():
            return
        try:
            doc = self.ev._read(self.path)
            if doc["version"] != 1 or doc["checksum"] != digest(doc["sources"]):
                return
            loaded = {}
            used_pools = 0
            for s in sorted(doc["sources"]):
                row = doc["sources"][s]
                if not isinstance(row, dict) or not self._ensure(s):
                    continue
                if not (row.get("scope") == self.scope
                        or ("scope" not in row and row.get("device") == self.keys[s])):
                    continue
                cost = len(pools(s))
                if used_pools + cost > MAX_CACHE_POOLS:
                    continue
                loaded[s] = row
                used_pools += cost
            self.records = loaded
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
        empty = unknown(source, pool)
        if not self._ensure(source):
            return empty
        record = self.records.get(source, {})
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
        if not self._ensure(source):
            return False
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

    def observe(self, record, entry, pool, *, at, started, sample=None):
        """Only the exact newly fetched pool can supply proof."""
        source = entry["sourceId"]
        parse = self.ev._utc
        sample = sample or self.ev.observation(entry, prefix(source, pool), at, self.ttl)
        fetched = parse(sample["fetchedAt"])
        previous = record["samples"].get(pool)
        if started and (fetched < started or (previous and fetched <= parse(previous["fetchedAt"]))):
            raise ValueError("replayed refresh")
        proof = self.ev.freshness(sample, at, self.ttl)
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

    def identify(self, record, entry, *, started, expected, at):
        """Reject replay and identity conflicts before accepting even an exclusion."""
        source = entry["sourceId"]
        if not self._ensure(source):
            raise ValueError("unsupported or capped quota source")
        identity = account(entry)
        parse = self.ev._utc
        fetched = parse(entry["fetchedAt"])
        if not fetched <= parse(entry["successfulAt"]) <= at or (expected and expected != identity):
            raise ValueError("unverified response")
        if ((started and fetched < started) or fetched.timestamp() * 1000 < self.login[source][1]
                or (record.get("floor") and fetched < parse(record["floor"]))):
            record["retry"] = True
            raise ValueError("observation predates refresh, login or account")
        switched = bool(record.get("account") and record["account"] != identity)
        if switched:
            active = record["samples"] or record["guards"].get(record["account"], {})
            if any(fetched <= parse(obs["fetchedAt"]) for obs in active.values()):
                record["retry"] = True
                raise ValueError("account needs a newer response")
        if record.get("seen"):
            seen = parse(record["seen"])
            if fetched < seen or (fetched == seen and (switched or (started and not expected))):
                raise ValueError("out-of-order report")
        return identity, switched

    def independent_zeros(self, entry, pool, at):
        """Salvage only unique, independently validated zeros from a malformed pool."""
        report = entry["report"]
        windows = report.get("windows")
        if report["status"] != "available" or not isinstance(windows, list):
            return None
        names = Counter(w["id"] for w in windows if isinstance(w, dict) and isinstance(w.get("id"), str))
        saved = {"samples": {}}
        for w in windows:
            if (not isinstance(w, dict) or not isinstance(w.get("id"), str)
                    or w.get("remainingPct") != 0 or names[w["id"]] != 1):
                continue
            isolated = dict(entry, report=dict(report, windows=[w]))
            try:
                sample = self.ev.observation(isolated, prefix(entry["sourceId"], pool), at, self.ttl)
                self.retain_zeros(saved, pool, sample, at)
            except INVALID:
                continue
        return saved["samples"].get(pool)

    def observations(self, entry, at):
        """Disabled and elapsed windows differ from malformed data. Only the latter vetoes binding."""
        source = entry["sourceId"]
        report = entry["report"]
        selected = pools(source)
        if report["status"] == "error":
            pool = report["error"]["pool"]
            if pool not in selected:
                raise ValueError("unknown error pool")
            selected = (pool,)
        samples = {}
        valid = True
        for pool in selected:
            try:
                sample = self.ev.observation(entry, prefix(source, pool), at, self.ttl, allow_empty=True)
                if sample:
                    self.ev.freshness(sample, at, self.ttl)  # validate every active reset, including elapsed ones
            except INVALID:
                valid = False
                sample = self.independent_zeros(entry, pool, at)
            if sample:
                samples[pool] = sample
        return samples, valid

    def stage(self, record, identity, samples, at):
        """Remember exclusions before deciding whether to activate or authorize this account."""
        active = identity == record.get("account") and identity not in record["guards"]
        target = record if active else {"samples": record["guards"].setdefault(identity, {})}
        for pool, sample in samples.items():
            previous = target["samples"].get(pool)
            if sample["state"] != "exhausted" or self.expires(sample) <= at:
                continue
            if previous and self.ev._utc(sample["fetchedAt"]) <= self.ev._utc(previous["fetchedAt"]):
                continue
            self.retain_zeros(target, pool, sample, at)

    def ingest(self, record, entry, *, at, started, expected):
        identity, switched = self.identify(record, entry, at=at, started=started, expected=expected)
        samples, valid = self.observations(entry, at)
        provisional = switched or (record["pending"] and not started)
        if not valid or provisional:
            self.stage(record, identity, samples, at)
        if not valid or not samples:
            return {}
        if switched:
            if not any(self.expires(sample) > at for sample in samples.values()):
                record["retry"] = True
                return {}
            self.suspend(record, at)
            record["floor"] = entry["fetchedAt"]
        record["account"] = identity
        record["seen"] = entry["fetchedAt"]
        if identity in record["guards"]:
            record["samples"] = record["guards"].pop(identity)
        if provisional:
            record.update(pending=True, retry=not started)
            return {}
        proofs = {}
        for pool, sample in samples.items():
            try:
                proof = self.observe(record, entry, pool, at=at, started=started, sample=sample)
                if proof:
                    proofs[pool] = proof
                if proof or self.view(entry["sourceId"], pool, at)["state"] == "exhausted":
                    record["failed"].remove(pool)
            except INVALID:
                continue
        if started and proofs:
            record["pending"] = False
        return proofs

    def update(self, source, entries, *, started=None, expected=None):
        if not self._ensure(source, admit=True):
            return {}
        at = now()
        old = self.records.get(source, {})
        changed = bool(old and old["device"] != self.keys[source])
        record = dict(scope=self.scope, device=self.keys[source], checked=utc(at), failed=list(pools(source)),
                      samples=old.get("samples", {}), account=old.get("account"), guards=old.get("guards", {}),
                      floor=old.get("floor"), pending=old.get("pending", False), seen=old.get("seen"))
        if changed:
            self.suspend(record, at)
            # A deletion has no remaining credential timestamp. Anchor it to
            # this read. Replacements already carry their own login timestamp.
            floor = old.get("floor") if self.login[source][1] else utc(started or request_time())
            record.update(floor=floor, pending=True)
        self.records[source] = record
        matches = [e for e in entries if isinstance(e, dict) and e.get("sourceId") == source]
        if len(matches) != 1:
            record["ambiguous"] = len(matches) > 1 or old.get("ambiguous", False)
            return {}
        try:
            return self.ingest(record, matches[0], at=at, started=started, expected=expected)
        except INVALID:
            return {}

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
            self.update(source, entries)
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
        route_sources = sorted({s for s, _ in routes if is_cache_source(s)})
        existing_sources = sorted(s for s in self.records if s not in route_sources)
        entry_sources = sorted({
            e["sourceId"] for e in entries
            if isinstance(e, dict) and is_cache_source(e.get("sourceId"))
            and e["sourceId"] not in route_sources and e["sourceId"] not in self.records
        })
        proofs = {}
        for s in route_sources + existing_sources + entry_sources:
            if not self._ensure(s, admit=True):
                continue
            for p, value in self.update(s, entries, started=started).items():
                proofs[(s, p)] = value
        blocked.update(key for key in routes if self.view(*key, now())["state"] == "exhausted")
        return proofs if blocked.issubset(proofs) else {}


def request_time():
    # Daemon timestamps have millisecond precision.
    at = now()
    return at.replace(microsecond=(at.microsecond // 1000) * 1000)
