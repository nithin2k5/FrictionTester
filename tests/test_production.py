"""Part-wise production count and batch labels (no database, no printer, no Tk)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from friction_tester import production  # noqa: E402


class FakeDb:
    """TBL_PART_PRODUCTION / TBL_PRODUCTION_PASSES in memory, same rules as db.py."""

    def __init__(self):
        self.rows, self.passes, self.down = {}, set(), False

    def _check(self):
        if self.down:
            raise OSError("MySQL down")

    def init_database(self):
        self._check()

    def get_production(self, part):
        self._check()
        return dict(self.rows[part]) if part in self.rows else None

    def set_production_target(self, part, target):
        self._check()
        row = self.rows.setdefault(part, {"part": part, "target": 0, "count": 0, "batch_no": 0})
        row["target"] = target
        return dict(row)

    def add_production_pass(self, part, uid):
        self._check()
        row = self.rows.setdefault(part, {"part": part, "target": 0, "count": 0, "batch_no": 0})
        if uid not in self.passes:
            self.passes.add(uid)
            row["count"] += 1
        return dict(row)

    def complete_batch(self, part, target, batch_no):
        self._check()
        row = self.rows[part]
        if row["batch_no"] == batch_no:
            row["count"], row["batch_no"] = max(row["count"] - target, 0), row["batch_no"] + 1
        return dict(row)


def test_count_is_once_per_part_and_a_batch_completes_once():
    db = FakeDb()
    db.set_production_target("A", 2)
    production.record_pass(db, "A", "P1")
    row = production.record_pass(db, "A", "P1")                  # repeated completion signal
    assert row["count"] == 1 and not production.batch_due(row)
    row = production.record_pass(db, "A", "P2")
    assert production.batch_due(row)
    printed = []
    new = production.finish_batch(db, row, printed.append)
    assert new == {"part": "A", "target": 2, "count": 0, "batch_no": 1} and len(printed) == 1
    assert db.complete_batch("A", 2, 0)["batch_no"] == 1           # the same batch again: no change
    assert production.batch_fields(row) == {"BATCH_QTY": "2", "BATCH_NO": "1", "BATCH_COUNT": "2", "TARGET": "2"}


def test_failed_print_keeps_the_count():
    db = FakeDb()
    db.set_production_target("A", 1)
    row = production.record_pass(db, "A", "P1")

    def broken(_row):
        raise OSError("printer offline")

    try:
        production.finish_batch(db, row, broken)
    except OSError:
        pass
    assert db.get_production("A")["count"] == 1 and db.get_production("A")["batch_no"] == 0


def test_part_key():
    assert production.part_key({"part_number": " 43790-BM400 ", "model": "M"}) == "43790-BM400"
    assert production.part_key({"part_number": "", "model": "M1"}) == "M1"


# ------------------------------------------------------------------ Test Console
class _Entry:
    def __init__(self):
        self.text = ""

    def delete(self, *_a):
        self.text = ""

    def insert(self, _i, text):
        self.text = text

    def get(self):
        return self.text

    def focus_set(self):
        pass


class _SyncThread:
    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


def _page(monkeypatch, db):
    from friction_tester import db as real_db, label_printer
    from friction_tester.ui import test_console as tc
    for name in ("init_database", "get_production", "set_production_target", "add_production_pass",
                 "complete_batch"):
        monkeypatch.setattr(real_db, name, getattr(db, name))
    monkeypatch.setattr(tc.threading, "Thread", _SyncThread)
    monkeypatch.setattr(tc, "save_settings", lambda s: None)
    printed = []

    def fake_print(template, record, info, printer, extra=None):
        if getattr(fake_print, "fail", False):
            raise OSError("printer offline")
        printed.append((record["part_number"], extra["BATCH_NO"], extra["BATCH_QTY"], template))

    monkeypatch.setattr(label_printer, "print_label", fake_print)
    asks = []

    class Page:
        for name in ("_run_db", "_set_prod", "_load_production", "_save_production_target",
                     "_production_pass", "_retry_production_pending", "_print_batch"):
            locals()[name] = getattr(tc.TestConsolePage, name)

        def __init__(self):
            self.settings = {"test": {"part_number": "A", "model": "MA", "batch_prn_template": "batch_label.prn",
                                      "printer_name": "P", "model_info": {}, "production_pending": []}}
            self.counters, self.prod, self._prod_loading = {"target": 0}, None, False
            self._batch_busy, self._alive, self.pc, self.pc_log = set(), True, True, None
            self.target, self.status, self.next_target = _Entry(), [], None

        def after(self, ms, fn):
            if ms == 0:
                fn()

        def _draw_progress(self):
            pass

        def _set_status(self, text, *_a, **_k):
            self.status.append(text)

        def _ask_production_target(self, part):
            asks.append(part)
            self._save_production_target(part, self.next_target)

        def load(self, part, target=None):
            self.settings["test"]["part_number"], self.next_target = part, target
            self._load_production()

        def pass_part(self, part, uid):
            self._production_pass({"part_number": part, "model": "M" + part, "part_id": uid})

    return Page(), printed, fake_print, asks


def test_console_counts_per_part_number_and_prints_one_batch_label(monkeypatch):
    db = FakeDb()
    page, printed, fake_print, asks = _page(monkeypatch, db)
    page.load("A", target=3)                                       # new part number: asks its target
    assert asks == ["A"] and page.prod["target"] == 3 and page.counters["target"] == 3
    page.pass_part("A", "U1")
    page.pass_part("A", "U2")
    page.pass_part("A", "U2")                                      # the same part again
    assert page.prod["count"] == 2
    page.load("B", target=5)
    page.pass_part("B", "U3")
    assert page.prod == {"part": "B", "target": 5, "count": 1, "batch_no": 0}
    page.load("A")                                                 # back to A: resumes, no question
    assert asks == ["A", "B"] and page.prod["count"] == 2 and page.target.get() == "3"
    page.pass_part("A", "U4")                                      # 3/3: one batch label, count reset
    assert printed == [("A", "1", "3", "batch_label.prn")]
    assert page.prod == {"part": "A", "target": 3, "count": 0, "batch_no": 1}
    assert db.rows["B"]["count"] == 1                              # B untouched


def test_console_keeps_the_count_when_the_batch_label_fails_and_retries(monkeypatch):
    db = FakeDb()
    page, printed, fake_print, asks = _page(monkeypatch, db)
    page.load("A", target=1)
    fake_print.fail = True
    page.pass_part("A", "U1")
    assert page.prod["count"] == 1 and page.prod["batch_no"] == 0 and "NOT printed" in page.status[-1]
    fake_print.fail = False
    page.pass_part("A", "U2")                  # next PASS: 2 PASS for target 1 = two batches, none lost
    assert printed == [("A", "1", "1", "batch_label.prn"), ("A", "2", "1", "batch_label.prn")]
    assert page.prod["batch_no"] == 2 and page.prod["count"] == 0


def test_console_keeps_passes_while_the_database_is_down(monkeypatch):
    db = FakeDb()
    page, printed, fake_print, asks = _page(monkeypatch, db)
    page.load("A", target=10)
    db.down = True
    page.pass_part("A", "U1")
    assert page.settings["test"]["production_pending"] == [["A", "U1"]] and "NOT saved" in page.status[-1]
    db.down = False
    page.pass_part("A", "U2")
    assert page.settings["test"]["production_pending"] == [] and db.rows["A"]["count"] == 2
