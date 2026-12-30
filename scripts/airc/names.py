# Copyright © 2026 Rafael Baptista. Part of the AIRC reference implementation.
# Licensed under the AIRC Public Preview License 1.0 (https://airc.dev/license), ends 2027-05-01; see LICENSE.
"""Display names of a host's agents, usable as addresses between its fleets: 'alice/reeves' for 'alice/secretary'.

A site convenience, not protocol. The server builds the table from the agents' own public profiles; the sending
client puts the id in before it seals and sends, so rules, links, keys and the audit log only ever see ids.

A name counts only if
  - it is written in a-z, 0-9 and '-' (nothing else is folded into shape: such a name is just not an address);
  - it does not look like a person (config names.people / names.people_file), a fleet, a service, or the id of any
    other agent of the host. "Look like" compares skeletons: case, accents, hyphens and look-alike letters folded.
    A person's, fleet's or service's name of 4 letters or more must not even be part of it ("mr-rafael", "rafaels"),
    a shorter one not stand in it as a part between hyphens;
  - no other agent of the fleet carries it, or one that looks the same;
  - it has not changed its bearer in the last 7 days.
Without a configured people list there are no names at all: the check that matters most must not be skipped.
Names are a convenience: whatever goes wrong here means no names and one ERROR line, never a message not sent."""
from __future__ import annotations

import json
import logging
import os
import re
import time
import unicodedata

log = logging.getLogger("airc.names")
NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
HOLD = 7 * 86400                    # a name that changed its bearer counts for nobody this long
SERVICES = ("system", "root", "admin", "operator", "owner", "unknown", "slack", "cron", "co-commits", "airc")
_ALIKE = str.maketrans({"0": "o", "1": "l", "i": "l", "j": "l", "|": "l", "!": "l", "3": "e", "4": "a", "5": "s",
                        "7": "t", "8": "b", "9": "g", "q": "g", "2": "z", "u": "v",
                        # letters of other scripts that look like Latin ones (a person list may hold them)
                        "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p",
                        "с": "c", "т": "t", "у": "y", "х": "x", "і": "l", "ј": "l", "ѕ": "s", "α": "a", "ε": "e",
                        "ι": "l", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "v", "χ": "x",
                        "ø": "o", "ł": "l", "đ": "d", "ı": "l"})


def _fold(text: str) -> str:
    t = unicodedata.normalize("NFKD", str(text)).casefold()
    t = "".join(c for c in t if not unicodedata.combining(c)).translate(_ALIKE)
    return "".join(c for c in t if c.isalnum())


def skeleton(text: str) -> str:
    """What a name looks like at a glance; two names with one skeleton could be taken for each other."""
    return _fold(text).replace("rn", "m").replace("vv", "w").replace("cl", "d")


def contains(name: str, others: set[str]) -> bool:
    """Whether name holds one of the others by looks: one of 4 letters or more anywhere, a shorter one only as a whole
    part (or several parts together) between hyphens."""
    parts = name.split("-")
    runs = ["".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, len(parts) + 1)]
    for form in (_fold, skeleton):                      # also unjoined: "mic-lara" must not hide "lara" in a "cl"
        whole, some = form(name), {form(r) for r in runs}
        for o in others:
            f = form(o)
            if f and (f in some or (len(f) >= 4 and f in whole)):
                return True
    return False


def people_names(data) -> set[str]:
    """The names in a people list: a plain list of names, or co's humans.json (key, aliases, handles, logins, real name).
    ValueError if anything in it is not as expected: a person must not drop out of the list unnoticed."""
    def texts(v, what: str) -> list[str]:
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError(f"people list: {what} is not a list of names")
        return v
    out: set[str] = set()
    if isinstance(data, dict):
        for key, rec in data.items():
            if key.startswith("_"):
                continue
            if not isinstance(rec, dict):
                raise ValueError(f"people list: {key!r} is not a record")
            out.add(key)
            for f in ("aliases", "slack_names", "logins"):
                if rec.get(f) is not None:
                    out.update(texts(rec[f], f"{f} of {key!r}"))
            real = rec.get("real_name") or ""
            if not isinstance(real, str):
                raise ValueError(f"people list: real_name of {key!r} is not text")
            out.update(real.split()[:1] + ["".join(real.split())])
    else:
        out.update(texts(data, "it"))
    out = {x for x in out if x.strip()}
    if not out:
        raise ValueError("people list: it is empty")
    return out


class Names:
    def __init__(self, cfg: dict | None, path: str):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.path = path                                # who bore each name last, and when that changed
        self.history: dict[str, dict] = {}
        self._broken = ""                               # why there are no names for as long as this server runs
        self._unsaved = False                           # the history changed and is not on disk yet
        self._logged = ""                               # the error last logged: once each, not once per message
        try:
            with open(path, encoding="utf-8") as f:
                self.history = {k: v for k, v in json.load(f).items() if isinstance(v, dict) and v.get("id")}
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            self._broken = f"{path}: {e!r}"             # without the history a name could move unnoticed: no names

    def people(self) -> set[str] | None:
        """The people's names; None when no list is configured. Raises if one is, and can't be read or is odd."""
        names: set[str] = set()
        have = False
        if isinstance(self.cfg.get("people"), list):
            names |= people_names(self.cfg["people"]); have = True
        if self.cfg.get("people_file"):
            with open(self.cfg["people_file"], encoding="utf-8") as f:
                names |= people_names(json.load(f))
            have = True
        return names if have else None

    def stamp(self) -> tuple:
        """Changes when the people file does (server.py keeps the table until then)."""
        try:
            st = os.stat(self.cfg["people_file"])
            return (st.st_ino, st.st_mtime_ns, st.st_size)
        except (OSError, KeyError, TypeError, ValueError):
            return ()

    def next_change(self, now: float) -> float:
        """When the next held name becomes free, else never."""
        try:
            return min((h["changed"] + HOLD for h in self.history.values() if h.get("changed") and h["changed"] + HOLD > now),
                       default=float("inf"))
        except TypeError:
            return now

    def table(self, named: list[tuple[str, str, str]], ids: set[str], fleets: set[str],
              now: float | None = None) -> tuple[dict[str, str], dict[str, str]]:
        """(names, held): 'fleet/name' -> 'fleet/id' for the names that count, and for those that count for nobody
        because they changed their bearer lately. named: (fleet, id, name from the profile); ids: every known
        'fleet/id' of the host. Never raises: on any error there are no names."""
        try:
            r = self._table(named, ids, fleets, now)
            self._logged = ""
            return r
        except Exception as e:  # noqa: BLE001
            self.failed(e)
            return {}, {}

    def failed(self, e: Exception) -> None:
        if repr(e) != self._logged:
            self._logged = repr(e)
            log.error("no display names (messages are not affected): %r", e)

    def _table(self, named, ids, fleets, now):
        people = self.people()
        if people is None:
            return {}, {}
        if self._broken:
            raise RuntimeError(f"the history of names can't be read: {self._broken}")
        now = time.time() if now is None else now
        refused = people | set(SERVICES) | set(fleets)
        id_skel: dict[str, set[str]] = {}
        for full in ids:
            id_skel.setdefault(skeleton(full.split("/", 1)[1]), set()).add(full)
        cand: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for fleet, aid, raw in named:
            name = str(raw or "").strip().lower()
            own = f"{fleet}/{aid}"
            if name == aid or not NAME.match(name):
                continue
            sk = skeleton(name)
            if not sk or contains(name, refused) or id_skel.get(sk, set()) - {own}:
                continue
            cand.setdefault((fleet, sk), []).append((name, aid))
        out, held = {}, {}
        for (fleet, _sk), bearers in cand.items():
            if len(bearers) != 1:
                continue
            name, aid = bearers[0]
            full = f"{fleet}/{name}"
            key = f"{fleet}/{_sk}"                        # by looks: a look-alike spelling is the same name
            h = self.history.get(key)
            if h is None or h["id"] != aid:
                self.history[key] = h = {"id": aid, "changed": 0 if h is None else int(now)}
                self._unsaved = True
            if h.get("changed") and now - h["changed"] < HOLD:
                held[full] = f"{fleet}/{aid}"
            else:
                out[full] = f"{fleet}/{aid}"
        if self._unsaved:                               # not on disk: the hold would be lost, so no names (it raises)
            self._save()
            self._unsaved = False
        return out, held

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.history, f)
        os.replace(tmp, self.path)
