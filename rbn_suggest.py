"""RBN check for log_check (desktop app): suggested corrections for calls.

Runs callcheck.check (the Reverse Beacon Network archive for the contest days
plus Super Check Partial, copied from logan) and merges its findings into
log_check's per-QSO analysis:

  rbn_level / rbn_suggest / rbn_p / rbn_why
        the call was probably copied wrong; the suggested call and why.
        Tested on 9 CQ WW CW logs against the public logs: "likely" flags
        were really busted 84% of the time, "possible" 40%.
  dupe_cleared
        log_check's own near-dupe check (a call worked once, one letter off a
        call worked 3+ times) is cleared when RBN or Super Check Partial shows
        the call is a real station: in SCP, or spotted more than twice. On the
        same logs that kept 25 of its 29 real busts and dropped 147 of its 184
        flags (precision 16% -> 68%).

Findings are keyed by each record's _LCID, so they stay attached to the right
QSO after edits and deletes, and disappear once that QSO's call is changed.
The RBN days are downloaded once (about 70 MB per contest day; logmiss's
cache next to this folder is reused).
"""

from hamcore import cty
from hamcore.locate import parse_qth

import callcheck

NEAR_DUPE_MAX_SPOTS = 2      # a near-dupe call RBN spotted more often than this is real


def default_qth(records):
    """'grid' or 'lat,lon' to offer as the QTH: MY_GRIDSQUARE, else the
    station call's location (US/VE call-area centroid)."""
    for r in records:
        g = (r.get("MY_GRIDSQUARE") or "").strip()
        if parse_qth(g):
            return g
    call = next((r.get("STATION_CALLSIGN") for r in records if r.get("STATION_CALLSIGN")), "")
    loc = cty.locate_call(call) if call else None
    if loc and loc.get("lat") is not None:
        return f"{loc['lat']:.2f},{loc['lon']:.2f}"
    return ""


def run(records, qth, radius_km=1500, progress=None, **kw):
    """Run the RBN check. Returns callcheck's report plus `by_lcid`.
    kw goes to callcheck.check (scp=, grids=, roots= for tests)."""
    home = parse_qth(qth or "")
    if not home:
        raise ValueError("enter your QTH as a grid square or lat,lon")
    rep = callcheck.check(records, home, radius_km, progress=progress, **kw)
    if rep.get("error"):
        raise ValueError(rep["error"])
    by = {}
    for f in rep["flags"]:
        r = records[f["i"]]
        by[r.get("_LCID", f["i"])] = f
    rep["by_lcid"] = by
    return rep


def merge(records, result, report):
    """Add the RBN findings to log_check's analysis `result` (in place)."""
    per = result["per_record"]
    spots = report.get("call_spots", {})
    in_scp = set(report.get("call_in_scp", []))
    by = report.get("by_lcid", {})
    likely = possible = cleared = 0
    for i, r in enumerate(records):
        p = per[i]
        call = (r.get("CALL") or "").upper().strip()
        p.update(rbn_level="", rbn_suggest="", rbn_p=None, rbn_why="", dupe_cleared="")
        f = by.get(r.get("_LCID", i))
        if f and f["call"].upper() == call:
            p["rbn_level"] = f["level"]
            p["rbn_suggest"] = f["suggest"]
            p["rbn_p"] = f["p"]
            p["rbn_why"] = "; ".join(f["reasons"])
            likely += f["level"] == "likely"
            possible += f["level"] == "possible"
        if p.get("dupe_of"):
            k = callcheck.call_key(call)
            if k in in_scp or spots.get(k, 0) > NEAR_DUPE_MAX_SPOTS:
                p["dupe_cleared"] = p["dupe_of"]
                p["dupe_of"] = ""
                cleared += 1
    result["rbn_likely"] = likely
    result["rbn_possible"] = possible
    result["dupe_cleared"] = cleared
    result["dupe_count"] = sum(1 for p in per if p.get("dupe_of"))
    result["rbn_days"] = report.get("days", [])
    result["rbn_near_skimmers"] = report.get("near_skimmers")
    return result


def suggestion(info):
    """(call, text, why) of the suggested correction for one QSO, or None."""
    if info.get("rbn_suggest"):
        lvl = info["rbn_level"]
        return (info["rbn_suggest"], f"→ {info['rbn_suggest']} (RBN {lvl}, {round(100 * info['rbn_p'])}%)",
                info.get("rbn_why", ""))
    if info.get("dupe_of"):
        return (info["dupe_of"], f"→ {info['dupe_of']} (near-dupe)",
                "worked once, one letter off a call worked 3+ times in this log")
    return None
