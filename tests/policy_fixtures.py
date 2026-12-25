"""Boundary doubles for tests of Git, budgets and benchmark receipt handling.

The archive and review-policy suites use registered actors and a fake daemon
instead. No production command flag or environment variable enables this mock.
"""
import contextlib
import uuid
from unittest.mock import patch


def actor_args(args):
    """Give each role and lens a distinct, stable synthetic identity."""
    def value(name, fallback=""):
        return args[args.index(name) + 1] if name in args else fallback

    def aid(label):
        key = "/".join((value("--slice"), value("--lens"), label))
        return str(uuid.uuid5(uuid.NAMESPACE_OID, key))

    options = {
        "record-explore": ("--author-agent-ids", ",".join(
            aid("author-" + str(i)) for i, _ in enumerate(value("--author-models").split(",")))),
        "record-redteam": ("--agent-id", aid("challenger")),
        "record-prereview": ("--reviewer-a-agent-id", aid("pre-A"), "--reviewer-b-agent-id", aid("pre-B")),
        "assign-worker": ("--agent-id", aid("worker-" + value("--model"))),
        "enter-review": ("--reviewer-agent-id", aid("reviewer")),
    }.get(args[0])
    return args + options if options and options[0] not in args else args


@contextlib.contextmanager
def synthetic_actors(flow):
    def identify(ctx, st, agent_id, role, model, *, sl=None):
        if not agent_id:
            raise flow.FlowError("test fixture missing agent")
        try:
            family = flow.evidence.family(model)
        except ValueError as exc:
            raise flow.FlowError(str(exc)) from exc
        return dict(agent_id=agent_id, session=agent_id, model=model, family=family)

    def verify_route(client, full):
        group = flow.evidence.family(full)
        provider, leaf = full.split("/", 1)
        return provider, leaf, group, {"id": leaf}

    live = {"pools": [
        {"source": "codex", "pool": "codex", "state": "available"},
        {"source": "antigravity", "pool": "gemini", "state": "available"},
        {"source": "antigravity", "pool": "3p", "state": "available"},
    ]}
    with patch.object(flow, "participant", identify), \
            patch.object(flow, "quota_snapshot", return_value=live), \
            patch.object(flow, "dispatch_client", return_value=object()), \
            patch.object(flow.evidence, "verified_model", verify_route):
        yield
