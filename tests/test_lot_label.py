"""Lot (box) count and lot label, as in the FeederCable tester (no Tk, no printer)."""

import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from friction_tester import lot_label  # noqa: E402

GS, RS, EOT = "\x1d", "\x1e", "\x04"
LABEL = f"[)>{RS}06{GS}VDIIPL0{GS}P0705CAJ00511N{GS}S511N{GS}T261130IAG1A0000125{GS}{RS}{EOT}"


def test_lot_label_fields_and_template():
    info = dict(pno="0705CAJ00511N", model="M1", alc="511N", vendor_code="DIIPL0", eo_number="",
                lot_no="261130IAG1A0000125", qty=40, count=40, emp="", machine_id="FT01")
    f = lot_label.fields(info, now=datetime.datetime(2026, 11, 30, 8, 5, 9))
    assert f["@partNumber@"] == "0705CAJ00511N" and f["@lotQty@"] == "40" and f["@serialNo@"] == "0000125"
    assert f["@dd/MM/yy@"] == "30/11/26" and f["@HH:mm:ss@"] == "08:05:09" and f["@machineID_NoAlphabet@"] == "01"
    with open(lot_label.template_path(), encoding="latin-1") as fh:
        text = lot_label.render(fh.read(), f)
    assert 'P/NO  : 0705CAJ00511N' in text and 'QTY   : 40' in text
    assert all("@" not in line for line in text.splitlines() if line.startswith("TEXT"))


class _Entry:
    def __init__(self):
        self.text = ""

    def delete(self, *_a):
        self.text = ""

    def insert(self, _i, text):
        self.text = text

    def focus_set(self):
        pass


def _page(monkeypatch):
    from friction_tester.ui import test_console as tc
    monkeypatch.setattr(tc, "save_settings", lambda s: None)

    class Page:
        for name in ("_lot_log", "_box_count", "_box_text", "_start_box", "_new_box_for_model", "short_box",
                     "_count_into_box", "_lot_info"):
            locals()[name] = getattr(tc.TestConsolePage, name)

        def __init__(self):
            self.settings = {"test": {"part_number": "0705CAJ00511N", "machine_id": "FT01",
                                      "model_info": {"MM_MODEL": "M1", "MM_ALC_CODE": "511N"}}}
            self.counters = {"target": 0}
            self._box = {"ok": 0, "shown": None, "no": 0, "reason": "", "last": None}
            self.target, self.dialogs = _Entry(), []

        def _show_counters(self):
            pass

        def _show_lot_dialog(self, info, batch):
            self.dialogs.append((batch, info))

        def ok(self, n=1):
            for i in range(n):
                self._count_into_box({"verdict": "OK", "model": "M1", "part_number": "0705CAJ00511N",
                                      "label_select": LABEL, "trace_select": f"261130IAG1A{i:07d}"})

    return Page()


def test_box_fills_to_the_lot_qty_and_opens_the_lot_dialog(monkeypatch):
    page = _page(monkeypatch)
    page.counters["target"] = 3
    page.ok(2)
    assert page._box_text() == "2/3" and page._box["no"] == 1 and not page.dialogs
    assert page.short_box() == "The box holds 2 of 3 good parts (batch 1)"
    page.ok()
    batch, info = page.dialogs[-1]
    assert batch == 1 and info["qty"] == 3 and info["count"] == 3 and info["vendor_code"] == "DIIPL0"
    assert info["pno"] == "0705CAJ00511N" and info["alc"] == "511N" and info["machine_id"] == "FT01"
    assert page._box_text() == "3/3" and page.short_box() is None     # full box shown until the next part
    page.ok()
    assert page._box_text() == "1/3" and page._box["no"] == 2          # numbered on its first part


def test_a_model_load_opens_a_new_box_and_asks_the_lot_qty_again(monkeypatch):
    page = _page(monkeypatch)
    page.counters["target"] = 5
    page.target.insert(0, "5")
    page.ok(2)
    page._new_box_for_model("M2")
    assert page.counters["target"] == 0 and page.target.text == "" and page._box["ok"] == 0
    assert page.short_box() is None and page._box["no"] == 1            # batch 1 was closed short
    page.counters["target"] = 2
    page.ok(2)
    assert page.dialogs[-1][0] == 2
