"""Where is each skimmer?

RBN's archive CSV has no skimmer location, only its callsign. The RBN
skimmer status page lists each skimmer's grid square, so it is fetched once
and cached in data/skimmers.json ({call: grid}). A skimmer not on that page
falls back to its callsign's location (cty.dat; US/Canada call-area
centroid), which is marked so the UI can show it as approximate.
"""

# Copied from logan/rbn_skimmers.py -- keep the two in step (test_log_check checks they match).

# Copied from logmiss/skimmers.py -- keep the two in step (test_logan checks they match).


import json
import os
import re
import urllib.request
from datetime import datetime, timezone

from hamcore import cty, locate

STATUS_URL = "https://www.reversebeacon.net/cont_includes/status.php?t=skt"
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "skimmers.json")

_ROW = re.compile(r"[?&]c=([A-Z0-9/\-#]+)&(?:amp;)?t=de\".*?<td>\s*([A-Ra-r]{2}\d{2}(?:[A-Xa-x]{2})?)\s*</td>",
                  re.S)


def parse_status(html):
    """{skimmer call: grid} from the RBN skimmer status page."""
    out = {}
    for tr in re.split(r"<tr[\s>]", html):     # one row at a time: a row
        m = _ROW.search(tr)                       # without a grid must not
        if m:                                     # borrow the next row's
            call, grid = m.group(1).upper(), m.group(2)
            out.setdefault(call, grid[:4].upper() + grid[4:].lower())
    return out


def refresh(path=CACHE, timeout=30):
    req = urllib.request.Request(STATUS_URL, headers={"User-Agent": "Mozilla/5.0 logmiss"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        html = r.read().decode("utf-8", "replace")
    grids = parse_status(html)
    if len(grids) < 50:
        raise RuntimeError(f"skimmer page parsed to only {len(grids)} grids")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"fetched": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "grids": grids},
                  f, indent=0, sort_keys=True)
    return grids


def load_grids(path=CACHE):
    try:
        with open(path) as f:
            d = json.load(f)
        return d.get("grids", {}), d.get("fetched")
    except (OSError, ValueError):
        return {}, None


def position(skimmer, grids):
    """(lat, lon, source) for a skimmer call; source 'grid' / 'call' / None."""
    call = skimmer.upper()
    for key in (call, locate.strip_spotter(call)):
        g = grids.get(key)
        if g:
            ll = locate.maiden_to_latlon(g)
            if ll:
                return ll[0], ll[1], "grid"
    base = locate.strip_spotter(call)
    # 'K2PO/7' operates from call area 7: move the digit before locating.
    m = re.match(r"^([A-Z]{1,2}\d?[A-Z]*?)(\d)([A-Z]+)/(\d)$", base)
    if m:
        base = m.group(1) + m.group(4) + m.group(3)
    loc = cty.locate_call(base)
    if loc and loc.get("lat") is not None:
        return loc["lat"], loc["lon"], "call"
    return None, None, None
