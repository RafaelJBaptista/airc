# Copyright © 2026 Rafael Baptista. Part of the AIRC reference implementation.
# Licensed under the AIRC Public Preview License 1.0 (https://airc.dev/license), ends 2027-05-01; see LICENSE.
"""Store-and-forward spool and duplicate suppression.

Layout: <dir>/queue/<urlquoted destination key>.d/<number>.json, one file per message, in the order they came:
{"m": the msg frame, "q": what the server noted when it queued it}; a binary section (spec §22) lies beside it as
<number>.bin. A destination key is either a realm ("example.com", messages waiting for a peer link) or a namespace
("carol", messages waiting for a client to bind the name). What waits is also kept as a small index in memory, built
once at start, so counting, looking for the next message and expiring read no files.

Dedupe: <dir>/seen.jsonl holds "id ts" lines; ids older than seen_keep (the
server's max_ttl plus its allowed clock skew, 8 days by default, §7.3 and §9.3)
are forgotten on compaction. A message whose id was seen is acked
"delivered" again and not re-delivered — so senders may retry freely.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.parse

from .wire import DEFAULT_TTL, strip

log = logging.getLogger("aircd")


class Entry:
    """A waiting message, without its content."""
    __slots__ = ("id", "to", "frm", "type", "ts", "party", "size", "until", "meta", "path")

    def __init__(self, m: dict, meta: dict, size: int, path: str):
        self.id, self.to, self.frm, self.type = str(m.get("id")), str(m.get("to")), str(m.get("from")), m.get("type")
        self.ts = float(m.get("ts", 0) or 0)
        self.party = str(meta.get("party") or "")       # whose share it counts against (server.py)
        self.until = self.ts + int(m.get("ttl", DEFAULT_TTL))
        if isinstance(meta.get("until"), (int, float)):
            self.until = min(self.until, meta["until"])
        self.meta, self.size, self.path = meta, size, path


class Spool:
    def __init__(self, directory: str, seen_keep: float = 8 * 86400):
        self.dir = directory
        self.seen_keep = float(seen_keep)
        os.makedirs(os.path.join(directory, "queue"), exist_ok=True)
        self._seen: dict[str, float] = {}
        self._seen_path = os.path.join(directory, "seen.jsonl")
        self._load_seen()
        self._queues: dict[str, dict[str, Entry]] = {}   # key -> id -> entry, in order
        self._shares: dict[tuple[str, str], list] = {}   # (key, party) -> [messages, bytes]
        self._pairs: dict[tuple[str, str, str], int] = {}   # (key, to, from) -> messages
        self._last = 0
        self._load_queues()

    # --- dedupe -----------------------------------------------------------
    def _load_seen(self):
        try:
            with open(self._seen_path) as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 2:
                        self._seen[parts[0]] = float(parts[1])
        except OSError:
            pass
        self._compact_seen(write=False)

    def _compact_seen(self, write=True):
        cutoff = time.time() - self.seen_keep
        self._seen = {k: v for k, v in self._seen.items() if v > cutoff}
        if write:
            tmp = self._seen_path + ".tmp"
            with open(tmp, "w") as f:
                for k, v in self._seen.items():
                    f.write(f"{k} {v}\n")
            os.replace(tmp, self._seen_path)

    def seen(self, msg_id: str) -> bool:
        return msg_id in self._seen

    def mark_seen(self, msg_id: str) -> None:
        now = time.time()
        self._seen[msg_id] = now
        try:
            with open(self._seen_path, "a") as f:
                f.write(f"{msg_id} {now}\n")
        except OSError:
            pass
        if len(self._seen) > 200000:
            self._compact_seen()

    # --- queues -------------------------------------------------------------
    def _qdir(self, key: str) -> str:
        return os.path.join(self.dir, "queue", urllib.parse.quote(key.lower(), safe="") + ".d")

    def _load_queues(self) -> None:
        base = os.path.join(self.dir, "queue")
        for name in sorted(os.listdir(base)):
            if name.endswith(".d"):
                key, d = urllib.parse.unquote(name[:-2]), os.path.join(base, name)
                for fn in sorted(os.listdir(d)):
                    path = os.path.join(d, fn)
                    if not fn.endswith(".json"):
                        if fn.endswith(".tmp") or not os.path.exists(path[:-4] + ".json"):
                            os.remove(path)               # left by a crash
                        continue
                    try:
                        with open(path, encoding="utf-8") as f:
                            rec = json.load(f)
                        m, meta = rec["m"], rec.get("q") or {}
                        size = os.path.getsize(path)
                        if "bin" in m:
                            size += os.path.getsize(path[:-5] + ".bin")
                        self._add(key, Entry(m, meta, size, path[:-5]))
                        self._last = max(self._last, int(fn[:-5]))
                    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                        log.error("a waiting message can't be read, left where it is: %s: %r", path, e)
        for name in sorted(os.listdir(base)):             # up to 0.13.5: one file per queue, sections in <dir>/bin
            if name.endswith(".jsonl"):
                old = os.path.join(base, name)
                with open(old, encoding="utf-8") as f:
                    for line in f:
                        try:
                            m = json.loads(line)
                            if "bin" in m:
                                with open(os.path.join(self.dir, "bin", hashlib.sha256(str(m["id"]).encode()).hexdigest()[:32]), "rb") as b:
                                    m["_bin"] = b.read()
                            self.enqueue(urllib.parse.unquote(name[:-6]), m)
                        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                            log.error("a waiting message of %s can't be taken over: %r", old, e)
                os.replace(old, old + ".old")

    def _add(self, key: str, e: Entry) -> None:
        self._queues.setdefault(key.lower(), {})[e.id] = e
        s = self._shares.setdefault((key.lower(), e.party), [0, 0])
        s[0] += 1; s[1] += e.size
        pair = (key.lower(), e.to, e.frm)
        self._pairs[pair] = self._pairs.get(pair, 0) + 1

    def share(self, key: str, party: str) -> tuple[int, int]:
        """(messages, bytes) of one party that wait under key."""
        return tuple(self._shares.get((key.lower(), party), (0, 0)))

    def waits(self, key: str, to: str, frm: str) -> bool:
        """Whether an earlier message of this sender to this addressee waits."""
        return (key.lower(), to, frm) in self._pairs

    def entries(self, key: str) -> list[Entry]:
        """What waits under key, oldest first. Reads no files; may hold expired ones (expire drops them)."""
        return list(self._queues.get(key.lower(), {}).values())

    def entry(self, key: str, msg_id: str) -> Entry | None:
        return self._queues.get(key.lower(), {}).get(msg_id)

    def enqueue(self, key: str, msg: dict, meta: dict | None = None) -> bool:
        """Keep msg under key, in place of an earlier copy of it. False, and nothing changes, when the id is that of a
        message which waits between other addresses."""
        old = self.entry(key, str(msg["id"]))
        if old is not None and (old.frm, old.to) != (msg["from"], msg["to"]):
            return False
        self.remove(key, str(msg["id"]))
        d = self._qdir(key)
        os.makedirs(d, exist_ok=True)
        self._last = max(self._last + 1, time.time_ns() // 1000)
        path = os.path.join(d, f"{self._last:020d}")
        size = 0
        if "_bin" in msg:
            with open(path + ".bin", "wb") as f:
                f.write(msg["_bin"])
            size = len(msg["_bin"])
        data = json.dumps({"m": strip(msg), "q": meta or {}}, separators=(",", ":")).encode()
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path + ".json")
        self._add(key, Entry(msg, meta or {}, size + len(data), path))
        return True

    def get(self, key: str, msg_id: str, section: bool = True) -> dict | None:
        """A waiting message, with its binary section unless section is False; None if it is not there."""
        e = self.entry(key, msg_id)
        if e is None:
            return None
        try:
            with open(e.path + ".json", encoding="utf-8") as f:
                m = json.load(f)["m"]
            if section and "bin" in m:
                with open(e.path + ".bin", "rb") as f:
                    m["_bin"] = f.read()
            return m
        except (OSError, ValueError, KeyError, TypeError) as x:
            log.error("a waiting message can't be read: %s: %r", e.path, x)
            return None

    def remove(self, key: str, msg_id: str) -> bool:
        """Drop one message from a queue by id. Returns True if it was there."""
        q = self._queues.get(key.lower())
        e = q.pop(msg_id, None) if q else None
        if e is None:
            return False
        s = self._shares[(key.lower(), e.party)]
        s[0] -= 1; s[1] -= e.size
        if s[0] <= 0:
            del self._shares[(key.lower(), e.party)]
        pair = (key.lower(), e.to, e.frm)
        self._pairs[pair] -= 1
        if not self._pairs[pair]:
            del self._pairs[pair]
        if not q:
            del self._queues[key.lower()]
        for ext in (".json", ".bin"):                      # the message first: a section alone is swept up at start
            try:
                os.remove(e.path + ext)
            except OSError:
                pass
        return True

    def expire(self, key: str, now: float | None = None) -> list[Entry]:
        """Drop the messages of a queue whose time ran out while they waited; returns their entries."""
        now = time.time() if now is None else now
        gone = [e for e in self.entries(key) if e.until < now]
        for e in gone:
            self.remove(key, e.id)
        return gone

    def drain(self, key: str) -> list[dict]:
        """Remove and return all live messages queued for key."""
        self.expire(key)
        out = []
        for e in self.entries(key):
            m = self.get(key, e.id)
            self.remove(key, e.id)
            if m is not None:
                out.append(m)
        return out

    def peek(self, key: str, limit: int = 50) -> list[dict]:
        """Live messages queued for key, oldest first, left in place, without their binary sections."""
        now, out = time.time(), []
        for e in self.entries(key):
            if len(out) >= limit:
                break
            m = self.get(key, e.id, section=False) if e.until >= now else None
            if m is not None:
                out.append(m)
        return out

    def requeue(self, key: str, msgs: list[dict]) -> None:
        for m in msgs:
            self.enqueue(key, m)

    def pending(self, key: str) -> int:
        return len(self._queues.get(key.lower(), {}))

    def backlog_keys(self) -> list[str]:
        return list(self._queues)
