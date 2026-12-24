"""Offline contract tests for the provider registry and usage adapters."""
import json
import os
from unittest.mock import patch
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from test_flow import flow

evidence = flow.evidence


class EvidenceTests(unittest.TestCase):
    def test_disabled_windows_cannot_supply_quota_evidence(self):
        report = self.entry("antigravity", ("gemini-weekly", 75), ("gemini-5h", 0))
        windows = report["report"]["windows"]
        for mark in (dict(disabled=True), dict(label="Gemini · 5h · Disabled")):
            for remaining in (0, 80, None):
                windows[1] = dict(mark, id="gemini-5h", remainingPct=remaining, resetsAt=self.future)
                group = evidence._summary([("antigravity", "gemini-")], [report], self.now, 120)
                self.assertEqual(group["state"], "available" if remaining is None else "unknown")

    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.future = (self.now + timedelta(hours=1)).isoformat()
        self.stamp = self.now.isoformat()

    def entry(self, source, *windows):
        rows = [dict(id=name, remainingPct=pct, resetsAt=self.future) for name, pct in windows]
        return dict(sourceId=source, fetchedAt=self.stamp, successfulAt=self.stamp,
                    report=dict(status="available", windows=rows))

    def test_deny_ambiguous_forwarders_and_unknowns(self):
        for route in ("claude/opus", "openai/claude", "antigravity/gemini-claude", "google/gemma-3",
                      "codex/gpt-anthropic", "openrouter/anthropic/haiku", "codex/auto",
                      "antigravity/gemini-pro-orchestrator", "proxy/gpt-9", "gemini/gemini-gpt",
                      "antigravity/gemini-fallback", "codex/gpt-codex-sonnet", "gpt-9"):
            with self.subTest(route=route), self.assertRaises(ValueError):
                evidence.family(route)

    def test_capabilities_are_versioned_and_not_extensible_by_accident(self):
        base = evidence.policy()
        self.assertEqual(base["version"], 2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review-policy.json"
            with self.assertRaises(ValueError):
                evidence.policy(path)
            for patch in (dict(version=True), dict(version=1), dict(version=2.0), dict(version=3),
                          dict(max_age_seconds=0), dict(max_age_seconds=301), dict(quota_fallback=1),
                          dict(quota_fallback="yes"), dict(ordinary_fallback=True), dict(allow_high_risk=True)):
                flow.write_private(path, json.dumps(dict(base, **patch)))
                with self.assertRaises(ValueError):
                    evidence.policy(path)
            flow.write_private(path, '{"version":2,' + json.dumps(base)[1:])
            with self.assertRaises(ValueError):
                evidence.policy(path)

    def test_gemini_acp_transport_is_bound_to_the_exact_native_session(self):
        session, model = str(uuid.uuid4()), "gemini-3.8-flash"

        def agent(provider="gemini", leaf=model, native=session):
            spec = dict(provider=provider, sessionId=native)
            meta = dict(provider="acp", model=leaf)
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
        for provider, leaf in (("codex", "gpt-6"), ("google", model), ("antigravity", model), ("acp", model),
                               ("gemini", "auto"), ("gemini", "gemini-claude"), ("gemini", "gpt-6")):
            with self.subTest(provider=provider, model=leaf), self.assertRaises(ValueError):
                evidence._native(agent(provider, leaf), provider, leaf)
        for native in ("bad", str(uuid.UUID(int=0))):
            with self.assertRaises(ValueError):
                evidence._native(agent(native=native), "gemini", model)
        for path, value in (("provider", "google"), ("runtimeInfo.provider", "acp"), ("persistence.provider", "acp"),
                            ("runtimeInfo.sessionId", str(uuid.uuid4())), ("persistence.sessionId", str(uuid.uuid4())),
                            ("persistence.nativeHandle", None), ("persistence.nativeHandle", str(uuid.uuid4())),
                            ("persistence.nativeHandle", [session]), ("persistence.metadata.model", None),
                            ("persistence.metadata.model", "gemini-other"), ("runtimeInfo.model", "gemini-other"),
                            ("model", "gemini-other"), ("persistence.metadata.sessionId", str(uuid.uuid4())),
                            ("persistence.metadata.threadId", session), ("persistence.metadata.pluginProviderPersistence", {}),
                            ("config.model", "gemini-other"), ("persistence.metadata.provider", "other")):
            broken = agent()
            target = broken
            *fields, field = path.split(".")
            for key in fields:
                target = target[key]
            if value is None:
                del target[field]
            else:
                target[field] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                evidence._native(broken, "gemini", model)

    def test_underlying_session_is_independent_of_model_and_plugin_encoding(self):
        session = str(uuid.uuid4())
        keys = set()
        for field, leaf in (("sessionId", "gemini-a"), ("conversationId", "gemini-b")):
            payload = {"version": 1, "data": {field: session}}
            spec = dict(provider="antigravity", sessionId="plugin:" + json.dumps(payload))
            doc = dict(provider="antigravity", config=dict(model=leaf), runtimeInfo=dict(spec, model=leaf),
                       persistence=dict(spec, metadata={"pluginProviderPersistence": payload}))
            keys.add(evidence._native(doc, "antigravity", leaf))
            payload["data"][field] = str(uuid.uuid4())
            with self.assertRaises(ValueError):
                evidence._native(doc, "antigravity", leaf)
        self.assertEqual(len(keys), 1)

    def test_all_eligible_pools_are_counted(self):
        client = SimpleNamespace(_review_catalog={"codex": {"gpt-test"}, "antigravity": {"gemini-test", "o9"}})
        reports = [self.entry("codex", ("weekly", 0)),
                   self.entry("antigravity", ("gemini-weekly", 40), ("3p-weekly", 10))]
        client.read = lambda *args: reports
        live = evidence.quota(client)
        self.assertEqual(live["openai"]["providers"], ["antigravity"])
        self.assertEqual(live["google"]["state"], "available")
        reports[1]["report"]["windows"][1]["remainingPct"] = 0
        self.assertEqual(evidence.quota(client)["openai"]["state"], "exhausted")
        reports[1]["report"]["windows"].pop()
        self.assertEqual(evidence.quota(client)["openai"]["state"], "unknown")
        reports.append(reports[1])
        self.assertEqual(evidence.quota(client)["google"]["state"], "unknown")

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
        project = lambda: evidence._summary([("codex", "")], [e], self.now, 120)["state"]
        self.assertEqual(project(), "exhausted")
        for bad in (None, False, -1, "0", float("inf"), float("nan")):
            e["report"]["windows"][0]["remainingPct"] = bad
            self.assertEqual(project(), "unknown")
        e["report"] = dict(status="error", error=dict(code="quota_exhausted", pool="codex", resetsAt=self.future))
        self.assertEqual(project(), "exhausted")
        for patch in (dict(code="rate_limit"), dict(code="timeout"), dict(code="offline"), dict(pool="one-model"),
                      dict(resetsAt=self.stamp), dict(resetsAt=None)):
            old = e["report"]["error"]
            e["report"]["error"] = dict(old, **patch)
            self.assertEqual(project(), "unknown")
            e["report"]["error"] = old
        e["successfulAt"] = self.future
        self.assertEqual(project(), "unknown")
