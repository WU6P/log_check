"""RBN daily archive -> compact per-skimmer cache.

The Reverse Beacon Network publishes one zip per UTC day at
https://data.reversebeacon.net/rbn_history/YYYYMMDD.zip, holding a CSV:

    callsign,de_pfx,de_cont,freq,band,dx,dx_pfx,dx_cont,mode,db,date,speed,tx_mode

A contest day is ~6 million rows and ~70 MB zipped; parsing it with the csv
module takes ~11 s. Every analysis only needs the spots of the 5-50 skimmers
near the user, plus a few global counts per spotted call (to grade busted
calls). So each day is converted once into:

    data/rbn/YYYYMMDD.idx.json   skimmer -> (offset, length, n) + the call table
                                 + global counts per call
    data/rbn/YYYYMMDD.bin        one zlib block per skimmer of fixed records

and the zip is deleted (keep it with keep_zip=True). Only "CQ" spots are kept
(not BEACON / NCDXF B / DX), since the question is who was calling CQ.
"""

# Copied from logan/rbn_rbnarchive.py -- keep the two in step (test_log_check checks they match).

# Copied from logmiss/rbnarchive.py -- keep the two in step (test_logan checks they match).

import csv
import io
import json
import os
import re
import struct
import time
import urllib.request
import zipfile
import zlib
from datetime import datetime, timezone

URL = "https://data.reversebeacon.net/rbn_history/{day}.zip"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data", "rbn")

# sec-of-day, call id, freq*10, band id, dB, wpm, tx-mode id
REC = struct.Struct("<IIIBbBB")
BANDS = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m",
         "10m", "6m", "4m", "2m", "other"]
BAND_ID = {b: i for i, b in enumerate(BANDS)}
TXMODES = ["CW", "RTTY", "other"]
TX_ID = {m: i for i, m in enumerate(TXMODES)}
FORMAT = 1
MAX_UNUSED_DAYS = 14      # a cached day not read for this long is deleted (prune)


def paths(day, root=DATA):
    return (os.path.join(root, day + ".zip"),
            os.path.join(root, day + ".idx.json"),
            os.path.join(root, day + ".bin"))


def have(day, root=DATA):
    _, idx, bin_ = paths(day, root)
    if not (os.path.exists(idx) and os.path.exists(bin_)):
        return False
    try:
        with open(idx) as f:
            return json.load(f).get("format") == FORMAT
    except (OSError, ValueError):
        return False


def download(day, root=DATA, progress=None, timeout=60):
    """Fetch the day's zip (to .part, then rename). Returns the zip path."""
    os.makedirs(root, exist_ok=True)
    zpath = paths(day, root)[0]
    if os.path.exists(zpath) and zipfile.is_zipfile(zpath):
        return zpath
    req = urllib.request.Request(URL.format(day=day),
                                 headers={"User-Agent": "logmiss/1.0"})
    tmp = zpath + ".part"
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress:
                progress(f"{day}: downloading {got >> 20}/{total >> 20} MB")
    os.replace(tmp, zpath)
    return zpath


def _rows(zpath):
    with zipfile.ZipFile(zpath) as z:
        name = z.namelist()[0]
        with z.open(name) as f:
            r = csv.reader(io.TextIOWrapper(f, encoding="utf-8", errors="replace"))
            header = next(r, None)
            for row in r:
                if len(row) >= 13:
                    yield row


def build_from_rows(day, rows, root=DATA):
    """Write the cache for one day from an iterable of CSV rows (13 columns)."""
    os.makedirs(root, exist_ok=True)
    calls, call_id = [], {}
    per_sk = {}                 # skimmer -> bytearray of records
    g_spots, g_sk = {}, {}      # call id -> total CQ spots / set of skimmers
    for row in rows:
        if row[8] != "CQ":
            continue
        sk = row[0].strip().upper()
        dx = row[5].strip().upper()
        if not sk or not dx:
            continue
        ts = row[10]
        try:
            sec = int(ts[11:13]) * 3600 + int(ts[14:16]) * 60 + int(ts[17:19])
            freq = int(round(float(row[3]) * 10))
            db = max(-128, min(127, int(row[9])))
        except (ValueError, IndexError):
            continue
        try:
            wpm = max(0, min(255, int(row[11] or 0)))
        except ValueError:
            wpm = 0
        cid = call_id.get(dx)
        if cid is None:
            cid = call_id[dx] = len(calls)
            calls.append(dx)
        b = BAND_ID.get(row[4].strip().lower(), BAND_ID["other"])
        tx = TX_ID.get(row[12].strip().upper(), TX_ID["other"])
        buf = per_sk.get(sk)
        if buf is None:
            buf = per_sk[sk] = bytearray()
        buf += REC.pack(sec, cid, freq, b, db, wpm, tx)
        g_spots[cid] = g_spots.get(cid, 0) + 1
        s = g_sk.get(cid)
        if s is None:
            g_sk[cid] = {sk}
        else:
            s.add(sk)
    _, idx_path, bin_path = paths(day, root)
    index, off = {}, 0
    with open(bin_path + ".part", "wb") as f:
        for sk in sorted(per_sk):
            blob = zlib.compress(bytes(per_sk[sk]), 6)
            f.write(blob)
            index[sk] = [off, len(blob), len(per_sk[sk]) // REC.size]
            off += len(blob)
    meta = {"format": FORMAT, "day": day, "calls": calls,
            "spots": [g_spots.get(i, 0) for i in range(len(calls))],
            "skimmers_per_call": [len(g_sk.get(i, ())) for i in range(len(calls))],
            "skimmers": index, "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with open(idx_path + ".part", "w") as f:
        json.dump(meta, f, separators=(",", ":"))
    os.replace(bin_path + ".part", bin_path)
    os.replace(idx_path + ".part", idx_path)
    return meta


def ensure(day, root=DATA, progress=None, keep_zip=False):
    """Make sure the day's cache exists (download + build if needed)."""
    if have(day, root):
        return
    zpath = download(day, root, progress)
    if progress:
        progress(f"{day}: indexing (~20 s)")
    build_from_rows(day, _rows(zpath), root)
    if not keep_zip:
        os.remove(zpath)
    if progress:
        progress(f"{day}: ready")


# --------------------------------------------------------------------------
# Cache housekeeping. The idx.json file's modification time is the day's
# "last used" time: load() refreshes it every time an analysis reads the day.
# --------------------------------------------------------------------------

_DAYFILE = re.compile(r"^(\d{8})\.(idx\.json|bin|zip)(\.part)?$")


def touch(day, root=DATA):
    _, idx, _ = paths(day, root)
    try:
        os.utime(idx, None)
    except OSError:
        pass


def cached(root=DATA):
    """[{day, bytes, last_used (epoch s)}] for every day in the cache, oldest use first."""
    days = {}
    try:
        names = os.listdir(root)
    except OSError:
        return []
    for n in names:
        m = _DAYFILE.match(n)
        if not m:
            continue
        p = os.path.join(root, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        d = days.setdefault(m.group(1), {"day": m.group(1), "bytes": 0, "idx": None, "other": 0})
        d["bytes"] += st.st_size
        if m.group(2) == "idx.json" and not m.group(3):
            d["idx"] = st.st_mtime
        else:
            d["other"] = max(d["other"], st.st_mtime)
    out = []
    for d in days.values():
        # last used = when an analysis last read the index; a download that
        # never got indexed counts from its file time
        out.append({"day": d["day"], "bytes": d["bytes"],
                    "last_used": d["idx"] if d["idx"] is not None else d["other"]})
    return sorted(out, key=lambda d: d["last_used"])


def usage(roots=(DATA,)):
    """{days, bytes, roots: [...]} over one or more cache folders."""
    seen, out = set(), {"days": 0, "bytes": 0, "roots": []}
    for root in roots:
        root = os.path.realpath(root)
        if root in seen:
            continue
        seen.add(root)
        c = cached(root)
        out["roots"].append({"root": root, "days": len(c), "bytes": sum(d["bytes"] for d in c)})
        out["days"] += len(c)
        out["bytes"] += sum(d["bytes"] for d in c)
    return out


def _remove_day(day, root):
    freed = 0
    for n in os.listdir(root):
        m = _DAYFILE.match(n)
        if m and m.group(1) == day:
            p = os.path.join(root, n)
            try:
                freed += os.path.getsize(p)
                os.remove(p)
            except OSError:
                pass
    for k in [k for k in _LOADED if k[0] == root and k[1] == day]:
        _LOADED.pop(k, None)
    return freed


def prune(root=DATA, keep=(), max_unused_days=MAX_UNUSED_DAYS, now=None):
    """Delete cached days not used for `max_unused_days`, except `keep`
    (the days the current analysis needs). Returns (days removed, bytes freed)."""
    now = time.time() if now is None else now
    keep = set(keep)
    removed, freed = [], 0
    for d in cached(root):
        if d["day"] in keep:
            continue
        if now - d["last_used"] > max_unused_days * 86400:
            freed += _remove_day(d["day"], root)
            removed.append(d["day"])
    return removed, freed


def clear(root=DATA, keep=()):
    """Delete every cached day (the cache-clean button). Returns (days, bytes)."""
    keep = set(keep)
    removed, freed = [], 0
    for d in cached(root):
        if d["day"] not in keep:
            freed += _remove_day(d["day"], root)
            removed.append(d["day"])
    return removed, freed


class Day:
    """A loaded day: the index in memory, skimmer blocks decoded on demand."""

    def __init__(self, day, root=DATA):
        self.day = day
        _, idx_path, self.bin_path = paths(day, root)
        with open(idx_path) as f:
            m = json.load(f)
        self.calls = m["calls"]
        self.spots = m["spots"]
        self.skimmers_per_call = m["skimmers_per_call"]
        self.skimmers = m["skimmers"]
        self.base = datetime.strptime(day, "%Y%m%d")
        self._blocks = {}

    def spots_of(self, skimmer):
        """[(sec_of_day, dx, freq_khz, band, db, wpm, txmode), ...]"""
        if skimmer in self._blocks:
            return self._blocks[skimmer]
        ent = self.skimmers.get(skimmer)
        if not ent:
            return []
        off, ln, _ = ent
        with open(self.bin_path, "rb") as f:
            f.seek(off)
            raw = zlib.decompress(f.read(ln))
        out = [(s, self.calls[c], fr / 10.0, BANDS[b], db, w, TXMODES[t])
               for s, c, fr, b, db, w, t in REC.iter_unpack(raw)]
        self._blocks[skimmer] = out
        return out

    def global_counts(self):
        """{call: (spots, distinct skimmers)} for the whole day."""
        return {c: (self.spots[i], self.skimmers_per_call[i])
                for i, c in enumerate(self.calls)}


_LOADED = {}


def load(day, root=DATA):
    touch(day, root)                     # last used = now
    key = (root, day)
    if key not in _LOADED:
        if len(_LOADED) >= 6:
            _LOADED.pop(next(iter(_LOADED)))
        _LOADED[key] = Day(day, root)
    return _LOADED[key]
