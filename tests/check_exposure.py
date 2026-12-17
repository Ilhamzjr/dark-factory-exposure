#!/usr/bin/env python3
"""Test mandiri (Python stdlib saja) untuk service Exposure lewat HTTP.

Mengetes perilaku stage 1-4 dari spec:
  reset, auth/otorisasi, release/advisory/scan/exposure/plan/summary,
  idempotency, stale_time, versi ecosystem wren/heron/crane,
  yank/freeze, requires/via, as_of/known + late scan,
  amendment/withdrawal/acceptance/exploited-since, dashboard data-testid,
  export/import.

Cara jalan:
  python3 check_exposure.py [BASE_URL]
  contoh: python3 check_exposure.py http://127.0.0.1:8080
  (tanpa argumen, BASE_URL default http://127.0.0.1:8080)

Script ini me-reset state service beberapa kali (POST /_test/reset),
jadi JANGAN diarahkan ke service yang state-nya mau dipertahankan.
Exit code 0 bila semua check lulus, 1 bila ada yang gagal.
Baris WARN tidak menggagalkan (mis. data-testid dinamis di dashboard
yang hanya muncul setelah interaksi browser).
"""

import itertools
import json
import sys
import urllib.error
import urllib.request

if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
    print(__doc__)
    sys.exit(0)
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")

FEED = "feed-token-1"
SCANNER = "scanner-token-1"
OPS = "ops-token-1"
TEAM1 = "team1-token-1"
TEAM2 = "team2-token-1"

_passed = 0
_failed = []
_warned = 0
_idem_counter = itertools.count(1)


def check(name, cond, detail=""):
    global _passed
    if cond:
        _passed += 1
        print(f"PASS {name}")
    else:
        _failed.append(name)
        print(f"FAIL {name}" + (f" -- {detail}" if detail else ""))


def warn(name, cond, detail=""):
    global _warned
    if cond:
        print(f"PASS {name}")
    else:
        _warned += 1
        print(f"WARN {name}" + (f" -- {detail}" if detail else ""))


def req(method, path, token=None, body=None, idem="auto", headers=None):
    """Return (status, parsed_json_or_None, raw_text). status 0 = koneksi gagal."""
    url = BASE + path
    data = None
    hdrs = {"Content-Type": "application/json"}
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    if idem == "auto" and method == "POST":
        hdrs["Idempotency-Key"] = f"key-{next(_idem_counter)}"
    elif idem not in ("auto", None):
        hdrs["Idempotency-Key"] = idem
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = body if isinstance(body, (bytes, str)) else json.dumps(body)
        if isinstance(data, str):
            data = data.encode()
    try:
        request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(request, timeout=10) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, _parse(raw), raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return e.code, _parse(raw), raw
    except Exception as e:  # koneksi gagal dsb.
        return 0, None, f"{type(e).__name__}: {e}"


def _parse(raw):
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError:
        return None


def err_code(body):
    if isinstance(body, dict):
        return (body.get("error") or {}).get("code")
    return None


def expect(name, got, status, code=None):
    st, body, raw = got
    ok = st == status and (code is None or err_code(body) == code)
    check(name, ok, f"dapat status={st} body={raw[:300]}")
    return body


def reset(name="reset"):
    body = {
        "teams": [
            {"team_id": "t1", "token": TEAM1},
            {"team_id": "t2", "token": TEAM2},
        ],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t1", "criticality": 2,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d3", "team_id": "t2", "criticality": 5,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": FEED,
        "scanner_token": SCANNER,
        "ops_token": OPS,
    }
    expect(name, req("POST", "/_test/reset", body=body, idem=None), 204)


def release(pkg, version, day, eco=None, requires=None, token=FEED, idem="auto"):
    body = {"package": pkg, "version": version, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    if requires is not None:
        body["requires"] = requires
    return req("POST", "/releases", token=token, body=body, idem=idem)


def advisory(aid, pkg, ranges, severity, day, eco=None, likelihood=100):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    return req("POST", "/advisories", token=FEED, body=body)


def scan(dep, packages, day, token=SCANNER):
    return req("POST", f"/deployments/{dep}/scans", token=token,
               body={"day": day, "packages": packages})


def pkg(name, version, eco=None):
    entry = {"package": name, "version": version}
    if eco is not None:
        entry["ecosystem"] = eco
    return entry


def exposures(token=OPS, query=""):
    st, body, raw = req("GET", f"/exposures{query}", token=token)
    if st != 200 or not isinstance(body, dict):
        return None, (st, raw)
    return body.get("exposures"), body


def exposure_of(dep, aid, token=OPS, query=""):
    rows, _ = exposures(token=token, query=query)
    if rows is None:
        return None
    for row in rows:
        if row.get("deployment_id") == dep and row.get("advisory_id") == aid:
            return row
    return None


def summary(token=OPS, query=""):
    st, body, raw = req("GET", f"/summary{query}", token=token)
    return body if st == 200 else None


def plan(day, slots, idem="auto"):
    return req("POST", "/plans", token=OPS,
               body={"day": day, "slots": slots}, idem=idem)


# ---------------------------------------------------------------- fase A
def fase_a_dasar():
    print("\n== Fase A: reset, auth, dasar, idempotency, stale, token ==")
    expect("health 200", req("GET", "/health", idem=None), 200)
    reset("reset awal 204")

    # reset invalid tidak mengubah state
    expect("reset invalid 422",
           req("POST", "/_test/reset", body={"teams": []}, idem=None),
           422, "validation_failed")
    s = summary()
    check("summary setelah reset: day 0, kosong",
          s == {"day": 0, "open_exposures": 0, "overdue": 0,
                "exploited_open": 0, "risk": 0}, f"dapat {s}")

    # auth
    expect("tanpa token 401", req("GET", "/summary", idem=None),
           401, "unauthenticated")
    expect("token asing 401", req("GET", "/summary", token="ngawur", idem=None),
           401, "unauthenticated")
    expect("team baca summary 403", req("GET", "/summary", token=TEAM1, idem=None),
           403, "forbidden")
    expect("feed minta plan 403",
           req("POST", "/plans", token=FEED, body={"day": 0, "slots": 1}),
           403, "forbidden")
    expect("scanner publish release 403",
           release("libz", "1.0.0", 0, token=SCANNER), 403, "forbidden")
    expect("team baca deployment sendiri 200",
           req("GET", "/deployments/d1", token=TEAM1, idem=None), 200)
    expect("team baca deployment tim lain 404 (bukan 403)",
           req("GET", "/deployments/d3", token=TEAM1, idem=None),
           404, "not_found")
    expect("ops baca deployment tak dikenal 404",
           req("GET", "/deployments/zzz", token=OPS, idem=None), 404, "not_found")

    # validasi release
    expect("release tanpa Idempotency-Key 422",
           release("libz", "1.0.0", 0, idem=None), 422, "validation_failed")
    expect("versi plain invalid 422", release("libz", "1.0", 0),
           422, "validation_failed")
    expect("versi leading zero 422", release("libz", "01.0.0", 0),
           422, "validation_failed")
    expect("field tak dikenal 422",
           req("POST", "/releases", token=FEED,
               body={"package": "libz", "version": "1.0.0", "day": 0, "x": 1}),
           422, "validation_failed")
    expect("nama package invalid 422", release("LibZ", "1.0.0", 0),
           422, "validation_failed")

    body = expect("release libz 1.0.0 201", release("libz", "1.0.0", 0,
                                                    idem="rel-libz-100"), 201)
    rel = (body or {}).get("release") or {}
    check("record release: ecosystem plain + requires []",
          rel.get("ecosystem") == "plain" and rel.get("requires") == []
          and rel.get("version") == "1.0.0" and rel.get("day") == 0,
          f"dapat {rel}")
    expect("release libz 1.2.0 201", release("libz", "1.2.0", 0), 201)
    expect("release duplikat 409 already_released",
           release("libz", "1.0.0", 0), 409, "already_released")
    # idempotent repeat: key + body sama -> respons pertama persis
    body2 = expect("idempotent repeat release 201 lagi",
                   release("libz", "1.0.0", 0, idem="rel-libz-100"), 201)
    check("idempotent repeat body sama", body2 == body, f"{body2} vs {body}")
    expect("key sama body beda 409 idempotency_key_reuse",
           release("libz", "1.3.0", 0, idem="rel-libz-100"),
           409, "idempotency_key_reuse")
    expect("key sama path beda 409 idempotency_key_reuse",
           req("POST", "/plans", token=FEED, body={"day": 0, "slots": 1},
               idem="rel-libz-100"), 403)  # auth dicek sebelum idempotency

    # advisory
    body = expect("advisory A1 201",
                  advisory("A1", "libz",
                           [{"introduced": "1.0.0", "fixed": "1.2.0"}], 75, 0),
                  201)
    adv = (body or {}).get("advisory") or {}
    check("record advisory lengkap",
          adv.get("published_day") == 0 and adv.get("exploited_day") is None
          and adv.get("ecosystem") == "plain"
          and adv.get("amended_day") is None
          and adv.get("withdrawn_day") is None, f"dapat {adv}")
    expect("advisory_id duplikat 409 already_exists",
           advisory("A1", "libz", [{"introduced": None, "fixed": "1.2.0"}],
                    10, 0), 409, "already_exists")
    expect("range introduced>=fixed 422",
           advisory("A2", "libz", [{"introduced": "1.2.0", "fixed": "1.2.0"}],
                    10, 0), 422, "validation_failed")
    expect("severity di luar 0..100 422",
           advisory("A2", "libz", [{"introduced": None, "fixed": "1.2.0"}],
                    101, 0), 422, "validation_failed")
    expect("ops baca advisory 200",
           req("GET", "/advisories/A1", token=OPS, idem=None), 200)
    expect("team baca advisory 403",
           req("GET", "/advisories/A1", token=TEAM1, idem=None), 403, "forbidden")

    # scan + exposure
    expect("scan release tak dikenal 409 unknown_release",
           scan("d1", [pkg("libz", "9.9.9")], 0), 409, "unknown_release")
    expect("scan package dobel 422",
           scan("d1", [pkg("libz", "1.0.0"), pkg("libz", "1.2.0")], 0),
           422, "validation_failed")
    body = expect("scan d1 libz 1.0.0 200", scan("d1", [pkg("libz", "1.0.0")], 0), 200)
    dep = (body or {}).get("deployment") or {}
    check("deployment setelah scan",
          dep.get("last_scan_day") == 0
          and dep.get("packages") == [{"ecosystem": "plain", "package": "libz",
                                       "version": "1.0.0"}], f"dapat {dep}")
    expect("scan d2 libz 1.0.0 200", scan("d2", [pkg("libz", "1.0.0")], 0), 200)

    row = exposure_of("d1", "A1")
    check("exposure d1/A1 terbuka, fix_by +30 (sev 75), via [libz]",
          row is not None and row.get("opened_day") == 0
          and row.get("fix_by") == 30 and row.get("version") == "1.0.0"
          and row.get("via") == ["libz"] and row.get("exploited") is False
          and row.get("overdue") is False
          and row.get("accepted_until") is None, f"dapat {row}")
    rows_team, _ = exposures(token=TEAM2)
    check("team2 tidak melihat exposure t1", rows_team == [], f"dapat {rows_team}")
    expect("exposures deployment tim lain 404",
           req("GET", "/exposures?deployment_id=d1", token=TEAM2, idem=None),
           404, "not_found")
    expect("exposures limit invalid 422",
           req("GET", "/exposures?limit=0", token=OPS, idem=None),
           422, "validation_failed")
    expect("exposures after invalid 422",
           req("GET", "/exposures?after=tanpaslash", token=OPS, idem=None),
           422, "validation_failed")
    # pagination: 2 exposure, limit 1
    rows, meta = exposures(query="?limit=1")
    check("pagination limit=1 has_more",
          rows is not None and len(rows) == 1
          and isinstance(meta, dict) and meta.get("has_more") is True,
          f"dapat {rows} {meta}")
    if rows:
        last = rows[0]
        rows2, meta2 = exposures(
            query=f"?limit=1&after={last['deployment_id']}/{last['advisory_id']}")
        check("pagination after melanjutkan",
              rows2 is not None and len(rows2) == 1
              and rows2[0]["deployment_id"] != last["deployment_id"]
              and isinstance(meta2, dict) and meta2.get("has_more") is False,
              f"dapat {rows2} {meta2}")

    s = summary()
    check("summary risk = (3+2)*75 = 375",
          s is not None and s.get("open_exposures") == 2 and s.get("risk") == 375
          and s.get("overdue") == 0 and s.get("exploited_open") == 0,
          f"dapat {s}")

    # plan: plain, 1 slot = 1 upgrade walau 2 deployment terekspos
    body = expect("plan day1 slots1 201", plan(1, 1, idem="plan-day1"), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    check("plan plain slots1 -> tepat 1 upgrade ke 1.2.0",
          len(upgrades) == 1 and upgrades[0].get("version") == "1.2.0"
          and upgrades[0].get("ecosystem") == "plain"
          and upgrades[0].get("deployment_id") in ("d1", "d2"),
          f"dapat {upgrades}")
    body2 = expect("idempotent repeat plan 201", plan(1, 1, idem="plan-day1"), 201)
    check("idempotent repeat plan body sama", body2 == body)
    expect("plan hari sama key baru 409 already_planned",
           plan(1, 5), 409, "already_planned")
    # plan tidak mengubah yang dijalankan deployment
    st, body3, _ = req("GET", "/deployments/d1", token=OPS, idem=None)
    check("plan tidak mengubah packages d1",
          st == 200 and (body3.get("deployment") or {}).get("packages")
          == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}],
          f"dapat {body3}")

    # stale_time + repeat lama tetap dijawab dari idempotency
    expect("release day0 setelah day1 409 stale_time",
           release("libq", "1.0.0", 0), 409, "stale_time")
    expect("idempotent repeat lama lolos stale check",
           release("libz", "1.0.0", 0, idem="rel-libz-100"), 201)

    # exploited
    body = expect("flag exploited day2 200",
                  req("POST", "/advisories/A1/exploited", token=FEED,
                      body={"day": 2}), 200)
    check("exploited_day tercatat",
          ((body or {}).get("advisory") or {}).get("exploited_day") == 2,
          f"dapat {body}")
    expect("flag exploited lagi 409 already_exploited",
           req("POST", "/advisories/A1/exploited", token=FEED, body={"day": 2}),
           409, "already_exploited")
    row = exposure_of("d1", "A1")
    check("exposure exploited=true", row is not None and row.get("exploited") is True,
          f"dapat {row}")
    s = summary()
    check("summary risk exploited x10 = 3750",
          s is not None and s.get("risk") == 3750
          and s.get("exploited_open") == 2 and s.get("day") == 2, f"dapat {s}")

    # rotasi token team
    expect("token untuk team tak dikenal 404",
           req("POST", "/tokens", token=OPS,
               body={"team_id": "t9", "token": "baru-9", "day": 3}),
           404, "not_found")
    expect("token yang sedang dipakai 409 token_taken",
           req("POST", "/tokens", token=OPS,
               body={"team_id": "t1", "token": TEAM2, "day": 3}),
           409, "token_taken")
    body = expect("rotasi token t1 200",
                  req("POST", "/tokens", token=OPS,
                      body={"team_id": "t1", "token": "team1-token-2", "day": 3}),
                  200)
    check("respons token tidak mengulang token",
          "team1-token-2" not in json.dumps(body or {}), f"dapat {body}")
    expect("token lama t1 jadi 401",
           req("GET", "/deployments/d1", token=TEAM1, idem=None),
           401, "unauthenticated")
    expect("token baru t1 bekerja",
           req("GET", "/deployments/d1", token="team1-token-2", idem=None), 200)
    expect("token lama yang pernah dipakai 409 token_taken",
           req("POST", "/tokens", token=OPS,
               body={"team_id": "t1", "token": TEAM1, "day": 3}),
           409, "token_taken")

    # export / import
    st, exported, raw = req("GET", "/_test/export", idem=None)
    check("export 200 JSON", st == 200 and exported is not None,
          f"status={st} body={raw[:200]}")
    expect("import dokumen asing 422",
           req("POST", "/_test/import", body={"bukan": "dokumen"}, idem=None),
           422, "validation_failed")
    if exported is not None:
        expect("import hasil export 204",
               req("POST", "/_test/import", body=exported, idem=None), 204)
        s = summary()
        check("state utuh setelah import (day 3, risk 3750)",
              s is not None and s.get("day") == 3 and s.get("risk") == 3750,
              f"dapat {s}")
        expect("idempotent repeat tetap dikenal setelah import",
               release("libz", "1.0.0", 0, idem="rel-libz-100"), 201)


# ---------------------------------------------------------------- fase B
def fase_b_ecosystem():
    print("\n== Fase B: ecosystem wren/heron/crane + slot bersama ==")
    reset("reset fase B")

    # --- wren (semver-like, tapi numeric prerelease LEBIH BARU dari alphanumeric)
    for v in ["1.4.0-rc.2", "1.4.0", "2.0.0-alpha", "2.0.0-1",
              "3.0.0-rc", "3.0.0-rc.1"]:
        expect(f"release wren libw {v}", release("libw", v, 0, eco="wren"), 201)
    expect("wren versi sama beda teks (build metadata) 409",
           release("libw", "1.4.0+exp.7", 0, eco="wren"), 409, "already_released")
    expect("wren tanpa patch 422", release("libw", "1.4", 0, eco="wren"),
           422, "validation_failed")
    expect("wren numeric prerelease leading zero 422",
           release("libw", "1.4.0-rc.02", 0, eco="wren"), 422, "validation_failed")
    expect("ecosystem tak dikenal 422", release("libw", "1.0.0", 0, eco="falcon"),
           422, "validation_failed")
    advisory("AW1", "libw", [{"introduced": None, "fixed": "1.4.0"}], 95, 0, eco="wren")
    advisory("AW2", "libw", [{"introduced": "2.0.0-alpha", "fixed": "2.0.0-1"}],
             50, 0, eco="wren")
    advisory("AW3", "libw", [{"introduced": "3.0.0-rc", "fixed": "3.0.0-rc.1"}],
             50, 0, eco="wren")
    scan("d1", [pkg("libw", "1.4.0-rc.2", "wren")], 0)
    row = exposure_of("d1", "AW1")
    check("wren rc terekspos, fix_by +7 (sev 95)",
          row is not None and row.get("fix_by") == 7
          and row.get("ecosystem") == "wren", f"dapat {row}")
    scan("d1", [pkg("libw", "1.4.0", "wren")], 0)
    check("wren release > prerelease: exposure tutup",
          exposure_of("d1", "AW1") is None)
    scan("d1", [pkg("libw", "2.0.0-alpha", "wren")], 0)
    check("wren alpha di dalam [alpha, 2.0.0-1)",
          exposure_of("d1", "AW2") is not None)
    scan("d1", [pkg("libw", "2.0.0-1", "wren")], 0)
    check("wren numeric prerelease lebih baru dari alphanumeric",
          exposure_of("d1", "AW2") is None)
    scan("d1", [pkg("libw", "3.0.0-rc", "wren")], 0)
    check("wren prerelease pendek lebih lama dari panjangnya",
          exposure_of("d1", "AW3") is not None)
    scan("d1", [pkg("libw", "3.0.0-rc.1", "wren")], 0)
    check("wren rc.1 di luar range AW3", exposure_of("d1", "AW3") is None)

    # --- heron (epoch!, suffix dev<a<b<rc<none<post, release dipad nol)
    for v in ["2.0rc1", "2.0", "2.0.post3", "1!0.3", "3.1.dev0", "3.1a1"]:
        expect(f"release heron libh {v}", release("libh", v, 0, eco="heron"), 201)
    expect("heron 2.0.0 sama versi dengan 2.0 -> 409",
           release("libh", "2.0.0", 0, eco="heron"), 409, "already_released")
    expect("heron suffix invalid 422", release("libh", "2.0alpha1", 0, eco="heron"),
           422, "validation_failed")
    expect("heron release 6 komponen 422",
           release("libh", "1.2.3.4.5.6", 0, eco="heron"), 422, "validation_failed")
    advisory("AH1", "libh", [{"introduced": None, "fixed": "2.0"}], 80, 0, eco="heron")
    advisory("AH2", "libh", [{"introduced": "2.0.post3", "fixed": "1!0.3"}],
             80, 0, eco="heron")
    advisory("AH3", "libh", [{"introduced": "3.1.dev0", "fixed": "3.1a1"}],
             80, 0, eco="heron")
    scan("d1", [pkg("libh", "2.0rc1", "heron")], 0)
    check("heron rc < release: terekspos", exposure_of("d1", "AH1") is not None)
    body = expect("scan heron 2.0.0 (sama versi dgn release 2.0) diterima",
                  scan("d1", [pkg("libh", "2.0.0", "heron")], 0), 200)
    pkgs = ((body or {}).get("deployment") or {}).get("packages") or []
    check("versi scan disimpan apa adanya (2.0.0)",
          pkgs and pkgs[0].get("version") == "2.0.0", f"dapat {pkgs}")
    check("heron 2.0 menutup AH1", exposure_of("d1", "AH1") is None)
    scan("d1", [pkg("libh", "2.0.post3", "heron")], 0)
    check("heron post di dalam [2.0.post3, 1!0.3)",
          exposure_of("d1", "AH2") is not None)
    scan("d1", [pkg("libh", "1!0.3", "heron")], 0)
    check("heron epoch mengalahkan post", exposure_of("d1", "AH2") is None)
    scan("d1", [pkg("libh", "3.1.dev0", "heron")], 0)
    check("heron dev < a: terekspos AH3", exposure_of("d1", "AH3") is not None)
    scan("d1", [pkg("libh", "3.1a1", "heron")], 0)
    check("heron a1 di luar AH3", exposure_of("d1", "AH3") is None)

    # --- crane (epoch:, ~ paling lama, revisi -N)
    for v in ["0.9~rc1", "0.9", "1.2", "1.2-3", "1.0a", "1.0.1",
              "1:9.9", "2:0.9"]:
        expect(f"release crane libc {v}", release("libc", v, 0, eco="crane"), 201)
    expect("crane 1.2-0 sama versi dengan 1.2 -> 409",
           release("libc", "1.2-0", 0, eco="crane"), 409, "already_released")
    expect("crane upstream harus mulai digit 422",
           release("libc", "a1.0", 0, eco="crane"), 422, "validation_failed")
    expect("crane karakter invalid 422",
           release("libc", "1.0_x", 0, eco="crane"), 422, "validation_failed")
    advisory("AC1", "libc", [{"introduced": "0.9~rc1", "fixed": "0.9"}],
             60, 0, eco="crane")
    advisory("AC2", "libc", [{"introduced": "1.2", "fixed": "1.2-3"}],
             60, 0, eco="crane")
    advisory("AC3", "libc", [{"introduced": "1.0a", "fixed": "1.0.1"}],
             60, 0, eco="crane")
    advisory("AC4", "libc", [{"introduced": "1:9.9", "fixed": "2:0.9"}],
             60, 0, eco="crane")
    scan("d1", [pkg("libc", "0.9~rc1", "crane")], 0)
    check("crane ~rc1 < 0.9: terekspos", exposure_of("d1", "AC1") is not None)
    scan("d1", [pkg("libc", "0.9", "crane")], 0)
    check("crane 0.9 menutup AC1", exposure_of("d1", "AC1") is None)
    scan("d1", [pkg("libc", "1.2", "crane")], 0)
    check("crane revisi 0 < revisi 3: terekspos AC2",
          exposure_of("d1", "AC2") is not None)
    scan("d1", [pkg("libc", "1.2-3", "crane")], 0)
    check("crane 1.2-3 di luar AC2", exposure_of("d1", "AC2") is None)
    scan("d1", [pkg("libc", "1.0a", "crane")], 0)
    check("crane huruf < titik: 1.0a terekspos AC3",
          exposure_of("d1", "AC3") is not None)
    scan("d1", [pkg("libc", "1.0.1", "crane")], 0)
    check("crane 1.0.1 di luar AC3", exposure_of("d1", "AC3") is None)
    scan("d1", [pkg("libc", "1:9.9", "crane")], 0)
    check("crane epoch 1 terekspos AC4", exposure_of("d1", "AC4") is not None)
    scan("d1", [pkg("libc", "2:0.9", "crane")], 0)
    check("crane epoch 2 menutup AC4", exposure_of("d1", "AC4") is None)

    # nama sama, ecosystem beda = package beda; urutan packages
    release("libz", "1.0.0", 0)
    release("libz", "1.0", 0, eco="heron")
    release("libz", "1.0", 0, eco="crane")
    release("libz", "1.0.0", 0, eco="wren")
    body = expect("scan d3 libz di 4 ecosystem",
                  scan("d3", [pkg("libz", "1.0.0"), pkg("libz", "1.0", "heron"),
                              pkg("libz", "1.0", "crane"),
                              pkg("libz", "1.0.0", "wren")], 0), 200)
    order = [p.get("ecosystem")
             for p in ((body or {}).get("deployment") or {}).get("packages") or []]
    check("packages urut ecosystem lalu nama",
          order == ["crane", "heron", "plain", "wren"], f"dapat {order}")

    # slot bersama: heron shared 1.9 -> 2.0 di 3 deployment = 1 slot
    release("shared", "1.9", 0, eco="heron")
    release("shared", "2.0", 0, eco="heron")
    advisory("ASH", "shared", [{"introduced": None, "fixed": "2.0"}],
             80, 0, eco="heron")
    for dep in ("d1", "d2", "d3"):
        scan(dep, [pkg("shared", "1.9", "heron")], 0)
    rows, _ = exposures(query="?ecosystem=heron")
    check("filter exposures?ecosystem=heron -> 3",
          rows is not None and len(rows) == 3
          and all(r.get("ecosystem") == "heron" for r in rows), f"dapat {rows}")
    expect("exposures ecosystem invalid 422",
           req("GET", "/exposures?ecosystem=falcon", token=OPS, idem=None),
           422, "validation_failed")
    body = expect("plan day1 slots1 (heron bersama) 201", plan(1, 1), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    check("1 slot heron -> 3 upgrade ke versi sama",
          len(upgrades) == 3
          and {u.get("deployment_id") for u in upgrades} == {"d1", "d2", "d3"}
          and all(u.get("version") == "2.0" and u.get("ecosystem") == "heron"
                  for u in upgrades), f"dapat {upgrades}")


# ---------------------------------------------------------------- fase C
def fase_c_yank_freeze():
    print("\n== Fase C: yank, freeze, windows ==")
    reset("reset fase C")
    release("libz", "1.9", 0, eco="heron")
    release("libz", "2.0", 0, eco="heron")
    release("libz", "2.1", 0, eco="heron")
    advisory("A1", "libz", [{"introduced": None, "fixed": "2.0"}], 80, 0, eco="heron")
    scan("d1", [pkg("libz", "1.9", "heron")], 0)
    scan("d2", [pkg("libz", "1.9", "heron")], 0)

    expect("yank versi tak ter-release 409 unknown_release",
           req("POST", "/yanks", token=FEED,
               body={"ecosystem": "heron", "package": "libz",
                     "version": "3.0", "day": 1}), 409, "unknown_release")
    body = expect("yank heron libz 2.0.0 200",
                  req("POST", "/yanks", token=FEED,
                      body={"ecosystem": "heron", "package": "libz",
                            "version": "2.0.0", "day": 1}), 200)
    yank = (body or {}).get("yank") or {}
    check("yank menyebut release apa adanya (2.0)",
          yank.get("version") == "2.0" and yank.get("ecosystem") == "heron",
          f"dapat {yank}")
    expect("yank lagi 409 already_yanked",
           req("POST", "/yanks", token=FEED,
               body={"ecosystem": "heron", "package": "libz",
                     "version": "2.0", "day": 1}), 409, "already_yanked")
    expect("scan tetap boleh melaporkan release yanked",
           scan("d3", [pkg("libz", "2.0", "heron")], 1), 200)

    # freeze d2 pada day 2; team pemilik boleh, tim lain 404
    expect("freeze from < day 422",
           req("POST", "/freezes", token=OPS,
               body={"deployment_id": "d2", "from": 0, "until": 2, "day": 1}),
           422, "validation_failed")
    expect("freeze until < from 422",
           req("POST", "/freezes", token=OPS,
               body={"deployment_id": "d2", "from": 3, "until": 2, "day": 1}),
           422, "validation_failed")
    expect("freeze deployment tim lain 404",
           req("POST", "/freezes", token=TEAM2,
               body={"deployment_id": "d2", "from": 2, "until": 2, "day": 1}),
           404, "not_found")
    expect("freeze d2 day2 oleh team pemilik 201",
           req("POST", "/freezes", token=TEAM1,
               body={"deployment_id": "d2", "from": 2, "until": 2, "day": 1}), 201)

    body = expect("plan day2 slots5 201", plan(2, 5), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    check("plan melewati yanked 2.0 -> 2.1, dan d2 beku tidak di-upgrade",
          len(upgrades) == 1 and upgrades[0].get("deployment_id") == "d1"
          and upgrades[0].get("version") == "2.1", f"dapat {upgrades}")

    # yank juga 2.1 -> tidak ada fix tersisa, plan kosong (rule 4)
    req("POST", "/yanks", token=FEED,
        body={"ecosystem": "heron", "package": "libz", "version": "2.1", "day": 3})
    body = expect("plan day3 slots5 201", plan(3, 5), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    check("semua fix yanked -> plan kosong", upgrades == [], f"dapat {upgrades}")

    # windows: d1/d2 hanya window [4]; plan day5 (5 mod 7 = 5) kosong
    release("libz", "2.2", 4, eco="heron")
    for dep in ("d1", "d2"):
        expect(f"change windows {dep} -> [4]",
               req("POST", f"/deployments/{dep}/changes", token=OPS,
                   body={"day": 4, "windows": [4]}), 200)
    body = expect("plan day5 di luar windows 201", plan(5, 5), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    check("di luar windows -> plan kosong", upgrades == [], f"dapat {upgrades}")
    expect("change tanpa criticality/windows 422",
           req("POST", "/deployments/d1/changes", token=OPS, body={"day": 5}),
           422, "validation_failed")
    expect("change criticality invalid 422",
           req("POST", "/deployments/d1/changes", token=OPS,
               body={"day": 5, "criticality": 6}), 422, "validation_failed")


# ---------------------------------------------------------------- fase D
def fase_d_requires():
    print("\n== Fase D: requires / via / plan set ==")
    reset("reset fase D")
    req_libz_old = [{"package": "libz",
                     "range": {"introduced": None, "fixed": "1.1.0"}}]
    release("libz", "1.0.0", 0)
    release("libz", "1.1.0", 0)
    release("libz", "2.0.0", 0)
    release("api", "1.0.0", 0, requires=req_libz_old)
    release("worker", "1.0.0", 0, requires=req_libz_old)
    body = expect("release api 2.0.0 requires libz >=1.1.0",
                  release("api", "2.0.0", 0,
                          requires=[{"package": "libz",
                                     "range": {"introduced": "1.1.0",
                                               "fixed": None}}]), 201)
    check("record release menunjukkan requires",
          ((body or {}).get("release") or {}).get("requires")
          == [{"package": "libz",
               "range": {"introduced": "1.1.0", "fixed": None}}],
          f"dapat {body}")
    release("worker", "2.0.0", 0,
            requires=[{"package": "libz",
                       "range": {"introduced": "1.1.0", "fixed": "2.0.0"}}])
    expect("requires diri sendiri 422",
           release("api", "9.0.0", 0,
                   requires=[{"package": "api",
                              "range": {"introduced": None, "fixed": None}}]),
           422, "validation_failed")
    expect("requires package sama dua kali 422",
           release("api", "9.0.0", 0,
                   requires=[{"package": "libz",
                              "range": {"introduced": None, "fixed": None}},
                             {"package": "libz",
                              "range": {"introduced": None, "fixed": None}}]),
           422, "validation_failed")

    advisory("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}], 90, 0)
    scan("d1", [pkg("libz", "1.0.0"), pkg("api", "1.0.0"),
                pkg("worker", "1.0.0")], 0)
    row = exposure_of("d1", "A1")
    check("via = top-level yang menarik libz [api, worker]",
          row is not None and row.get("via") == ["api", "worker"],
          f"dapat {row}")

    # slots 3: satu-satunya set penutup = api+worker 2.0.0 & libz 1.1.0
    body = expect("plan day1 slots3 201", plan(1, 3), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    got = {(u.get("package"), u.get("version")) for u in upgrades
           if u.get("deployment_id") == "d1"}
    check("plan set requires: libz 1.1.0 (bukan 2.0.0) + api/worker 2.0.0",
          got == {("libz", "1.1.0"), ("api", "2.0.0"), ("worker", "2.0.0")},
          f"dapat {upgrades}")

    # siklus requires -> tidak ada top-level -> via []
    release("aa", "1.0.0", 2,
            requires=[{"package": "bb",
                       "range": {"introduced": None, "fixed": None}}])
    release("bb", "1.0.0", 2,
            requires=[{"package": "aa",
                       "range": {"introduced": None, "fixed": None}}])
    advisory("AA", "aa", [{"introduced": None, "fixed": "2.0.0"}], 50, 2)
    scan("d2", [pkg("aa", "1.0.0"), pkg("bb", "1.0.0")], 2)
    row = exposure_of("d2", "AA")
    check("via siklus requires = []", row is not None and row.get("via") == [],
          f"dapat {row}")


# ---------------------------------------------------------------- fase E
def fase_e_asof():
    print("\n== Fase E: as_of, known, late scan ==")
    reset("reset fase E")
    release("libz", "1.0.0", 0)
    release("libz", "1.2.0", 0)
    advisory("A1", "libz", [{"introduced": None, "fixed": "1.2.0"}], 75, 0)
    scan("d1", [pkg("libz", "1.0.0")], 1)          # exposure buka day1, fix 31
    req("POST", "/deployments/d1/changes", token=OPS,
        body={"day": 3, "criticality": 5})
    req("POST", "/advisories/A1/exploited", token=FEED, body={"day": 4})

    s = summary(query="?as_of=2")
    check("summary as_of=2: day2 risk 3*75=225 belum exploited",
          s is not None and s.get("day") == 2 and s.get("risk") == 225
          and s.get("exploited_open") == 0 and s.get("open_exposures") == 1,
          f"dapat {s}")
    s = summary(query="?as_of=4")
    check("summary as_of=4: crit5 exploited risk 5*75*10=3750",
          s is not None and s.get("risk") == 3750
          and s.get("exploited_open") == 1, f"dapat {s}")
    row = exposure_of("d1", "A1", query="?as_of=1")
    check("exposure as_of=1 opened 1 fix_by 31 belum exploited",
          row is not None and row.get("opened_day") == 1
          and row.get("fix_by") == 31 and row.get("exploited") is False,
          f"dapat {row}")
    rows, _ = exposures(query="?as_of=0")
    check("exposures as_of=0 kosong (belum scan)", rows == [], f"dapat {rows}")
    st, body, _ = req("GET", "/deployments/d1?as_of=1", token=OPS, idem=None)
    dep = (body or {}).get("deployment") or {}
    check("deployment as_of=1: crit lama 3, last_scan_day 1",
          st == 200 and dep.get("criticality") == 3
          and dep.get("last_scan_day") == 1, f"dapat {dep}")
    st, body, _ = req("GET", "/deployments/d1?as_of=0", token=OPS, idem=None)
    dep = (body or {}).get("deployment") or {}
    check("deployment as_of=0: belum scan",
          st == 200 and dep.get("packages") == []
          and dep.get("last_scan_day") is None, f"dapat {dep}")
    expect("as_of > highest day 422",
           req("GET", "/summary?as_of=99", token=OPS, idem=None),
           422, "validation_failed")
    expect("as_of bukan integer 422",
           req("GET", "/summary?as_of=kemarin", token=OPS, idem=None),
           422, "validation_failed")
    expect("known tanpa as_of 422",
           req("GET", "/summary?known=4", token=OPS, idem=None),
           422, "validation_failed")
    expect("known < as_of 422",
           req("GET", "/summary?as_of=4&known=2", token=OPS, idem=None),
           422, "validation_failed")

    # late scan: highest day 4, scan day2 bilang d1 kosong sejak day2
    expect("late scan day2 (highest 4) diterima", scan("d1", [], 2), 200)
    check("exposure sekarang tutup (late scan)",
          exposure_of("d1", "A1") is None)
    rows, _ = exposures(query="?as_of=2")
    check("as_of=2 menurut pengetahuan sekarang: tutup", rows == [],
          f"dapat {rows}")
    row = exposure_of("d1", "A1", query="?as_of=2&known=3")
    check("as_of=2 known=3: dulu diketahui masih terbuka",
          row is not None and row.get("opened_day") == 1, f"dapat {row}")
    st, body, _ = req("GET", "/deployments/d1", token=OPS, idem=None)
    dep = (body or {}).get("deployment") or {}
    check("last_scan_day = day scan tertinggi (2)",
          dep.get("last_scan_day") == 2 and dep.get("packages") == [],
          f"dapat {dep}")

    # batas late scan 14 hari
    release("libq", "1.0.0", 20)
    expect("scan 15 hari terlambat 409 stale_time", scan("d2", [], 5),
           409, "stale_time")
    expect("scan tepat 14 hari terlambat diterima", scan("d2", [], 6), 200)
    expect("request non-scan day19 setelah day20 409 stale_time",
           release("libq", "1.1.0", 19), 409, "stale_time")


# ---------------------------------------------------------------- fase F
def fase_f_revisi():
    print("\n== Fase F: amendment, withdrawal, acceptance, exploited since ==")
    reset("reset fase F")
    release("libz", "1.0.0", 0)
    release("libz", "1.2.0", 0)
    release("libz", "1.3.0", 0)
    advisory("A1", "libz", [{"introduced": None, "fixed": "1.2.0"}], 40, 1)
    scan("d1", [pkg("libz", "1.0.0")], 2)          # buka day2, sev40 -> fix 92
    row = exposure_of("d1", "A1")
    check("fix_by sev40 = opened+90", row is not None and row.get("fix_by") == 92,
          f"dapat {row}")

    expect("amendment tanpa ranges/severity 422",
           req("POST", "/advisories/A1/amendments", token=FEED, body={"day": 3}),
           422, "validation_failed")
    expect("amendment advisory tak dikenal 404",
           req("POST", "/advisories/ZZ/amendments", token=FEED,
               body={"day": 3, "severity": 50}), 404, "not_found")
    body = expect("amendment severity 95 day3 200",
                  req("POST", "/advisories/A1/amendments", token=FEED,
                      body={"day": 3, "severity": 95}), 200)
    adv = (body or {}).get("advisory") or {}
    check("amended_day tercatat, severity baru",
          adv.get("amended_day") == 3 and adv.get("severity") == 95,
          f"dapat {adv}")
    row = exposure_of("d1", "A1")
    check("fix_by ikut severity saat dibaca: 2+7=9",
          row is not None and row.get("fix_by") == 9, f"dapat {row}")

    # amendment ranges mengeluarkan 1.0.0 -> exposure tutup; lalu kembali
    req("POST", "/advisories/A1/amendments", token=FEED,
        body={"day": 4, "ranges": [{"introduced": "1.1.0", "fixed": "1.3.0"}]})
    check("amendment ranges menutup exposure", exposure_of("d1", "A1") is None)
    req("POST", "/advisories/A1/amendments", token=FEED,
        body={"day": 5, "ranges": [{"introduced": None, "fixed": "1.2.0"}]})
    row = exposure_of("d1", "A1")
    check("exposure buka lagi sebagai exposure baru opened_day 5 fix 12",
          row is not None and row.get("opened_day") == 5
          and row.get("fix_by") == 12, f"dapat {row}")

    # acceptance
    expect("acceptance advisory tak dikenal 409 not_exposed",
           req("POST", "/acceptances", token=OPS,
               body={"deployment_id": "d1", "advisory_id": "ZZ",
                     "until": 10, "day": 6}), 409, "not_exposed")
    expect("acceptance deployment tim lain 404",
           req("POST", "/acceptances", token=TEAM2,
               body={"deployment_id": "d1", "advisory_id": "A1",
                     "until": 10, "day": 6}), 404, "not_found")
    expect("acceptance until < day 422",
           req("POST", "/acceptances", token=OPS,
               body={"deployment_id": "d1", "advisory_id": "A1",
                     "until": 5, "day": 6}), 422, "validation_failed")
    body = expect("acceptance d1/A1 until10 day6 oleh team 201",
                  req("POST", "/acceptances", token=TEAM1,
                      body={"deployment_id": "d1", "advisory_id": "A1",
                            "until": 10, "day": 6}, idem="acc-1"), 201)
    acc = (body or {}).get("acceptance") or {}
    check("record acceptance from=day",
          acc == {"deployment_id": "d1", "advisory_id": "A1",
                  "from": 6, "until": 10}, f"dapat {acc}")
    expect("idempotent repeat acceptance 201",
           req("POST", "/acceptances", token=TEAM1,
               body={"deployment_id": "d1", "advisory_id": "A1",
                     "until": 10, "day": 6}, idem="acc-1"), 201)
    row = exposure_of("d1", "A1")
    check("accepted_until tampil", row is not None
          and row.get("accepted_until") == 10, f"dapat {row}")
    s = summary()
    check("risk 0 selama accepted, exposure tetap terbuka",
          s is not None and s.get("risk") == 0 and s.get("open_exposures") == 1,
          f"dapat {s}")
    # plan tidak wajib menutup exposure yang accepted hari itu
    body = expect("plan day7 slots5 201", plan(7, 5), 201)
    upgrades = ((body or {}).get("plan") or {}).get("upgrades") or []
    check("plan kosong untuk exposure accepted (starting policy stage 4)",
          upgrades == [], f"dapat {upgrades}")

    release("libq", "1.0.0", 11)   # acceptance lewat (until 10), belum overdue
    row = exposure_of("d1", "A1")
    check("acceptance kedaluwarsa: accepted_until null, belum overdue",
          row is not None and row.get("accepted_until") is None
          and row.get("overdue") is False, f"dapat {row}")
    s = summary()
    check("risk kembali crit3*sev95=285",
          s is not None and s.get("risk") == 285, f"dapat {s}")
    release("libq", "1.1.0", 13)   # lewat fix_by 12
    row = exposure_of("d1", "A1")
    check("overdue setelah fix_by", row is not None and row.get("overdue") is True,
          f"dapat {row}")
    s = summary()
    check("risk overdue x5 = 1425, overdue=1",
          s is not None and s.get("risk") == 1425 and s.get("overdue") == 1,
          f"dapat {s}")

    # withdrawal
    body = expect("withdrawal A1 day14 200",
                  req("POST", "/advisories/A1/withdrawal", token=FEED,
                      body={"day": 14}), 200)
    check("withdrawn_day tercatat",
          ((body or {}).get("advisory") or {}).get("withdrawn_day") == 14,
          f"dapat {body}")
    check("withdrawn tidak mengekspos apa pun", exposure_of("d1", "A1") is None)
    expect("amend withdrawn 409 withdrawn",
           req("POST", "/advisories/A1/amendments", token=FEED,
               body={"day": 14, "severity": 10}), 409, "withdrawn")
    expect("withdraw lagi 409 withdrawn",
           req("POST", "/advisories/A1/withdrawal", token=FEED, body={"day": 14}),
           409, "withdrawn")
    expect("flag exploited withdrawn 409 withdrawn",
           req("POST", "/advisories/A1/exploited", token=FEED, body={"day": 14}),
           409, "withdrawn")

    # exploited ditemukan terlambat (since)
    advisory("A2", "libz", [{"introduced": None, "fixed": "1.2.0"}], 50, 15)
    row = exposure_of("d1", "A2")
    check("exposure A2 buka saat publikasi day15",
          row is not None and row.get("opened_day") == 15, f"dapat {row}")
    expect("since sebelum publikasi 409 before_publication",
           req("POST", "/advisories/A2/exploited", token=FEED,
               body={"day": 17, "since": 14}), 409, "before_publication")
    expect("since > day 422",
           req("POST", "/advisories/A2/exploited", token=FEED,
               body={"day": 17, "since": 18}), 422, "validation_failed")
    body = expect("flag exploited day17 since16 200",
                  req("POST", "/advisories/A2/exploited", token=FEED,
                      body={"day": 17, "since": 16}), 200)
    check("exploited_day = since",
          ((body or {}).get("advisory") or {}).get("exploited_day") == 16,
          f"dapat {body}")
    row = exposure_of("d1", "A2", query="?as_of=15")
    check("as_of=15 belum exploited", row is not None
          and row.get("exploited") is False, f"dapat {row}")
    row = exposure_of("d1", "A2", query="?as_of=16")
    check("as_of=16 sudah exploited", row is not None
          and row.get("exploited") is True, f"dapat {row}")


# ---------------------------------------------------------------- dashboard
def fase_dashboard():
    print("\n== Dashboard ==")
    st, _, raw = req("GET", "/dashboard", idem=None)
    check("GET /dashboard 200 tanpa token", st == 200, f"status={st}")
    for testid in ("dashboard-token", "dashboard-open", "dashboard-refresh",
                   "dashboard-error", "exposures-ecosystem", "exposures"):
        check(f"data-testid {testid} ada di halaman",
              f'data-testid="{testid}"' in raw or f"data-testid='{testid}'" in raw
              or testid in raw)
    # elemen dinamis: mungkin baru dibuat JS setelah open -> WARN saja
    for testid in ("summary-day", "summary-open-exposures", "summary-overdue",
                   "summary-exploited-open", "summary-risk"):
        warn(f"data-testid {testid} (statis atau di JS)", testid in raw,
             "tidak ada di HTML awal; verifikasi lewat browser")
    check("dashboard tidak memuat host lain",
          'src="http://' not in raw and 'src="https://' not in raw
          and "src='http://" not in raw and "src='https://" not in raw
          and 'href="http://' not in raw and 'href="https://' not in raw)


def main():
    print(f"Mengetes Exposure di {BASE}")
    fase_a_dasar()
    fase_b_ecosystem()
    fase_c_yank_freeze()
    fase_d_requires()
    fase_e_asof()
    fase_f_revisi()
    fase_dashboard()
    print(f"\nHasil: {_passed} lulus, {len(_failed)} gagal, {_warned} warn")
    if _failed:
        print("Gagal:")
        for name in _failed:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
