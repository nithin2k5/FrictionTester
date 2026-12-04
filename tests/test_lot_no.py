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
