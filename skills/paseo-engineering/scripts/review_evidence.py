#!/usr/bin/env python3
"""Local, read-only Paseo evidence. Never trust a model alias or inspect a transcript."""

import hashlib
import json
import math
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

POLICY_VERSION = 2
POLICY = Path(__file__).resolve().parents[1] / "review-policy.json"
ROLE_ROUTES = POLICY.with_name("role-routes.json")
ROLES = ("coordinator", "triage", "explorer", "redteam", "worker", "reviewer")
IDENTIFIER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", re.ASCII)
PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}", re.ASCII)
FORBIDDEN_PROVIDERS = frozenset({"acp", "__proto__", "constructor", "prototype"})
FORBIDDEN_PROFILE_IDS = frozenset({"__proto__", "constructor", "prototype"})
SINGLE_FAMILY_PROVIDERS = {
    "gemini": "google",
    "google": "google",
    "codex": "openai",
    "openai": "openai",
    "claude": "anthropic",
    "anthropic": "anthropic",
    "deepseek": "deepseek",
    "qwen": "qwen",
}
UUID_PROVIDERS = frozenset({"antigravity", "codex", "gemini", "claude", "deepseek"})
ACP_DISALLOWED_PROVIDERS = frozenset({"acp", "antigravity", "codex", "openai", "claude", "anthropic", "google"})
CODEX_META_DISALLOWED_PROVIDERS = frozenset({"antigravity", "gemini", "google", "claude", "anthropic"})
_FAMILY_MATCHERS = (
    ("anthropic", re.compile(r"^(?:claude|anthropic|sonnet|opus|haiku)$", re.ASCII)),
    ("deepseek", re.compile(r"^deepseek$", re.ASCII)),
    ("google", re.compile(r"^(?:gemini[0-9]*|gemma[0-9]*|google|learnlm)$", re.ASCII)),
    ("openai", re.compile(r"^(?:gpt[0-9]*|codex|chatgpt|openai|o[0-9]+)$", re.ASCII)),
    ("qwen", re.compile(r"^(?:qwen[0-9]*|qwq)$", re.ASCII)),
)
PROFILE_COMMAND = ("daemon", "config", "get", "daemon.agentProfiles")


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "duplicate field")
    return obj


def _read(path):
    try:
        before = path.lstat()
        _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "unsafe evidence file")
        with path.open("rb") as stream:
            data = stream.read()
        after = path.lstat()
        _require((before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) ==
                 (after.st_dev, after.st_ino, after.st_mtime_ns, len(data)), "evidence changed")
        obj = json.loads(data, object_pairs_hook=_unique)
        _require(isinstance(obj, dict), "expected an object")
        return obj
    except (OSError, RecursionError, ValueError) as exc:
        raise ValueError("missing, invalid or unstable evidence file") from exc


def policy(path=None):
    """Validate review-policy.json. Risk evidence and session separation stay mandatory."""
    d = _read(POLICY if path is None else Path(path))
    allowed = {"version", "max_age_seconds", "quota_fallback"}
    _require({"version", "max_age_seconds"}.issubset(d) and set(d).issubset(allowed)
             and type(d["version"]) is int and d["version"] == POLICY_VERSION
             and type(d["max_age_seconds"]) is int and 1 <= d["max_age_seconds"] <= 300
             and ("quota_fallback" not in d or type(d["quota_fallback"]) is bool),
             "unsupported review-policy.json")
    return d


def role_routes(path=None):
    """Read the ordered profile IDs only. Model settings come from the local daemon."""
    doc = _read(ROLE_ROUTES if path is None else Path(path))
    _require(set(doc) == {"version", "roles"} and type(doc["version"]) is int and doc["version"] == 1
             and isinstance(doc["roles"], dict) and set(doc["roles"]) == set(ROLES), "invalid role-routes.json")
    for keys in doc["roles"].values():
        _require(isinstance(keys, list) and 1 <= len(keys) <= 50
                 and all(isinstance(key, str) and IDENTIFIER.fullmatch(key)
                         and key not in FORBIDDEN_PROFILE_IDS for key in keys)
                 and len(set(keys)) == len(keys), "invalid or duplicate route ID")
    return doc


def is_valid_provider(value):
    return isinstance(value, str) and bool(PROVIDER_ID.fullmatch(value)) and value not in FORBIDDEN_PROVIDERS


def is_valid_model_leaf(leaf):
    if not isinstance(leaf, str) or not (1 <= len(leaf) <= 256) or leaf == "-":
        return False
    if leaf.startswith("/") or leaf.endswith("/") or "//" in leaf:
        return False
    if any(ch.isspace() or ord(ch) < 32 or 0x7f <= ord(ch) <= 0x9f or ch == "\ufeff" for ch in leaf):
        return False
    tail = leaf.rsplit("/", 1)[-1]
    head = re.split(r"[-:@\[]", tail, maxsplit=1)[0].strip("._")
    return bool(head)


def _classify_family(provider, leaf_lower):
    tokens = [tok for tok in re.split(r"[/\-_.:@\[\]]+", leaf_lower) if tok]
    for group, pattern in _FAMILY_MATCHERS:
        if any(pattern.match(tok) for tok in tokens):
            return group
    if provider in SINGLE_FAMILY_PROVIDERS:
        return SINGLE_FAMILY_PROVIDERS[provider]
    tail = leaf_lower.rsplit("/", 1)[-1]
    head = re.split(r"[-:@\[]", tail, maxsplit=1)[0].strip("._")
    _require(bool(head), "invalid model spec")
    return "other:" + head


def pool_for(source, group):
    return ("gemini" if group == "google" else "3p") if source == "antigravity" else source


def family(model):
    """Validate provider/model syntax and derive a deterministic model family label."""
    _require(isinstance(model, str) and "/" in model, "unverified or prohibited route")
    provider, leaf = model.split("/", 1)
    _require(is_valid_provider(provider) and is_valid_model_leaf(leaf), "unverified or prohibited route")
    return _classify_family(provider, leaf.lower())


def _uuid(value):
    _require(isinstance(value, str) and len(value) == 36, "unknown session")
    canonical = str(uuid.UUID(value))
    _require(canonical == value.lower() and uuid.UUID(value).int, "invalid session")
    return canonical


def _check_transport(agent, provider, model):
    _require(is_valid_provider(provider) and is_valid_model_leaf(model), "invalid provider or model")
    rt, persistence = agent["runtimeInfo"], agent["persistence"]
    meta = persistence.get("metadata", {})
    raw = rt["sessionId"]
    _require(isinstance(meta, dict)
             and rt["provider"] == persistence["provider"] == agent["provider"] == provider
             and rt["model"] == agent["config"]["model"] == model
             and agent.get("model") in (None, model)
             and persistence.get("sessionId") == raw
             and isinstance(raw, str) and raw == raw.strip() and bool(raw)
             and meta.get("model", model) == model,
             "runtime and persisted identity disagree")
    has_thread = "threadId" in meta
    has_plugin = "pluginProviderPersistence" in meta
    _require(not (has_thread and (has_plugin or raw.startswith("plugin:"))), "conflicting transport metadata")
    if meta.get("provider") == "acp":
        _require(provider not in ACP_DISALLOWED_PROVIDERS
                 and meta.get("model") == model
                 and persistence.get("nativeHandle") == raw
                 and meta.get("sessionId", raw) == raw
                 and not has_thread and not has_plugin,
                 "unverified ACP transport")
    else:
        codex_meta = (meta.get("provider") == "codex"
                      and provider not in CODEX_META_DISALLOWED_PROVIDERS
                      and meta.get("threadId") == raw)
        _require((meta.get("provider", provider) == provider or codex_meta)
                 and persistence.get("nativeHandle") in (None, raw),
                 "provider metadata mismatch")
    if provider == "codex" or meta.get("provider") == "codex" or has_thread:
        _require(meta.get("threadId") == raw, "thread and session disagree")
    return raw, meta


def _session_hash(provider, raw, meta):
    if raw.startswith("plugin:") or provider == "antigravity":
        _require(raw.startswith("plugin:"), "missing provider persistence")
        wrapped = json.loads(raw[7:], object_pairs_hook=_unique)
        _require(isinstance(wrapped, dict) and wrapped == meta["pluginProviderPersistence"]
                 and type(wrapped.get("version")) is int and wrapped["version"] == 1
                 and isinstance(wrapped.get("data"), dict),
                 "inconsistent plugin persistence")
        data = wrapped["data"]
        native = {_uuid(data[k]) for k in ("conversationId", "sessionId") if k in data}
        _require(len(native) == 1, "ambiguous provider session")
        return hashlib.sha256(native.pop().encode("ascii")).hexdigest()
    _require("pluginProviderPersistence" not in meta, "unexpected plugin persistence")
    parsed_uuid = False
    try:
        uuid.UUID(raw)
        parsed_uuid = True
    except (ValueError, AttributeError, TypeError):
        parsed_uuid = False
    if parsed_uuid or provider in UUID_PROVIDERS:
        return hashlib.sha256(_uuid(raw).encode("ascii")).hexdigest()
    _require(8 <= len(raw) <= 256 and all(33 <= ord(c) <= 126 for c in raw)
             and not raw.startswith("plugin:"),
             "invalid custom session id")
    return hashlib.sha256(("raw:" + raw).encode("ascii")).hexdigest()


def _native(agent, provider, model):
    raw, meta = _check_transport(agent, provider, model)
    return _session_hash(provider, raw, meta)


def _stored(home, agent_id):
    base = Path(home) / "agents"
    _require(not base.is_symlink() and base.is_dir(), "missing local agent registry")
    candidates = list(base.glob("*/" + _uuid(agent_id) + ".json"))
    _require(len(candidates) == 1 and not candidates[0].parent.is_symlink()
             and candidates[0].resolve().parent.parent == base.resolve(), "ambiguous agent record")
    return _read(candidates[0])


def _dispatch_rows(client):
    # Only the dispatch client is shared within one transition. Cleanup always
    # uses its own client and fresh listings before destructive operations.
    if not hasattr(client, "_dispatch_rows"):
        client._dispatch_rows = client.listing()
    return client._dispatch_rows


def _coordinator(client, agent_id):
    _require(client.st["coordinator_id"] == agent_id, "not this coordinator")
    rows = [r for r in _dispatch_rows(client) if r.get("id") == agent_id]
    _require(len(rows) == 1, "coordinator missing or ambiguous")
    return rows[0], client.read("inspect", agent_id)


def _active(row):
    enabled = row.get("enabled", True)
    ok_enabled = enabled is True or (isinstance(enabled, str) and enabled.lower() in ("enabled", "true"))
    return (row.get("archivedAt") is None and row.get("archived", False) is False
            and row.get("disabled", False) is False and row.get("status", "available") == "available"
            and ok_enabled)


def active_providers(client):
    """Cache provider ls once per CLI transition and reject duplicate provider IDs."""
    if hasattr(client, "_provider_map"):
        return client._provider_map
    providers = client.read("provider", "ls")
    _require(isinstance(providers, list), "unknown providers")
    by_id = {}
    duplicates = set()
    for entry in providers:
        if not isinstance(entry, dict):
            continue
        source = entry.get("provider")
        if not isinstance(source, str):
            continue
        if source in by_id:
            duplicates.add(source)
        else:
            by_id[source] = entry
    client._provider_duplicates = duplicates
    client._provider_map = {
        s: entry for s, entry in by_id.items()
        if s not in duplicates and is_valid_provider(s)
        and _active(entry) and entry.get("status") == "available"
    }
    return client._provider_map


def _models_for(client, source):
    """Lazily query provider models only for referenced active providers."""
    providers = active_providers(client)
    _require(source in providers, "provider_not_ready")
    cache = getattr(client, "_provider_models", None)
    if cache is None:
        cache = {}
        client._provider_models = cache
    if source not in cache:
        raw = client.read("provider", "models", source)
        cache[source] = [m for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []
    return cache[source]


def _profiles(client):
    if not hasattr(client, "_role_profiles"):
        client._role_profiles = None
        data = client.read(*PROFILE_COMMAND)
        _require(isinstance(data, dict) and not data.get("error"), "unknown profile source")
        client._role_profiles = data.get("value")
    rows = client._role_profiles
    _require(isinstance(rows, list), "missing profiles")
    return rows


def verified_model(client, full):
    """Resolve an exact route against live active providers and per-leaf model entries."""
    group = family(full)
    provider, leaf = full.split("/", 1)
    models = _models_for(client, provider)
    matches = [m for m in models if m.get("id") == leaf]
    _require(bool(matches), "model_not_listed")
    _require(len(matches) == 1 and _active(matches[0]), "model_not_ready")
    return provider, leaf, group, matches[0]


def _normalize_system_prompt(raw):
    if raw is None:
        return None
    _require(isinstance(raw, str) and "\0" not in raw, "invalid_system_prompt")
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return None
    _require(len(normalized) <= 16384, "invalid_system_prompt")
    return normalized


def _options(profile, provider, model):
    thinking, mode = profile.get("thinkingOptionId"), profile.get("modeId")
    choices = model.get("thinkingOptionIds")
    if thinking is not None:
        _require(isinstance(choices, list) and isinstance(thinking, str) and IDENTIFIER.fullmatch(thinking)
                 and choices.count(thinking) == 1, "unsupported_thinking")
    # CLI mode labels are localized display names. Only exact mode IDs count.
    known = False
    if mode is not None:
        _require(isinstance(mode, str) and IDENTIFIER.fullmatch(mode), "invalid_mode")
        known = mode == provider.get("defaultMode")
        for entry in (provider, model):
            if "modeIds" in entry:
                ids = entry["modeIds"]
                _require(isinstance(ids, list) and ids.count(mode) == 1, "unsupported_mode")
                known = True
    raw_name = profile.get("name")
    profile_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    system_prompt = _normalize_system_prompt(profile.get("systemPrompt"))
    extra = {}
    if profile_name is not None:
        extra["profileName"] = profile_name
    if system_prompt is not None:
        extra["systemPrompt"] = system_prompt
    return dict(thinkingOptionId=thinking, requestedModeId=mode, modeVerified=known,
                modeId=mode if known else None, **extra)


def _candidate(client, rows, key, quota):
    if not isinstance(key, str) or key in FORBIDDEN_PROFILE_IDS:
        return dict(id=key, state="unverified", reason="invalid_profile_id")
    matches = [row for row in rows if isinstance(row, dict) and row.get("id") == key]
    if len(matches) != 1:
        return dict(id=key, state="unverified", reason="duplicate_profile" if matches else "missing_profile")
    profile = matches[0]
    source, leaf = profile.get("provider"), profile.get("model")
    if not isinstance(source, str) or not isinstance(leaf, str):
        return dict(id=key, state="unverified", reason="prohibited_or_unknown_route")
    full = f"{source}/{leaf}"
    try:
        group = family(full)
    except ValueError:
        return dict(id=key, state="unverified", reason="prohibited_or_unknown_route")
    try:
        _require(_active(profile), "inactive_profile")
        _, _, _, model = verified_model(client, full)
        provider = active_providers(client)[source]
        options = _options(profile, provider, model)
    except ValueError as exc:
        return dict(id=key, family=group, state="unverified", reason=str(exc))
    pool = pool_for(source, group)
    pools = quota.get("pools", ()) if isinstance(quota, dict) else ()
    routes = [r for r in pools if isinstance(r, dict) and r.get("source") == source and r.get("pool") == pool]
    state = "unknown"
    if len(routes) == 1 and routes[0].get("state") in ("available", "exhausted"):
        state = routes[0]["state"]
    return dict(id=key, model=full, source=source, family=group, pool=pool, state=state, **options)


def role_candidates(client, quota, role):
    """Keep the declared order and every unresolved entry."""
    if not hasattr(client, "_role_routes"):
        client._role_routes = role_routes()["roles"]
    rows = _profiles(client)
    return [_candidate(client, rows, key, quota) for key in client._role_routes[role]]


def matches_role(eligibility, role, full, runtime=None):
    """Only plans and historical records without a live participant pass runtime=None."""
    for row in eligibility["candidates"][role]:
        if row["state"] != "available" or row["model"] != full:
            continue
        if runtime is not None:
            if row["thinkingOptionId"] is not None and runtime.get("thinkingOptionId") != row["thinkingOptionId"]:
                continue
            if row["requestedModeId"] is not None and runtime.get("modeId") != row["requestedModeId"]:
                continue
        return True
    return False


def _check_stored_updated_at(stored, row, detail, record):
    if record is None and row.get("status") == "running" and str(detail.get("Status", "")).lower() == "running":
        if "updatedAt" in stored:
            _require(_utc(stored["updatedAt"]) <= _utc(row["updatedAt"]), "agent registration or model drift")
        return
    _require(stored.get("updatedAt", row["updatedAt"]) == row["updatedAt"], "agent registration or model drift")


def identity(client, agent_id, record):
    """Resolve a registered child or the ledger coordinator against the same local service."""
    try:
        if record is None:
            row, detail = _coordinator(client, agent_id)
        else:
            row = client.lookup(agent_id, record, _dispatch_rows(client))
            detail = client.inspect(row)
        provider, model = detail["Provider"], detail["Model"]
        full = provider + "/" + model
        _, _, group, model_info = verified_model(client, full)
        stored = _stored(client.service["home"], agent_id)
        _require(stored["id"] == detail["Id"] == row["id"] == agent_id and row["provider"] == full
                 and row["archivedAt"] is None and detail["ArchivedAt"] is None
                 and stored.get("archivedAt") is None
                 and row["updatedAt"] == detail["UpdatedAt"]
                 and (record is None or row.get("labels") == stored.get("labels"))
                 and row["workspaceId"] and row["workspaceId"] == stored["workspaceId"]
                 and Path(stored["cwd"]).resolve() == Path(detail["Cwd"]).expanduser().resolve(),
                 "agent registration or model drift")
        _check_stored_updated_at(stored, row, detail, record)
        option = stored["runtimeInfo"].get("thinkingOptionId")
        if option is not None and "thinkingOptionIds" in model_info:
            allowed = model_info["thinkingOptionIds"]
            _require(isinstance(option, str) and option and isinstance(allowed, list) and option in allowed,
                     "unavailable thinking option")
        if not hasattr(client, "_runtime_options"):
            client._runtime_options = {}
        client._runtime_options[agent_id] = dict(thinkingOptionId=option, modeId=stored["runtimeInfo"].get("modeId"))
        return dict(session=_native(stored, provider, model), model=full, family=group, agent_id=agent_id)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        raise ValueError("cannot verify live provider, model and native session") from exc


def _utc(stamp):
    date = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    _require(date.tzinfo is not None, "missing timezone")
    return date.astimezone(timezone.utc)


def _window(w):
    pct = w["remainingPct"]
    used = w.get("usedPct")
    disabled = w.get("disabled", False)
    _require(type(disabled) is bool, "invalid quota window status")
    if disabled or w.get("label", "").casefold().endswith("disabled"):
        _require(pct is None and used is None, "disabled quota window contains conflicting data")
        return None
    _require(type(pct) in (int, float) and 0 <= pct <= 100 and
             (used is None or (type(used) in (int, float) and math.isclose(used + pct, 100))),
             "invalid consumption")
    reset = w.get("resetsAt")
    _require(reset is not None or pct > 0, "missing reset for exhausted window")
    return dict(id=w["id"], remainingPct=pct, resetsAt=reset)


def observation(entry, prefix, now, ttl, *, allow_empty=False):
    fetched, success = _utc(entry["fetchedAt"]), _utc(entry["successfulAt"])
    _require(fetched <= success <= now, "failed or future quota observation")
    report = entry["report"]
    if report["status"] == "error":
        error = report["error"]
        pool = prefix.rstrip("-") or entry["sourceId"]
        _require(error["code"] == "quota_exhausted" and error["pool"] == pool
                 and not report.get("windows") and error["resetsAt"],
                 "unrecognized or unscoped quota error")
        return dict(source=entry["sourceId"], pool=pool, fetchedAt=entry["fetchedAt"],
                    maxAgeSeconds=ttl, resetsAt=error["resetsAt"], state="exhausted", error=error["code"])
    _require(report["status"] == "available" and not entry.get("error") and not report.get("error"),
             "missing authoritative usage")
    windows = {}
    for w in report["windows"]:
        name = w["id"]
        _require(isinstance(name, str), "unmapped usage window")
        if prefix:
            if not name.startswith(prefix):
                _require(name.startswith("3p-" if prefix == "gemini-" else "gemini-"), "unknown account pool")
                continue
            _require(name not in windows and name[len(prefix):] in ("5h", "weekly", "daily", "monthly", "primary", "secondary"),
                     "unmapped usage window")
        else:
            _require(name not in windows and bool(IDENTIFIER.fullmatch(name)), "unmapped usage window")
        windows[name] = _window(w)
    active = [w for w in windows.values() if w]
    if allow_empty and not active:
        return None
    _require(active, "no active quota windows")
    state = "exhausted" if min(w["remainingPct"] for w in active) == 0 else "available"
    return dict(source=entry["sourceId"], pool=prefix.rstrip("-") or entry["sourceId"],
                fetchedAt=entry["fetchedAt"], maxAgeSeconds=ttl, windows=active, state=state)


def freshness(observation, now, ttl):
    resets = [w["resetsAt"] for w in observation.get("windows", [])]
    if "resetsAt" in observation:
        resets.append(observation["resetsAt"])
    deadlines = [_utc(reset) for reset in resets if reset is not None]
    if (now - _utc(observation["fetchedAt"])).total_seconds() > ttl or any(t <= now for t in deadlines):
        return dict(observation, state="unknown", expired=True, previous=observation["state"])
    return observation


def confirms_pool(previous, current):
    """A newer sample must account for every still-binding zero in the same pool."""
    if (current.get("state") not in ("available", "exhausted")
            or current["source"] != previous["source"] or current["pool"] != previous["pool"]):
        return False
    before, after = _utc(previous["fetchedAt"]), _utc(current["fetchedAt"])
    if after <= before:
        return after == before and previous == current
    present = {w["id"] for w in current.get("windows", [])}
    return all(w["id"] in present for w in previous.get("windows", [])
               if w["remainingPct"] == 0 and _utc(w["resetsAt"]) > after)
