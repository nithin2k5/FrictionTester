"""Test Console lamps: both cables + machine row read in one bit request (no hardware, no Tk window)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from friction_tester.config import DEFAULT_SETTINGS as DEFAULTS  # noqa: E402
from friction_tester.ui.test_console import SENSOR_LAMPS, TestConsolePage  # noqa: E402

ON = {"P00000", "P00003", "P00006", "P00009", "P0000A", "P0000B", "P0000D", "P0000F",   # machine scan
      "P00013", "P00017", "P00018", "P00019", "P00030", "P00034"}                        # 2026-11-09


class FakeBackend:
    def __init__(self):
        self.calls = []

    def read_bits(self, addresses):
        self.calls.append(list(addresses))
        from friction_tester.plc import xgb_address as xa
        return {a: f"P{xa.parse(a).word:04d}{xa.parse(a).bit:X}" in ON for a in addresses}


class Page:
    SIDES = TestConsolePage.SIDES
    _read_sensor_lamps = TestConsolePage._read_sensor_lamps

    def __init__(self):
        import copy
        self.settings = copy.deepcopy(DEFAULTS)
        self.be = FakeBackend()

    def _lamp_backend(self):
        return self.be


def test_machine_scan_lights_the_expected_lamps_in_one_request():
    page = Page()
    sides = [{"lamps": {}}, {"lamps": {}}]
    common = {}
    page._read_sensor_lamps(sides, common)
    assert len(page.be.calls) == 1
    select, shift = (s["lamps"] for s in sides)
    assert set(select) == set(shift) == set(SENSOR_LAMPS)
    # backup 2026-11-08: P00006 = SL Extension SOL Home -> "Backward" (P00007 End -> "Forward")
    assert select["Clamp ON"] and select["Drive OK"] and select["Backward"] and not select["Forward"]
    assert not select["Servo"]
    assert shift["Clamp ON"] and shift["Drive OK"] and shift["Backward"] and not shift["Origin"]
    assert common == {"E-stop top": True, "E-stop bottom": True, "Start": False,
                      "SL servo out": True, "SH servo out": True, "NG box": False}


def test_drive_lamps_follow_the_drive_that_moves_the_cable():
    """Servo / Drive OK / Origin lamps read the inputs of the drive that moves each cable
    (pc_profile.DRIVE_OF, drives exchanged on the machine) - the same ones the jog/test checks use."""
    from friction_tester.plc import pc_profile as pp
    for cable in pp.AXES:
        cfg = DEFAULTS["test"][cable]
        for setting, status in (("servo_input", "servo_on"), ("drive_ok_input", "alarm_normal"),
                                ("origin_input", "origin_complete")):
            assert cfg[setting] == pp.STATUS[cable][status][2], (cable, setting)


def test_servo_out_lamps_follow_the_drive_that_moves_the_cable():
    """The machine row's servo-output lamps are named by cable, like the panels above them."""
    lamps = DEFAULTS["test"]["machine_lamps"]
    assert lamps["SL servo out"] == TestConsolePage.SERVO_OUT["select"]
    assert lamps["SH servo out"] == TestConsolePage.SERVO_OUT["shift"]


def test_saved_settings_get_the_current_drive_lamps():
    """A settings.json saved by an older version keeps no stale Origin / Servo / Drive OK address."""
    from friction_tester.config import load_settings
    import json, tempfile, os
    old = {"settings_version": 8, "test": {
        "select": {"origin_input": "P00016", "servo_input": "P00010", "drive_ok_input": "P00013"},
        "shift": {"origin_input": "P00012", "servo_input": "P00014", "drive_ok_input": "P00017"}}}
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "settings.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(old, f)
        s = load_settings(path)
    for cable in ("select", "shift"):
        for key in ("origin_input", "servo_input", "drive_ok_input"):
            assert s["test"][cable][key] == DEFAULTS["test"][cable][key], (cable, key)
    assert any("origin_input" in n for n in s["migrated"])


def test_val_is_the_mean_of_pull_and_push():
    from friction_tester.ui.test_console import evaluate
    assert evaluate([1.0, 2.0, 3.0], [4.0, 5.0, 6.0], 0, 10)["mean"] == 3.5
    assert evaluate([], [], 0, 10)["mean"] == 0.0


def test_report_val_is_the_mean_of_the_stored_pull_and_push():
    from decimal import Decimal
    from friction_tester.ui import report_page as rp
    row = {"TR_CH1_FWD_1": Decimal("1"), "TR_CH1_FWD_2": Decimal("2"), "TR_CH1_FWD_3": None,
           "TR_CH1_RET_1": Decimal("3"), "TR_CH1_RET_2": Decimal("6")}
    assert rp._val(row) == 3.0 and rp._val({}) is None
    assert "VAL" in [c for c, *_ in rp.LIST_COLS] and rp._csv_value(3.0) == "3"


def test_no_model_popup_on_run_and_on_the_start_button(monkeypatch):
    """RUN, or a press of the machine's Start button, with no model loaded shows a pop-up."""
    from friction_tester.ui import test_console as tc
    shown = []
    monkeypatch.setattr(tc.messagebox, "showwarning", lambda title, *a, **k: shown.append(title))

    class Page:
        _flow = "idle"
        settings = {"test": {"select": {"model": ""}}}
        _set_status = lambda self, *a, **k: None
        after_idle = lambda self, fn: fn()
        _model_is_loaded = tc.TestConsolePage._model_is_loaded
        _check_start_button = tc.TestConsolePage._check_start_button
        _skip_scan = lambda self: False
        start_flow = lambda self: None

    page = Page()
    assert page._model_is_loaded() is False and shown == ["No model loaded"]
    for start in (False, True, True, False):          # one press = one pop-up
        page._check_start_button({"Start": start})
    assert shown == ["No model loaded"] * 2
    fresh = Page()
    fresh._check_start_button({"Start": True})         # button already held when the page opens: no pop-up
    assert len(shown) == 2
    page.settings["test"]["select"]["model"] = "M1"
    page._check_start_button({"Start": False}); page._check_start_button({"Start": True})
    assert page._model_is_loaded() is True and len(shown) == 2


class _Box:
    def __init__(self, text=""):
        self.text = text

    def delete(self, *_a):
        self.text = ""


def _button_page(tc, flow="idle", model="M1", skip=False):
    class Page:
        _flow = flow
        settings = {"test": {"select": {"model": model}, "skip_scan": skip}}
        NG_BOX_TEXT = tc.TestConsolePage.NG_BOX_TEXT
        _check_start_button = tc.TestConsolePage._check_start_button
        _ng_part_done = tc.TestConsolePage._ng_part_done
        _ng_part_boxed = tc.TestConsolePage._ng_part_boxed
        _ng_block = tc.TestConsolePage._ng_block
        _model_is_loaded = tc.TestConsolePage._model_is_loaded
        after_idle = lambda self, fn: fn()

        def __init__(self):
            self.runs, self.status, self.popup = 0, [], []
            self.scan_entries = {"select": _Box("L1"), "shift": _Box("L2")}

        def _show_ng_popup(self):
            self.popup.append("open")

        def _close_ng_popup(self):
            self.popup.append("closed")

        def _skip_scan(self):
            return self.settings["test"]["skip_scan"]

        def _set_status(self, text, *a, **k):
            self.status.append(text)

        def start_flow(self):
            self.runs += 1
    return Page()


def test_start_button_acts_as_run():
    from friction_tester.ui import test_console as tc
    page = _button_page(tc)
    for start in (True, False, True, True, False):    # held at open: nothing; then one press = one RUN
        page._check_start_button({"Start": start})
    assert page.runs == 1
    busy = _button_page(tc, flow="run_both")
    busy._check_start_button({"Start": False}); busy._check_start_button({"Start": True})
    assert busy.runs == 0                               # a test is running: ignored
    at = _button_page(tc, flow="at_scan_shift", skip=True)
    at._check_start_button({"Start": False}); at._check_start_button({"Start": True})
    assert at.runs == 1                                 # AT, scan off: Start runs SHIFT


def test_ng_part_waits_for_the_ng_box():
    from friction_tester.ui import test_console as tc
    page = _button_page(tc)
    page._check_start_button({"NG box": False})
    page._ng_part_done({"verdict": "OK"})
    assert not getattr(page, "_ng_pending", False) and page._ng_block() is False
    page._ng_part_done({"verdict": "NG", "stages": [{"stage": "select", "verdict": "OK"},
                                                    {"stage": "shift", "verdict": "NG"}]})
    assert page.settings["test"]["ng_box_cables"] == ["SHIFT"]       # named on the pop-up
    assert page._ng_pending and page._ng_block("Start") is True and "NG box" in page.status[-1]
    assert page.popup == ["open"]                          # NG: the pop-up opens
    page._check_start_button({"NG box": False})
    page._check_start_button({"NG box": True})            # NG reset pressed
    assert page._ng_pending is False and page._ng_block() is False
    assert page.popup == ["open", "closed"]                # ... closes the pop-up
    assert all(b.text == "" for b in page.scan_entries.values())   # and empties the scan boxes
    held = _button_page(tc)
    held._check_start_button({"NG box": True})
    held._ng_part_done({"verdict": "NG"})
    held._check_start_button({"NG box": True})          # still ON from before: not a fresh press
    assert held._ng_pending is True


def test_settings_are_saved_atomically(tmp_path):
    import json
    from friction_tester.config import save_settings, load_settings
    path = tmp_path / "settings.json"
    save_settings({"test": {"machine_id": "7"}}, path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"test": {"machine_id": "7"}}
    assert not (tmp_path / "settings.json.tmp").exists()
    assert load_settings(path)["test"]["machine_id"] == "7"


def test_ng_block_is_kept_in_settings(monkeypatch):
    from friction_tester.ui import test_console as tc
    saved = []
    monkeypatch.setattr(tc, "save_settings", lambda s: saved.append(s["test"]["ng_box_pending"]))

    class Page:
        _ng_pending = tc.TestConsolePage._ng_pending

        def __init__(self, settings):
            self.settings = settings

    settings = {"test": {}}
    Page(settings)._ng_pending = True
    assert Page(settings)._ng_pending is True and saved == [True]     # a reopened page still blocks
    Page(settings)._ng_pending = False
    assert Page(settings)._ng_pending is False and saved == [True, False]


def test_text_scale_choices():
    from friction_tester.ui import theme
    assert theme.text_scale_label(1.15) == "115%" and theme.text_scale_label("bad") == "100%"
    assert theme.text_scale_label(1.29) == "130%"

    class Root:
        class tk:
            calls = []
            value = 1.25

            @classmethod
            def call(cls, *args):
                cls.calls.append(args)
                if len(args) == 3:
                    cls.value = args[2]
                return cls.value

    assert theme.apply_text_scale(Root, 1.3) == 1.3 and abs(Root.tk.value - 1.25 * 1.3) < 1e-9
    Root.tk.calls.clear()
    assert theme.apply_text_scale(Root, 1.0) == 1.0 and Root.tk.calls == []      # 100 %: left alone
