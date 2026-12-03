"""Callsign -> country from AD1C's cty.dat (data/cty.json, built by
tools/build_cty.py): the country file N1MM and the other contest loggers
score with.

Why this exists next to `locate`: dxcc.json comes from the ARRL PDF, which
keeps only coarse prefix blocks, so call-area and WAE splits collapse into a
parent (NP4 -> USA instead of Puerto Rico, VK9X -> Australia instead of
Christmas I., IT9 -> Italy instead of Sicily, KG6xx -> Guantanamo Bay...).
cty.dat lists those prefixes one by one, with their own CQ/ITU zones and
~23,000 exact-call exceptions. A CQ WW N6RO log counted ~30 country mults
short through the PDF table.

    from hamcore import cty
    r = cty.resolve("NP4A")     # {'name': 'Puerto Rico', 'dxcc': 'Puerto Rico',
                                #  'code': '202', 'cq': 8, 'itu': 11, 'cont': 'NA',
                                #  'lat': 18.2, 'lon': -66.5, 'wae': False}

- `name`  the CQ WW / WAE country (counts Sicily, Shetland... separately)
- `dxcc`  the ARRL DXCC entity, in dxcc.json's spelling (WAE folds into its
          parent: Sicily -> Italy); `code` is its ARRL number
- `cq`, `itu`, `cont`  for this prefix or call, not just the entity default

Exact-call entries describe where a licensee is *now* (the file's date,
`VERSION`). For older logs, `resolve(call, exact=False)` skips the ones that
move a call to the US / Canadian mainland (KH7X and KL7LT moved there; their
old contest QSOs were from Hawaii / Alaska). `exact_for(date)` picks the
setting from a QSO date.

`locate_call(call)` is a drop-in for `locate.locate_call` (same dict, plus
cq/itu) that asks cty.dat first and falls back to the dxcc.json/ITU chain.
"""
# ---------------------------------------------------------------------------
# VENDORED from hamcore 1.1.0 -- do not edit here.
# Edit AI/hamcore/hamcore/cty.py and re-run:
#     python3 -m hamcore.vendor sync
# ---------------------------------------------------------------------------

import datetime as _dt
import json
import re

from . import data_path, locate as _locate

_D = json.loads(data_path("cty.json").read_text(encoding="utf-8"))
VERSION = _D["version"]
ENTITIES = _D["entities"]
_PREFIX = _D["prefix"]
_EXACT = _D["exact"]
_MAINLAND = {"United States", "Canada"}
_SKIP = {"P", "M", "MM", "AM", "QRP", "A", "R", "B", "LH", "J", "LGT"}
_AREA = re.compile(r"^(\d?[A-Z]{1,2})\d")
# cty.dat files every KG4 call under Guantanamo Bay, but only KG4 + one or two
# letters is Guantanamo; KG4 + three letters is an ordinary US call. Loggers
# special-case it, so do we.
_KG4_US = re.compile(r"^KG4[A-Z]{3}$")

# exact entries younger than this before VERSION are trusted for a QSO
EXACT_WINDOW_DAYS = 365


def _rec(row):
    e = ENTITIES[row[0]]
    r = dict(e)
    if len(row) > 1 and row[1] is not None:
        r["cq"] = row[1]
    if len(row) > 2 and row[2] is not None:
        r["itu"] = row[2]
    if len(row) > 3 and row[3] is not None:
        r["cont"] = row[3]
    return r


def _lookup(base):
    if _KG4_US.match(base):
        base = "K4" + base[3:]
    for n in range(len(base), 0, -1):
        row = _PREFIX.get(base[:n])
        if row is not None:
            return _rec(row)
    return None


def _keep_exact(call, exact):
    """exact=False (a log older than the cty.dat file): drop an exact entry
    that moves a call *to* the US / Canadian mainland from the place its
    prefix says (KH7X, KL7LT: holders of Hawaii / Alaska calls who moved).

    Entries the other way are kept: a mainland-format call listed as DX is
    usually a long-time resident (KV4FZ in the US Virgin Is., KG6DX on Guam).
    Sometimes it is a recent move (AA7LE, listed as Hawaii now, was on the
    mainland in the 2024 CBS), but nothing in the file tells the two apart.
    Special-event entries (TO calls, DP1POL, 4U1A...) are kept."""
    if exact:
        return True
    e = ENTITIES[_EXACT[call][0]]["name"]
    if e not in _MAINLAND:
        return True
    p = _lookup(call)
    return p is None or p["name"] == e


def exact_for(qso_date):
    """True when a QSO on `qso_date` (date, datetime or 'YYYYMMDD') is recent
    enough for cty.dat's exact-call entries to describe it."""
    if not qso_date or not VERSION:
        return True
    if isinstance(qso_date, str):
        try:
            qso_date = _dt.datetime.strptime(qso_date[:8], "%Y%m%d").date()
        except ValueError:
            return True
    if isinstance(qso_date, _dt.datetime):
        qso_date = qso_date.date()
    ver = _dt.date.fromisoformat(VERSION)
    return (ver - qso_date).days <= EXACT_WINDOW_DAYS


def resolve(call, exact=True):
    """cty record for a callsign, or None.

    Order: exact '=CALL' entry; for portable calls, a separate prefix part
    decides (DL/W1AW -> Germany, W1AW/KH6 -> Hawaii) and a lone digit moves
    the call area (JA1XX/3 -> JA3); then the longest matching prefix."""
    call = (call or "").upper().strip()
    if not call:
        return None
    if call in _EXACT and _keep_exact(call, exact):
        return _rec(_EXACT[call])
    parts = [p for p in call.split("/") if p]
    if len(parts) == 1:
        return _lookup(call)
    cand = [p for p in parts if p not in _SKIP]
    if not cand:
        return _lookup(parts[0])
    home = max(cand, key=len)
    digits = [p for p in cand if p.isdigit()]
    others = [p for p in cand if p is not home and not p.isdigit()]
    if others:
        r = _lookup(min(others, key=len))
        if r:
            return r
    if digits:
        moved = _AREA.sub(lambda m: m.group(1) + digits[0], home, count=1)
        r = _lookup(moved)
        if r:
            return r
    if home in _EXACT and _keep_exact(home, exact):
        return _rec(_EXACT[home])
    return _lookup(home)


def locate_call(call, exact=True):
    """`locate.locate_call` with cty.dat first: {'entity', 'lat', 'lon',
    'cont', 'src', 'cq', 'itu'}. `entity` is the DXCC entity in dxcc.json's
    spelling; US / Canadian calls get their call-area centroid. Calls cty.dat
    cannot place go to `locate.locate_call` (src 'dxcc' / 'itu' / 'none')."""
    r = resolve(call, exact)
    if r is None:
        return _locate.locate_call(call)
    lat, lon, _ = _locate.refine_domestic(call, r["dxcc"], r["lat"], r["lon"])
    return {"entity": r["dxcc"], "lat": lat, "lon": lon, "cont": r["cont"],
            "src": "cty", "cq": r["cq"], "itu": r["itu"]}
