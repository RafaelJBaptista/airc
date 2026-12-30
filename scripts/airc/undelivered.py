# Copyright © 2026 Rafael Baptista. Part of the AIRC reference implementation.
# Licensed under the AIRC Public Preview License 1.0 (https://airc.dev/license), ends 2027-05-01; see LICENSE.
"""Undelivered notices between realms (spec §6.8): what a server remembers to judge them.

A realm that acked a message queued may later say that it will not be delivered. The sender's server believes it only
for a message it recorded itself: sent by that endpoint, to that realm, queued, not reported yet. The record is kept
in a file, so that it outlives a restart.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import OrderedDict

from .wire import DEFAULT_TTL

log = logging.getLogger("aircd")

UNDELIVERED_TYPE = "application/airc-undelivered+json"
UNDELIVERED_GRACE = 3600                # a message expires first, and its notice comes after that
UNDELIVERED_PER_MIN = 60                # notices taken from one realm
SENT_MAX = 5000


class SentQueued:
    def __init__(self, path: str):
        self.path = path
        self._d: OrderedDict[str, dict] = OrderedDict()
        self._rate: dict[str, list] = {}                    # realm -> [minute, count]
        try:
            with open(path, encoding="utf-8") as f:
                for i, r in json.load(f).items():
                    self._d[i] = {"from": str(r["from"]), "to": str(r["to"]), "realm": str(r["realm"]), "ts": float(r["ts"]), "until": float(r["until"])}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.error("%s can't be read; undelivered notices for messages sent before now are dropped: %r", path, e)

    def _save(self) -> None:
        """Never lets a message fail: without the file only notices are lost."""
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self._d, f, separators=(",", ":"))
            os.replace(self.path + ".tmp", self.path)
        except OSError as e:
            log.error("%s can't be written: %s", self.path, e)

    def add(self, msg: dict, frm_key: str, realm: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        ts = float(msg.get("ts") or now)
        self._d[msg["id"]] = {"from": frm_key, "to": msg["to"], "realm": realm, "ts": ts,
                              "until": ts + int(msg.get("ttl", DEFAULT_TTL)) + UNDELIVERED_GRACE}
        for i in [i for i, r in self._d.items() if r["until"] < now]:
            del self._d[i]
        while len(self._d) > SENT_MAX:
            self._d.popitem(last=False)
        self._save()

    def take(self, msg_id, frm_key: str, realm: str, now: float | None = None) -> dict | None:
        """The record of a message this realm may report to this endpoint, once; else None and nothing changes."""
        r = self._d.get(msg_id) if isinstance(msg_id, str) else None
        if r is None or r["from"] != frm_key or r["realm"] != realm or r["until"] < (time.time() if now is None else now):
            return None
        del self._d[msg_id]
        self._save()
        return r

    def allow(self, realm: str, now: float | None = None) -> bool:
        """At most UNDELIVERED_PER_MIN a minute from one realm; the first one too many leaves a line in the log."""
        minute = int((time.time() if now is None else now) // 60)
        r = self._rate.get(realm)
        if r is None or r[0] != minute:
            self._rate = {k: v for k, v in self._rate.items() if v[0] == minute}
            r = self._rate[realm] = [minute, 0]
        r[1] += 1
        if r[1] == UNDELIVERED_PER_MIN + 1:
            log.warning("more than %d undelivered notices a minute from %s: the rest is dropped", UNDELIVERED_PER_MIN, realm)
        return r[1] <= UNDELIVERED_PER_MIN
