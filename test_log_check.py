#!/usr/bin/env python3
"""Tests for log_check's core engine (logcore.py). Pure stdlib, no GUI.

    python3 test_log_check.py        # or: python3 -m unittest -v
"""

import json
import os
import pathlib
import unittest

import hamcore

import logcore as lc


def adif(*recs):
    """Build an ADIF document from (field=value) dicts for round-trip tests."""
    out = ["header <EOH>"]
    for r in recs:
        out.append(" ".join(f"<{k}:{len(str(v))}>{v}" for k, v in r.items()) + " <EOR>")
    return "\n".join(out)


def qso(call, date="20260101", time="000000", **extra):
    d = {"CALL": call, "QSO_DATE": date, "TIME_ON": time}
    d.update(extra)
    return d


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
class TestParsing(unittest.TestCase):
    def test_adif_basic(self):
        recs = lc.parse_adif_records(
            "x <EOH> <CALL:4>W1AW <BAND:3>20M <MODE:2>CW <EOR>"
            " <CALL:5>K3EST <BAND:3>15M <MODE:3>SSB <EOR>")
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["CALL"], "W1AW")
        self.assertEqual(recs[1]["MODE"], "SSB")

    def test_adif_tag_inside_value(self):
        # A value containing "<EOR>" must not split the record early.
        recs = lc.parse_adif_records("<EOH> <CALL:4>W1AW <COMMENT:10><EOR> hack <EOR>")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["COMMENT"], "<EOR> hack")

    def test_cabrillo_basic(self):
        text = ("START-OF-LOG: 3.0\n"
                "QSO: 14025 CW 2026-01-01 0000 N6RO 599 25 JJ0VNR 599 KW\n"
                "QSO: 21025 CW 2026-01-01 0001 N6RO 599 25 BD3TE 599 100\n"
                "X-QSO: 21025 CW 2026-01-01 0002 N6RO 599 25 DUPE 599 100\n")
        recs = lc.parse_cabrillo_records(text)
        self.assertEqual(len(recs), 2)            # X-QSO skipped
        self.assertEqual(recs[0]["CALL"], "JJ0VNR")
        self.assertEqual(recs[0]["BAND"], "20M")
        self.assertEqual(recs[0]["SRX_STRING"], "KW")
        self.assertEqual(recs[1]["SRX_STRING"], "100")

    def test_records_from_text_dispatch(self):
        self.assertEqual(len(lc.records_from_text("<EOH> <CALL:4>W1AW <EOR>")), 1)
        self.assertEqual(
            len(lc.records_from_text("QSO: 14025 CW 2026-01-01 0000 N6RO 599 1 W1AW 599 2")), 1)

    def test_serialize_roundtrip(self):
        recs = lc.parse_adif_records(adif(qso("W1AW", BAND="20M")))
        recs[0]["_internal"] = "ignore me"
        out = lc.serialize_adif(recs)
        again = lc.parse_adif_records(out)
        self.assertEqual(again[0]["CALL"], "W1AW")
        self.assertEqual(again[0]["BAND"], "20M")
        self.assertNotIn("_INTERNAL", again[0])     # underscore keys not written

    def test_detect_format(self):
        self.assertEqual(lc.detect_format("<EOH> <CALL:4>W1AW <EOR>"), "adif")
        self.assertEqual(
            lc.detect_format("START-OF-LOG: 3.0\nQSO: 14025 CW 2026-01-01 0000 "
                             "N6RO 599 25 W1AW 599 1"), "cabrillo")

    def test_cabrillo_roundtrip_preserves_file(self):
        text = ("START-OF-LOG: 3.0\n"
                "CONTEST: CQ-WW-CW\n"
                "QSO: 14025 CW 2026-01-01 0000 N6RO 599 25 JJ0VNR 599 KW\n"
                "X-QSO: 21025 CW 2026-01-01 0002 N6RO 599 25 DUPE 599 100\n"
                "END-OF-LOG:\n")
        recs = lc.records_from_text(text)
        out = lc.serialize_cabrillo(recs, text)
        # header / footer / X-QSO kept verbatim, QSO untouched round-trips
        self.assertIn("CONTEST: CQ-WW-CW", out)
        self.assertIn("END-OF-LOG:", out)
        self.assertIn("X-QSO: 21025 CW 2026-01-01 0002 N6RO 599 25 DUPE 599 100", out)
        self.assertIn("JJ0VNR", out)
        self.assertEqual(len(lc.parse_cabrillo_records(out)), 1)

    def test_cabrillo_roundtrip_applies_call_edit(self):
        text = ("QSO: 14025 CW 2026-01-01 0000 N6RO 599 25 JJ0VNR 599 KW\n"
                "QSO: 21025 CW 2026-01-01 0001 N6RO 599 25 BD3TE 599 100\n")
        recs = lc.records_from_text(text)
        recs[0]["CALL"] = "JA0VNR"          # fix a busted call
        del recs[1]                          # delete the second QSO
        out = lc.serialize_cabrillo(recs, text)
        self.assertIn("JA0VNR", out)
        self.assertNotIn("JJ0VNR", out)
        self.assertNotIn("BD3TE", out)       # deleted line dropped
        # sent side (MYCALL N6RO, sent exch 599 25) survives untouched
        self.assertIn("N6RO 599 25 JA0VNR", out)

    def test_cabrillo_no_edit_byte_identical(self):
        # padded columns + trailing spaces + CRLF must survive an untouched save
        text = ("START-OF-LOG: 3.0\r\n"
                "CALLSIGN: K3EST\r\n"
                "QSO:   14036 CW 2026-06-20 0000 K3EST    599 77   JH4UYB   599 61   \r\n"
                "QSO:   21025 CW 2026-06-20 0001 K3EST    599 77   JA8RUZ   599 67   \r\n"
                "END-OF-LOG:\r\n")
        recs = lc.records_from_text(text)
        self.assertEqual(lc.serialize_cabrillo(recs, text), text)

    def test_cabrillo_edit_keeps_column_alignment(self):
        # an edited line must keep the same column layout as untouched lines
        line = ("QSO:   14036 CW 2026-06-20 0000 K3EST         599 77     "
                "JH4UYB        599 61       ")
        text = "START-OF-LOG: 3.0\r\n" + line + "\r\n" + line.replace(
            "JH4UYB", "JA8RUZ") + "\r\nEND-OF-LOG:\r\n"
        recs = lc.records_from_text(text)
        recs[0]["SRX_STRING"] = "71"          # same-length exchange fix
        out = lc.serialize_cabrillo(recs, text)
        edited = [ln for ln in out.splitlines() if "JH4UYB" in ln][0]
        # value changed, but the call still starts at the same column as before
        self.assertIn("599 71", edited)
        self.assertEqual(line.index("JH4UYB"), edited.index("JH4UYB"))
        self.assertEqual(len(edited), len(line))         # width preserved

    def test_cabrillo_edit_shorter_value_pads(self):
        line = ("QSO:   14008 CW 2026-06-20 0416 K3EST         599 77     "
                "JA4MLR        599 2672     ")
        text = line + "\r\n"
        recs = lc.records_from_text(text)
        recs[0]["SRX_STRING"] = "72"          # 2672 -> 72 (shorter)
        out = lc.serialize_cabrillo(recs, text).rstrip("\r\n")
        self.assertIn("599 72", out)
        self.assertEqual(len(out), len(line))            # trailing pad absorbs it

    def test_cabrillo_roundtrip_applies_exchange_edit(self):
        text = "QSO: 14025 CW 2026-01-01 0000 N6RO 599 25 W1AW 599 5\n"
        recs = lc.records_from_text(text)
        recs[0]["SRX_STRING"] = "3"          # corrected received exchange
        out = lc.serialize_cabrillo(recs, text)
        self.assertIn("W1AW 599 3", out)
        self.assertNotIn("599 5", out)

    def test_qso_datetime(self):
        self.assertIsNone(lc.qso_datetime({"QSO_DATE": "bad"}))
        dt = lc.qso_datetime({"QSO_DATE": "20260101", "TIME_ON": "0102"})
        self.assertEqual((dt.hour, dt.minute), (1, 2))


# --------------------------------------------------------------------------
# DXCC / rarity
# --------------------------------------------------------------------------
class TestRare(unittest.TestCase):
    def test_entity_resolution(self):
        self.assertEqual(lc.entity_of("W1AW"), "United States of America")
        self.assertEqual(lc.entity_of("JJ0VNR"), "Japan")

    def test_rare_flag(self):
        # P5 (DPR of Korea) is rank 1 on the most-wanted list.
        self.assertEqual(lc.rare_rank("P5DX"), 1)
        # An ordinary US call is not rare.
        self.assertIsNone(lc.rare_rank("W1AW"))

    def test_rare_slash_call(self):
        # A /MM or portable indicator shouldn't break resolution.
        self.assertIsNone(lc.rare_rank("W1AW/M"))

    def test_multiletter_prefix_not_swallowed(self):
        # France 'TM' must not collapse to the catch-all 'T' (Kiribati) and get
        # a false rare flag — the original false-positive this guards against.
        self.assertEqual(lc.entity_of("TM6M"), "France")
        self.assertIsNone(lc.rare_rank("TM6M"))
        # A genuine rare DX op from Desecheo (KP5/...) is still flagged.
        self.assertIsNotNone(lc.rare_rank("KP5/NP3VI"))

    def test_coarse_prefix_overrides(self):
        # Common KP4/Puerto Rico and R1/European-Russia calls must not be
        # mislabelled as their rare neighbours (Navassa / Franz Josef Land).
        self.assertEqual(lc.entity_of("KP4CC"), "Puerto Rico")
        self.assertIsNone(lc.rare_rank("KP4CC"))
        self.assertEqual(lc.entity_of("R1DX"), "European Russia")
        self.assertIsNone(lc.rare_rank("R1DX"))
        # But the genuinely rare neighbours still resolve and flag.
        # cty.dat: Franz Josef Land is RI1F plus a few exact R1FJ calls;
        # a made-up R1FJ is ordinary European Russia.
        self.assertEqual(lc.rare_rank("RI1FJ"), 51)     # Franz Josef Land
        self.assertEqual(lc.rare_rank("R1FJM"), 51)
        self.assertEqual(lc.rare_rank("KP1AA"), 31)     # Navassa I.

    def test_cty_splits(self):
        # Splits the coarse dxcc.json chain got wrong without an override.
        self.assertEqual(lc.entity_of("NP4A"), "Puerto Rico")
        self.assertEqual(lc.entity_of("T42A"), "Cuba")          # not Kiribati
        self.assertEqual(lc.entity_of("HF9A"), "Poland")       # not S. Shetland
        self.assertEqual(lc.entity_of("KG6ABC"), "United States of America")
        self.assertEqual(lc.entity_of("KG4ABC"), "United States of America")
        self.assertIsNone(lc.rare_rank("KG6ABC"))
        self.assertEqual(lc.entity_of("IT9A"), "Italy")         # WAE folds to DXCC
        self.assertEqual(lc.entity_of("VK9XX"), "Christmas I.")

    def test_cty_zone_added(self):
        # VE2IM is in zone 2 (cty exact entry); Canada's set alone would flag it.
        self.assertIsNone(lc.zone_problem(qso("VE2IM", CQZ="2")))
        self.assertIsNotNone(lc.zone_problem(qso("VE3AA", CQZ="14")))

    def test_cty_old_log_moved_licensee(self):
        # KH7X now lives on the mainland; a 2015 QSO was with Hawaii.
        self.assertEqual(lc.entity_of("KH7X"), "United States of America")
        self.assertEqual(lc.entity_of("KH7X", False), "Hawaii")
        self.assertIsNone(lc.zone_problem(qso("KH7X", date="20151128", CQZ="31")))

    def test_analyze_counts_rare(self):
        recs = [qso("W1AW"), qso("P5DX"), qso("K3EST")]
        res = lc.analyze(recs, exchange_field="")
        self.assertEqual(res["rare_count"], 1)
        self.assertEqual(res["per_record"][1]["rank"], 1)
        self.assertIsNone(res["per_record"][0]["rank"])


# --------------------------------------------------------------------------
# Zone vs. entity
# --------------------------------------------------------------------------
class TestZone(unittest.TestCase):
    def test_zone_parse(self):
        self.assertEqual(lc._parse_zones("25"), {25})
        self.assertEqual(lc._parse_zones("3,4,5"), {3, 4, 5})
        self.assertEqual(lc._parse_zones("1-5"), {1, 2, 3, 4, 5})
        self.assertIsNone(lc._parse_zones("(G)"))      # marker -> indeterminate
        self.assertIsNone(lc._parse_zones(None))

    def test_zone_mismatch(self):
        self.assertEqual(lc.zone_problem({"CALL": "JA1ABC", "CQZ": "5"})[1], 5)  # JA is 25
        self.assertIsNone(lc.zone_problem({"CALL": "JA1ABC", "CQZ": "25"}))

    def test_multizone_giant_not_flagged(self):
        self.assertIsNone(lc.zone_problem({"CALL": "W1AW", "CQZ": "5"}))     # US 3,4,5
        self.assertIsNone(lc.zone_problem({"CALL": "VE3XYZ", "CQZ": "5"}))   # VE 1-5
        self.assertEqual(lc.zone_problem({"CALL": "W1AW", "CQZ": "8"})[1], 8)  # outside 3-5

    def test_analyze_zone_count(self):
        recs = [qso("JA1ABC", CQZ="25"), qso("JA2DEF", CQZ="5")]
        res = lc.analyze(recs, exchange_field="")
        self.assertEqual(res["zone_count"], 1)
        self.assertTrue(res["per_record"][1]["zone_bust"])
        self.assertEqual(res["per_record"][1]["zone_exp"], "25")


# --------------------------------------------------------------------------
# Callsign plausibility
# --------------------------------------------------------------------------
class TestCallProblem(unittest.TestCase):
    def test_good_call(self):
        self.assertEqual(lc.call_problem("W1AW"), "")
        self.assertEqual(lc.call_problem("JX9X"), "")

    def test_malformed(self):
        self.assertEqual(lc.call_problem("ABCDEF"), "malformed")   # no digit
        self.assertEqual(lc.call_problem(""), "malformed")
        self.assertEqual(lc.call_problem("12345"), "malformed")    # no letter

    def test_unresolved(self):
        self.assertEqual(lc.call_problem("0Q1QQ"), "unresolved")   # well-formed, no country

    def test_analyze_callbad_count(self):
        res = lc.analyze([qso("W1AW"), qso("0Q1QQ")], exchange_field="")
        self.assertEqual(res["callbad_count"], 1)
        self.assertEqual(res["per_record"][1]["call_bad"], "unresolved")


# --------------------------------------------------------------------------
# Near-dupe (UBN-style)
# --------------------------------------------------------------------------
class TestNearDupe(unittest.TestCase):
    def test_suffix_split(self):
        self.assertEqual(lc._suffix_split("K3EST"), ("K3", "EST"))
        self.assertEqual(lc._suffix_split("JR2HCZ"), ("JR2", "HCZ"))
        self.assertIsNone(lc._suffix_split("NODIGIT"))   # no number
        self.assertIsNone(lc._suffix_split("K3"))        # no suffix

    def test_near_dupe_of_busy_station(self):
        recs = [qso("K3EST")] * 3 + [qso("K3FST")] + [qso("W1AW")]
        d = lc.near_dupes(recs)
        self.assertEqual(d.get("K3FST"), "K3EST")        # suffix EST vs FST
        self.assertNotIn("W1AW", d)

    def test_number_or_prefix_diff_not_flagged(self):
        # IO8T vs IO3T differ in the number, JE1X vs JH1X in the prefix —
        # different stations, not a suffix mis-copy.
        self.assertEqual(lc.near_dupes([qso("IO3T")] * 3 + [qso("IO8T")]), {})
        self.assertEqual(lc.near_dupes([qso("JH1JNJ")] * 3 + [qso("JE1JNJ")]), {})

    def test_no_dupe_when_anchor_rare(self):
        # K3EST worked only twice (< freq_min) -> not a confident anchor.
        recs = [qso("K3EST")] * 2 + [qso("K3FST")]
        self.assertEqual(lc.near_dupes(recs), {})

    def test_analyze_dupe_flag(self):
        recs = [qso("K3EST")] * 3 + [qso("K3FST")]
        res = lc.analyze(recs, exchange_field="")
        self.assertEqual(res["dupe_count"], 1)
        self.assertEqual(res["per_record"][3]["dupe_of"], "K3EST")


# --------------------------------------------------------------------------
# Exchange detection
# --------------------------------------------------------------------------
class TestExchangeDetect(unittest.TestCase):
    def test_candidates_exclude_universal_and_app(self):
        recs = [qso("W1AW", BAND="20M", CQZ="5", APP_N1MM_X="1")]
        cands = lc.exchange_candidates(recs)
        self.assertIn("CQZ", cands)
        self.assertNotIn("BAND", cands)
        self.assertNotIn("APP_N1MM_X", cands)

    def test_detect_priority(self):
        recs = [qso(f"W{i}AW", STATE="CA", RST_RCVD="599") for i in range(5)]
        # STATE outranks RST_RCVD in the priority list.
        self.assertEqual(lc.detect_exchange_field(recs), "STATE")


# --------------------------------------------------------------------------
# Exchange consistency / busts
# --------------------------------------------------------------------------
class TestExchangeCheck(unittest.TestCase):
    def test_fixed_contest_flags_outlier(self):
        # 90%+ send zone "3"; one QSO with "8" is a bust.
        recs = [qso(f"W{i}AW", time=f"00{i:02d}00", CQZ="3") for i in range(9)]
        recs.append(qso("K9XYZ", time="001000", CQZ="8"))
        res = lc.analyze(recs, exchange_field="CQZ")
        self.assertTrue(res["is_fixed"])
        self.assertEqual(res["per_record"][-1]["exch_bust"], True)
        self.assertEqual(res["bust_count"], 1)

    def test_per_station_inconsistency(self):
        # Same station, two bands, two different zones -> the minority is flagged.
        recs = [
            qso("DL1ABC", time="000000", BAND="20M", CQZ="14"),
            qso("DL1ABC", time="010000", BAND="15M", CQZ="14"),
            qso("DL1ABC", time="020000", BAND="10M", CQZ="99"),
        ]
        res = lc.analyze(recs, exchange_field="CQZ", force_exchange=True)
        busts = [p["exch_bust"] for p in res["per_record"]]
        self.assertEqual(busts, [False, False, True])

    def test_serial_field_not_applicable(self):
        # Near-unique serials shouldn't be cross-checked (no false busts).
        recs = [qso(f"W{i}AW", SRX=str(i)) for i in range(10)]
        res = lc.analyze(recs, exchange_field="SRX")
        self.assertTrue(res["is_serial"])
        self.assertFalse(res["exch_applicable"])
        self.assertEqual(res["bust_count"], 0)


# --------------------------------------------------------------------------
# Auto-fix rule
# --------------------------------------------------------------------------
class TestAutoFix(unittest.TestCase):
    def test_early_wrong_then_consistent(self):
        # KW logged once as 100 early, then KW twice -> fix the 100 to KW.
        recs = [
            qso("VK9XYZ", time="000000", BAND="20M", RX_PWR="100"),
            qso("VK9XYZ", time="010000", BAND="15M", RX_PWR="KW"),
            qso("VK9XYZ", time="020000", BAND="10M", RX_PWR="KW"),
        ]
        res = lc.analyze(recs, exchange_field="RX_PWR", force_exchange=True)
        self.assertEqual(len(res["fixes"]), 1)
        idx, old, new = res["fixes"][0]
        self.assertEqual((idx, old, new), (0, "100", "KW"))
        lc.apply_fixes(recs, "RX_PWR", res["fixes"])
        self.assertEqual(recs[0]["RX_PWR"], "KW")

    def test_two_qso_disagreement_fixes_older(self):
        recs = [
            qso("DL1ABC", time="000000", CQZ="14"),   # older
            qso("DL1ABC", time="010000", CQZ="99"),   # newer
        ]
        res = lc.analyze(recs, exchange_field="CQZ", force_exchange=True)
        self.assertEqual(res["fixes"], [(0, "14", "99")])   # change the older one

    def test_no_fix_when_tied(self):
        recs = [
            qso("DL1ABC", time="000000", CQZ="14"),
            qso("DL1ABC", time="010000", CQZ="14"),
            qso("DL1ABC", time="020000", CQZ="99"),
            qso("DL1ABC", time="030000", CQZ="99"),
        ]
        res = lc.analyze(recs, exchange_field="CQZ", force_exchange=True)
        self.assertEqual(res["fixes"], [])      # 2 vs 2 -> ambiguous

    def test_no_fix_when_scattered(self):
        # Right value is not a contiguous trailing run -> don't auto-fix.
        recs = [
            qso("DL1ABC", time="000000", CQZ="14"),
            qso("DL1ABC", time="010000", CQZ="99"),
            qso("DL1ABC", time="020000", CQZ="14"),
        ]
        res = lc.analyze(recs, exchange_field="CQZ", force_exchange=True)
        self.assertEqual(res["fixes"], [])

    def test_fix_multiple_early(self):
        recs = [
            qso("ZL7AA", time="000000", RX_PWR="5"),
            qso("ZL7AA", time="010000", RX_PWR="5"),
            qso("ZL7AA", time="020000", RX_PWR="KW"),
            qso("ZL7AA", time="030000", RX_PWR="KW"),
            qso("ZL7AA", time="040000", RX_PWR="KW"),
        ]
        res = lc.analyze(recs, exchange_field="RX_PWR", force_exchange=True)
        # 3 KW (tail) > 2 fives -> both fives corrected.
        self.assertEqual(sorted(f[0] for f in res["fixes"]), [0, 1])
        lc.apply_fixes(recs, "RX_PWR", res["fixes"])
        self.assertTrue(all(r["RX_PWR"] == "KW" for r in recs))


class TestChangeReport(unittest.TestCase):
    """summary_text / change_details / unified_diff / build_change_report."""

    def _tag(self, recs):
        for k, r in enumerate(recs):
            r["_LCID"] = k
        return recs

    def test_summary_text_plain(self):
        recs = [qso("W1AW"), qso("DL1ABC")]
        res = lc.analyze(recs, exchange_field="")
        s = lc.summary_text(res, len(recs))
        self.assertIn("2 QSOs", s)
        self.assertNotIn("<b>", s)              # no HTML

    def test_change_details_modified(self):
        orig = self._tag([qso("W1AW", CQZ="05"), qso("K3EST", CQZ="05")])
        cur = [dict(r) for r in orig]
        cur[0]["CQZ"] = "04"                     # edit one field
        det = lc.change_details(orig, cur)
        self.assertEqual(len(det["modified"]), 1)
        self.assertEqual(det["modified"][0]["n"], 1)
        self.assertEqual(det["modified"][0]["fields"],
                         [{"key": "CQZ", "from": "05", "to": "04"}])
        self.assertEqual(det["removed"], [])
        self.assertEqual(det["added"], [])

    def test_change_details_removed_and_added(self):
        orig = self._tag([qso("W1AW"), qso("K3EST")])
        cur = [dict(orig[0])]                    # dropped K3EST
        cur.append(qso("N6RO"))                  # brand-new (no _LCID)
        det = lc.change_details(orig, cur)
        self.assertEqual([r["call"] for r in det["removed"]], ["K3EST"])
        self.assertEqual([r["call"] for r in det["added"]], ["N6RO"])

    def test_unified_diff_identical_is_empty(self):
        self.assertEqual(lc.unified_diff(["a", "b"], ["a", "b"]), "")

    def test_unified_diff_change(self):
        d = lc.unified_diff(["a", "b", "c"], ["a", "B", "c"])
        self.assertIn("-b", d)
        self.assertIn("+B", d)
        self.assertIn(" a", d)                   # context line kept
        self.assertTrue(d.startswith("--- original"))

    def test_build_change_report_roundtrip(self):
        orig = self._tag([qso("W1AW", CQZ="05"), qso("K3EST", CQZ="05")])
        cur = [dict(r) for r in orig]
        cur[0]["CQZ"] = "04"
        rep = lc.build_change_report(orig, cur, file_name="mylog", fmt="adif",
                                     check_summary="2 QSOs")
        self.assertIn("log_check — change report", rep)
        self.assertIn("mylog.adi", rep)
        self.assertIn("Modified QSOs:", rep)
        self.assertIn("CQZ: '05' -> '04'", rep)
        self.assertIn("== Unified diff", rep)

    def test_build_change_report_no_changes(self):
        orig = self._tag([qso("W1AW")])
        cur = [dict(r) for r in orig]
        rep = lc.build_change_report(orig, cur)
        self.assertIn("no changes", rep)


class TestVendoredHamcore(unittest.TestCase):
    """locate/sun/bands/solar/adif live in hamcore now. Editing the vendored
    copy here instead of the source is the exact failure that let log_check
    resolve India to the South Pole for months, so it is a test."""

    def test_the_vendored_copy_has_not_been_edited(self):
        self.assertEqual(hamcore.verify(), [])

    def test_data_files_match_hamcore(self):
        """These projects still read their own dxcc/itu/rare.json — logan
        generates them — so hamcore does not own them yet. What it can do is
        make divergence loud: this is the exact drift that left log_check
        resolving India to the South Pole, and nine sub-Antarctic entities
        stranded at (-90, 0) in every copy but one."""
        import hamcore
        # The app reads hamcore's copies directly now; docs/ still ships
        # them to the browser for the web build, so that is what can drift.
        here = pathlib.Path(__file__).resolve().parent / "docs"
        for name in ("dxcc.json", "itu.json", "rare.json"):
            mine = here / name
            if not mine.exists():
                continue
            self.assertEqual(
                json.loads(mine.read_text()),
                json.loads(hamcore.data_path(name).read_text()),
                f"{name} has drifted from hamcore — copy one over the other")


class TestRbnCheck(unittest.TestCase):
    """RBN check (desktop): callcheck engine copied from logan + rbn_suggest merge."""

    @classmethod
    def setUpClass(cls):
        import tempfile
        import rbn_rbnarchive
        import rbn_suggest
        cls.rs = rbn_suggest
        cls.root = tempfile.mkdtemp(prefix="logcheck_rbn_")
        rows = []
        def row(sk, dx, t, freq=14025.0, band="20m"):
            return [sk, "", "", str(freq), band, dx, "", "", "CQ", "20", "2024-11-23 " + t, "28", "CW"]
        for m in range(0, 60, 2):                       # K5TR: a big station, ~3000 spots
            rows.append(row("N6TV", "K5TR", f"01:{m:02d}:00"))
            for k in range(100):
                rows.append(row(f"DL{k}ABC", "K5TR", f"01:{m:02d}:30"))
        for m in range(0, 60, 10):                      # W6ABC: a real station worked once
            rows.append(row("N6TV", "W6ABC", f"02:{m:02d}:00", 14040.0))
        rbn_rbnarchive.build_from_rows("20241123", rows, cls.root)
        cab = ["START-OF-LOG: 3.0", "CONTEST: CQ-WW-CW", "CALLSIGN: WU6P",
               "QSO: 14025 CW 2024-11-23 0110 WU6P 599 3 K5TF 599 4",      # busted K5TR
               "QSO: 14040 CW 2024-11-23 0210 WU6P 599 3 W6ABD 599 3",     # look-alike of W6ABC, which is in SCP
               "QSO: 14030 CW 2024-11-23 0211 WU6P 599 3 W1AW 599 5",
               "END-OF-LOG:"]
        cls.recs = lc.records_from_text("\n".join(cab))
        for k, r in enumerate(cls.recs):
            r["_LCID"] = k
        cls.rep = cls.rs.run(cls.recs, "CM97cf", scp={"K5TR", "W1AW", "W6ABC"},
                             grids={"N6TV": "CM97cf"}, roots={"20241123": cls.root})

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.root, ignore_errors=True)

    def test_suggestion_found_and_merged(self):
        res = lc.analyze(self.recs)
        self.rs.merge(self.recs, res, self.rep)
        p = res["per_record"][0]
        self.assertEqual(p["rbn_suggest"], "K5TR")
        self.assertEqual(p["rbn_level"], "likely")
        self.assertIn("never spotted by RBN", p["rbn_why"])
        call, text, why = self.rs.suggestion(p)
        self.assertEqual(call, "K5TR")
        self.assertIn("RBN likely", text)
        self.assertEqual(res["rbn_likely"], 1)
        self.assertFalse(res["per_record"][2]["rbn_level"])       # W1AW is fine

    def test_finding_follows_the_record_and_drops_after_edit(self):
        recs = [dict(r) for r in self.recs]
        recs.insert(0, dict(recs[2], _LCID=99))                    # shift indexes
        res = lc.analyze(recs)
        self.rs.merge(recs, res, self.rep)
        self.assertEqual(res["per_record"][1]["rbn_suggest"], "K5TR")
        recs[1]["CALL"] = "K5TR"                                   # user applied it
        res = lc.analyze(recs)
        self.rs.merge(recs, res, self.rep)
        self.assertEqual(res["per_record"][1]["rbn_suggest"], "")

    def test_near_dupe_cleared_when_rbn_or_scp_knows_the_call(self):
        recs = [{"CALL": c, "QSO_DATE": "20241123", "TIME_ON": "0100", "BAND": b, "_LCID": k}
                for k, (c, b) in enumerate([("OK1ABC", "20M"), ("OK1ABC", "40M"), ("OK1ABC", "15M"),
                                            ("OK1ABD", "20M"), ("OK1ABX", "10M")])]
        res = lc.analyze(recs)
        self.assertEqual(res["per_record"][3]["dupe_of"], "OK1ABC")
        self.assertEqual(res["per_record"][4]["dupe_of"], "OK1ABC")
        rep = {"by_lcid": {}, "call_spots": {"OK1ABD": 40, "OK1ABX": 1}, "call_in_scp": []}
        self.rs.merge(recs, res, rep)
        self.assertEqual(res["per_record"][3]["dupe_of"], "")      # spotted 40x: real
        self.assertEqual(res["per_record"][3]["dupe_cleared"], "OK1ABC")
        self.assertEqual(res["per_record"][4]["dupe_of"], "OK1ABC")  # 1 spot: still suspect
        self.assertEqual(res["dupe_cleared"], 1)
        self.assertEqual(res["dupe_count"], 1)

    def test_default_qth(self):
        self.assertEqual(self.rs.default_qth([{"MY_GRIDSQUARE": "CM97"}]), "CM97")
        q = self.rs.default_qth([{"STATION_CALLSIGN": "WU6P"}])
        self.assertTrue(q and "," in q)

    def test_copies_match_logan(self):
        """callcheck.py and the rbn_ helpers are copies of logan's."""
        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("callcheck.py", "rbn_rbnarchive.py", "rbn_skimmers.py"):
            src = os.path.join(here, "..", "logan", name)
            if not os.path.exists(src):
                self.skipTest("logan not next to log_check")
            mine = [ln for ln in open(os.path.join(here, name)).read().splitlines()
                    if not ln.startswith("# Copied from logan/")]
            ref = open(src).read().splitlines()
            self.assertEqual([ln for ln in mine if ln.strip()], [ln for ln in ref if ln.strip()],
                             f"{name} has drifted from logan/{name}: copy it again")


if __name__ == "__main__":
    unittest.main(verbosity=2)
