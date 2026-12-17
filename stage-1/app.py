#!/usr/bin/env python3
"""Exposure service: stages 1-4. Python standard library only."""
import copy
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qsl, unquote

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
PKG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
NUM = r"(?:0|[1-9][0-9]{0,8})"


class ApiError(Exception):
    def __init__(self, status, code, message=""):
        self.status, self.code, self.message = status, code, message or code


def err422(msg="validation failed"):
    return ApiError(422, "validation_failed", msg)


def err404(msg="not found"):
    return ApiError(404, "not_found", msg)


def err409(code, msg=""):
    return ApiError(409, code, msg or code)


# ---------------------------------------------------------------- versions
def parse_version(eco, text):
    """Return a comparable key tuple, or None if text is not a version of eco."""
    if not isinstance(text, str) or not text or len(text) > 64:
        return None
    if eco == "plain":
        m = re.fullmatch(rf"({NUM})\.({NUM})\.({NUM})", text)
        return tuple(int(x) for x in m.groups()) if m else None
    if eco == "wren":
        m = re.fullmatch(
            rf"({NUM})\.({NUM})\.({NUM})"
            r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
            r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?", text)
        if not m:
            return None
        core = tuple(int(m.group(i)) for i in (1, 2, 3))
        pre = m.group(4)
        if pre is None:
            return (core, 1, ())
        ids = []
        for ident in pre.split("."):
            if ident.isdigit():
                if not re.fullmatch(NUM, ident):
                    return None
                ids.append((1, int(ident), ""))
            else:
                ids.append((0, 0, ident))
        return (core, 0, tuple(ids))
    if eco == "heron":
        m = re.fullmatch(
            rf"(?:({NUM})!)?({NUM}(?:\.{NUM}){{0,4}})"
            rf"(?:(a|b|rc)({NUM})|\.(post|dev)({NUM}))?", text)
        if not m:
            return None
        epoch = int(m.group(1)) if m.group(1) else 0
        rel = [int(x) for x in m.group(2).split(".")]
        rel += [0] * (5 - len(rel))
        if m.group(3):
            rank = {"a": 1, "b": 2, "rc": 3}[m.group(3)]
            num = int(m.group(4))
        elif m.group(5):
            rank = 5 if m.group(5) == "post" else 0
            num = int(m.group(6))
        else:
            rank, num = 4, 0
        return (epoch, tuple(rel), rank, num)
    if eco == "crane":
        m = re.fullmatch(r"(?:([0-9]+):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?", text)
        if not m:
            return None
        epoch_s, upstream, revision = m.group(1), m.group(2), m.group(3) or "0"
        if epoch_s is not None and not re.fullmatch(NUM, epoch_s):
            return None
        for part in (upstream, revision):
            for run in re.findall(r"[0-9]+", part):
                if len(run) > 9:
                    return None
        return (int(epoch_s) if epoch_s else 0,
                _crane_part_key(upstream), _crane_part_key(revision))
    return None


def _crane_char_rank(c):
    if c == "~":
        return 0
    if c == ".":
        return 1000
    if c == "+":
        return 1001
    return 10 + ord(c)  # letters, compared as strings


def _crane_part_key(part):
    pairs = []
    i, n = 0, len(part)
    while True:
        j = i
        while j < n and not part[j].isdigit():
            j += 1
        nondigit = part[i:j]
        k = j
        while k < n and part[k].isdigit():
            k += 1
        digit = int(part[j:k]) if k > j else 0
        # sentinel rank 1 = end of run: after ~, before any letter/./+
        pairs.append((tuple(_crane_char_rank(c) for c in nondigit) + (1,), digit))
        i = k
        if i >= n:
            break
    pairs.append(((1,), 0))  # terminator: end-of-part vs a following ~ / letter
    return tuple(pairs)


def vkey(eco, text):
    return parse_version(eco, text)


def in_range(eco, version_text, rng):
    v = vkey(eco, version_text)
    if rng.get("introduced") is not None and v < vkey(eco, rng["introduced"]):
        return False
    if rng.get("fixed") is not None and not v < vkey(eco, rng["fixed"]):
        return False
    return True


def in_any_range(eco, version_text, ranges):
    return any(in_range(eco, version_text, r) for r in ranges)


# ---------------------------------------------------------------- validation
def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def check_obj(body, required, optional=()):
    if not isinstance(body, dict):
        raise err422("body must be an object")
    keys = set(body)
    if not set(required) <= keys or not keys <= set(required) | set(optional):
        raise err422("unexpected or missing fields")


def v_day(body, field="day"):
    d = body.get(field)
    if not is_int(d) or d < 0:
        raise err422("day must be an integer >= 0")
    return d


def v_ecosystem(body):
    eco = body.get("ecosystem", "plain")
    if eco not in ECOSYSTEMS:
        raise err422("unknown ecosystem")
    return eco


def v_package_name(x):
    if not isinstance(x, str) or not PKG_RE.match(x):
        raise err422("bad package name")
    return x


def v_id(x):
    if not isinstance(x, str) or not ID_RE.match(x):
        raise err422("bad id")
    return x


def v_version(eco, x):
    if parse_version(eco, x) is None:
        raise err422("bad version")
    return x


def v_range(eco, rng):
    check_obj(rng, ("introduced", "fixed"))
    for f in ("introduced", "fixed"):
        if rng[f] is not None:
            v_version(eco, rng[f])
    if rng["introduced"] is not None and rng["fixed"] is not None:
        if not vkey(eco, rng["introduced"]) < vkey(eco, rng["fixed"]):
            raise err422("introduced must be older than fixed")
    return {"introduced": rng["introduced"], "fixed": rng["fixed"]}


def v_ranges(eco, ranges):
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
        raise err422("ranges must hold 1 to 10 ranges")
    return [v_range(eco, r) for r in ranges]


def v_criticality(x):
    if not is_int(x) or not 1 <= x <= 5:
        raise err422("criticality 1..5")
    return x


def v_windows(x):
    if (not isinstance(x, list) or not x
            or any(not is_int(w) or not 0 <= w <= 6 for w in x)
            or len(set(x)) != len(x)):
        raise err422("windows: non-empty distinct integers 0..6")
    return list(x)


def v_token_text(x):
    if not isinstance(x, str) or not x:
        raise err422("token must be a non-empty string")
    return x


# ---------------------------------------------------------------- state
def empty_state():
    return {
        "teams": {},            # team_id -> {"team_id", "token"}
        "deployments": {},      # id -> {"deployment_id","team_id","criticality","windows"}
        "feed_token": None, "scanner_token": None, "ops_token": None,
        "tokens_ever": [],
        "highest_day": 0,
        "seq": 0,
        "releases": [],         # {ecosystem,package,version,day,seq,requires,yanked}
        "advisories": {},       # id -> record with history
        "scans": [],            # {deployment_id,day,seq,packages}
        "changes": [],          # {deployment_id,day,seq,criticality?,windows?}
        "plans": {},            # str(day) -> plan
        "freezes": [],
        "acceptances": [],
        "idempotency": {},      # scope -> key -> {path,body,status,response}
        "request_days": [],     # {seq,day} of successful state-changing requests
        "as_of_floor": 0, "known_floor": 0, "scan_floor": 0,
    }


def normalize_state(raw, version):
    """Validate/normalize an imported state dict; raise ValueError if bad."""
    if not isinstance(raw, dict):
        raise ValueError("state")
    st = empty_state()
    for k in st:
        if k in raw:
            st[k] = copy.deepcopy(raw[k])
    if not isinstance(st["teams"], dict) or not isinstance(st["deployments"], dict):
        raise ValueError("teams/deployments")
    if not is_int(st["highest_day"]) or st["highest_day"] < 0:
        raise ValueError("highest_day")
    if not is_int(st["seq"]) or st["seq"] < 0:
        raise ValueError("seq")
    for t in st["teams"].values():
        if not isinstance(t, dict) or not isinstance(t.get("team_id"), str) \
                or not isinstance(t.get("token"), str):
            raise ValueError("team")
    for d in st["deployments"].values():
        if not isinstance(d, dict) or d.get("team_id") not in st["teams"] \
                or not is_int(d.get("criticality")) or not isinstance(d.get("windows"), list):
            raise ValueError("deployment")
    for f in ("feed_token", "scanner_token", "ops_token"):
        if st[f] is not None and not isinstance(st[f], str):
            raise ValueError(f)
    if not isinstance(st["tokens_ever"], list):
        raise ValueError("tokens_ever")
    # backfill tokens_ever from current tokens if absent in old documents
    for tok in [t["token"] for t in st["teams"].values()] + \
               [st["feed_token"], st["scanner_token"], st["ops_token"]]:
        if tok and tok not in st["tokens_ever"]:
            st["tokens_ever"].append(tok)
    if not isinstance(st["releases"], list) or not isinstance(st["advisories"], dict) \
            or not isinstance(st["scans"], list) or not isinstance(st["changes"], list) \
            or not isinstance(st["plans"], dict) or not isinstance(st["freezes"], list) \
            or not isinstance(st["acceptances"], list) \
            or not isinstance(st["idempotency"], dict) \
            or not isinstance(st["request_days"], list):
        raise ValueError("collections")
    for r in st["releases"]:
        if not isinstance(r, dict) or not isinstance(r.get("package"), str) \
                or not isinstance(r.get("version"), str):
            raise ValueError("release")
        r.setdefault("ecosystem", "plain")
        r.setdefault("requires", [])
        r.setdefault("yanked", False)
        r.setdefault("day", 0)
        r.setdefault("seq", 0)
        if r["ecosystem"] not in ECOSYSTEMS or parse_version(r["ecosystem"], r["version"]) is None:
            raise ValueError("release version")
    for a in st["advisories"].values():
        if not isinstance(a, dict) or not isinstance(a.get("package"), str) \
                or not isinstance(a.get("ranges"), list) or not is_int(a.get("severity")):
            raise ValueError("advisory")
        a.setdefault("ecosystem", "plain")
        a.setdefault("likelihood", 0)
        a.setdefault("published_day", 0)
        a.setdefault("exploited_day", None)
        a.setdefault("exploited_seq", None)
        a.setdefault("amended_day", None)
        a.setdefault("withdrawn_day", None)
        a.setdefault("seq", 0)
        if "history" not in a or not isinstance(a["history"], list) or not a["history"]:
            a["history"] = [{"day": a["published_day"], "seq": a["seq"],
                             "ranges": copy.deepcopy(a["ranges"]),
                             "severity": a["severity"], "withdrawn": False}]
            if a["withdrawn_day"] is not None:
                a["history"].append({"day": a["withdrawn_day"], "seq": a["seq"],
                                     "ranges": copy.deepcopy(a["ranges"]),
                                     "severity": a["severity"], "withdrawn": True})
    for s in st["scans"]:
        if not isinstance(s, dict) or not isinstance(s.get("packages"), list):
            raise ValueError("scan")
        s.setdefault("seq", 0)
        for p in s["packages"]:
            if not isinstance(p, dict):
                raise ValueError("scan package")
            p.setdefault("ecosystem", "plain")
    for c in st["changes"]:
        if not isinstance(c, dict):
            raise ValueError("change")
        c.setdefault("seq", 0)
    for f in ("as_of_floor", "known_floor", "scan_floor"):
        if not is_int(st[f]) or st[f] < 0:
            st[f] = 0
    if version < 3:
        st["as_of_floor"] = max(st["as_of_floor"], st["highest_day"])
    if version < 4:
        st["known_floor"] = max(st["known_floor"], st["highest_day"])
        st["scan_floor"] = max(st["scan_floor"], st["highest_day"])
    return st


DATA_FILE = os.environ.get("DATA_FILE") or (
    "/data/state.json" if os.path.isdir("/data") and os.access("/data", os.W_OK)
    else os.path.join(os.getcwd(), "state.json"))


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.state = empty_state()
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            if isinstance(doc, dict) and doc.get("format") == "exposure-state":
                self.state = normalize_state(doc["state"], int(doc.get("version", 4)))
        except Exception:
            pass

    def persist(self):
        doc = {"format": "exposure-state", "version": 4, "state": self.state}
        directory = os.path.dirname(os.path.abspath(DATA_FILE))
        os.makedirs(directory, exist_ok=True)
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, DATA_FILE)
        try:
            dfd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass


STORE = Store()


# ---------------------------------------------------------------- derived views
def caller_of(state, token):
    """Return (scope, kind, team_id) or None. kind: feed/scanner/ops/team."""
    if not token:
        return None
    if token == state["feed_token"]:
        return ("feed", "feed", None)
    if token == state["scanner_token"]:
        return ("scanner", "scanner", None)
    if token == state["ops_token"]:
        return ("ops", "ops", None)
    for tid, t in state["teams"].items():
        if token == t["token"]:
            return (f"team:{tid}", "team", tid)
    return None


def release_index(state):
    """(eco, package) -> list of releases sorted by version; and lookup by equivalence."""
    by_pkg = {}
    for r in state["releases"]:
        by_pkg.setdefault((r["ecosystem"], r["package"]), []).append(r)
    for lst in by_pkg.values():
        lst.sort(key=lambda r: vkey(r["ecosystem"], r["version"]))
    return by_pkg


def find_release(state, eco, package, version_text):
    vk = vkey(eco, version_text)
    for r in state["releases"]:
        if r["ecosystem"] == eco and r["package"] == package \
                and vkey(eco, r["version"]) == vk:
            return r
    return None


def deployment_at(state, dep_id, read_day, cutoff=None):
    """Deployment record fields as of end of read_day (seq < cutoff if given)."""
    base = state["deployments"][dep_id]
    crit, windows = base["criticality"], list(base["windows"])
    best = None
    for c in state["changes"]:
        if c["deployment_id"] != dep_id or c["day"] > read_day:
            continue
        if cutoff is not None and c.get("seq", 0) >= cutoff:
            continue
        if best is None or (c["day"], c.get("seq", 0)) >= (best["day"], best.get("seq", 0)):
            # apply in order below; collect instead
            pass
    applicable = [c for c in state["changes"]
                  if c["deployment_id"] == dep_id and c["day"] <= read_day
                  and (cutoff is None or c.get("seq", 0) < cutoff)]
    for c in sorted(applicable, key=lambda c: (c["day"], c.get("seq", 0))):
        if "criticality" in c:
            crit = c["criticality"]
        if "windows" in c:
            windows = list(c["windows"])
    scans = [s for s in state["scans"]
             if s["deployment_id"] == dep_id and s["day"] <= read_day
             and (cutoff is None or s.get("seq", 0) < cutoff)]
    packages, last_scan_day = [], None
    if scans:
        latest = max(scans, key=lambda s: (s["day"], s.get("seq", 0)))
        packages = sorted((dict(p) for p in latest["packages"]),
                          key=lambda p: (p["ecosystem"], p["package"]))
        last_scan_day = latest["day"]
    return {"deployment_id": dep_id, "team_id": base["team_id"],
            "criticality": crit, "windows": windows,
            "packages": packages, "last_scan_day": last_scan_day}


def advisory_at(adv, read_day, cutoff=None):
    """(ranges, severity) at read_day, or None if not published / withdrawn then."""
    entries = [h for h in adv["history"] if h["day"] <= read_day
               and (cutoff is None or h.get("seq", 0) < cutoff)]
    if not entries:
        return None
    last = max(entries, key=lambda h: (h["day"], h.get("seq", 0)))
    if last.get("withdrawn"):
        return None
    return last["ranges"], last["severity"]


def advisory_record(adv):
    return {"advisory_id": adv["advisory_id"], "ecosystem": adv["ecosystem"],
            "package": adv["package"], "ranges": copy.deepcopy(adv["ranges"]),
            "severity": adv["severity"], "likelihood": adv["likelihood"],
            "published_day": adv["published_day"],
            "exploited_day": adv["exploited_day"],
            "amended_day": adv["amended_day"],
            "withdrawn_day": adv["withdrawn_day"]}


def release_record(r):
    return {"ecosystem": r["ecosystem"], "package": r["package"],
            "version": r["version"], "day": r["day"],
            "requires": copy.deepcopy(r.get("requires", []))}


def fix_by_offset(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def compute_via(state, eco, package, packages):
    """Top-level packages (same ecosystem) reaching `package` via requires."""
    running = {p["package"]: p["version"] for p in packages if p["ecosystem"] == eco}
    if package not in running:
        return []
    edges = {}
    required_by_other = set()
    for name, ver in running.items():
        rel = find_release(state, eco, name, ver)
        reqs = [q["package"] for q in (rel.get("requires", []) if rel else [])
                if q["package"] in running]
        edges[name] = reqs
        required_by_other.update(reqs)
    via = []
    for top in running:
        if top in required_by_other:
            continue
        seen, stack = set(), [top]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(edges.get(cur, []))
        if package in seen:
            via.append(top)
    return sorted(via)


def compute_exposures(state, read_day, cutoff=None):
    """Open exposures at end of read_day. Internal fields prefixed with _."""
    out = []
    dep_views = {did: deployment_at(state, did, read_day, cutoff)
                 for did in state["deployments"]}
    # scans per deployment, for opened_day timelines
    scans_by_dep = {}
    for s in state["scans"]:
        if s["day"] <= read_day and (cutoff is None or s.get("seq", 0) < cutoff):
            scans_by_dep.setdefault(s["deployment_id"], []).append(s)
    for adv in state["advisories"].values():
        at = advisory_at(adv, read_day, cutoff)
        if at is None:
            continue
        ranges, severity = at
        eco, pkg = adv["ecosystem"], adv["package"]
        exploited = adv["exploited_day"] is not None \
            and adv["exploited_day"] <= read_day \
            and (cutoff is None or (adv.get("exploited_seq") or 0) < cutoff)
        for did, view in dep_views.items():
            running = {p["package"]: p["version"] for p in view["packages"]
                       if p["ecosystem"] == eco}
            if pkg not in running or not in_any_range(eco, running[pkg], ranges):
                continue
            # timeline of (day, seq) moments: scans of this dep + advisory history
            moments = []
            for s in scans_by_dep.get(did, []):
                ver = None
                for p in s["packages"]:
                    if p["ecosystem"] == eco and p["package"] == pkg:
                        ver = p["version"]
                moments.append((s["day"], s.get("seq", 0), "scan", ver))
            for h in adv["history"]:
                if h["day"] <= read_day and (cutoff is None or h.get("seq", 0) < cutoff):
                    moments.append((h["day"], h.get("seq", 0), "adv",
                                    None if h.get("withdrawn") else h["ranges"]))
            moments.sort(key=lambda m: (m[0], m[1]))
            cur_ver, cur_ranges, holds, opened = None, None, False, None
            for day, _seq, kind, data in moments:
                if kind == "scan":
                    cur_ver = data
                else:
                    cur_ranges = data
                now = cur_ver is not None and cur_ranges is not None \
                    and in_any_range(eco, cur_ver, cur_ranges)
                if now and not holds:
                    opened = day
                holds = now
            if not holds or opened is None:
                continue
            fix_by = opened + fix_by_offset(severity)
            accepted_until = None
            for acc in state["acceptances"]:
                if acc["deployment_id"] == did and acc["advisory_id"] == adv["advisory_id"] \
                        and acc["from"] <= read_day <= acc["until"] \
                        and (cutoff is None or acc.get("seq", 0) < cutoff):
                    accepted_until = acc["until"] if accepted_until is None \
                        else max(accepted_until, acc["until"])
            out.append({
                "deployment_id": did, "advisory_id": adv["advisory_id"],
                "ecosystem": eco, "package": pkg, "version": running[pkg],
                "via": compute_via(state, eco, pkg, view["packages"]),
                "opened_day": opened, "fix_by": fix_by,
                "exploited": exploited,
                "overdue": read_day > fix_by and accepted_until is None,
                "accepted_until": accepted_until,
                "_severity": severity, "_ranges": ranges,
                "_criticality": view["criticality"],
                "_exploited_day": adv["exploited_day"] if exploited else None,
            })
    out.sort(key=lambda e: (e["deployment_id"], e["advisory_id"]))
    return out


def public_exposure(e):
    return {k: v for k, v in e.items() if not k.startswith("_")}


def exposure_weight(e, day):
    if e["accepted_until"] is not None:
        return 0
    w = e["_criticality"] * e["_severity"]
    if e["_exploited_day"] is not None and e["_exploited_day"] <= day:
        w *= 10
    if day > e["fix_by"]:
        w *= 5
    return w


def known_cutoff(state, known):
    for rd in sorted(state["request_days"], key=lambda r: r["seq"]):
        if rd["day"] > known:
            return rd["seq"]
    return None


# ---------------------------------------------------------------- plans
class Planner:
    def __init__(self, state, day, slots):
        self.state, self.day, self.slots = state, day, slots
        self.deadline = time.monotonic() + 0.75
        self.by_pkg = release_index(state)
        self.exposures = compute_exposures(state, day)
        self.frozen = {f["deployment_id"] for f in state["freezes"]
                       if f["from"] <= day <= f["until"]}
        self.views = {did: deployment_at(state, did, state["highest_day"])
                      for did in state["deployments"]}
        self.eligible = {did for did, v in self.views.items()
                         if day % 7 in v["windows"] and did not in self.frozen}
        self.running = {}   # did -> {(eco,pkg): version}
        for did, v in self.views.items():
            self.running[did] = {(p["ecosystem"], p["package"]): p["version"]
                                 for p in v["packages"]}
        # relevant exposures: eligible deployment, not accepted on plan day
        self.relevant = [e for e in self.exposures
                         if e["deployment_id"] in self.eligible
                         and e["accepted_until"] is None]
        for e in self.relevant:
            e["_weight"] = exposure_weight(e, day)
        self.assignment = {did: {} for did in self.views}  # did -> {(eco,pkg): version}
        self._rule3_cache = {}
        self._cand_cache = {}

    # -- slot accounting
    def slot_cost(self, assignment=None):
        assignment = self.assignment if assignment is None else assignment
        cost, groups = 0, set()
        for did, pkgs in assignment.items():
            for (eco, pkg), ver in pkgs.items():
                if eco == "plain":
                    cost += 1
                else:
                    groups.add((eco, pkg, vkey(eco, ver)))
        return cost + len(groups)

    def added_cost(self, additions):
        """additions: list of (did, eco, pkg, version). Extra slots vs current plan."""
        cur_groups = {(eco, pkg, vkey(eco, ver))
                      for pkgs in self.assignment.values()
                      for (eco, pkg), ver in pkgs.items() if eco != "plain"}
        cost, new_groups = 0, set()
        for _did, eco, pkg, ver in additions:
            if eco == "plain":
                cost += 1
            else:
                g = (eco, pkg, vkey(eco, ver))
                if g not in cur_groups and g not in new_groups:
                    new_groups.add(g)
                    cost += 1
        return cost

    def remaining(self):
        return self.slots - self.slot_cost()

    # -- releases / requirements
    def newer_releases(self, eco, pkg, current_version):
        cur = vkey(eco, current_version)
        return [r for r in self.by_pkg.get((eco, pkg), [])
                if not r.get("yanked") and vkey(eco, r["version"]) > cur]

    def requires_of(self, eco, pkg, version):
        rel = find_release(self.state, eco, pkg, version)
        return rel.get("requires", []) if rel else []

    def rule3_ok(self, did, assign):
        """assign: full assignment dict for this deployment. Dependency rule."""
        key = (did, tuple(sorted(assign.items())))
        if key in self._rule3_cache:
            return self._rule3_cache[key]
        ok = self._rule3_ok(did, assign)
        self._rule3_cache[key] = ok
        return ok

    def _rule3_ok(self, did, assign):
        running = self.running[did]
        final = dict(running)
        final.update(assign)
        for (eco, pkg), ver in assign.items():
            for req in self.requires_of(eco, pkg, ver):
                q = (eco, req["package"])
                if q not in final or not in_range(eco, final[q], req["range"]):
                    return False
        for (eco, pkg), ver in running.items():
            if (eco, pkg) in assign:
                continue
            for req in self.requires_of(eco, pkg, ver):
                q = (eco, req["package"])
                if q in assign and not in_range(eco, final[q], req["range"]):
                    return False
        return True

    def is_closed(self, e):
        ver = self.assignment[e["deployment_id"]].get((e["ecosystem"], e["package"]))
        return ver is not None and not in_any_range(e["ecosystem"], ver, e["_ranges"])

    def open_relevant(self):
        return [e for e in self.relevant if not self.is_closed(e)]

    # -- candidate versions closing exposures of one dep/package
    def candidates(self, did, eco, pkg):
        """{version: [exposures closed]} oldest-closing-per-advisory + oldest closing all."""
        key = (did, eco, pkg)
        if key in self._cand_cache:
            return self._cand_cache[key]
        exps = [e for e in self.relevant if e["deployment_id"] == did
                and e["ecosystem"] == eco and e["package"] == pkg]
        result = {}
        if exps:
            newer = self.newer_releases(eco, pkg, self.running[did][(eco, pkg)])
            chosen = {}
            for e in exps:
                for r in newer:
                    if not in_any_range(eco, r["version"], e["_ranges"]):
                        chosen[r["version"]] = r
                        break
            for r in newer:  # oldest closing every exposure on this package
                if all(not in_any_range(eco, r["version"], e["_ranges"]) for e in exps):
                    chosen[r["version"]] = r
                    break
            # versions already forming a slot group for this package
            for pkgs in self.assignment.values():
                ver = pkgs.get((eco, pkg))
                if ver and vkey(eco, ver) > vkey(eco, self.running[did][(eco, pkg)]):
                    rel = find_release(self.state, eco, pkg, ver)
                    if rel and not rel.get("yanked"):
                        chosen[rel["version"]] = rel
            for ver in chosen:
                closed = [e for e in exps
                          if not in_any_range(eco, ver, e["_ranges"])]
                if closed:
                    result[ver] = closed
        self._cand_cache[key] = result
        return result

    def greedy_step(self):
        """Add the best bundle/single by weight per slot. True if something added."""
        # candidate actions keyed by (eco,pkg,version); plain handled per deployment
        actions = {}
        dep_pkg_best = {}
        open_ids = {id(e) for e in self.open_relevant()}
        # first pass: best alternative weight per dep/package
        per_dep = []
        for e in self.open_relevant():
            did, eco, pkg = e["deployment_id"], e["ecosystem"], e["package"]
            if (eco, pkg) in self.assignment[did]:
                continue
            if (did, eco, pkg) in dep_pkg_best:
                continue
            cands = self.candidates(did, eco, pkg)
            weights = {ver: sum(x["_weight"] for x in closed if id(x) in open_ids)
                       for ver, closed in cands.items()}
            dep_pkg_best[(did, eco, pkg)] = max(weights.values(), default=0)
            per_dep.append((did, eco, pkg, cands, weights))
        for did, eco, pkg, cands, weights in per_dep:
            for ver, closed in cands.items():
                w = weights[ver]
                if w <= 0:
                    continue
                # skip dep in a bundle if another version closes far more for it
                if w < 0.5 * dep_pkg_best[(did, eco, pkg)]:
                    continue
                trial = dict(self.assignment[did])
                trial[(eco, pkg)] = ver
                if not self.rule3_ok(did, trial):
                    continue
                akey = (eco, pkg, ver) if eco != "plain" else (eco, pkg, ver, did)
                act = actions.setdefault(akey, {"additions": [], "weight": 0})
                act["additions"].append((did, eco, pkg, ver))
                act["weight"] += w
        best, best_rank = None, None
        for act in actions.values():
            cost = self.added_cost(act["additions"])
            if cost > self.remaining():
                continue
            rank = (act["weight"] / cost if cost else float("inf"),
                    act["weight"], -cost)
            if best_rank is None or rank > best_rank:
                best, best_rank = act, rank
        if best is None:
            return False
        for did, eco, pkg, ver in best["additions"]:
            self.assignment[did][(eco, pkg)] = ver
        self._cand_cache.clear()  # group versions changed
        return True

    # -- set search for one exposure (dependency rule 4)
    def set_search(self, target, node_budget=4000):
        did, eco, pkg = target["deployment_id"], target["ecosystem"], target["package"]
        if (eco, pkg) in self.assignment[did]:
            return None  # already upgraded but not closing (checked by caller)
        remaining = self.remaining()
        base = dict(self.assignment[did])
        nodes = [0]
        best = [None]  # (added_cost, n_additions, additions dict)

        def additions_cost(assign):
            adds = [(did, e2, p2, v2) for (e2, p2), v2 in assign.items()
                    if (e2, p2) not in base]
            return self.added_cost(adds), adds

        def options_for(key, must_ranges, must_close_ranges, fix_req=None):
            e2, p2 = key
            running_ver = self.running[did].get(key)
            if running_ver is None:
                return []
            opts, seen_sig = [], {}
            for r in self.newer_releases(e2, p2, running_ver):
                ver = r["version"]
                if any(not in_range(e2, ver, rng) for rng in must_ranges):
                    continue
                if must_close_ranges is not None and \
                        in_any_range(e2, ver, must_close_ranges):
                    continue
                if fix_req is not None:
                    q_eco, q_pkg, q_ver = fix_req
                    bad = any(req["package"] == q_pkg
                              and not in_range(e2, q_ver, req["range"])
                              for req in r.get("requires", []))
                    if bad:
                        continue
                sig = json.dumps(r.get("requires", []), sort_keys=True)
                in_group = e2 != "plain" and any(
                    pkgs.get(key) is not None
                    and vkey(e2, pkgs[key]) == vkey(e2, ver)
                    for pkgs in self.assignment.values())
                count = seen_sig.get(sig, 0)
                if count >= 3 and not in_group:
                    continue
                seen_sig[sig] = count + 1
                opts.append((0 if in_group else 1, ver))
                if len(opts) >= 16:
                    break
            opts.sort(key=lambda t: (t[0], vkey(e2, t[1])))
            return [ver for _c, ver in opts]

        def search(assign):
            nodes[0] += 1
            if nodes[0] > node_budget or time.monotonic() > self.deadline:
                return
            cost, adds = additions_cost(assign)
            if cost > remaining:
                return
            if best[0] is not None and (cost, len(adds)) >= (best[0][0], best[0][1]):
                # still may need to explore equal-cost completions only if incomplete;
                # a completion adds >=0 cost, so prune when already at best and
                # this assign is not itself a valid completion (checked below).
                pass
            running = self.running[did]
            final = dict(running)
            final.update(assign)
            # target package must be assigned a closing version
            if (eco, pkg) not in assign:
                for ver in options_for((eco, pkg), [], target["_ranges"]):
                    nxt = dict(assign)
                    nxt[(eco, pkg)] = ver
                    search(nxt)
                    if best[0] is not None and best[0][0] == 0:
                        return
                return
            if in_any_range(eco, assign[(eco, pkg)], target["_ranges"]):
                return
            # collect first violation
            violation = None
            for (e2, p2), ver in assign.items():
                for req in self.requires_of(e2, p2, ver):
                    q = (e2, req["package"])
                    if q not in final:
                        return  # this version can never work
                    if q in assign:
                        if not in_range(e2, final[q], req["range"]):
                            return  # conflict between assigned versions
                    elif not in_range(e2, final[q], req["range"]):
                        violation = ("range", q, req["range"])
                        break
                if violation:
                    break
            if violation is None:
                for (e2, p2), ver in running.items():
                    if (e2, p2) in assign:
                        continue
                    for req in self.requires_of(e2, p2, ver):
                        q = (e2, req["package"])
                        if q in assign and not in_range(e2, final[q], req["range"]):
                            violation = ("requirer", (e2, p2), q, final[q])
                            break
                    if violation:
                        break
            if violation is None:
                if best[0] is None or (cost, len(adds)) < (best[0][0], best[0][1]):
                    best[0] = (cost, len(adds),
                               {k: v for k, v in assign.items() if k not in base})
                return
            if best[0] is not None and cost >= best[0][0] and len(adds) >= best[0][1]:
                return
            if violation[0] == "range":
                _t, q, rng = violation
                # all ranges imposed on q by assigned requirers
                ranges = [req["range"] for (e2, p2), ver in assign.items()
                          for req in self.requires_of(e2, p2, ver)
                          if (e2, req["package"]) == q]
                close = target["_ranges"] if q == (eco, pkg) else None
                for ver in options_for(q, ranges, close):
                    nxt = dict(assign)
                    nxt[q] = ver
                    search(nxt)
            else:
                _t, s_key, q, q_ver = violation
                for ver in options_for(s_key, [], None,
                                       fix_req=(q[0], q[1], q_ver)):
                    nxt = dict(assign)
                    nxt[s_key] = ver
                    search(nxt)

        search(dict(base))
        return best[0][2] if best[0] else None

    def build(self):
        while True:
            while self.greedy_step():
                pass
            # set phase: first (heaviest) exposure a set can close
            added = False
            for e in sorted(self.open_relevant(),
                            key=lambda x: (-x["_weight"], x["deployment_id"],
                                           x["advisory_id"])):
                if time.monotonic() > self.deadline:
                    break
                if self.remaining() <= 0:
                    # only zero-cost sets can still help: target group must exist
                    eco, pkg = e["ecosystem"], e["package"]
                    if eco == "plain" or not any(
                            (eco, pkg) in pkgs for pkgs in self.assignment.values()):
                        continue
                found = self.set_search(e)
                if found:
                    for (eco, pkg), ver in found.items():
                        self.assignment[e["deployment_id"]][(eco, pkg)] = ver
                    self._cand_cache.clear()
                    added = True
                    break
            if not added:
                break
        upgrades = [{"deployment_id": did, "ecosystem": eco, "package": pkg,
                     "version": ver}
                    for did, pkgs in self.assignment.items()
                    for (eco, pkg), ver in pkgs.items()]
        upgrades.sort(key=lambda u: (u["deployment_id"], u["ecosystem"], u["package"]))
        return {"day": self.day, "slots": self.slots, "upgrades": upgrades}


def build_plan(state, day, slots):
    return Planner(state, day, slots).build()


# ---------------------------------------------------------------- HTTP layer
DASHBOARD = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Exposure dashboard</title></head>
<body>
<h1>Exposure</h1>
<label>Ops token <input type="text" data-testid="dashboard-token"></label>
<button type="button" data-testid="dashboard-open">Open</button>
<button type="button" data-testid="dashboard-refresh">Refresh</button>
<div data-testid="dashboard-error" hidden></div>
<label>Ecosystem
<select data-testid="exposures-ecosystem">
<option value="">All ecosystems</option>
<option value="plain">plain</option>
<option value="wren">wren</option>
<option value="heron">heron</option>
<option value="crane">crane</option>
</select></label>
<div id="fleet" hidden>
<div>Day <span data-testid="summary-day"></span></div>
<div>Open exposures <span data-testid="summary-open-exposures"></span></div>
<div>Overdue <span data-testid="summary-overdue"></span></div>
<div>Exploited open <span data-testid="summary-exploited-open"></span></div>
<div>Risk <span data-testid="summary-risk"></span></div>
<div data-testid="exposures"></div>
</div>
<script>
const $ = id => document.querySelector('[data-testid="' + id + '"]');
let opened = false;
async function load() {
  const token = $('dashboard-token').value;
  const eco = $('exposures-ecosystem').value;
  const headers = {'Authorization': 'Bearer ' + token};
  try {
    const sRes = await fetch('/summary', {headers});
    if (!sRes.ok) throw new Error('summary ' + sRes.status);
    const summary = await sRes.json();
    const q = '/exposures?limit=50' + (eco ? '&ecosystem=' + encodeURIComponent(eco) : '');
    const eRes = await fetch(q, {headers});
    if (!eRes.ok) throw new Error('exposures ' + eRes.status);
    const data = await eRes.json();
    $('dashboard-error').hidden = true;
    $('dashboard-error').textContent = '';
    $('summary-day').textContent = String(summary.day);
    $('summary-open-exposures').textContent = String(summary.open_exposures);
    $('summary-overdue').textContent = String(summary.overdue);
    $('summary-exploited-open').textContent = String(summary.exploited_open);
    $('summary-risk').textContent = String(summary.risk);
    const box = $('exposures');
    box.textContent = '';
    for (const e of data.exposures) {
      const row = document.createElement('div');
      row.setAttribute('data-testid', 'exposure-' + e.deployment_id + '/' + e.advisory_id);
      const mk = (suffix, text) => {
        const s = document.createElement('span');
        s.setAttribute('data-testid',
          'exposure-' + e.deployment_id + '/' + e.advisory_id + suffix);
        s.textContent = text;
        row.appendChild(s);
        row.appendChild(document.createTextNode(' '));
      };
      mk('-package', e.ecosystem + ' ' + e.package);
      mk('-version', e.version);
      mk('-due', String(e.fix_by));
      mk('-state', e.exploited ? 'exploited' : (e.overdue ? 'overdue' : 'open'));
      box.appendChild(row);
    }
    document.getElementById('fleet').hidden = false;
    opened = true;
  } catch (err) {
    opened = false;
    document.getElementById('fleet').hidden = true;
    $('exposures').textContent = '';
    const box = $('dashboard-error');
    box.textContent = 'Could not read the fleet: check the ops token.';
    box.hidden = false;
  }
}
$('dashboard-open').addEventListener('click', load);
$('dashboard-refresh').addEventListener('click', load);
$('exposures-ecosystem').addEventListener('change', () => { if (opened) load(); });
</script>
</body></html>
"""


def parse_body(raw):
    try:
        body = json.loads(raw.decode("utf-8")) if raw else None
    except Exception:
        raise err422("malformed body")
    if not isinstance(body, dict):
        raise err422("body must be an object")
    return body


def parse_query(qs, allowed):
    params = {}
    for k, v in parse_qsl(qs, keep_blank_values=True):
        if k not in allowed or k in params:
            raise err422("unknown or repeated query parameter")
        params[k] = v
    return params


def query_int(params, name):
    raw = params[name]
    if not re.fullmatch(r"-?[0-9]+", raw):
        raise err422(f"{name} must be an integer")
    return int(raw)


class Service:
    def __init__(self, store):
        self.store = store
        self.state = store.state

    # -- auth helpers
    def auth(self, headers, kinds):
        token = None
        authz = headers.get("authorization", "")
        if authz.startswith("Bearer "):
            token = authz[7:]
        caller = caller_of(self.state, token) if token else None
        if caller is None:
            raise ApiError(401, "unauthenticated", "missing or unknown token")
        if caller[1] not in kinds:
            raise ApiError(403, "forbidden", "caller may not make this call")
        return caller

    def stale(self, day):
        if day < self.state["highest_day"]:
            raise err409("stale_time", "day is before the highest accepted day")

    def idempotent(self, caller, path, body, headers, day, execute):
        """execute(seq) -> (status, obj); may raise ApiError (stale/state)."""
        key = headers.get("idempotency-key")
        if key is None or not 1 <= len(key) <= 200:
            raise err422("Idempotency-Key header of 1 to 200 characters required")
        scope = caller[0]
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        bucket = self.state["idempotency"].setdefault(scope, {})
        if key in bucket:
            rec = bucket[key]
            if rec["path"] != path or rec["body"] != canonical:
                raise err409("idempotency_key_reuse",
                             "key already used with a different request")
            return rec["status"], copy.deepcopy(rec["response"])
        seq = self.state["seq"] + 1
        try:
            status, obj = execute(seq)
        except ApiError as e:
            obj = {"error": {"code": e.code, "message": e.message}}
            bucket[key] = {"path": path, "body": canonical,
                           "status": e.status, "response": copy.deepcopy(obj)}
            self.store.persist()
            return e.status, obj
        self.state["seq"] = seq
        self.state["highest_day"] = max(self.state["highest_day"], day)
        self.state["request_days"].append({"seq": seq, "day": day})
        bucket[key] = {"path": path, "body": canonical,
                       "status": status, "response": copy.deepcopy(obj)}
        self.store.persist()
        return status, obj

    # -- routing
    def dispatch(self, method, raw_path, qs, headers, raw_body):
        segments = [unquote(s) for s in raw_path.split("/") if s != ""]
        path = "/" + "/".join(segments)
        if method == "GET" and segments == ["health"]:
            return 200, {"status": "ok"}
        if method == "GET" and segments == ["dashboard"]:
            return 200, ("text/html; charset=utf-8", DASHBOARD)
        if segments[:1] == ["_test"]:
            return self.test_endpoints(method, segments, raw_body)
        routes = {
            ("POST", ("tokens",)): self.post_tokens,
            ("POST", ("releases",)): self.post_releases,
            ("POST", ("advisories",)): self.post_advisories,
            ("POST", ("plans",)): self.post_plans,
            ("POST", ("yanks",)): self.post_yanks,
            ("POST", ("freezes",)): self.post_freezes,
            ("POST", ("acceptances",)): self.post_acceptances,
            ("GET", ("exposures",)): self.get_exposures,
            ("GET", ("summary",)): self.get_summary,
        }
        handler = routes.get((method, tuple(segments)))
        if handler:
            return handler(path, qs, headers, raw_body)
        if len(segments) == 2 and segments[0] == "advisories" and method == "GET":
            return self.get_advisory(segments[1], qs, headers)
        if len(segments) == 3 and segments[0] == "advisories" and method == "POST" \
                and segments[2] in ("exploited", "amendments", "withdrawal"):
            return self.post_advisory_action(segments[1], segments[2], path,
                                             headers, raw_body)
        if len(segments) == 2 and segments[0] == "deployments" and method == "GET":
            return self.get_deployment(segments[1], qs, headers)
        if len(segments) == 3 and segments[0] == "deployments" and method == "POST" \
                and segments[2] in ("scans", "changes"):
            return self.post_deployment_action(segments[1], segments[2], path,
                                               headers, raw_body)
        raise err404("unknown route")

    def test_endpoints(self, method, segments, raw_body):
        if method == "POST" and segments == ["_test", "reset"]:
            body = parse_body(raw_body)
            check_obj(body, ("teams", "deployments", "feed_token",
                             "scanner_token", "ops_token"))
            teams, tokens = {}, []
            if not isinstance(body["teams"], list) \
                    or not isinstance(body["deployments"], list):
                raise err422("teams and deployments must be lists")
            for t in body["teams"]:
                check_obj(t, ("team_id", "token"))
                v_id(t["team_id"])
                v_token_text(t["token"])
                if t["team_id"] in teams:
                    raise err422("duplicate team_id")
                teams[t["team_id"]] = {"team_id": t["team_id"], "token": t["token"]}
                tokens.append(t["token"])
            deployments = {}
            for d in body["deployments"]:
                check_obj(d, ("deployment_id", "team_id", "criticality", "windows"))
                v_id(d["deployment_id"])
                if d["team_id"] not in teams:
                    raise err422("deployment team_id is not a listed team")
                v_criticality(d["criticality"])
                v_windows(d["windows"])
                if d["deployment_id"] in deployments:
                    raise err422("duplicate deployment_id")
                deployments[d["deployment_id"]] = {
                    "deployment_id": d["deployment_id"], "team_id": d["team_id"],
                    "criticality": d["criticality"], "windows": list(d["windows"])}
            for f in ("feed_token", "scanner_token", "ops_token"):
                v_token_text(body[f])
                tokens.append(body[f])
            if len(set(tokens)) != len(tokens):
                raise err422("tokens must be unique")
            st = empty_state()
            st["teams"], st["deployments"] = teams, deployments
            st["feed_token"] = body["feed_token"]
            st["scanner_token"] = body["scanner_token"]
            st["ops_token"] = body["ops_token"]
            st["tokens_ever"] = tokens
            self.store.state = st
            self.state = st
            self.store.persist()
            return 204, None
        if method == "GET" and segments == ["_test", "export"]:
            return 200, {"format": "exposure-state", "version": 4,
                         "state": copy.deepcopy(self.state)}
        if method == "POST" and segments == ["_test", "import"]:
            body = parse_body(raw_body)
            if set(body) - {"format", "version", "state"} \
                    or body.get("format") != "exposure-state" \
                    or "state" not in body:
                raise err422("not an exported document")
            version = body.get("version", 1)
            if not is_int(version) or not 1 <= version <= 4:
                raise err422("unknown document version")
            try:
                st = normalize_state(body["state"], version)
            except Exception:
                raise err422("invalid exported document")
            self.store.state = st
            self.state = st
            self.store.persist()
            return 204, None
        raise err404("unknown route")

    # -- POST endpoints
    def post_tokens(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("ops",))
        body = parse_body(raw_body)
        check_obj(body, ("token", "day"),
                  ("team_id", "role", "feed", "scanner"))
        selectors = [k for k in ("team_id", "role", "feed", "scanner") if k in body]
        if len(selectors) != 1:
            raise err422("name exactly one of team_id, role, feed or scanner")
        day = v_day(body)
        token = v_token_text(body["token"])
        sel = selectors[0]
        if sel == "team_id":
            v_id(body["team_id"])
        elif sel == "role":
            if body["role"] not in ("feed", "scanner"):
                raise err422("role must be feed or scanner")
        elif body[sel] is not True:
            raise err422(f"{sel} must be true")

        def execute(seq):
            self.stale(day)
            if sel == "team_id" and body["team_id"] not in self.state["teams"]:
                raise err404("unknown team")
            if token in self.state["tokens_ever"]:
                raise err409("token_taken", "token already held")
            if sel == "team_id":
                self.state["teams"][body["team_id"]]["token"] = token
                shown = {"team_id": body["team_id"], "day": day}
            elif sel == "role":
                self.state[body["role"] + "_token"] = token
                shown = {"role": body["role"], "day": day}
            else:
                self.state[sel + "_token"] = token
                shown = {sel: True, "day": day}
            self.state["tokens_ever"].append(token)
            return 200, {"token": shown}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_releases(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("feed",))
        body = parse_body(raw_body)
        check_obj(body, ("package", "version", "day"), ("ecosystem", "requires"))
        eco = v_ecosystem(body)
        pkg = v_package_name(body["package"])
        ver = v_version(eco, body["version"])
        day = v_day(body)
        requires = body.get("requires", [])
        if not isinstance(requires, list) or len(requires) > 10:
            raise err422("requires: list of up to 10")
        seen, norm_reqs = set(), []
        for req in requires:
            check_obj(req, ("package", "range"))
            rp = v_package_name(req["package"])
            if rp == pkg or rp in seen:
                raise err422("requirement package repeated or own package")
            seen.add(rp)
            norm_reqs.append({"package": rp, "range": v_range(eco, req["range"])})

        def execute(seq):
            self.stale(day)
            if find_release(self.state, eco, pkg, ver) is not None:
                raise err409("already_released", "package version already released")
            rel = {"ecosystem": eco, "package": pkg, "version": ver, "day": day,
                   "seq": seq, "requires": norm_reqs, "yanked": False}
            self.state["releases"].append(rel)
            return 201, {"release": release_record(rel)}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_advisories(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("feed",))
        body = parse_body(raw_body)
        check_obj(body, ("advisory_id", "package", "ranges", "severity",
                         "likelihood", "day"), ("ecosystem",))
        eco = v_ecosystem(body)
        aid = v_id(body["advisory_id"])
        pkg = v_package_name(body["package"])
        ranges = v_ranges(eco, body["ranges"])
        if not is_int(body["severity"]) or not 0 <= body["severity"] <= 100:
            raise err422("severity 0..100")
        if not is_int(body["likelihood"]) or not 0 <= body["likelihood"] <= 1000:
            raise err422("likelihood 0..1000")
        day = v_day(body)

        def execute(seq):
            self.stale(day)
            if aid in self.state["advisories"]:
                raise err409("already_exists", "advisory_id already known")
            adv = {"advisory_id": aid, "ecosystem": eco, "package": pkg,
                   "ranges": ranges, "severity": body["severity"],
                   "likelihood": body["likelihood"], "published_day": day,
                   "exploited_day": None, "exploited_seq": None,
                   "amended_day": None, "withdrawn_day": None, "seq": seq,
                   "history": [{"day": day, "seq": seq,
                                "ranges": copy.deepcopy(ranges),
                                "severity": body["severity"], "withdrawn": False}]}
            self.state["advisories"][aid] = adv
            return 201, {"advisory": advisory_record(adv)}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_advisory_action(self, aid, action, path, headers, raw_body):
        caller = self.auth(headers, ("feed",))
        adv = self.state["advisories"].get(aid)
        if adv is None:
            raise err404("unknown advisory")
        body = parse_body(raw_body)
        if action == "exploited":
            check_obj(body, ("day",), ("since",))
            day = v_day(body)
            since = body.get("since")
            if since is not None and (not is_int(since) or not 0 <= since <= day):
                raise err422("since must be an integer from 0 to day")
        elif action == "amendments":
            check_obj(body, ("day",), ("ranges", "severity"))
            if "ranges" not in body and "severity" not in body:
                raise err422("amendment needs ranges or severity")
            day = v_day(body)
            ranges = v_ranges(adv["ecosystem"], body["ranges"]) \
                if "ranges" in body else None
            if "severity" in body and (not is_int(body["severity"])
                                       or not 0 <= body["severity"] <= 100):
                raise err422("severity 0..100")
        else:  # withdrawal
            check_obj(body, ("day",))
            day = v_day(body)

        def execute(seq):
            self.stale(day)
            if adv["withdrawn_day"] is not None:
                raise err409("withdrawn", "advisory is withdrawn")
            if action == "exploited":
                if adv["exploited_day"] is not None:
                    raise err409("already_exploited", "already flagged")
                eff = since if since is not None else day
                if eff < adv["published_day"]:
                    raise err409("before_publication",
                                 "since is before publication")
                adv["exploited_day"] = eff
                adv["exploited_seq"] = seq
            elif action == "amendments":
                if ranges is not None:
                    adv["ranges"] = ranges
                if "severity" in body:
                    adv["severity"] = body["severity"]
                adv["amended_day"] = day
                adv["history"].append(
                    {"day": day, "seq": seq,
                     "ranges": copy.deepcopy(adv["ranges"]),
                     "severity": adv["severity"], "withdrawn": False})
            else:
                adv["withdrawn_day"] = day
                adv["history"].append(
                    {"day": day, "seq": seq,
                     "ranges": copy.deepcopy(adv["ranges"]),
                     "severity": adv["severity"], "withdrawn": True})
            return 200, {"advisory": advisory_record(adv)}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_deployment_action(self, dep_id, action, path, headers, raw_body):
        caller = self.auth(headers, ("scanner",) if action == "scans" else ("ops",))
        if dep_id not in self.state["deployments"]:
            raise err404("unknown deployment")
        body = parse_body(raw_body)
        if action == "scans":
            check_obj(body, ("day", "packages"))
            day = v_day(body)
            if not isinstance(body["packages"], list):
                raise err422("packages must be a list")
            packages, seen = [], set()
            for p in body["packages"]:
                check_obj(p, ("package", "version"), ("ecosystem",))
                eco = v_ecosystem(p)
                pkg = v_package_name(p["package"])
                ver = v_version(eco, p["version"])
                if (eco, pkg) in seen:
                    raise err422("package listed twice")
                seen.add((eco, pkg))
                packages.append({"ecosystem": eco, "package": pkg, "version": ver})

            def execute(seq):
                if day < self.state["highest_day"] - 14 \
                        or day < self.state["scan_floor"]:
                    raise err409("stale_time", "scan day too far in the past")
                for p in packages:
                    if find_release(self.state, p["ecosystem"], p["package"],
                                    p["version"]) is None:
                        raise err409("unknown_release",
                                     "package version not released")
                self.state["scans"].append(
                    {"deployment_id": dep_id, "day": day, "seq": seq,
                     "packages": packages})
                read = max(self.state["highest_day"], day)
                return 200, {"deployment": deployment_at(self.state, dep_id, read)}
            return self.idempotent(caller, path, body, headers, day, execute)
        # changes
        check_obj(body, ("day",), ("criticality", "windows"))
        if "criticality" not in body and "windows" not in body:
            raise err422("change needs criticality or windows")
        day = v_day(body)
        change = {"deployment_id": dep_id, "day": day}
        if "criticality" in body:
            change["criticality"] = v_criticality(body["criticality"])
        if "windows" in body:
            change["windows"] = v_windows(body["windows"])

        def execute(seq):
            self.stale(day)
            change["seq"] = seq
            self.state["changes"].append(change)
            return 200, {"deployment": deployment_at(self.state, dep_id, day)}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_plans(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("ops",))
        body = parse_body(raw_body)
        check_obj(body, ("day", "slots"))
        day = v_day(body)
        if not is_int(body["slots"]) or not 0 <= body["slots"] <= 1000:
            raise err422("slots 0..1000")
        slots = body["slots"]

        def execute(seq):
            self.stale(day)
            if str(day) in self.state["plans"]:
                raise err409("already_planned", "a plan exists for that day")
            plan = build_plan(self.state, day, slots)
            self.state["plans"][str(day)] = plan
            return 201, {"plan": copy.deepcopy(plan)}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_yanks(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("feed",))
        body = parse_body(raw_body)
        check_obj(body, ("package", "version", "day"), ("ecosystem",))
        eco = v_ecosystem(body)
        pkg = v_package_name(body["package"])
        ver = v_version(eco, body["version"])
        day = v_day(body)

        def execute(seq):
            self.stale(day)
            rel = find_release(self.state, eco, pkg, ver)
            if rel is None:
                raise err409("unknown_release", "version not released")
            if rel.get("yanked"):
                raise err409("already_yanked", "release already yanked")
            rel["yanked"] = True
            return 200, {"yank": {"ecosystem": eco, "package": pkg,
                                  "version": rel["version"], "day": day}}
        return self.idempotent(caller, path, body, headers, day, execute)

    def _own_deployment_or_404(self, caller, dep_id):
        dep = self.state["deployments"].get(dep_id)
        if dep is None or (caller[1] == "team" and dep["team_id"] != caller[2]):
            raise err404("unknown deployment")
        return dep

    def post_freezes(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("team", "ops"))
        body = parse_body(raw_body)
        check_obj(body, ("deployment_id", "from", "until", "day"))
        dep_id = v_id(body["deployment_id"])
        day = v_day(body)
        frm, until = body["from"], body["until"]
        if not is_int(frm) or frm < day or not is_int(until) or until < frm:
            raise err422("from >= day and until >= from required")

        def execute(seq):
            self.stale(day)
            self._own_deployment_or_404(caller, dep_id)
            freeze = {"deployment_id": dep_id, "from": frm, "until": until,
                      "day": day, "seq": seq}
            self.state["freezes"].append(freeze)
            return 201, {"freeze": {"deployment_id": dep_id, "from": frm,
                                    "until": until, "day": day}}
        return self.idempotent(caller, path, body, headers, day, execute)

    def post_acceptances(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("team", "ops"))
        body = parse_body(raw_body)
        check_obj(body, ("deployment_id", "advisory_id", "until", "day"))
        dep_id = v_id(body["deployment_id"])
        if not isinstance(body["advisory_id"], str) or not body["advisory_id"]:
            raise err422("advisory_id must be a string")
        day = v_day(body)
        until = body["until"]
        if not is_int(until) or until < day:
            raise err422("until >= day required")

        def execute(seq):
            self.stale(day)
            self._own_deployment_or_404(caller, dep_id)
            open_now = compute_exposures(self.state, self.state["highest_day"])
            if not any(e["deployment_id"] == dep_id
                       and e["advisory_id"] == body["advisory_id"]
                       for e in open_now):
                raise err409("not_exposed", "no open exposure for that advisory")
            self.state["acceptances"].append(
                {"deployment_id": dep_id, "advisory_id": body["advisory_id"],
                 "from": day, "until": until, "seq": seq})
            return 201, {"acceptance": {"deployment_id": dep_id,
                                        "advisory_id": body["advisory_id"],
                                        "from": day, "until": until}}
        return self.idempotent(caller, path, body, headers, day, execute)

    # -- GET endpoints
    def _read_day_cutoff(self, params):
        """Validate as_of/known (after limit/after checks by caller)."""
        highest = self.state["highest_day"]
        read_day, cutoff = highest, None
        if "known" in params and "as_of" not in params:
            raise err422("known requires as_of")
        if "as_of" in params:
            read_day = query_int(params, "as_of")
            if not 0 <= read_day <= highest or read_day < self.state["as_of_floor"]:
                raise err422("as_of out of range")
        if "known" in params:
            known = query_int(params, "known")
            if not read_day <= known <= highest \
                    or known < self.state["known_floor"]:
                raise err422("known out of range")
            cutoff = known_cutoff(self.state, known)
        return read_day, cutoff

    def get_exposures(self, path, qs, headers, raw_body):
        caller = self.auth(headers, ("team", "ops"))
        params = parse_query(qs, ("deployment_id", "limit", "after",
                                  "ecosystem", "as_of", "known"))
        dep_filter = params.get("deployment_id")
        if dep_filter is not None:
            self._own_deployment_or_404(caller, dep_filter)
        limit = 100
        if "limit" in params:
            limit = query_int(params, "limit")
            if not 1 <= limit <= 500:
                raise err422("limit 1..500")
        after = None
        if "after" in params:
            parts = params["after"].split("/")
            if len(parts) != 2 or not ID_RE.match(parts[0]) \
                    or not ID_RE.match(parts[1]):
                raise err422("after must be <deployment_id>/<advisory_id>")
            after = (parts[0], parts[1])
        eco_filter = params.get("ecosystem")
        if eco_filter is not None and eco_filter not in ECOSYSTEMS:
            raise err422("unknown ecosystem")
        read_day, cutoff = self._read_day_cutoff(params)
        exposures = compute_exposures(self.state, read_day, cutoff)
        if caller[1] == "team":
            own = {did for did, d in self.state["deployments"].items()
                   if d["team_id"] == caller[2]}
            exposures = [e for e in exposures if e["deployment_id"] in own]
        if dep_filter is not None:
            exposures = [e for e in exposures if e["deployment_id"] == dep_filter]
        if eco_filter is not None:
            exposures = [e for e in exposures if e["ecosystem"] == eco_filter]
        if after is not None:
            exposures = [e for e in exposures
                         if (e["deployment_id"], e["advisory_id"]) > after]
        has_more = len(exposures) > limit
        return 200, {"exposures": [public_exposure(e) for e in exposures[:limit]],
                     "has_more": has_more}

    def get_summary(self, path, qs, headers, raw_body):
        self.auth(headers, ("ops",))
        params = parse_query(qs, ("as_of", "known"))
        read_day, cutoff = self._read_day_cutoff(params)
        exposures = compute_exposures(self.state, read_day, cutoff)
        return 200, {
            "day": read_day,
            "open_exposures": len(exposures),
            "overdue": sum(1 for e in exposures if e["overdue"]),
            "exploited_open": sum(1 for e in exposures if e["exploited"]),
            "risk": sum(exposure_weight(e, read_day) for e in exposures),
        }

    def get_advisory(self, aid, qs, headers):
        self.auth(headers, ("ops",))
        adv = self.state["advisories"].get(aid)
        if adv is None:
            raise err404("unknown advisory")
        parse_query(qs, ())
        return 200, {"advisory": advisory_record(adv)}

    def get_deployment(self, dep_id, qs, headers):
        caller = self.auth(headers, ("team", "ops"))
        self._own_deployment_or_404(caller, dep_id)
        params = parse_query(qs, ("as_of",))
        read_day = self.state["highest_day"]
        if "as_of" in params:
            read_day = query_int(params, "as_of")
            if not 0 <= read_day <= self.state["highest_day"] \
                    or read_day < self.state["as_of_floor"]:
                raise err422("as_of out of range")
        return 200, {"deployment": deployment_at(self.state, dep_id, read_day)}


SERVICE = Service(STORE)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Exposure/1.0"

    def log_message(self, *args):
        pass

    def _handle(self, method):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            raw = b""
            while True:
                size_line = self.rfile.readline(65536).strip()
                try:
                    size = int(size_line.split(b";")[0], 16)
                except ValueError:
                    break
                if size == 0:
                    self.rfile.readline(65536)
                    break
                raw += self.rfile.read(size)
                self.rfile.readline(65536)
        split = urlsplit(self.path)
        headers = {k.lower(): v for k, v in self.headers.items()}
        with STORE.lock:
            SERVICE.state = STORE.state
            try:
                status, obj = SERVICE.dispatch(
                    method, split.path, split.query, headers, raw)
            except ApiError as e:
                status = e.status
                obj = {"error": {"code": e.code, "message": e.message}}
            except Exception as e:  # never leak a stack trace to the client
                status = 500
                obj = {"error": {"code": "internal", "message": str(e)}}
        if status == 204 or obj is None:
            payload, ctype = b"", "application/json"
        elif isinstance(obj, tuple):
            ctype, payload = obj[0], obj[1].encode("utf-8")
        else:
            ctype = "application/json"
            payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(payload)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_HEAD(self):
        self._handle("HEAD")


def main():
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
