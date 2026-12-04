# log_check

A small desktop tool for **sanity-checking a ham-radio contest log** before you
submit it. Load an ADIF (`.adi`/`.adif`) or Cabrillo (`.log`) log and it runs
five checks, highlighting the suspect QSOs in an editable table so you can fix or
delete them.

It reuses the ADIF/Cabrillo parsing and the ARRL-DXCC → ITU callsign-series
country-resolution chain from the **Contest_Plan** project.

## What it checks (at a glance)

Each QSO is run through five independent checks; the **Flags** column names
every hit and rows are colored **pink** (rare), **yellow** (any other issue),
or **orange** (both).

| Flag | Check | What it catches |
|------|-------|-----------------|
| `RARE` | **Rare DXCC** | A worked callsign that resolves to a "most-wanted" entity (`rare.json`, 82 entities) — in a normal log, almost always a busted call. Conservative: only a *confident* prefix match flags. |
| `EXCH` | **Exchange bust** | A station whose received exchange isn't consistent across its QSOs (a station sends the same exchange all contest). Field auto-detected (`CQZ`, `RX_PWR`, `STATE`, …); offers one-click fixes. |
| `ZONE` | **Zone vs. entity** | A logged CQ/ITU zone that doesn't match the zone implied by the resolved DXCC entity — usually a busted call or a mis-typed zone. |
| `CALL!` / `CALL?` | **Callsign plausibility** | A callsign that's **malformed** (`CALL!`, wrong shape) or **unresolved** (`CALL?`, maps to no DXCC/ITU country — an exotic prefix that's usually a typo). |
| `DUPE?` | **Near-dupe / UBN** | A call worked **once** that's a single letter off a busier call worked 3+ times with the same prefix — a likely mis-copy. The Review window lists the busier station's QSOs for reference and offers a one-click correction. |

Flagged QSOs appear in an editable table and in a step-through **Review**
window; fixes you apply are written back when you **Save…**. Each check is
described in full below.

## Repository & status

- **GitHub:** <https://github.com/WU6P/log_check> — public, MIT licensed.
- **Live web app (GitHub Pages):** <https://wu6p.github.io/log_check/> — served
  from the `docs/` folder; no install, runs entirely in the browser.
- **Tests:** 34 Python (`python3 test_log_check.py`) + 29 JavaScript
  (`cd docs && node test_logcore.mjs`), all passing.

## The checks

Rows are highlighted **pink** for a rare-DXCC hit and **yellow** for any of the
other issues (orange when both fire); the **Flags** column names each
(`RARE`, `EXCH`, `ZONE`, `CALL?`/`CALL!`, `DUPE?`).

**1. Rare DXCC (pink).**
Every worked callsign is resolved to its DXCC entity. If that entity is on the
"most wanted" list (`rare.json`, 82 entities) the QSO is flagged — in a domestic
contest a stray *P5 / Bouvet / Navassa* is almost always a busted callsign worth
an eyeball. The resolver is deliberately conservative: a callsign only earns a
rare flag on a *confident* DXCC match (cty.dat, see *Callsign resolution*
below, or a dxcc.json prefix that keeps every leading letter), so
`KP3/KP4`→Puerto Rico, `KP2`→Virgin Is., `R1`→European Russia and other common calls
aren't mislabelled as their rare island neighbours.

**2. Exchange (highlighted yellow).**
A station sends the *same* exchange all contest, so the received exchange should
agree across every QSO with that station. Pick the exchange field (auto-detected
— `CQZ` for CQ WW, `RX_PWR` for ARRL DX, `SRX_STRING`, `STATE`, … — and
override-able in the drop-down). Then:

* QSOs whose exchange disagrees with what the **same station** gave on its other
  QSOs are flagged.
* If **≥ 90 %** of the whole log carries one value, the contest is treated as a
  *fixed exchange* and lone values that differ from the log-wide majority are
  flagged too.
* A field whose values are nearly all unique (serial numbers) can't be
  cross-checked, so the check is skipped unless you tick **force check**.

**Auto-fix** corrects the clear-cut cases only: when a station's *early* QSO(s)
carry the wrong value but every *later* QSO carries the same right value (a
contiguous run) and that value is a strict majority, the early ones are
corrected to it. Ambiguous cases (ties, scattered values) are highlighted but
left for you to decide.

**3. Zone vs. entity (`ZONE`).**
When the log has a `CQZ`/`ITUZ` zone, it's checked against the worked entity's
real CQ/ITU zone (from `dxcc.json`, plus cty.dat's zone for that prefix). A JA logged as zone 5 (Japan is 25) stands
out. Multi-zone countries (USA `3,4,5`, Canada `1-5`) and entities with an
indeterminate zone are never flagged, so it's quiet on clean logs. Call-area
splits (Hawaii/Alaska/Guam, Asiatic Russia, the Canaries, bare `R<digit>`
calls) resolve — and zone-check — against the right entity through cty.dat.

**4. Callsign plausibility (`CALL!` / `CALL?`).**
Flags a callsign that's **malformed** (wrong shape) or **unresolved** (maps to
no DXCC *or* ITU country — an exotic prefix that's usually a typo).

**5. Near-dupe / UBN (`DUPE?`).**
A call worked **once** whose suffix is a single letter off a call worked 3+
times **with the same prefix** (e.g. `JR2HCZ` vs a busy `JR2SCZ`) is flagged as
a probable mis-copy of that busier station — the classic copy error. The shared
prefix and a suffix of ≥ 3 letters keep it from flagging genuinely different
short contest calls (`S53A` vs `S53D`). In the review window the busier
station's own QSOs are listed in a read-only reference table (band / time /
mode) so you can confirm the mis-copy at a glance, then apply the suggested
correction with one click.

## Editing

* **Inline:** double-click any of the Date / Time / Call / Band / Mode / RST /
  Exchange cells to edit; the checks re-run and the highlights update.
* **Full editor:** double-click the row number (or select a row and press
  *Edit fields…*) to edit every ADIF field of that QSO, or add a new field.
* **Delete:** select one or more rows and press *Delete QSO* (asks to confirm).
* **Save…** writes the (edited) log back out **in the format it was loaded in**
  — an ADIF in gives an ADIF (`.adi`) out, a Cabrillo `.log` in gives a Cabrillo
  `.log` out. Cabrillo saves are rebuilt in place over the original file, so the
  header, footer and every untouched token (the whole sent side) are preserved
  verbatim; only edited calls / exchanges / times change and deleted QSOs drop.
  Save also writes a companion **`<name>_changes.txt`** report: the check-results
  summary, a field-by-field summary of every QSO modified / removed / added, and a
  unified diff of the original vs the saved log — keep it with your log entry as a
  record of exactly what you corrected.
* **Help** opens a panel describing the checks, the local-data policy, and the
  accepted input / output formats.

## RBN check (desktop app only)

**RBN check…** compares every call in the log with two public references:

- the **Reverse Beacon Network archive** for the contest days: how often every
  skimmer in the world spotted each call, and what the skimmers near you
  heard;
- **Super Check Partial**, the list of calls active in contests.

A call is probably copied wrong when RBN never heard it, it is not in Super
Check Partial and you worked it once, while a call one letter away (or with
two neighbouring letters swapped) was spotted many times.

- Such QSOs are flagged **RBN!** (likely) or **RBN?** (possible).
- The **Suggestion** column shows the likely right call. Hover it for the
  reasons.
- Select rows and press **Use suggested call** to change them. The change goes
  into the `_changes.txt` report on Save.
- **show only flagged QSOs** hides the rest of the table.

The same check clears **DUPE?** flags whose call RBN or Super Check Partial
shows is a real station. It clears a flag when the call is in Super Check
Partial or RBN spotted it more than twice.

Tested on 9 CQ WW CW logs (2023 and 2024; US, Europe, Japan; big and small
stations). The ground truth was the public logs: a logged call is busted when
it did not submit a log and a look-alike is in 20 times more of 600 sampled
logs.

| check | flags that were really busted | busts found |
|---|---|---|
| near-dupe (log only) | 16% | 4% |
| near-dupe after the RBN / SCP clean-up | 68% | 3% (25 of its 29) |
| RBN likely | 84% | 12% |
| RBN possible | 40% | 28% |

Check against your recording before you change a call. Callers in a run
pile-up seldom call CQ, so RBN often has never heard them.

Two other RBN ideas were tested and left out, because the public logs showed
they would mislead:

- **"logged on the wrong band"**: RBN heard the station on another band
  within 3 minutes. The other station's own log agreed with your band in 154
  of 159 checked cases.
- **"your clock was off"**: a 5-minute error could not be told from normal
  spot timing.

The engine (`callcheck.py`, `rbn_rbnarchive.py`, `rbn_skimmers.py`) is
copied from [logan](https://github.com/WU6P/logan), and a test keeps the
copies identical. `rbn_suggest.py` merges its findings into log_check's
checks. The first check of a contest downloads its RBN days (about 70 MB per
day, cached in `data/`; a `../logmiss` cache is reused) and Super Check
Partial (0.4 MB). **Clear RBN cache…** deletes the downloaded days, and days
not used for 14 days are deleted automatically at each RBN check (never the
days being checked). The web version does not have the RBN check.

## Running

Needs PyQt5. A self-contained virtualenv is the easiest path:

```sh
python3 -m venv .venv
.venv/bin/pip install PyQt5
./run.sh                     # or: .venv/bin/python log_check.py
```

## Tests

The whole engine (`logcore.py`) is GUI-free and unit-tested:

```sh
python3 test_log_check.py    # 59 tests, pure stdlib — no PyQt5 needed
```

## Files

| file | purpose |
|------|---------|
| `log_check.py`     | PyQt5 GUI |
| `logcore.py`       | parsing, DXCC/rarity resolution, exchange analysis (stdlib) |
| `test_log_check.py`| unit tests for `logcore.py` and the RBN check |
| `rbn_suggest.py`   | RBN check: runs `callcheck` and merges its suggestions into the checks |
| `callcheck.py`, `rbn_rbnarchive.py`, `rbn_skimmers.py` | RBN + Super Check Partial call check, copied from logan |
| `hamcore/` | vendored shared core: ADIF, `cty` (cty.dat) and `dxcc.json` / `itu.json` / `rare.json` |

## Web version (runs in a browser / GitHub Pages)

A fully client-side JavaScript port lives in [`docs/`](docs/) — same five checks,
same editing, but no install and no server, so it can be hosted free on GitHub
Pages (which serves straight from a `/docs` folder). `docs/logcore.js` mirrors
`logcore.py` and `docs/test_logcore.mjs` mirrors this project's tests (46).
See [`docs/README.md`](docs/README.md) for running it locally and deploying.

## Callsign resolution

Callsigns are resolved with AD1C's **cty.dat** first (`hamcore.cty`, data in
`hamcore/data/cty.json`; the web page loads `docs/cty.json`). It is the country
file N1MM and the other contest loggers use. It lists call-area splits (NP4 = Puerto Rico,
VK9X = Christmas I., T4 = Cuba), island entities and ~23,000 exact calls one by
one, and gives each prefix its own CQ/ITU zone. The rarity check uses its ARRL
entity code. The zone check uses the entity's zone set from `dxcc.json` plus
cty.dat's zone for that prefix or call (so VE2IM in zone 2 is not flagged).

For a QSO more than a year older than the cty.dat file, exact-call entries that
move a call to the US/Canadian mainland are skipped (KH7X lives in the US now,
but his 2015 QSOs were from Hawaii).

The old chain (`dxcc.json` longest prefix with the confidence rule, the
curated `_PREFIX_OVERRIDES`, then the ITU series) is only the fallback for the
calls cty.dat cannot place. `logcore.py` and `docs/logcore.js` are parallel
implementations, kept in sync by the mirror test suites; change both.
