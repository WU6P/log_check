"""Callsign check: which calls in your log were probably copied wrong?

Two references, both public:
  RBN            the Reverse Beacon Network archive for the contest days: how
                 often every skimmer in the world spotted each call, and what
                 the skimmers near you heard (data.reversebeacon.net, the same
                 per-day cache logmiss uses; logmiss's cache is reused).
  Super Check    MASTER.SCP from supercheckpartial.com, the list of calls
  Partial        active in contests.

For each QSO the look-alikes of the logged call are the calls one edit away
(a letter changed, added or dropped) or with two neighbouring letters swapped.
A look-alike is a candidate when RBN spotted it far more often than the logged
call (or it is in SCP and the logged call is not), and your log does not have
it on that band already.

A logistic model then scores how likely the QSO is a miscopy. It was fitted
on CQ WW CW 2023/2024 against the public logs (a logged call is busted when it
did not submit a log and a look-alike is in 20x more of 600 sampled logs) and
tested leave-one-station-out on 9 stations (US, EU, JA, big and small):

    likely   (>= 0.5)  81% of flags really busted, 12% of busts found,
                       suggested call right 82% of the time
    possible (>= 0.3)  45% really busted, 41% of busts found, 62% right

What decides it, strongest first: the logged call was never spotted by RBN,
it is not in SCP, it is in your log only once, and the look-alike was spotted
many times. Callers in your run rarely call CQ, so they are often not on RBN:
treat every flag as a suggestion to check against your recording, not a fix.
"""

# Copied from logan/callcheck.py -- keep the two in step (test_log_check checks they match).

import math
import os
import threading
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from hamcore import bands as hbands, cty, locate
from hamcore.adif import qso_datetime

import rbn_rbnarchive as rbnarchive
import rbn_skimmers as skimmers

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SCP_PATH = os.path.join(DATA, "MASTER.SCP")
SCP_URL = "https://www.supercheckpartial.com/MASTER.SCP"
LOGMISS_RBN = os.path.join(HERE, "..", "logmiss", "data", "rbn")
LOGMISS_SKIMMERS = os.path.join(HERE, "..", "logmiss", "data", "skimmers.json")

# P(miscopy) = 1 / (1 + exp(-z)),
# z = W0 + W_C*log10(spots of logged call + 1) + W_Y*log10(spots of look-alike + 1)
#       + W_SCP*[logged call in SCP] + W_CNT*log10(QSOs with it in your log)
#       + W_HEARD*[logged call heard near you on that band]
W0, W_C, W_Y, W_SCP, W_CNT, W_HEARD = -0.88, -1.09, 0.32, -1.42, -0.81, -0.23
LIKELY, POSSIBLE = 0.5, 0.3
MAX_DAYS = 4
FREQ_DT, FREQ_DF = 600, 1.0      # "on your frequency": +-10 min, +-1 kHz

_SUFFIX = {"P", "M", "MM", "AM", "QRP", "A", "B", "R", "LH"}
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/"


def call_key(call):
    """Station part of a call: 'DL/W1AW' -> 'W1AW', 'OH0X/P' -> 'OH0X'."""
    parts = [p for p in (call or "").upper().strip().split("/") if p]
    if not parts:
        return ""
    keep = [p for p in parts if p not in _SUFFIX and not p.isdigit()] or parts
    return max(keep, key=len)


def neighbours(c):
    """Strings one edit (insert, delete, substitute) or one adjacent swap from c."""
    out = set()
    for i in range(len(c) + 1):
        for ch in ALPHABET:
            out.add(c[:i] + ch + c[i:])
        if i < len(c):
            out.add(c[:i] + c[i + 1:])
            for ch in ALPHABET:
                out.add(c[:i] + ch + c[i + 1:])
        if i < len(c) - 1:
            out.add(c[:i] + c[i + 1] + c[i] + c[i + 2:])
    out.discard(c)
    return out


def probability(spots_c, spots_y, c_in_scp, n_in_log, c_heard):
    z = (W0 + W_C * math.log10(spots_c + 1) + W_Y * math.log10(spots_y + 1)
         + W_SCP * bool(c_in_scp) + W_CNT * math.log10(max(n_in_log, 1)) + W_HEARD * bool(c_heard))
    return 1 / (1 + math.exp(-z))


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------

def load_scp(path=SCP_PATH):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return {ln.strip().upper() for ln in f
                    if ln.strip() and not ln.startswith(("#", "!"))}
    except OSError:
        return set()


def refresh_scp(path=SCP_PATH, timeout=30):
    req = urllib.request.Request(SCP_URL, headers={"User-Agent": "logan"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    calls = {ln.strip().upper() for ln in body.decode("utf-8", "replace").splitlines()
             if ln.strip() and not ln.startswith(("#", "!"))}
    if len(calls) < 1000:
        raise RuntimeError(f"MASTER.SCP has only {len(calls)} calls")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)
    return calls


def qso_rows(records):
    """logan records -> [{i, dt, call, band, freq (kHz or None)}]."""
    out = []
    for i, r in enumerate(records):
        dt = qso_datetime(r)
        call = (r.get("CALL") or "").upper().strip()
        if not dt or not call:
            continue
        freq = None
        try:
            f = float(r.get("FREQ") or "")
            freq = f * 1000 if f < 1000 else f      # ADIF MHz, Cabrillo kHz
        except ValueError:
            pass
        band = hbands.normalize(r.get("BAND") or "") or (hbands.band_for(freq) if freq else "") or ""
        out.append({"i": i, "dt": dt, "call": call, "band": band, "freq": freq})
    return out


def contest_days(rows):
    """UTC days to check: all of them when the log spans <= MAX_DAYS, else
    the busiest run of MAX_DAYS consecutive days (a whole-year ADIF)."""
    per = Counter(r["dt"].date() for r in rows)
    if not per:
        return [], False
    days = sorted(per)
    if (days[-1] - days[0]).days < MAX_DAYS:
        return [d.strftime("%Y%m%d") for d in days], False
    best, best_n = None, -1
    for d in days:
        n = sum(per.get(d + timedelta(k), 0) for k in range(MAX_DAYS))
        if n > best_n:
            best, best_n = d, n
    return [(best + timedelta(k)).strftime("%Y%m%d") for k in range(MAX_DAYS)
            if per.get(best + timedelta(k))], True


def cache_roots():
    """The RBN cache folders this check reads: its own, and logmiss's when present."""
    roots = [rbnarchive.DATA]
    if os.path.isdir(LOGMISS_RBN):
        roots.append(LOGMISS_RBN)
    return roots


def cache_usage():
    return rbnarchive.usage(cache_roots())


def cache_clear():
    """Delete every cached RBN day in cache_roots(). Returns (days, bytes)."""
    days, freed = [], 0
    for root in cache_roots():
        d, f = rbnarchive.clear(root)
        days += d
        freed += f
    return days, freed


def day_root(day):
    """Use logmiss's cached day when it has one; otherwise logan's own cache."""
    if rbnarchive.have(day, LOGMISS_RBN):
        return LOGMISS_RBN
    return rbnarchive.DATA


# --------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------

def check(records, home, radius_km=1500, progress=None, scp=None, grids=None, roots=None):
    """records: logan QSO dicts; home: (lat, lon). Returns the report dict.
    roots: {day: cache dir} to override where RBN days come from (tests)."""
    say = progress or (lambda m: None)
    rows = qso_rows(records)
    days, trimmed = contest_days(rows)
    if not days:
        return {"error": "no QSOs with a date and time"}
    keep = set(days)
    rows = [r for r in rows if r["dt"].strftime("%Y%m%d") in keep]
    # housekeeping: drop cached days nobody has used for two weeks (never these)
    for root in (set(roots.values()) if roots else cache_roots()):
        rbnarchive.prune(root, keep=keep)
    if scp is None:
        scp = load_scp()
        if not scp:
            say("downloading Super Check Partial")
            try:
                scp = refresh_scp()
            except Exception as e:
                say(f"Super Check Partial unavailable ({e}); RBN only")
                scp = set()
    if grids is None:
        grids, _ = skimmers.load_grids()
        if not grids:
            grids, _ = skimmers.load_grids(LOGMISS_SKIMMERS)
        if not grids:
            try:
                grids = skimmers.refresh()
            except Exception:
                grids = {}
    lat0, lon0 = home
    base = datetime.strptime(days[0], "%Y%m%d")
    glob, near = Counter(), defaultdict(list)
    near_sk = set()
    for d in days:
        root = (roots or {}).get(d) or day_root(d)
        rbnarchive.ensure(d, root, progress=say)
        say(f"{d}: reading spots")
        D = rbnarchive.load(d, root)
        off = (D.base - base).total_seconds()
        for i, c in enumerate(D.calls):
            glob[call_key(c)] += D.spots[i]
        for sk in D.skimmers:
            sl, so, _ = skimmers.position(sk, grids)
            if sl is None or locate.gc_km(lat0, lon0, sl, so) > radius_km:
                continue
            near_sk.add(sk)
            for sec, dx, fr, band, db, wpm, tx in D.spots_of(sk):
                near[call_key(dx)].append((off + sec, band, fr))
    for k in near:
        near[k].sort()
    say("checking calls")

    logged_band = defaultdict(set)
    count = Counter()
    for r in rows:
        k = call_key(r["call"])
        logged_band[r["band"]].add(k)
        count[k] += 1
    heard_band = defaultdict(set)
    for k, sp in near.items():
        for _, b, _ in sp:
            heard_band[k].add(b)

    cand_cache = {}
    flags = []
    for r in rows:
        c = call_key(r["call"])
        if not c:
            continue
        if c not in cand_cache:
            g = glob.get(c, 0)
            cand_cache[c] = [y for y in neighbours(c)
                             if glob.get(y, 0) >= max(10, 3 * max(g, 1)) or (y in scp and c not in scp)]
        cands = [y for y in cand_cache[c] if y not in logged_band[r["band"]]]
        if not cands:
            continue
        y = max(cands, key=lambda v: (v in scp, glob.get(v, 0)))
        gc, gy = glob.get(c, 0), glob.get(y, 0)
        p = probability(gc, gy, c in scp, count[c], r["band"] in heard_band.get(c, ()))
        if p < POSSIBLE:
            continue
        t = (r["dt"] - base).total_seconds()
        seen = on_freq(near.get(y, ()), t, r["band"], r["freq"])
        reasons = []
        reasons.append("never spotted by RBN" if gc == 0 else f"spotted {gc}x by RBN")
        reasons.append("not in Super Check Partial" if c not in scp else "in Super Check Partial")
        if count[c] == 1:
            reasons.append("only QSO with this call in your log")
        reasons.append(f"{y}: spotted {gy}x by RBN" + (", in Super Check Partial" if y in scp else ""))
        if seen:
            reasons.append(f"{y} was spotted on {seen['freq']:.1f} kHz at "
                           f"{(base + timedelta(seconds=seen['t'])).strftime('%H%Mz')} by a skimmer near you")
        rc = cty.resolve(y)
        flags.append({
            "i": r["i"], "time": r["dt"].strftime("%Y-%m-%d %H:%M"), "band": r["band"],
            "freq": r["freq"], "call": r["call"], "suggest": y,
            "suggest_country": rc["name"] if rc else "",
            "p": round(p, 2), "level": "likely" if p >= LIKELY else "possible",
            "spots_logged": gc, "spots_suggest": gy, "in_scp": c in scp, "suggest_in_scp": y in scp,
            "times_in_log": count[c], "on_freq": bool(seen), "reasons": reasons,
        })
    flags.sort(key=lambda f: (-f["p"], f["time"]))
    logged = {call_key(r["call"]) for r in rows}
    return {
        # evidence for every logged call, so other checks (log_check's
        # near-dupes) can tell a real station from a likely bust
        "call_spots": {k: glob.get(k, 0) for k in sorted(logged) if k},
        "call_in_scp": sorted(k for k in logged if k in scp),
        "days": days, "trimmed": trimmed, "qsos": len(rows), "flags": flags,
        "n_likely": sum(f["level"] == "likely" for f in flags),
        "n_possible": sum(f["level"] == "possible" for f in flags),
        "near_skimmers": len(near_sk), "radius_km": radius_km, "scp_calls": len(scp),
        "home": {"lat": lat0, "lon": lon0},
    }


def on_freq(spots, t, band, freq):
    """A spot of the look-alike on this band within FREQ_DT/FREQ_DF of the QSO."""
    import bisect
    i = bisect.bisect_left(spots, (t - FREQ_DT,))
    while i < len(spots) and spots[i][0] <= t + FREQ_DT:
        st, b, f = spots[i]
        if b == band and (freq is None or abs(f - freq) <= FREQ_DF):
            return {"t": st, "freq": f}
        i += 1
    return None


# --------------------------------------------------------------------------
# Background job for the web page (downloads can take a minute)
# --------------------------------------------------------------------------

JOB = {"running": False, "msg": "", "error": None, "result": None}
_LOCK = threading.Lock()


def start(records, home, radius_km=1500):
    with _LOCK:
        if JOB["running"]:
            return False
        JOB.update(running=True, msg="starting", error=None, result=None)

    def run():
        try:
            JOB["result"] = check(records, home, radius_km, progress=lambda m: JOB.update(msg=m))
            JOB["msg"] = "done"
        except Exception as e:
            JOB["error"] = f"{type(e).__name__}: {e}"
            if "404" in str(e):
                JOB["error"] += " (RBN publishes each day's archive on the next day)"
        finally:
            JOB["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return True
