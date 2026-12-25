#!/usr/bin/env python3
"""Private device balance hint. No daemon usage, dispatch or review evidence."""

import http.client
import json
import os
import re
import ssl
import stat
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path


def _validate(info):
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid() or info.st_nlink != 1 or not 0 < info.st_size <= 4096):
        raise ValueError("unsafe credential")
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size]


def _credential(*, read=False):
    # Pin the full path component by component, including HOME. Views only stat the leaf.
    home = Path.home()
    if os.name != "posix" or home.anchor != "/" or ".." in home.parts:
        raise ValueError("unsupported credential path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = os.open("/", flags)
        stack.callback(os.close, parent)
        for component in (*home.parts[1:], ".config", "deepseek"):
            parent = os.open(component, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        marker = _validate(os.stat("api-key", dir_fd=parent, follow_symlinks=False))
        if not read:
            return marker, None
        fd = os.open("api-key", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        stack.callback(os.close, fd)
        if _validate(os.fstat(fd)) != marker:
            raise ValueError("credential replaced")
        raw = os.read(fd, 4097)
        if (len(raw) != marker[-1] or _validate(os.fstat(fd)) != marker
                or not re.fullmatch(rb"[A-Za-z0-9._~-]+(?:\r?\n)?", raw)):
            raise ValueError("invalid credential")
        return marker, raw.rstrip(b"\r\n").decode("ascii")


def _invalid_number(_):
    raise ValueError("non-JSON number")


def _request(token, unique):
    # A direct connection ignores proxy variables and cannot follow redirects.
    # Build the TLS context explicitly to avoid environment-driven key logging.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    conn = http.client.HTTPSConnection("api.deepseek.com", timeout=5, context=context)
    try:
        conn.set_debuglevel(0)
        conn.request("GET", "/user/balance", headers={"Authorization": "Bearer " + token})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("balance unavailable")
        raw = response.read(65537)
        if len(raw) > 65536 or response.length:
            raise ValueError("invalid response length")
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=_invalid_number)
        value = payload["is_available"]
        if type(value) is not bool:
            raise ValueError("invalid availability")
        return value
    finally:
        conn.close()


class Balance:
    """A separate record in quota-v1 keeps old daemon writers and proof paths independent."""

    def __init__(self, flow, device):
        self.flow = flow
        self.cache = flow.quota_cache
        self.device = device
        self.path = device.root / "deepseek.json"

    def binding(self, marker):
        return self.cache.digest(["deepseek", self.cache.metadata(self.device.home / "server-id"), marker])

    def current(self):
        try:
            return self.binding(_credential()[0])
        except (OSError, ValueError, RuntimeError, AttributeError, NotImplementedError):
            return None

    def load(self, binding):
        self.cache.check_path(self.path)
        try:
            doc = self.device.ev._read(self.path)
            row = doc["balance"]
            if (type(doc["version"]) is int and doc["version"] == 1 and doc["checksum"] == self.cache.digest(row)
                    and row["binding"] == binding and type(row["cooldown"]) is bool
                    and row["state"] in ("available", "exhausted", "unknown")
                    and (row["state"] == "unknown" or row["cooldown"] == (row["state"] == "exhausted"))):
                self.device.ev._utc(row["checked"])
                return row
        except self.cache.INVALID:
            pass
        return {}

    def due(self, row, *, manual):
        if not row:
            return True
        age = self.cache.now() - self.device.ev._utc(row["checked"])
        if age < timedelta() or (row["state"] == "unknown" and age < self.cache.BACKOFF):
            return False
        return manual or (not row["cooldown"] and (
            row["state"] == "unknown" or age >= timedelta(seconds=self.device.ttl)))

    def fresh(self, row):
        if row.get("state") not in ("available", "exhausted"):
            return False
        age = self.cache.now() - self.device.ev._utc(row["checked"])
        return timedelta() <= age < timedelta(seconds=self.device.ttl)

    def save(self, binding, state, cooldown):
        row = dict(binding=binding, checked=self.cache.utc(self.cache.now()), state=state, cooldown=cooldown)
        doc = dict(version=1, balance=row, checksum=self.cache.digest(row))
        self.cache.check_path(self.device.root, directory=True)
        self.cache.check_path(self.path)
        if self.current() != binding:
            raise ValueError("balance binding changed")
        self.flow.write_private(self.path, json.dumps(doc, sort_keys=True))
        # Rotation can race the rename itself. Readers already check the binding.
        # Revoke a late positive before releasing the device lock as well.
        if state == "available" and self.current() != binding:
            self.cache.check_path(self.device.root, directory=True)
            self.cache.check_path(self.path)
            row["state"] = "unknown"
            doc["checksum"] = self.cache.digest(row)
            self.flow.write_private(self.path, json.dumps(doc, sort_keys=True))

    def refresh(self):
        binding = self.current()
        if not binding or self.flow.fcntl is None:
            return
        self.cache.check_path(self.path)
        before = self.cache.metadata(self.path)
        with self.flow.ledger_lock(self.device.root):
            self.cache.check_path(self.device.root, directory=True)
            self.cache.check_path(self.device.root / ".lock")
            prior = self.load(binding)
            if binding != self.current() or not self.due(prior, manual=True):
                return
            # A changed file is only a hint. Coalesce a completed, fresh
            # observation for this exact credential and device, never another's.
            if before != self.cache.metadata(self.path) and self.fresh(prior):
                return
            # Revoke old positive capacity before I/O, even if the caller is interrupted.
            cooldown = prior.get("cooldown", False)
            self.save(binding, "unknown", cooldown)
            try:
                marker, token = _credential(read=True)
                if self.binding(marker) != binding or self.current() != binding:
                    return
                available = _request(token, self.device.ev._unique)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, OverflowError,
                    http.client.HTTPException):
                # Count backoff from completion, even after a slow failed request.
                if self.current() == binding:
                    self.save(binding, "unknown", cooldown)
                return
            if self.current() == binding:
                self.save(binding, "available" if available else "exhausted", not available)

    def view(self):
        binding = self.current()
        if not binding:
            return None
        empty = dict(source="deepseek", pool="deepseek", state="unknown", fetchedAt=None, expiresAt=None)
        try:
            row = self.load(binding)
            if self.fresh(row) and binding == self.current():
                checked = self.device.ev._utc(row["checked"])
                expires = checked + timedelta(seconds=self.device.ttl)
                return dict(empty, state=row["state"], fetchedAt=self.cache.utc(checked),
                            expiresAt=self.cache.utc(expires))
        except (OSError, ValueError, KeyError, OverflowError, RuntimeError):
            pass
        return empty

    def dispatch_view(self):
        view = self.view()
        if view is None or view["state"] != "unknown":
            return view
        try:
            binding = self.current()
            if binding is None:
                return view
            row = self.load(binding)
            if not row or binding != self.current():
                return view
            if row.get("cooldown") is True:
                checked = self.cache.utc(self.device.ev._utc(row["checked"]))
                return dict(source="deepseek", pool="deepseek", state="exhausted",
                            fetchedAt=checked, expiresAt=None)
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RuntimeError):
            return view
        return view
