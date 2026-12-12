from friction_tester import db
from friction_tester.ui.report_page import _shown


def _record(**kw):
    rec = {"profile": "printing_program_old_pc_words", "time": "2026-12-04T11:43:21", "model": "M",
           "type": "AT", "part_number": "P", "verdict": "OK", "label_select": "L1", "label_shift": "L2",
           "stages": [{"stage": "select", "verdict": "OK", "result": {}},
                      {"stage": "shift", "verdict": "OK", "result": {}}]}
    rec.update(kw)
    return rec


def test_each_cable_row_stores_its_own_label_lot_number():
    rows = db.result_rows(_record(lot_no_select="00015", lot_no_shift="00016"), "uid", "src")
    assert [r["TR_LOT_NO"] for r in rows] == ["00015", "00016"]


def test_no_label_no_lot_number_and_report_shows_dash():
    rows = db.result_rows(_record(verdict="NG"), "uid", "src")
    assert [r["TR_LOT_NO"] for r in rows] == [None, None]
    assert _shown(rows[0], "TR_LOT_NO") == "-"
    assert _shown({"TR_LOT_NO": "00015"}, "TR_LOT_NO") == "00015"


def _console(serials=None):
    """Just enough of a TestConsolePage for _print_label: settings and no live window."""
    from types import SimpleNamespace
    t = {"prn_template": "PART.prn", "printer_name": "P", "model_info": {"MM_MODEL": "M"},
         "label_serials": dict(serials or {})}
    return SimpleNamespace(settings={"test": t}, integration={}, _alive=False, _label_error=None)


def test_label_serial_counts_per_model_and_a_new_model_starts_at_1(monkeypatch):
    from friction_tester import label_printer
    from friction_tester.ui import test_console
    from friction_tester.ui.test_console import TestConsolePage
    monkeypatch.setattr(label_printer, "print_label", lambda *a, **k: None)
    monkeypatch.setattr(test_console, "save_settings", lambda s: None)
    page = _console({"OLD": 72})
    lot = lambda model: TestConsolePage._print_label(page, {"verdict": "OK", "model": model})
    assert [lot("NEW"), lot("NEW")] == ["00001", "00002"]       # AT: SELECT, then SHIFT
    assert lot("OLD") == "00073"                                 # another model keeps its own count
    assert lot("NEW") == "00003"
    assert page.settings["test"]["label_serials"] == {"OLD": 73, "NEW": 3}


def test_label_serials_survive_a_settings_reload():
    from friction_tester.config import DEFAULT_SETTINGS, _merge
    merged = _merge(DEFAULT_SETTINGS, {"test": {"label_serials": {"SAMPLE": 4, "U171": 72}}})
    assert merged["test"]["label_serials"] == {"SAMPLE": 4, "U171": 72}
    assert DEFAULT_SETTINGS["test"]["label_serials"] == {}       # the defaults are not changed
