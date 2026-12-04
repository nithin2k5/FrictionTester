"""Scanned labels: traceability code and the model check (no hardware, no database)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import re  # noqa: E402

from friction_tester.label_scan import ScanError, fields, parse, trace_code  # noqa: E402

M = dict(alc="P367M400", part="43790-BM400")
GS, RS, EOT = "\x1d", "\x1e", "\x04"
# The SELECT / SHIFT cable label (ISO 15434 format 06), as the scanner sends it
LABEL = (f"[)>{RS}06{GS}VT007{GS}P43790BM400{GS}SP367M400{GS}T261023I1G1A0000118{GS}"
         f"C67.1,81.3,104.1,108.9,-0.45,+0.08{GS}{RS}{EOT}")


def lbl(trace="261023I1G1A0000118", part="43790BM400", alc="P367M400", sep=True):
    text = LABEL.replace("261023I1G1A0000118", trace).replace("P43790BM400", "P" + part)
    text = text.replace("SP367M400", "S" + alc)
    return text if sep else re.sub("[\x1d\x1e\x04]", "", text)


def test_the_machine_label():
    got = parse(LABEL, **M)
    assert got == {"trace": "261023I1G1A0000118", "alc": "P367M400", "part": "43790-BM400"}
    assert fields(LABEL)[:4] == ["VT007", "P43790BM400", "SP367M400", "T261023I1G1A0000118"]


def test_separators_dropped_by_the_scanner_and_case():
    plain = lbl(sep=False)
    assert fields(plain) == []
    assert parse(plain, **M)["trace"] == "261023I1G1A0000118"
    assert parse(plain.lower(), alc="p367m400", part="43790bm400")["trace"] == "261023I1G1A0000118"


def test_a_label_of_another_model_is_refused():
    with pytest.raises(ScanError, match="part number 43790-BM400"):
        parse(lbl(part="43790BM500"), **M)
    with pytest.raises(ScanError, match="ALC code P367M400"):
        parse(lbl(alc="P367M401"), **M)
    with pytest.raises(ScanError, match="no traceability code"):
        parse(LABEL.replace("T261023I1G1A0000118", "X1"), **M)
    with pytest.raises(ScanError, match="no traceability code"):
        parse("43790BM400 P367M400", **M)
    with pytest.raises(ScanError, match="empty"):
        parse("  ", **M)


def test_wrong_part_says_what_the_label_holds():
    from friction_tester.label_scan import WrongPart
    with pytest.raises(WrongPart) as err:
        parse(lbl(part="58810K1000"), **M)
    assert err.value.missing == [("part number", "43790-BM400")]
    assert err.value.on_label == {"part": "58810K1000", "alc": "P367M400"}
    with pytest.raises(WrongPart) as err:
        parse(lbl(part="58810K1000", alc="Q1", sep=False), **M)
    assert [n for n, _v in err.value.missing] == ["part number", "ALC code"] and err.value.on_label["part"] == ""


def test_the_model_needs_part_number_and_alc():
    with pytest.raises(ScanError, match="no ALC code"):
        parse(LABEL, part="43790-BM400")
    with pytest.raises(ScanError, match="no part number / ALC code"):
        parse(LABEL)


def test_trace_code():
    assert trace_code(LABEL) == "261023I1G1A0000118"
    assert trace_code(lbl(trace="261124I1G1@0000007", sep=False)) == "261124I1G1@0000007"


def test_label_printer_fills_the_trace_fields():
    from friction_tester import label_printer
    f = label_printer.fields({"label_shift": "AB12TR2", "trace_shift": "TR2", "cable": "SHIFT", "verdict": "OK"})
    assert f["TRACE"] == "TR2" and f["TRACE_SHIFT"] == "TR2" and f["TRACE_SELECT"] == ""
    assert f["LABEL"] == "AB12TR2" and f["CABLE"] == "SHIFT"
    out = label_printer.render(b"^FD{TRACE}^FS {CABLE}", f)
    assert out == b"^FDTR2^FS SHIFT"


def test_settings_v11_turns_scanning_on():
    from friction_tester.config import migrate
    new = migrate({"settings_version": 10, "test": {"skip_scan": True, "label_rule": {"mode": "none"}}})
    assert new["settings_version"] == 16 and new["test"]["skip_scan"] is False
    assert "label_rule" not in new["test"] and "scanned label" in new["migrated"][0]


def test_settings_v12_drops_the_label_formats():
    from friction_tester.config import migrate
    new = migrate({"settings_version": 11, "test": {"scan": {"formats": ["{ALC}{TRACE}"], "unique_trace": True}}})
    assert new["settings_version"] == 16 and new["test"]["scan"] == {"unique_trace": False}
    assert "part number" in new["migrated"][0] and "unique_trace turned off" in new["migrated"][1]


# ------------------------------------------------------------------ Test Console scan logic
class _Entry:
    def __init__(self, text=""):
        self.text = text

    def get(self):
        return self.text

    def delete(self, *_a):
        self.text = ""

    def insert(self, _i, text):
        self.text = text

    def config(self, **_k):
        pass

    def focus_set(self):
        pass


class _Ctl:
    def __init__(self):
        self.sent = []

    def submit(self, *cmd):
        self.sent.append(cmd)


class _SyncThread:
    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


def _console(monkeypatch, scanned=None):
    """The scan methods of TestConsolePage on a stand-in page (fake DB, printer, Tk)."""
    from friction_tester import db
    from friction_tester.ui import test_console as tc
    taken = {} if scanned is None else scanned
    errors = []

    def claim(trace, label, model="", model_type="", cable="", alc=""):
        if trace in taken:
            raise db.DuplicateTrace(trace, {"TS_RESULT": taken[trace], "TS_CABLE": "select"})
        taken[trace] = "TESTING"

    monkeypatch.setattr(db, "init_database", lambda: None)
    monkeypatch.setattr(db, "claim_trace", claim)
    monkeypatch.setattr(db, "finish_trace", lambda t, uid, res: taken.__setitem__(t, res))
    monkeypatch.setattr(db, "release_trace", lambda t: taken.pop(t, None))
    monkeypatch.setattr(tc.threading, "Thread", _SyncThread)
    monkeypatch.setattr(tc, "save_settings", lambda settings: None)      # never the real settings.json
    monkeypatch.setattr(tc.messagebox, "showerror", lambda title, text, parent=None: errors.append(title))
    monkeypatch.setattr(tc.messagebox, "showwarning", lambda title, text, parent=None: errors.append((title, text)))

    class Page:
        for name in ("on_scan", "_dispatch_scan", "_parse_label", "_claim_scan", "_log_scan",
                     "_finish_scans", "_release_scans", "_skip_scan", "_pc_part_done",
                     "_outline_scan_box", "_scan_box_expected", "_shift_scan_blocker", "_scans_dropped", "_wrong_part",
                     "_not_ready_popup", "_not_ready_reason", "_console_not_ready", "_ng_part_done",
                     "NG_BOX_TEXT", "_date_problem", "_note_part_date"):
            locals()[name] = getattr(tc.TestConsolePage, name)

        def __init__(self):
            self.settings = {"test": {"select": {"model": "58810-K1000"}, "model_type": "AT",
                                      "part_number": "43790-BM400",
                                      "model_info": {"MM_ALC_CODE": "P367M400"}, "skip_scan": False,
                                      "scan": {"unique_trace": True}}}
            self.scan_entries = {"select": _Entry(), "shift": _Entry()}
            self._claims, self._scanned, self._scan_busy, self._alive = {}, {}, False, True
            self._flow, self.pc, self.shared = "scan_both", True, False
            self.ctl, self.status, self.printed = _Ctl(), [], []
            self.counters = {"target": 0}

        def after(self, _ms, fn):
            fn()

        def _set_flow(self, state):
            self._flow = state

        def _pc_info(self):
            return {"model": "M", "type": "AT", "conditions": {}}

        def _set_status(self, text, *_a, **_k):
            self.status.append(text)

        def _print_label(self, record, what="Part OK"):
            if record.get("verdict") == "OK":
                self.printed.append((record.get("cable"), record.get("trace_select") or record.get("trace_shift")))

        def _append_result_row(self, record):
            pass

        def _show_ng_popup(self):
            pass

        def _date_popup(self, why):
            errors.append(("PC date", why))

        def scan(self, key, text):
            self.scan_entries[key].text = text
            self.on_scan(key)

    page = Page()
    page.store = type("Store", (), {"submit": lambda self, rec: None, "pending": lambda self: [],
                                    "retry": lambda self: None})()
    return page, taken, errors


INFO = {"model": "M", "type": "AT", "conditions": {}}


def test_console_both_labels_are_scanned_unique_and_matching(monkeypatch):
    """AT and MT: the SELECT label, then the SHIFT label (each its own code); the SHIFT label
    goes to the controller with the test conditions and starts the part."""
    S1, H1, OLD = "261023I1G1A0000002", "261023I1G1A0000003", "261023I1G1A0000001"
    page, taken, errors = _console(monkeypatch, scanned={OLD: "OK"})
    assert page._scan_box_expected() == "select"
    page.scan("shift", lbl(H1))                                      # SELECT comes first
    assert page.ctl.sent == [("scan", "shift", lbl(H1), "")] and H1 not in taken
    page.scan("select", lbl(S1, part="58810K1000", alc="X1"))        # another model's label
    assert errors == ["Wrong part"] and len(page.ctl.sent) == 1 and page.scan_entries["select"].get() == ""
    page.scan("shift", lbl(H1, part="58810K1000"))                   # wrong part, even in the wrong box
    assert errors == ["Wrong part", "Wrong part"] and len(page.ctl.sent) == 1
    page.scan("select", lbl(OLD))                                    # tested before
    assert errors[-1] == "Label already tested" and len(page.ctl.sent) == 1
    page.scan("select", lbl(S1))
    assert page.ctl.sent[-1] == ("scan", "select", lbl(S1), S1) and taken[S1] == "TESTING"
    assert page._scan_box_expected() == "shift"
    page.scan("select", lbl(H1))                                     # SELECT box already done
    assert page.ctl.sent[-1] == ("scan", "select", lbl(H1), "") and H1 not in taken
    page.scan("shift", lbl(S1))                                      # the SELECT cable's label again
    assert errors[-1] == "Wrong label" and len(page.ctl.sent) == 3
    page.scan("shift", lbl(H1, sep=False))
    assert page.ctl.sent[-1] == ("scan", "shift", lbl(H1, sep=False), H1, INFO)
    assert page._scan_box_expected() is None
    page._flow = "run_both"
    page._pc_part_done({"part_id": "P1", "type": "AT", "model": "58810-K1000", "verdict": "NG",
                        "trace_select": S1, "trace_shift": H1,
                        "stages": [{"stage": "select", "verdict": "OK"}, {"stage": "shift", "verdict": "NG"}]})
    assert taken[S1] == "OK" and taken[H1] == "NG"
    assert page.printed == []                                       # SHIFT NG: no label at all
    assert page._ng_pending and page._console_not_ready() == page.NG_BOX_TEXT   # NG box first
    assert page._shift_scan_blocker() == page.NG_BOX_TEXT


def test_console_label_scanned_while_not_ready_says_why(monkeypatch):
    page, taken, errors = _console(monkeypatch)
    page._flow = "idle"
    page.scan("select", lbl("261023I1G1A0000008"))
    title, text = errors[-1]
    assert title == "Not ready" and "enter the Lot Qty" in text
    assert not page.ctl.sent and page.scan_entries["select"].get() == ""
    page.counters["target"], page._arm_block = 10, "Parameters not confirmed for M1"
    page.scan("select", lbl("261023I1G1A0000008"))
    assert "Parameters not confirmed" in errors[-1][1] and not page.ctl.sent
    page.scan("select", lbl("261023I1G1A0000008", part="58810K1000"))   # a wrong part says so first
    assert errors[-1] == "Wrong part"


def test_console_shift_label_waits_for_the_unsaved_part(monkeypatch):
    S1, H1 = "261023I1G1A0000006", "261023I1G1A0000007"
    page, taken, errors = _console(monkeypatch)
    page.scan("select", lbl(S1))
    page.store.pending = lambda: ["P0"]
    page.scan("shift", lbl(H1))
    assert len(page.ctl.sent) == 1 and H1 not in taken and "not saved yet" in page.status[-1]


def test_console_at_prints_both_labels_only_when_both_cables_pass(monkeypatch):
    page, taken, errors = _console(monkeypatch)
    rec = {"part_id": "P4", "type": "AT", "model": "58810-K1000", "trace_select": "TR-S4",
           "trace_shift": "TR-H4", "label_select": "AB12TR-S4", "label_shift": "AB12TR-H4"}
    page._pc_part_done(dict(rec, verdict="NG", stages=[{"stage": "select", "verdict": "NG"},
                                                       {"stage": "shift", "verdict": "OK"}]))
    assert page.printed == []                                       # SELECT NG: none either
    page._pc_part_done(dict(rec, verdict="OK", stages=[{"stage": "select", "verdict": "OK"},
                                                       {"stage": "shift", "verdict": "OK"}]))
    assert page.printed == [("SELECT", "TR-S4"), ("SHIFT", "TR-H4")]


def test_console_mt_two_labels_and_stop_frees_untested_codes(monkeypatch):
    M1, M2, H9 = "261023I1G1A0000004", "261023I1G1A0000005", "261023I1G1A0000009"
    page, taken, errors = _console(monkeypatch)
    page.settings["test"]["model_type"] = "MT"
    page.scan("select", lbl(M1))
    page.scan("shift", lbl(M2))
    assert page.ctl.sent == [("scan", "select", lbl(M1), M1), ("scan", "shift", lbl(M2), M2, INFO)]
    page._flow = "run_both"
    page._pc_part_done({"part_id": "P2", "type": "MT", "verdict": "OK", "trace_select": M1,
                        "trace_shift": M2, "stages": [{"stage": "select", "verdict": "OK"},
                                                      {"stage": "shift", "verdict": "OK"}]})
    assert taken == {M1: "OK", M2: "OK"} and page.printed == [("BOTH", M1)]
    # SELECT label scanned, then STOP: the controller drops it -> its code is freed
    page._flow, page._scanned = "scan_both", {}
    page.scan("select", lbl(H9))
    assert taken[H9] == "TESTING"
    page._scans_dropped()
    assert H9 not in taken and page._scanned == {} and page.scan_entries["select"].get() == ""


def test_console_scan_is_refused_when_the_database_cannot_check(monkeypatch):
    from friction_tester import db
    page, taken, errors = _console(monkeypatch)

    def down(*_a, **_k):
        raise OSError("MySQL down")

    monkeypatch.setattr(db, "claim_trace", down)
    page.scan("select", lbl("261023I1G1A0000002"))
    assert not page.ctl.sent and "needs the database" in page.status[-1]


def test_label_printer_fills_the_at_placeholders():
    from friction_tester import label_printer
    record = {"model": "NLF", "part_number": "PN-1", "cable": "SELECT", "verdict": "OK",
              "label_select": "AB12", "stages": [{"stage": "select", "result": {"val": 1.234}},
                                                 {"stage": "shift", "result": {"val": 2.5}}]}
    f = label_printer.fields(record, {"MM_ALC_CODE": "A1"},
                             {"vendor_code": "T01", "machine_id": "M2", "serial": 42})
    out = label_printer.render(b"@partNumber@|@modelName@|@alcCode@|@vendorCode@|@lotNo@|"
                               b"@traceabilityCode@|@station1@|@station2@|@machineID_NoAlphabet@|{ALC_CODE}", f)
    assert out == b"PN-1|NLF|A1|T01|00042|00042|1.23|2.50|2|A1"
    assert len(f["@YYMMDD@"]) == 6 and len(f["@ddMMyy@"]) == 6 and f["@HH:mm:ss@"].count(":") == 2


def test_label_at_names_match_in_any_case():
    from friction_tester import label_printer
    rec = {"stages": [{"stage": "select", "result": {"val": 1.5}}, {"stage": "shift", "result": {"val": 2.25}}]}
    f = label_printer.fields(rec, None, {"serial": 7})
    assert label_printer.render(b"@Station1@|@STATION2@|@LotNo@", f) == b"1.50|2.25|00007"


def test_label_own_station_per_at_label():
    from friction_tester import label_printer
    stages = [{"stage": "select", "result": {"val": 0.41}}, {"stage": "shift", "result": {"val": 0.38}}]
    tpl = b"Station @StationNo@ @StationLoad@|@Station1@|@Station2@|@StationName@"
    out = [label_printer.render(tpl, label_printer.fields({"cable": c, "stages": stages}))
           for c in ("SELECT", "SHIFT", "BOTH")]
    assert out == [b"Station 1 0.41|0.41|0.38|Station 1", b"Station 2 0.38|0.41|0.38|Station 2",
                   b"Station  |0.41|0.38|"]


def test_label_station_values_from_plc_finals():
    from friction_tester import label_printer
    rec = {"stages": [{"stage": "both", "finals": {"1": 120, "2": 250}}]}
    assert label_printer.station_values(rec) == {"select": 120, "shift": 250}
    shared = {"channel_cable": {"1": "shift", "2": "select"}, "force_scale": 0.01}
    v = label_printer.station_values(rec, shared)
    assert abs(v["select"] - 2.5) < 1e-9 and abs(v["shift"] - 1.2) < 1e-9
    at = {"stages": [{"stage": "shift", "finals": {"1": 7, "2": 9}}]}
    assert label_printer.station_values(at) == {"shift": 9}


def test_label_blank_without_serial_or_vendor():
    from friction_tester import label_printer
    f = label_printer.fields({"verdict": "OK"})
    assert f["@lotNo@"] == "" and f["@vendorCode@"] == "" and f["@station1@"] == ""


def test_console_refuses_a_label_made_after_the_pc_date(monkeypatch):
    """PC clock set back a day: a label made "tomorrow" is refused with the PC-date pop-up."""
    import datetime
    page, taken, errors = _console(monkeypatch)
    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).strftime("%y%m%d")
    page.scan("select", lbl(f"{tomorrow}I1G1A0000001"))
    assert errors and errors[-1][0] == "PC date" and "PC date is behind" in errors[-1][1]
    assert not page.ctl.sent and not taken and page.scan_entries["select"].get() == ""

    page, taken, errors = _console(monkeypatch)
    page.settings["test"]["latest_date"] = (datetime.date.today() + datetime.timedelta(days=2)).isoformat()
    page.scan("select", lbl("261023I1G1A0000002"))
    assert errors[-1][0] == "PC date" and "has gone back" in errors[-1][1] and not page.ctl.sent

    page, taken, errors = _console(monkeypatch)
    page.settings["test"]["date_check"] = False                      # switched off: not checked
    page.settings["test"]["latest_date"] = "2099-01-01"
    page.scan("select", lbl("261023I1G1A0000003"))
    assert not [e for e in errors if e and e[0] == "PC date"]
