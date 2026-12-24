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
IDENTIFIER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
SOURCES = {"antigravity", "codex", "openai", "gemini", "google"}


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
    """The only editable switches. Risk evidence, session separation and the family allowlist stay mandatory."""
    d = _read(POLICY if path is None else Path(path))
    _require(set(d) == {"version", "quota_fallback", "max_age_seconds"}
             and type(d["version"]) is int and d["version"] == POLICY_VERSION
             and type(d["quota_fallback"]) is bool
             and type(d["max_age_seconds"]) is int and 1 <= d["max_age_seconds"] <= 300,
             "unsupported review-policy.json")
    return d


def _safe_id(value):
    return (isinstance(value, str) and IDENTIFIER.fullmatch(value)
            and value not in ("__proto__", "constructor", "prototype"))


def _triple(row):
    return row.get("provider"), row.get("model"), row.get("thinkingOptionId")


def _model_candidates(rows):
    _require(isinstance(rows, list) and 1 <= len(rows) <= 50, "invalid candidate count")
    seen = set()
    for row in rows:
        _require(isinstance(row, dict) and {"provider", "model"} <= set(row)
                 and set(row) <= {"provider", "model", "thinkingOptionId"}, "invalid candidate fields")
        source, model, thinking = _triple(row)
        _require(isinstance(source, str) and isinstance(model, str)
                 and ("thinkingOptionId" not in row or _safe_id(thinking)), "invalid model candidate")
        family(source + "/" + model)
        _require(_triple(row) not in seen, "duplicate model candidate")
        seen.add(_triple(row))


def role_routes(path=None):
    """Ordered duties and optional alternatives within each profile."""
    doc = _read(ROLE_ROUTES if path is None else Path(path))
    _require(set(doc) - {"modelCandidates"} == {"version", "roles"}
             and type(doc["version"]) is int and doc["version"] == 1
             and isinstance(doc["roles"], dict) and set(doc["roles"]) == set(ROLES), "invalid role-routes.json")
    for keys in doc["roles"].values():
        _require(isinstance(keys, list) and 1 <= len(keys) <= 50 and all(_safe_id(key) for key in keys)
                 and len(set(keys)) == len(keys), "invalid or duplicate route ID")
    alternatives = doc.get("modelCandidates", {})
    _require(isinstance(alternatives, dict), "invalid modelCandidates map")
    for key, rows in alternatives.items():
        _require(_safe_id(key), "invalid profile ID")
        _model_candidates(rows)
    return doc


def family(model):
    """Narrower than historical ledger recognition. No arbitrary forwards or auto routers."""
    _require(isinstance(model, str) and re.fullmatch(r"[a-z]+/[a-z0-9][a-z0-9._-]*", model)
             and not re.search("claude|anthropic|opus|sonnet|haiku|fallback|orchestrator|auto", model),
             "unverified or prohibited route")
    provider, leaf = model.split("/")
    if provider in ("google", "gemini", "antigravity") and re.fullmatch(r"gemini(-[a-z0-9._-]+)?", leaf):
        _require(not re.search("gpt|codex", leaf), "ambiguous model")
        return "google"
    if provider in ("openai", "codex", "antigravity") and re.fullmatch(
            r"(gpt|chatgpt|codex|o[0-9]+)(-[a-z0-9._-]+)?", leaf) and "gemini" not in leaf:
        return "openai"
    raise ValueError("no approved provider/model mapping")


def _uuid(value):
    _require(isinstance(value, str) and len(value) == 36, "unknown session")
    canonical = str(uuid.UUID(value))
    _require(canonical == value.lower() and uuid.UUID(value).int, "invalid session")
    return canonical


def _native(agent, provider, model):
    rt, persistence = agent["runtimeInfo"], agent["persistence"]
    meta = persistence.get("metadata", {})
    raw = rt["sessionId"]
    _require(rt["provider"] == persistence["provider"] == agent["provider"] == provider
             and rt["model"] == agent["config"]["model"] == model
             and persistence["sessionId"] == raw and isinstance(raw, str)
             and meta.get("model", model) == model,
             "runtime and persisted identity disagree")
    if meta.get("provider") == "acp":
        # Only Gemini CLI may name the ACP transport in its provider metadata.
        _require(provider == "gemini" and family(provider + "/" + model) == "google"
                 and meta.get("model") == model and agent.get("model", model) == model
                 and persistence.get("nativeHandle") == raw
                 and meta.get("sessionId", raw) == raw
                 and not {"threadId", "pluginProviderPersistence"}.intersection(meta),
                 "unverified Gemini CLI transport")
    else:
        _require(meta.get("provider", provider) == provider, "provider metadata mismatch")
        if provider == "gemini":
            _require(persistence.get("nativeHandle", raw) == raw, "conflicting Gemini handle")
    if provider == "antigravity":
        _require(raw.startswith("plugin:"), "missing provider persistence")
        wrapped = json.loads(raw[7:], object_pairs_hook=_unique)
        _require(wrapped == meta["pluginProviderPersistence"] and wrapped["version"] == 1,
                 "inconsistent plugin persistence")
        data = wrapped["data"]
        native = {_uuid(data[k]) for k in ("conversationId", "sessionId") if k in data}
        _require(len(native) == 1, "ambiguous provider session")
        raw = native.pop()
    elif provider == "codex":
        _require(meta["threadId"] == raw, "thread and session disagree")
    return hashlib.sha256(_uuid(raw).encode("ascii")).hexdigest()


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


def _catalog(client):
    """Cache only within a single CLI transition. Never carry evidence across retries."""
    if hasattr(client, "_review_catalog"):
        return client._review_catalog
    providers = client.read("provider", "ls")
    _require(isinstance(providers, list), "unknown providers")
    by_provider = {}
    inventory = {}
    thinking = {}
    for entry in providers:
        source = entry["provider"]
        if source not in SOURCES or str(entry.get("enabled")).lower() in ("disabled", "false"):
            continue
        _require(source not in by_provider, "ambiguous provider inventory")
        by_provider[source] = set()
        if entry["status"] != "available" or str(entry.get("enabled")).lower() not in ("enabled", "true"):
            continue
        models = client.read("provider", "models", source)
        if models is None or models == []:
            continue  # This provider stays unverified; another may serve the profile.
        _require(isinstance(models, list), "unverified model catalog")
        inventory[source] = models
        by_provider[source] = {m["id"] for m in models}
        thinking.update({(source, m["id"]): m["thinkingOptionIds"] for m in models if "thinkingOptionIds" in m})
    client._review_providers = providers
    client._review_inventory = inventory
    client._review_thinking = thinking
    client._review_catalog = by_provider
    return by_provider


PROFILE_COMMAND = ("daemon", "config", "get", "daemon.agentProfiles")


def _profiles(client):
    if not hasattr(client, "_role_profiles"):
        client._role_profiles = None
        data = client.read(*PROFILE_COMMAND)
        _require(isinstance(data, dict) and not data.get("error"), "unknown profile source")
        client._role_profiles = data.get("value")
    rows = client._role_profiles
    _require(isinstance(rows, list), "missing profiles")
    return rows


def _active(row):
    return (row.get("archivedAt") is None and row.get("archived", False) is False
            and row.get("disabled", False) is False and row.get("status", "available") == "available"
            and str(row.get("enabled", True)).lower() in ("enabled", "true"))


def verified_model(client, full):
    """Resolve an exact route, including duplicate and disabled catalog entries."""
    family(full)
    source, leaf = full.split("/")
    _require(leaf in _catalog(client).get(source, set()), "model_not_listed")
    sources = [p for p in client._review_providers if p["provider"] == source]
    _require(len(sources) == 1 and _active(sources[0]), "provider_not_ready")
    models = [m for m in client._review_inventory[source] if m["id"] == leaf]
    _require(len(models) == 1 and _active(models[0]), "model_not_ready")
    return sources[0], models[0]


def _options(profile, provider, model, *, customized):
    thinking, mode = profile.get("thinkingOptionId"), profile.get("modeId")
    choices = model.get("thinkingOptionIds")
    default_thinking = model.get("defaultThinkingOptionId", provider.get("defaultThinkingOptionId"))
    if customized and thinking is None and isinstance(choices, list) and _safe_id(default_thinking):
        thinking = default_thinking
    if thinking is not None:
        _require(isinstance(choices, list) and isinstance(thinking, str) and IDENTIFIER.fullmatch(thinking)
                 and choices.count(thinking) == 1, "unsupported_thinking")
    # CLI mode labels are localized display names. Only exact mode IDs count.
    requested = mode
    default = provider.get("defaultMode")
    if customized and mode is None and _safe_id(default):
        mode = default
    known = False
    if mode is not None:
        _require(isinstance(mode, str) and IDENTIFIER.fullmatch(mode), "invalid_mode")
        known = mode == default
        for entry in (provider, model):
            if "modeIds" in entry:
                ids = entry["modeIds"]
                _require(isinstance(ids, list) and ids.count(mode) == 1, "unsupported_mode")
                known = True
    return dict(thinkingOptionId=thinking, requestedModeId=requested, modeVerified=known,
                modeId=mode if known else None)


def _candidate(client, profile, quota, index, *, customized):
    source, leaf, thinking = _triple(profile)
    full = f"{source}/{leaf}"
    result = dict(id=profile["id"], candidateIndex=index, state="unverified")
    try:
        group = family(full)
    except ValueError:
        return dict(result, reason="prohibited_or_unknown_route")
    result.update(model=full, source=source, family=group,
                  thinkingOptionId=thinking if _safe_id(thinking) else None)
    try:
        _require(_active(profile), "inactive_profile")
        provider, model = verified_model(client, full)
        options = _options(profile, provider, model, customized=customized)
    except ValueError as exc:
        return dict(result, reason=str(exc))
    pool = source if source != "antigravity" else ("gemini" if group == "google" else "3p")
    routes = [p for p in quota.get(group, {}).get("pools", []) if p["source"] == source]
    state = "unknown"
    if len(routes) == 1 and routes[0].get("pool") == pool and routes[0]["state"] in ("available", "exhausted"):
        state = routes[0]["state"]
    return dict(result, pool=pool, state=state, **options)


def routing(client):
    if not hasattr(client, "_role_routes"):
        client._role_routes = role_routes()
    return client._role_routes


def profile_scope(routes, role, profile_id=None):
    keys = routes["roles"][role]
    if profile_id is not None:
        _require(profile_id in keys, "profile is not assigned to this duty")
        return [profile_id]
    # A customized primary owns its failover. Preserve legacy duty order otherwise.
    return keys[:1] if keys[0] in routes.get("modelCandidates", {}) else keys


def _expand(profile, alternatives):
    """The live device override replaces slot one, including its thinking option."""
    yield profile
    for choice in alternatives[1:]:
        if _triple(choice) != _triple(profile):
            # Keep the same profile, permissions and prompts. An omitted option
            # on an alternative asks for the provider default.
            yield dict(profile, provider=choice["provider"], model=choice["model"],
                       thinkingOptionId=choice.get("thinkingOptionId"))


def role_candidates(client, quota, role, profile_id=None):
    """Keep candidate order and unresolved entries for exhaustion proofs."""
    doc = routing(client)
    keys = profile_scope(doc, role, profile_id)
    rows = _profiles(client)
    result = []
    for key in keys:
        matches = [row for row in rows if isinstance(row, dict) and row.get("id") == key]
        if len(matches) != 1:
            result.append(dict(id=key, state="unverified", reason="duplicate_profile" if matches else "missing_profile"))
            continue
        choices = doc.get("modelCandidates", {}).get(key, [])
        result.extend(_candidate(client, profile, quota, i, customized=bool(choices))
                      for i, profile in enumerate(_expand(matches[0], choices), 1))
    return result


class NoEligiblePair(ValueError):
    """Verified role evidence rules out a pair for the proposed dispatch."""


def _by_family(candidates):
    # An invalid ID cannot stand in for an exhausted route in either family.
    _require(all(row.get("family") for row in candidates), "unresolved role")
    groups = {}
    for group in ("openai", "google"):
        subset = [row for row in candidates if row["family"] == group]
        _require(subset, "missing role in one family")
        # A known live backup defeats exhaustion. Otherwise every route must be
        # verified, including providers outside the default two.
        ready = next((row for row in subset if row["state"] == "available"), None)
        if ready is None:
            _require(all(row["state"] == "exhausted" for row in subset), "unknown role quota")
        groups[group] = ready or subset[0]
    return groups


def _proof_scopes(client, role, bindings):
    doc = routing(client)
    custom = doc.get("modelCandidates", {})
    scopes = []
    for key in bindings.get(role) or [None]:
        profile_scope(doc, role, key)  # Also validate explicitly requested duties.
        # Pin customized profiles independently. A legacy single-model
        # selection must not filter out any of the duty's opposite routes.
        scope = key if key in custom or doc["roles"][role][0] in custom else None
        if scope not in scopes:
            scopes.append(scope)
    return scopes


def role_eligibility(client, quota, surviving, opposite, *, redteam=False, bindings=None):
    """Positive proof requires every selected opposite route to be exhausted."""
    roles = {"google": {}, "openai": {}}
    candidates = {}
    for role in (("redteam",) if redteam else ("reviewer", "worker")):
        candidates[role] = []
        for key in _proof_scopes(client, role, bindings or {}):
            rows = role_candidates(client, quota, role, key)
            # A single-family list can prove every reviewer depleted, but
            # cannot prove two-family eligibility for the exception.
            if role == "reviewer" and rows and all(row["state"] == "exhausted" for row in rows):
                raise NoEligiblePair("no eligible reviewer among selected profiles")
            candidates[role].extend(rows)
            for group, details in _by_family(rows).items():
                if role not in roles[group] or details["state"] == "available":
                    roles[group][role] = details
    _require(all(isinstance(r, dict) for r in _profiles(client)), "malformed profiles")
    if roles[opposite]["redteam" if redteam else "reviewer"]["state"] == "available":
        return None
    if (any(r["state"] == "available" for r in roles[opposite].values())
            or any(r["state"] != "available" for r in roles[surviving].values())):
        raise NoEligiblePair("no eligible review pair for the proposed family")
    return dict(reason="all selected opposite role pools exhausted", roles=roles, candidates=candidates)


def match_candidate(rows, full, runtime=None, *, profile_id=None, require_balance=False):
    """Bind identity, mode and thinking to one candidate. Plans lack live options."""
    for row in rows:
        if row["state"] != "available" and (require_balance or row["state"] != "unknown"):
            continue
        if row["model"] != full or (profile_id is not None and profile_id != row["id"]):
            continue
        if runtime is not None:
            if runtime.get("profileId") is not None and runtime["profileId"] != row["id"]:
                continue
            if row["thinkingOptionId"] is not None and runtime.get("thinkingOptionId") != row["thinkingOptionId"]:
                continue
            mode = row["requestedModeId"] or row["modeId"]
            if mode is not None and runtime.get("modeId") != mode:
                continue
        return row
    return None


def matches_role(eligibility, role, full, runtime=None, *, profile_id=None):
    return match_candidate(eligibility["candidates"][role], full, runtime,
                           profile_id=profile_id, require_balance=True) is not None


def bound_profile(client, duty, full, profile_id=None, runtime=None):
    """Profiles with internal models constrain ordinary and fallback dispatches."""
    doc = routing(client)
    keys = profile_scope(doc, duty, profile_id)
    if profile_id is None and not any(k in doc.get("modelCandidates", {}) for k in keys):
        return None
    rows = role_candidates(client, {}, duty, profile_id)
    matched = match_candidate(rows, full, runtime, profile_id=profile_id)
    _require(matched, "participant does not match the effective profile")
    return matched["id"]


def _runtime_options(stored):
    runtime = stored["runtimeInfo"]
    profiles = {part[k] for part in (stored, stored["config"], runtime)
                for k in ("profileId", "agentProfileId") if part.get(k) is not None}
    _require(len(profiles) <= 1, "conflicting profile identity")
    return dict(thinkingOptionId=runtime.get("thinkingOptionId"), modeId=runtime.get("modeId"),
                profileId=next(iter(profiles), None))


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
        group = family(full)
        stored = _stored(client.service["home"], agent_id)
        _require(stored["id"] == detail["Id"] == row["id"] == agent_id and row["provider"] == full
                 and row["archivedAt"] is None and detail["ArchivedAt"] is None
                 and row["updatedAt"] == detail["UpdatedAt"]
                 and stored.get("updatedAt", row["updatedAt"]) == row["updatedAt"]
                 and (record is None or row.get("labels") == stored.get("labels"))
                 and row["workspaceId"] and row["workspaceId"] == stored["workspaceId"]
                 and Path(stored["cwd"]).resolve() == Path(detail["Cwd"]).expanduser().resolve()
                 and model in _catalog(client).get(provider, set()), "agent registration or model drift")
        option = stored["runtimeInfo"].get("thinkingOptionId")
        choices = getattr(client, "_review_thinking", {})
        if option is not None and (provider, model) in choices:
            allowed = choices[provider, model]
            _require(isinstance(option, str) and option and isinstance(allowed, list) and option in allowed,
                     "unavailable thinking option")
        if not hasattr(client, "_runtime_options"):
            client._runtime_options = {}
        client._runtime_options[agent_id] = _runtime_options(stored)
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


def _observation(entry, prefix, now, ttl):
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
        if prefix and not name.startswith(prefix):
            _require(name.startswith("3p-" if prefix == "gemini-" else "gemini-"), "unknown account pool")
            continue
        _require(name not in windows and name[len(prefix):] in ("5h", "weekly", "daily", "monthly", "primary", "secondary"),
                 "unmapped usage window")
        windows[name] = _window(w)
    active = [w for w in windows.values() if w]
    _require(active, "no active quota windows")
    state = "exhausted" if min(w["remainingPct"] for w in active) == 0 else "available"
    return dict(source=entry["sourceId"], pool=prefix.rstrip("-") or entry["sourceId"],
                fetchedAt=entry["fetchedAt"], maxAgeSeconds=ttl, windows=active, state=state)


def _pool(entry, prefix, now, ttl):
    observation = _observation(entry, prefix, now, ttl)
    resets = [w["resetsAt"] for w in observation.get("windows", [])]
    if "resetsAt" in observation:
        resets.append(observation["resetsAt"])
    deadlines = [_utc(reset) for reset in resets if reset is not None]
    if (now - _utc(observation["fetchedAt"])).total_seconds() > ttl or any(t <= now for t in deadlines):
        # An expired observation only requests a refresh. It can never authorize fallback.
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
    # A scoped quota error names the whole pool. Window reports additionally
    # identify each limit, so another positive (or zero) limit cannot replace it.
    present = {w["id"] for w in current.get("windows", [])}
    return all(w["id"] in present for w in previous.get("windows", [])
               if w["remainingPct"] == 0 and _utc(w["resetsAt"]) > after)


def _agy_openai(model):
    try:
        return family("antigravity/" + model) == "openai"
    except ValueError:
        return False


def _routes(catalog):
    routes = {"openai": [], "google": []}
    for provider, models in catalog.items():
        if provider != "antigravity":
            group = "openai" if provider in ("codex", "openai") else "google"
            routes[group].append((provider, ""))
            continue
        routes["google"].append((provider, "gemini-"))
        if any(_agy_openai(m) for m in models):
            routes["openai"].append((provider, "3p-"))
    return routes


def _summary(routes, entries, now, ttl):
    pools = []
    for source, prefix in routes:
        matches = [r for r in entries if r.get("sourceId") == source]
        try:
            _require(len(matches) == 1, "missing or ambiguous account mapping")
            pools.append(_pool(matches[0], prefix, now, ttl))
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            pools.append(dict(source=source, state="unknown"))
    providers = [p["source"] for p in pools if p["state"] == "available"]
    exhausted = pools and all(p["state"] == "exhausted" for p in pools)
    return dict(pools=pools, providers=providers,
                state="available" if providers else ("exhausted" if exhausted else "unknown"))


def quota(client, *, refresh=True):
    """Project daemon reports without exposing account details or raw CLI errors."""
    unknown = {k: dict(state="unknown", pools=[], providers=[]) for k in ("openai", "google")}
    try:
        ttl = policy()["max_age_seconds"]
        catalog = _catalog(client)
        entries = client.read("usage", "--refresh") if refresh else client.read("usage")
        now = datetime.now(timezone.utc)
        if not isinstance(entries, list):
            return unknown
        return {k: _summary(routes, entries, now, ttl) for k, routes in _routes(catalog).items()}
    except (OSError, TypeError, KeyError, ValueError, AttributeError, OverflowError):
        return unknown
