from friction_tester.ui.report_page import _shown


def test_ng_part_shows_dash_label_on_both_cable_rows():
    rows = [{"TR_STAGE": s, "TR_LABEL": f"LBL-{s}", "TR_LOT_RESULT": "NG", "TR_STAGE_RESULT": v}
            for s, v in (("SELECT", "OK"), ("SHIFT", "NG"))]
    assert [_shown(r, "TR_LABEL") for r in rows] == ["-", "-"]
    assert _shown(rows[0], "TR_STAGE") == "SELECT"           # other columns unchanged


def test_ok_and_incomplete_parts_keep_their_label():
    assert _shown({"TR_LABEL": "A1", "TR_LOT_RESULT": "OK"}, "TR_LABEL") == "A1"
    assert _shown({"TR_LABEL": "A2", "TR_LOT_RESULT": "INCOMPLETE"}, "TR_LABEL") == "A2"
