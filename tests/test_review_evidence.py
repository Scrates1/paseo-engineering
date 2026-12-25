"""Offline contract tests for the provider registry, identity, and usage adapters."""
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_flow import flow

evidence = flow.evidence


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.future = (self.now + timedelta(hours=1)).isoformat()
        self.stamp = self.now.isoformat()

    def entry(self, source, *windows):
        rows = [dict(id=name, remainingPct=pct, resetsAt=self.future) for name, pct in windows]
        return dict(sourceId=source, fetchedAt=self.stamp, successfulAt=self.stamp,
                    report=dict(status="available", windows=rows))

    def _project(self, entry, prefix):
        try:
            obs = evidence.observation(entry, prefix, self.now, 120)
            return evidence.freshness(obs, self.now, 120)["state"]
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            return "unknown"

    def test_disabled_windows_cannot_supply_quota_evidence(self):
        report = self.entry("antigravity", ("gemini-weekly", 75), ("gemini-5h", 0))
        windows = report["report"]["windows"]
        for mark in (dict(disabled=True), dict(label="Gemini · 5h · Disabled")):
            for remaining in (0, 80, None):
                windows[1] = dict(mark, id="gemini-5h", remainingPct=remaining, resetsAt=self.future)
                self.assertEqual(self._project(report, "gemini-"), "available" if remaining is None else "unknown")

    def test_bijective_provider_model_syntax_and_family_classification(self):
        valid = {
            "claude/claude-opus-4-8[1m]": ("anthropic", "claude"),
            "antigravity/claude-opus-5-5": ("anthropic", "3p"),
            "antigravity/gemini-4-neon": ("google", "gemini"),
            "antigravity/gemini-pro-orchestrator-neon": ("google", "gemini"),
            "antigravity/o9": ("openai", "3p"),
            "antigravity/mystery-model": ("other:mystery", "3p"),
            "codex/gpt-6.1-sol": ("openai", "codex"),
            "gemini/auto": ("google", "gemini"),
            "deepseek/deepseek-flash": ("deepseek", "deepseek"),
            "openrouter/anthropic/claude-3.7-sonnet": ("anthropic", "openrouter"),
            "openrouter/deepseek-ai/DeepSeek-V3": ("deepseek", "openrouter"),
            "openrouter/mistralai/mistral-large": ("other:mistral", "openrouter"),
            "copilot/gpt-5.2": ("openai", "copilot"),
            "google/gemma-3-27b": ("google", "google"),
            "qwen/default": ("qwen", "qwen"),
        }
        for route, (expected_family, expected_pool) in valid.items():
            with self.subTest(valid=route):
                fam = evidence.family(route)
                self.assertEqual(fam, expected_family)
                source = route.split("/", 1)[0]
                self.assertEqual(evidence.pool_for(source, fam), expected_pool)

        invalid = (
            "gpt-9",
            "acp/gemini-3.8-flash",
            "__proto__/model",
            "constructor/model",
            "prototype/model",
            "Codex/gpt-6.1-sol",
            "codex/-",
            "codex/-x",
            "codex/:70b",
            "codex/[1m]",
            "codex/foo/:70b",
            "codex/...",
            "codex/",
            "/gpt-6.1-sol",
            "codex/a//b",
            "codex/deepseek\u3000flash",
            "codex/bad\nmodel",
            "codex/\ufeffmodel",
        )
        for route in invalid:
            with self.subTest(invalid=route), self.assertRaises(ValueError):
                evidence.family(route)

    def test_capabilities_are_versioned_and_not_extensible_by_accident(self):
        base = evidence.policy()
        self.assertEqual(base["version"], 2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review-policy.json"
            with self.assertRaises(ValueError):
                evidence.policy(path)
            for ok_doc in (dict(version=2, max_age_seconds=120),
                           dict(version=2, max_age_seconds=60, quota_fallback=True),
                           dict(version=2, max_age_seconds=300, quota_fallback=False)):
                flow.write_private(path, json.dumps(ok_doc))
                self.assertEqual(evidence.policy(path), ok_doc)
            for patch_doc in (dict(version=True), dict(version=1), dict(version=2.0), dict(version=3),
                              dict(max_age_seconds=0), dict(max_age_seconds=301), dict(quota_fallback=1),
                              dict(quota_fallback="yes"), dict(ordinary_fallback=True), dict(allow_high_risk=True)):
                flow.write_private(path, json.dumps(dict(base, **patch_doc)))
                with self.assertRaises(ValueError):
                    evidence.policy(path)
            flow.write_private(path, '{"version":2,' + json.dumps(base)[1:])
            with self.assertRaises(ValueError):
                evidence.policy(path)

    def test_acp_and_custom_transports_enforce_strict_session_hashing(self):
        session, model = str(uuid.uuid4()), "gemini-3.8-flash"

        def agent(provider="gemini", leaf=model, native=session, meta_provider="acp"):
            spec = dict(provider=provider, sessionId=native)
            meta = dict(provider=meta_provider, model=leaf)
            return dict(provider=provider, config=dict(model=leaf), runtimeInfo=dict(spec, model=leaf),
                        persistence=dict(spec, nativeHandle=native, metadata=meta))

        verified = evidence._native(agent(), "gemini", model)
        classic = agent()
        classic["persistence"].pop("nativeHandle")
        classic["persistence"]["metadata"]["provider"] = "gemini"
        self.assertEqual(verified, evidence._native(classic, "gemini", model))
        classic["persistence"]["nativeHandle"] = str(uuid.uuid4())
        with self.assertRaises(ValueError):
            evidence._native(classic, "gemini", model)
        # Third-party ACP provider is allowed; built-in non-ACP providers are rejected.
        self.assertEqual(verified, evidence._native(agent("opencode", "claude-sonnet-4"), "opencode", "claude-sonnet-4"))
        for provider, leaf in (("codex", "gpt-6"), ("google", model), ("antigravity", model), ("acp", model),
                               ("openai", "gpt-6"), ("claude", "claude-opus-4-8[1m]"), ("anthropic", "claude-sonnet-4")):
            with self.subTest(acp_rejected=(provider, leaf)), self.assertRaises(ValueError):
                evidence._native(agent(provider, leaf), provider, leaf)

        # Custom codex-compatible provider metadata.
        custom_codex = agent("custom-codex", "gpt-6", meta_provider="codex")
        custom_codex["persistence"]["metadata"]["threadId"] = session
        self.assertEqual(verified, evidence._native(custom_codex, "custom-codex", "gpt-6"))

        # C3: Nil/malformed UUID variants NEVER fall back to non-UUID custom ID branch.
        for bad_uuid in (str(uuid.UUID(int=0)), "a" * 32, "{" + session + "}", "urn:uuid:" + session, "short", "has space123"):
            with self.subTest(bad_uuid=bad_uuid), self.assertRaises(ValueError):
                bad_doc = agent("custom-opencode", "coder-v1", native=bad_uuid, meta_provider="custom-opencode")
                evidence._native(bad_doc, "custom-opencode", "coder-v1")

        # C3: Non-UUID custom IDs hash identically across distinct providers (anti-alias).
        h1 = evidence._native(agent("custom-a", "coder-v1", native="sess_custom_9988", meta_provider="custom-a"),
                              "custom-a", "coder-v1")
        h2 = evidence._native(agent("custom-b", "coder-v2", native="sess_custom_9988", meta_provider="custom-b"),
                              "custom-b", "coder-v2")
        self.assertEqual(h1, h2)

        # C3: Built-in UUID providers reject non-UUID custom session IDs.
        for built_in in ("codex", "gemini", "claude", "deepseek"):
            with self.subTest(built_in=built_in), self.assertRaises(ValueError):
                doc = agent(built_in, "model-1", native="sess_custom_9988", meta_provider=built_in)
                if built_in == "codex":
                    doc["persistence"]["metadata"]["threadId"] = "sess_custom_9988"
                evidence._native(doc, built_in, "model-1")

        # C3: Reject meta=None and mixed threadId + pluginProviderPersistence.
        null_meta = agent()
        null_meta["persistence"]["metadata"] = None
        with self.assertRaises(ValueError):
            evidence._native(null_meta, "gemini", model)
        mixed = agent("codex", "gpt-6", meta_provider="codex")
        mixed["persistence"]["metadata"].update(threadId=session, pluginProviderPersistence={"version": 1, "data": {"sessionId": session}})
        with self.assertRaises(ValueError):
            evidence._native(mixed, "codex", "gpt-6")

    def test_underlying_session_is_independent_of_model_and_plugin_encoding(self):
        session = str(uuid.uuid4())
        keys = set()
        for field, leaf in (("sessionId", "gemini-a"), ("conversationId", "claude-opus-5-5")):
            payload = {"version": 1, "data": {field: session}}
            spec = dict(provider="antigravity", sessionId="plugin:" + json.dumps(payload))
            doc = dict(provider="antigravity", config=dict(model=leaf), runtimeInfo=dict(spec, model=leaf),
                       persistence=dict(spec, metadata={"pluginProviderPersistence": payload}))
            keys.add(evidence._native(doc, "antigravity", leaf))
            payload["data"][field] = str(uuid.uuid4())
            with self.assertRaises(ValueError):
                evidence._native(doc, "antigravity", leaf)
        self.assertEqual(len(keys), 1)

    def test_lazy_per_leaf_model_verification_and_duplicate_provider_rejection(self):
        calls = []

        def read(*args):
            calls.append(args)
            if args == ("provider", "ls"):
                return [
                    dict(provider="codex", enabled=True, status="available"),
                    dict(provider="copilot", enabled=True, status="available"),
                    dict(provider="dup", enabled=True, status="available"),
                    dict(provider="dup", enabled=False, status="unavailable"),
                ]
            if args == ("provider", "models", "codex"):
                return [
                    dict(id="gpt-6.1-sol", thinkingOptionIds=["high"]),
                    dict(id="gpt-legacy", disabled=True),
                ]
            return []

        client = SimpleNamespace(read=read)
        provider, leaf, group, info = evidence.verified_model(client, "codex/gpt-6.1-sol")
        self.assertEqual((provider, leaf, group), ("codex", "gpt-6.1-sol", "openai"))
        self.assertEqual(info["thinkingOptionIds"], ["high"])
        # Lazy: copilot was never queried.
        self.assertEqual(calls, [("provider", "ls"), ("provider", "models", "codex")])
        # Disabled sibling model is rejected without breaking healthy sibling.
        with self.assertRaisesRegex(ValueError, "model_not_ready"):
            evidence.verified_model(client, "codex/gpt-legacy")
        # Duplicate provider ID is rejected even when second row is disabled.
        with self.assertRaisesRegex(ValueError, "provider_not_ready"):
            evidence.verified_model(client, "dup/model-a")

    def test_custom_window_names_accepted_for_non_prefixed_providers(self):
        report = self.entry("copilot", ("premium_interactions", 80), ("5h", 50))
        self.assertEqual(self._project(report, ""), "available")
        report["report"]["windows"][0]["remainingPct"] = 0
        self.assertEqual(self._project(report, ""), "exhausted")
        bad = self.entry("copilot", ("-bad-window", 50))
        self.assertEqual(self._project(bad, ""), "unknown")

    def test_refresh_cannot_replace_a_depleted_pool_with_a_sibling_or_older_sample(self):
        cached = [self.entry("codex", ("weekly", 0)),
                  self.entry("antigravity", ("gemini-weekly", 40), ("3p-weekly", 30))]
        prior = dict(self.entry("codex", ("weekly", 50)),
                     fetchedAt=(self.now - timedelta(seconds=1)).isoformat())
        conflicting = self.entry("codex", ("weekly", 50))
        for latest in ([cached[1]], [prior, cached[1]], [conflicting, cached[1]]):
            with self.assertRaises(flow.FlowError):
                self.compare_reports(cached[0], next((e for e in latest if e["sourceId"] == "codex"), None))

    def compare_reports(self, previous, current):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home, PASEO_HOST=""):
            device = flow.quota_cache.Device(Path(home).resolve(), evidence)
            record = {"samples": {}}
            device.observe(record, previous, "codex", at=self.now, started=None)
            if current is None:
                current = {}
            try:
                return device.observe(record, current, "codex", at=self.now, started=None)["state"]
            except (ValueError, KeyError) as exc:
                raise flow.FlowError("unconfirmed") from exc

    def test_each_zero_window_must_be_rechecked_before_its_reset(self):
        for age in (1, 300):
            old = (self.now - timedelta(seconds=age)).isoformat()
            previous = dict(self.entry("codex", ("weekly", 0), ("5h", 80)), fetchedAt=old)
            for remaining in (50, 0):
                with self.assertRaises(flow.FlowError):
                    self.compare_reports(previous, self.entry("codex", ("5h", remaining)))
            disabled = self.entry("codex", ("weekly", None), ("5h", 80))
            disabled["report"]["windows"][0]["disabled"] = True
            with self.assertRaises(flow.FlowError):
                self.compare_reports(previous, disabled)
            both = self.entry("codex", ("weekly", 50), ("5h", 80))
            self.assertEqual(self.compare_reports(previous, both), "available")
            previous["report"]["windows"][1]["remainingPct"] = 0
            with self.assertRaises(flow.FlowError):
                self.compare_reports(previous, self.entry("codex", ("weekly", 70)))
            previous["report"]["windows"][1]["resetsAt"] = self.stamp
            self.assertEqual(self.compare_reports(previous, self.entry("codex", ("weekly", 70))), "available")

    def test_pool_error_requires_a_newer_verified_report_from_the_same_pool(self):
        previous = self.entry("codex")
        error = dict(code="quota_exhausted", pool="codex", resetsAt=self.future)
        previous["report"] = dict(status="error", error=error)
        self.assertEqual(self.compare_reports(previous, previous), "exhausted")
        current = self.entry("codex", ("weekly", 80))
        with self.assertRaises(flow.FlowError):
            self.compare_reports(previous, current)
        previous["fetchedAt"] = (self.now - timedelta(seconds=1)).isoformat()
        self.assertEqual(self.compare_reports(previous, current), "available")
        current["report"]["windows"].append(dict(id="5h", remainingPct=0, resetsAt=self.future))
        self.assertEqual(self.compare_reports(previous, current), "exhausted")

    def test_only_fresh_explicit_scoped_reports(self):
        e = self.entry("codex", ("weekly", 0))
        self.assertEqual(self._project(e, ""), "exhausted")
        for bad in (None, False, -1, "0", float("inf"), float("nan")):
            e["report"]["windows"][0]["remainingPct"] = bad
            self.assertEqual(self._project(e, ""), "unknown")
        e["report"] = dict(status="error", error=dict(code="quota_exhausted", pool="codex", resetsAt=self.future))
        self.assertEqual(self._project(e, ""), "exhausted")
        for patch_err in (dict(code="rate_limit"), dict(code="timeout"), dict(code="offline"), dict(pool="one-model"),
                          dict(resetsAt=self.stamp), dict(resetsAt=None)):
            old = e["report"]["error"]
            e["report"]["error"] = dict(old, **patch_err)
            self.assertEqual(self._project(e, ""), "unknown")
            e["report"]["error"] = old
        e["successfulAt"] = self.future
        self.assertEqual(self._project(e, ""), "unknown")
