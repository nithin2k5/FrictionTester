"""Test Console — the measurement screen, laid out like the LabVIEW
"Friction Test Machine" it replaces.

Two cable panels side by side:
    SELECT CABLE -> Loadcell 01
    SHIFT CABLE  -> Loadcell 02
each with its test conditions, test results (PULL1-3 / PUSH1-3, means,
OK/NG), a Load-vs-Stroke graph and live LOAD / STROKE / SPEED readouts.
Underneath, per cable: the cylinder forward/backward and part-presence
lamps read from the PLC, and the clamp counter.

The page polls connected devices for the live values: LOAD comes from the
loadcell; STROKE and SPEED have no source yet and show "--". It does not
run the automatic test sequence; `CablePanel.show_results`, `set_live` and
`plot` are the hooks that sequence will feed.
"""

import datetime
import math
import os
import threading
import time
import tkinter as tk
from tkinter import ttk

import copy
import csv
import queue as _queue

from . import alert as messagebox
from . import theme as T
from .alert import Tri
from .theme import light as theme      # light industrial theme
from ..console_log import channel
from .plot import LoadStrokePlot
from ..config import save_settings
from .. import clock_check
from ..plc.modbus_map import ModbusMapping, ModbusPlcBackend, make_mapping
from ..plc.part_flow import SharedCycleFlow, panel_assignments
from ..plc.shared_cycle import STEP_NAMES, CycleTracker, SharedCycleMonitor, read_snapshot
from ..plc import pc_profile as pp

NO_DATA = "—"      # shown for a value that was not measured (a measured zero shows 0)


TESTING = "TESTING..."     # the OK / NG box while a cable is being tested
VALUE_FG = "#0b3a75"     # measured values (dark blue, ISA-101: values stand out from labels)
FIELD_BG = T.L_SUNKEN
from ..plc.pc_flow import TRACE_COLOR
PULL_COLOR = TRACE_COLOR["pull"]
PUSH_COLOR = TRACE_COLOR["push"]
LAMP_OFF = "#c9d0d7"
LAMP_ON = "#1fa83a"
# Lamp name -> settings key (test.<cable>.<key>): cylinder position and part presence.
SENSOR_LAMPS = {"Forward": "forward_sensor", "Backward": "backward_sensor", "Part": "part_sensor",
                "Clamp ON": "clamp_on_sensor", "Clamp OFF": "clamp_off_sensor",
                "Drive OK": "drive_ok_input", "Servo": "servo_input", "Origin": "origin_input"}
LAMP_ROWS = 3
POLL_MS = 300
from ..paths import APP_ROOT as APP_DIR


def evaluate(pulls, pushes, load_min, load_max):
    """Means and the OK/NG judgement: Val, the mean of all |readings|, must lie in [min, max]."""
    values = [abs(v) for v in list(pulls) + list(pushes)]
    pull_mean = sum(pulls) / len(pulls) if pulls else 0.0
    push_mean = sum(pushes) / len(pushes) if pushes else 0.0
    mean = sum(values) / len(values) if values else 0.0
    ok = bool(values) and load_min <= mean <= load_max
    return {"pull_mean": pull_mean, "push_mean": push_mean, "mean": mean,
            "max": max(values) if values else 0.0, "ok": ok}


_WRONG_LABEL = Tri("Wrong label", "தவறான லேபிள்", "गलत लेबल")


def _font(size, bold=False):
    return (theme.FONT, size, "bold") if bold else (theme.FONT, size)


_ui = channel("UI")
_status = channel("STATUS")


class _ScanEntry(tk.Entry):
    """A scan box: disabled unless the flow waits for its label, yet the program can still
    fill and clear it (Tk ignores insert / delete on a disabled entry)."""

    def _edit(self, fn, *args):
        state = self.cget("state")
        if state != "normal":
            tk.Entry.config(self, state="normal")
        try:
            return fn(*args)
        finally:
            if state != "normal":
                tk.Entry.config(self, state=state)

    def insert(self, *args):
        return self._edit(super().insert, *args)

    def delete(self, *args):
        return self._edit(super().delete, *args)


class _FitLabel(tk.Label):
    """A bold label whose text is drawn as large as fits its box (up to LARGEST pt),
    refitted when the box is resized or the text changes - so OK / NG fill the
    judgement box and a longer word (INCMP) shrinks instead of being cut off."""

    LARGEST, SMALLEST = 30, 10

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self._size = None
        self.bind("<Configure>", lambda _e: self._fit())

    def configure(self, cnf=None, **kw):
        result = super().configure(cnf, **kw)
        if "text" in kw or (cnf and "text" in cnf):
            self._fit()
        return result

    config = configure

    def _fit(self):
        import tkinter.font as tkfont
        width, height, text = self.winfo_width(), self.winfo_height(), self.cget("text")
        if width <= 1 or height <= 1:
            return
        size = self.LARGEST
        while size > self.SMALLEST:
            f = tkfont.Font(family=theme.FONT, size=size, weight="bold")
            # height - 6: the label's request (linespace + pady + ring) stays inside its cell
            if f.measure(text) <= width - 12 and f.metrics("linespace") <= height - 6:
                break
            size -= 2
        if size != self._size:
            self._size = size
            super().configure(font=_font(size, True))


class CablePanel(tk.Frame):
    """One cable: conditions, results, graph and live readouts."""

    def __init__(self, master, title, cfg):
        super().__init__(master, bg=theme.PANEL, highlightbackground=theme.BORDER, highlightthickness=1)
        self.cfg = cfg
        self.title = title
        self.last_ok = None              # OK/NG of the last measured test, None if not measured

        # Title row: Max
        top = tk.Frame(self, bg=theme.PANEL)
        top.pack(fill="x", padx=10, pady=(6, 2))
        self.max_lbl = tk.Label(top, text="Max", bg=theme.PANEL, fg=T.L_TEXT, font=_font(9, True))
        self.max_lbl.pack(side="left", padx=(0, 3))
        self.res = {"max": self._value(top, NO_DATA)}
        self.res["max"].pack(side="left")
        self.max_unit = tk.Label(top, text="kgf", bg=theme.PANEL, fg=T.L_TEXT, font=_font(8))
        self.max_unit.pack(side="left", padx=(2, 0))
        # Spike limit (kgf, typed) right of the cable name, packed right to left: the graph marks
        # each excursion past it, and the result logs how many there were and where.
        self.on_save = None              # set by the page: saves settings.json
        tk.Label(top, text="kgf", bg=theme.PANEL, fg=T.L_TEXT, font=_font(8)).pack(side="right", padx=(2, 10))
        self.spike_ent = self._entry(top, cfg.get("spike_limit"), width=6, fmt="{:.2f}")
        self.spike_ent.pack(side="right")
        tk.Label(top, text="Spike limit", bg=theme.PANEL, fg=T.L_TEXT,
                 font=_font(9, True)).pack(side="right", padx=(10, 4))
        # Enter saves, after a sign-in; leaving the box without Enter puts the saved value back
        self._spike_asking = False
        for ev in ("<Return>", "<KP_Enter>"):
            self.spike_ent.bind(ev, lambda _e: self._apply_spike_limit())
        self.spike_ent.bind("<FocusOut>", lambda _e: self._spike_ent_reset())
        self.spike_ent.bind("<Escape>", lambda _e: self._spike_ent_reset())
        tk.Label(top, text=title, bg=theme.PANEL, fg=T.L_TEXT, font=_font(14)).pack(side="left", expand=True)
        tk.Frame(self, bg=theme.BORDER, height=1).pack(fill="x", padx=8)
        self.model_lbl = tk.Label(self, text="", bg=theme.PANEL, fg=theme.HEADER_FG,
                                  font=_font(9, True), anchor="w")
        self.model_lbl.pack(fill="x", padx=10, pady=(2, 0))
        self._show_model(cfg.get("model", ""))
        # Where the numbers on this panel come from (PLC channel, serial loadcell, ...)
        self.source_lbl = tk.Label(self, text="", bg=theme.PANEL, fg=theme.MUTED, font=_font(8),
                                   anchor="w", justify="left")
        self.source_lbl.pack(fill="x", padx=10)

        # TEST CONDITION | TEST RESULTS | VAL over the OK / NG judgement - one grid, so
        # the Val and judgement boxes line up with the table rows (see _build_tables).
        self._build_tables(self).pack(fill="x", padx=8, pady=4)

        self.plot = LoadStrokePlot(self)
        self.plot.add_series("PULL", PULL_COLOR)
        self.plot.add_series("PUSH", PUSH_COLOR)
        self.plot.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        self._gcap = None          # capture being drawn, how many of its samples are drawn,
        self._gn = 0               # its first sample time, and the stroke number on the graph
        self._gt0 = None
        self._gstroke = None
        self._gmiss = 0            # samples of the capture being drawn that had no LVDT stroke
        self._gerr = None          # test id the LVDT error popup was last shown for (once a test)
        self._gspeed = self._glen = None   # Speed / Stroke conditions of the stroke on the graph
        self._graw = {"PULL": [], "PUSH": []}   # LVDT readings of the traces on the graph
        self._gload = {"PULL": [], "PUSH": []}   # their loads (the series shows only the Stroke)
        self._gtimes = {"PULL": [], "PUSH": []}  # and their times since the capture began
        self._gbins = {"PULL": {}, "PUSH": {}}   # stroke bin -> [point index, samples] (GRAPH_PER_MM)
        self._scale_graph()
        self.plot.set_spike_limit(cfg.get("spike_limit"))

        live = tk.Frame(self, bg=theme.PANEL)
        live.pack(fill="x", padx=8, pady=(2, 6))
        self.live, self.live_units = {}, {}
        for key, label, unit in (("load", "LOAD", "kgf"), ("stroke", "STROKE", "mm"), ("speed", "SPEED", "mm/s")):
            tk.Label(live, text=label, bg=theme.PANEL, fg=theme.HEADER_FG, font=_font(9, True)).pack(side="left")
            self.live[key] = self._value(live, NO_DATA, width=6, size=11)
            self.live[key].pack(side="left", padx=(4, 2))
            self.live_units[key] = tk.Label(live, text=unit, bg=theme.PANEL, fg=T.L_TEXT, font=_font(8))
            self.live_units[key].pack(side="left", padx=(0, 8))

    # ----------------------------------------------------------- widgets
    def _value(self, parent, text, width=5, size=10):
        # A 1px highlight ring like the entries', so result boxes and
        # condition boxes are the same height and line up row for row.
        return tk.Label(parent, text=text, bg=FIELD_BG, fg=VALUE_FG, font=_font(size), width=width,
                        relief="flat", bd=0, highlightthickness=1, highlightbackground=T.L_BORDER)

    def _entry(self, parent, value, width=5, fmt="{:g}"):
        e = tk.Entry(parent, bg=theme.ENTRY_BG, fg=T.L_TEXT, insertbackground=T.L_TEXT, justify="center",
                     font=_font(10), width=width, bd=0, relief="flat",
                     highlightbackground=T.L_BORDER, highlightcolor=T.L_PRIMARY, highlightthickness=1)
        if value is not None:                # empty (null) conditions stay blank
            e.insert(0, fmt.format(value))
        return e

    def _caption(self, parent, text):
        return tk.Label(parent, text=text, bg=theme.PANEL, fg=theme.TITLE_FG, font=_font(9, True))

    def _small(self, parent, text, fg=T.L_TEXT):
        return tk.Label(parent, text=text, bg=theme.PANEL, fg=fg, font=_font(8))

    def _apply_spike_limit(self):
        """Enter in the Spike limit box: after a sign-in (Admin page users or the recovery
        account) the limit goes to the graph's limit lines and settings.json (the next result
        logs its spikes against it). Cancel or a failed sign-in puts the saved value back.
        Blank = no limit; anything else must be a number above 0. True when saved."""
        from .login import ask_login
        text = self.spike_ent.get().strip()
        try:
            limit = abs(float(text)) if text else None
        except ValueError:
            limit = "bad"
        if limit == "bad" or limit == 0:
            self.spike_ent.config(highlightbackground=theme.FAIL)
            return False
        self.spike_ent.config(highlightbackground=T.L_BORDER)
        old = self.cfg.get("spike_limit")
        if limit == old:
            self._spike_ent_reset()
            return False
        show = lambda v: "none" if v is None else f"{v:.2f} kgf"
        self._spike_asking = True                # the sign-in takes the focus: keep the typed value
        try:
            ok = ask_login(self, "Test Console", f"{self.title} spike limit: {show(old)} -> {show(limit)}")
        finally:
            self._spike_asking = False
        if not ok:
            self._spike_ent_reset()
            return False
        self.cfg["spike_limit"] = limit
        self.plot.set_spike_limit(limit)
        self._spike_ent_reset()
        if self.on_save:
            self.on_save()
        return True

    def _spike_ent_reset(self):
        """Show the saved spike limit again (an edit not confirmed with Enter is dropped)."""
        if self._spike_asking:
            return
        v = self.cfg.get("spike_limit")
        self.spike_ent.delete(0, "end")
        if v is not None:
            self.spike_ent.insert(0, f"{v:.2f}")
        self.spike_ent.config(highlightbackground=T.L_BORDER)

    def _show_model(self, model):
        self.model_lbl.config(text=f"Model  {model}" if model else "Model  —")

    def load_conditions(self, model, cond):
        """Fill TEST CONDITION from a model (Model Change) and remember it."""
        values = {"speed": cond["speed"], "delay": cond["delay"], "stroke": cond["stroke"],
                  "pos1": cond["positions"][0], "pos2": cond["positions"][1], "pos3": cond["positions"][2],
                  "load_min": cond["load_min"], "load_max": cond["load_max"]}
        for key, value in values.items():
            e = self.ent[key]
            e.delete(0, "end")
            fmt = "{:.2f}" if key.startswith("load") else "{:g}"
            e.insert(0, "" if value is None else fmt.format(value))
        self.cfg.update(cond, model=model)
        self._show_model(model)
        if not any(s["x"] for s in self.plot.series.values()):
            self._scale_graph()              # empty graph: rescale to the new stroke

    def _build_tables(self, parent):
        """TEST CONDITION and TEST RESULTS in one grid, so their rows line up.

        Columns:  0 label | 1 entry | 2 unit | 3 pos no. | 4 entry | 5 unit | 6 divider |
                  7 PULLn | 8 value | 9 kgf | 10 PUSHn | 11 value | 12 kgf | 13 divider |
                  14 VAL (rows 1-2) over the OK / NG judgement (rows 3-4)
        Rows:     0 captions | 1 Speed / PULL1 | 2 Delay / PULL2 | 3 Stroke / PULL3 | 4 LOAD / Mean
        The spare width is shared equally: half widens the tables' boxes, half the VAL column.
        """
        f = tk.Frame(parent, bg=theme.PANEL)
        cfg = self.cfg
        self.ent = {}
        # Entry and value boxes stretch with their columns (weights set below)
        # when the panel gives the tables more than their natural width.
        cell = {"padx": 2, "pady": 1, "sticky": "ew"}

        def text(col, row, t, bold=False, fg=T.L_TEXT, sticky="w", **kw):
            lbl = tk.Label(f, text=t, bg=theme.PANEL, fg=fg, font=_font(9 if bold else 8, bold))
            lbl.grid(row=row, column=col, sticky=sticky, **kw)
            return lbl

        # Captions
        self._caption(f, "TEST CONDITION").grid(row=0, column=0, columnspan=3, sticky="w")
        text(3, 0, "Position", fg=theme.HEADER_FG, sticky="", columnspan=3)
        self._caption(f, "TEST RESULTS").grid(row=0, column=7, columnspan=6, sticky="w")

        # Test conditions, rows 1-3
        for r, (key, label, unit) in enumerate((("speed", "Speed", "mm/s"), ("delay", "Delay", "s"),
                                                ("stroke", "Stroke", "mm")), start=1):
            text(0, r, label)
            self.ent[key] = self._entry(f, cfg[key])
            self.ent[key].grid(row=r, column=1, **cell)
            text(2, r, unit, padx=(0, 3))
            text(3, r, str(r), sticky="e")
            self.ent[f"pos{r}"] = self._entry(f, cfg["positions"][r - 1])
            self.ent[f"pos{r}"].grid(row=r, column=4, **cell)
            text(5, r, "mm")

        # LOAD min ~ max, row 4, sharing the entry columns above
        text(0, 4, "LOAD", bold=True)
        self.ent["load_min"] = self._entry(f, cfg["load_min"], fmt="{:.2f}")
        self.ent["load_min"].grid(row=4, column=1, **cell)
        text(3, 4, "~", sticky="e")
        self.ent["load_max"] = self._entry(f, cfg["load_max"], fmt="{:.2f}")
        self.ent["load_max"].grid(row=4, column=4, **cell)
        text(5, 4, "kgf")

        # Divider between the two tables
        tk.Frame(f, bg=theme.BORDER, width=1).grid(row=0, column=6, rowspan=5, sticky="ns", padx=5)

        # Test results, rows 1-3, then the means on row 4
        self.row_lbls, self.res_units = {}, []
        for i in range(1, 4):
            for col, kind in ((7, "PULL"), (10, "PUSH")):
                self.row_lbls[f"{kind.lower()}{i}"] = text(col, i, f"{kind}{i}")
                self.res[f"{kind.lower()}{i}"] = self._value(f, NO_DATA)
                self.res[f"{kind.lower()}{i}"].grid(row=i, column=col + 1, **cell)
                self.res_units.append(text(col + 2, i, "kgf", padx=(0, 3)))
        for col, kind in ((7, "pull"), (10, "push")):
            self.row_lbls[f"{kind}_mean"] = text(col, 4, "Mean", bold=True)
            self.res[f"{kind}_mean"] = self._value(f, NO_DATA)
            self.res[f"{kind}_mean"].grid(row=4, column=col + 1, **cell)
            self.res_units.append(text(col + 2, 4, "kgf", padx=(0, 3)))

        # VAL: the test's value (the mean of all PULL and PUSH readings, what OK / NG
        # judges), large, over the judgement. Both fill their cells and fit their text.
        tk.Frame(f, bg=theme.BORDER, width=1).grid(row=0, column=13, rowspan=5, sticky="ns", padx=5)
        # pady=3: the same top / bottom edges as the 20 px boxes centred in the 26 px rows
        self._caption(f, "VAL").grid(row=0, column=14, sticky="w", padx=2)
        self.val_unit = text(14, 0, "kgf", sticky="e", padx=4)
        self.res["val"] = _FitLabel(f, text=NO_DATA, bg=FIELD_BG, fg=VALUE_FG, font=_font(10, True),
                                    relief="flat", bd=0, highlightthickness=1, highlightbackground=T.L_BORDER,
                                    width=1, height=1)
        self.res["val"].grid(row=1, column=14, rowspan=2, sticky="nsew", padx=2, pady=3)
        self.judge = _FitLabel(f, text="– – –", bg=FIELD_BG, fg=T.L_TEXT_3, font=_font(10, True),
                               relief="flat", bd=0, highlightthickness=1, highlightbackground=T.L_BORDER,
                               width=1, height=1)     # sized by its grid cell, not its text
        self.judge.grid(row=3, column=14, rowspan=2, sticky="nsew", padx=2, pady=3)
        f.columnconfigure(14, weight=4)    # as wide as the four box columns together

        # Same height for every data row, so the two tables share baselines
        for col in (1, 4, 8, 11):          # condition entries and result values
            f.columnconfigure(col, weight=1, uniform="boxes")
        f.rowconfigure(0, minsize=20)
        for r in range(1, 5):
            f.rowconfigure(r, minsize=26, uniform="rows")
        return f

    # ------------------------------------------------------------- data
    def read_conditions(self):
        """Validated test conditions from the entry boxes (also stored in cfg)."""
        vals = {}
        for k, e in self.ent.items():        # a blank box is an empty (null) condition
            text = e.get().strip()
            try:
                vals[k] = float(text) if text else None
            except ValueError:
                raise ValueError("Test conditions must be numbers (or left empty)")
        if vals["load_min"] is not None and vals["load_max"] is not None and vals["load_min"] > vals["load_max"]:
            raise ValueError("LOAD minimum is above the maximum")
        if (vals["speed"] is not None and vals["speed"] <= 0) or \
                (vals["stroke"] is not None and vals["stroke"] <= 0) or \
                (vals["delay"] is not None and vals["delay"] < 0):
            raise ValueError("Speed and stroke must be > 0, delay ≥ 0")
        from .. import db
        db.check_positions(self.title, vals["pos1"], vals["pos3"])
        self.cfg.update({
            "speed": vals["speed"], "delay": vals["delay"], "stroke": vals["stroke"],
            "positions": [vals["pos1"], vals["pos2"], vals["pos3"]],
            "load_min": vals["load_min"], "load_max": vals["load_max"],
        })
        return self.cfg

    def show_results(self, pulls, pushes):
        """Fill PULL1-3 / PUSH1-3, the means and OK/NG from measured loads."""
        cond = self.read_conditions()
        if cond["load_min"] is None or cond["load_max"] is None:
            raise ValueError("LOAD limits are empty - load a model or enter them before judging")
        for i in range(3):
            self.res[f"pull{i + 1}"].config(text=f"{pulls[i]:.2f}" if i < len(pulls) else "0.00")
            self.res[f"push{i + 1}"].config(text=f"{pushes[i]:.2f}" if i < len(pushes) else "0.00")
        r = evaluate(pulls, pushes, cond["load_min"], cond["load_max"])
        self.res["pull_mean"].config(text=f"{r['pull_mean']:.2f}")
        self.res["push_mean"].config(text=f"{r['push_mean']:.2f}")
        self.res["max"].config(text=f"{r['max']:.2f}")
        self.res["val"].config(text=f"{r['mean']:.2f}")
        self.judge.config(text="OK" if r["ok"] else "NG", fg=theme.PASS if r["ok"] else theme.FAIL)
        self.last_ok = r["ok"]
        return r

    def reset_results(self):
        self.last_ok = None              # no judgement for the current test yet
        for lbl in self.res.values():
            lbl.config(text=NO_DATA)     # "—" = not measured, distinct from a measured 0
        self.judge.config(text="– – –", fg=T.L_TEXT_3)
        self.plot.clear()
        self.plot.set_note(None)
        self._scale_graph()
        self._gcap, self._gstroke = None, None

    def _condition(self, key):
        """A test condition as typed in its box (None when empty or not a number)."""
        try:
            return float(self.ent[key].get().strip())
        except ValueError:
            return None

    def _scale_graph(self):
        """Stroke axis of the graph from the Stroke condition (+/-0.6 x stroke, start line)."""
        self.plot.set_stroke(self._condition("stroke"))

    LVDT_MISSING = 10      # samples without an LVDT stroke before the graph reports it
    from ..plc.pc_flow import GRAPH_PER_MM   # graph points per mm of stroke: each the mean of its samples

    def draw_capture(self, cap):
        """Add a measuring stroke's new graph points (Capture.graph: the NI card load when
        graph_force = "daq") to the graph, Load against the LVDT stroke (NI card) like the
        LabVIEW screen. The LVDT reads an absolute position, so with a Stroke condition it
        is centred like the LabVIEW graph: the PULL start becomes -stroke/2 and the pull
        direction is positive.
        The trace has GRAPH_PER_MM points per mm of stroke: every sample (the NI card
        delivers each analog sample) falls into a 1/GRAPH_PER_MM mm bin of the LVDT
        reading, and a bin is drawn as one point, the mean load at the mean stroke of its
        samples - a smooth line like the LabVIEW graph instead of the sensor noise.
        The LVDT is the only stroke axis. When it gives no reading nothing is drawn, and
        when it does not follow the axis the trace is drawn as read; either way a red note
        on the graph and an error popup (once a test) say why.
        Each stroke number starts a fresh graph; its PULL and PUSH share it."""
        name = "PULL" if cap.kind == "pull" else "PUSH"
        if cap is not self._gcap:
            if cap.stroke_no != self._gstroke:
                self.plot.clear()
                self._gstroke = cap.stroke_no
                self._graw = {"PULL": [], "PUSH": []}
                self._gload = {"PULL": [], "PUSH": []}
                self._gtimes = {"PULL": [], "PUSH": []}
                self._gbins = {"PULL": {}, "PUSH": {}}
                self._glast = {"PULL": None, "PUSH": None}
                self.plot.set_xlabel("Stroke [mm]")
            else:
                self.plot.series[name]["x"], self.plot.series[name]["y"] = [], []
                self._graw[name], self._gload[name], self._gtimes[name], self._gbins[name] = [], [], [], {}
                self._glast[name] = None
            self._gcap, self._gn, self._gt0, self._gmiss = cap, 0, None, 0
            self._gclosed = False
            self._gspeed, self._glen = self._condition("speed"), self._condition("stroke")
        new = cap.graph[self._gn:]
        self._gn += len(new)
        loads = self._gload[name]
        drawn = False
        for t, load, stroke in new:
            if load is None:
                continue
            if self._gt0 is None:
                self._gt0 = t
            if stroke is None:
                self._gmiss += 1
                continue
            raw, times, drawn = self._graw[name], self._gtimes[name], True
            self._glast[name] = (stroke, load)      # the newest sample ends the trace (_centre_stroke)
            entry = self._gbins[name].setdefault(math.floor(stroke * self.GRAPH_PER_MM), [len(raw), 0])
            i, n = entry
            entry[1] = n + 1
            if n == 0:                       # a new bin: the next point of the trace
                raw.append(stroke)
                times.append(t - self._gt0)
                loads.append(load)
            else:                            # running mean of the bin's samples
                raw[i] += (stroke - raw[i]) / (n + 1)
                loads[i] += (load - loads[i]) / (n + 1)
                times[i] = t - self._gt0
        ended = (cap.stop_event.is_set() and not (cap.thread and cap.thread.is_alive())
                 and self._gn == len(cap.graph))
        closing = ended and name == "PUSH" and not self._gclosed and bool(self._graw["PUSH"])
        if closing:
            self._gclosed = True             # the PUSH is over: close the loop at -stroke/2
            drawn = True
        if drawn:
            self._centre_stroke()
        problem = None
        if not self._graw[name]:
            if self._gmiss >= self.LVDT_MISSING or (ended and self._gmiss):
                problem = ("No LVDT reading - the graph is not drawn ("
                           + (getattr(cap, "lvdt_note", None) or "no stroke value from the NI card") + ")")
        elif ended:
            problem = self._lvdt_stuck(name)
        self.plot.set_note(problem or getattr(cap, "graph_note", None))
        if problem:
            self._lvdt_error(cap, problem)
        if drawn:
            self.plot.redraw()
            self.plot.extend_to_data()

    def _centre_stroke(self):
        """LVDT readings -> the graph's stroke axis: the PULL start is -stroke/2 and the
        pull direction is positive, whatever the LVDT's zero and polarity. A PUSH drawn
        without its PULL starts at +stroke/2 and runs negative. Only the Stroke is shown
        (within_stroke): the PLC's extra 1 mm (D00490) past +stroke/2 is left off the graph,
        and the PUSH joins the PULL at +stroke/2, and once it has ended at -stroke/2 (join_at_turn).
        Without a Stroke condition the readings are drawn as read."""
        from ..plc.pc_flow import centre_lvdt, join_at_turn, within_stroke
        names = ("PULL", "PUSH")
        last = getattr(self, "_glast", {})
        raw, loads = {}, {}
        for name in names:                   # bin means, then the newest sample (where the axis is)
            end = last.get(name) if len(self._graw[name]) > 1 else None
            if end and end[0] == self._graw[name][-1]:
                end = None                   # the last bin is that one sample already
            raw[name] = self._graw[name] + ([end[0]] if end else [])     # at the newest position,
            loads[name] = self._gload[name] + ([self._gload[name][-1]] if end else [])   # averaged load
        if self._glen:
            half = self._glen / 2
            xs = centre_lvdt(raw["PULL"], raw["PUSH"], half)
            cut = [within_stroke(x, loads[name], half) for name, x in zip(names, xs)]
            closed = getattr(self, "_gclosed", False)                      # PUSH ended: close at -half too
            for name, (x, y) in zip(names, join_at_turn(*cut, half, close=closed)):
                self.plot.series[name]["x"], self.plot.series[name]["y"] = x, y
        else:
            for name in names:
                self.plot.series[name]["x"] = list(raw[name])
                self.plot.series[name]["y"] = list(loads[name])

    def _lvdt_stuck(self, name):
        """Why a finished trace's LVDT readings cannot be the stroke (the LVDT did not
        follow the axis: not wired, wrong NI channel, or not scaled to mm), else None."""
        from ..plc.pc_flow import lvdt_follows
        if not (self._gspeed and self._glen):
            return None
        raw = self._graw[name]
        expected = min(max(self._gtimes[name]) * self._gspeed, self._glen)
        if expected < 1.0 or lvdt_follows(raw, expected):
            return None
        return (f"The LVDT moved only {max(raw) - min(raw):.2f} mm while the axis travelled about "
                f"{expected:.1f} mm - check its wiring and the Scale / Offset of its NI card row")

    def _lvdt_error(self, cap, text):
        """Error popup for a graph without a usable LVDT stroke, once a test."""
        if self._gerr == cap.test_id:
            return
        self._gerr = cap.test_id
        self.after_idle(lambda: messagebox.showerror(
            Tri("LVDT error", "LVDT பிழை", "LVDT त्रुटि"),
            Tri("The LVDT stroke could not be read for this test. Check the LVDT, then test again.",
                "இந்த சோதனைக்கு LVDT அளவீட்டைப் படிக்க முடியவில்லை. LVDT-ஐச் சரிபார்த்து, மீண்டும் சோதிக்கவும்.",
                "इस टेस्ट के लिए LVDT स्ट्रोक नहीं पढ़ा जा सका। LVDT जाँचें, फिर दोबारा टेस्ट करें।",
                f"{self.title}: {text}"), parent=self))

    def set_source(self, text):
        self.source_lbl.config(text=text)

    def set_result_labels(self, first, second, unit, final_label="Max"):
        """Relabel the result rows (PULL/PUSH, or FWD/RET until the direction is mapped)."""
        for i in range(1, 4):
            self.row_lbls[f"pull{i}"].config(text=f"{first}{i}")
            self.row_lbls[f"push{i}"].config(text=f"{second}{i}")
        for lbl in self.res_units:
            lbl.config(text=unit)
        self.max_lbl.config(text=final_label)
        self.max_unit.config(text=unit)
        self.val_unit.config(text=unit)

    def show_plc_channel(self, channel, meas, verdict, mapped, shared_cfg):
        """Show one PLC channel's stored samples, final value and the overall verdict.

        Positions 1-3 go in the result rows; the two extra windows are listed
        separately. Values are raw PLC counts unless a force scale is set.
        Means are not calculated here - the PLC's final value is shown instead.
        """
        roles = shared_cfg.get("direction_role") or {}
        scale = float(shared_cfg.get("force_scale") or 0)
        unit = (shared_cfg.get("force_unit") or "") if scale else "raw"

        def fmt(v):
            if v is None:
                return NO_DATA
            return f"{v * scale:.2f}" if scale else f"{v:d}"

        if roles.get("forward") in ("pull", "push") and roles.get("return") in ("pull", "push") \
                and roles["forward"] != roles["return"]:
            first_dir = "forward" if roles["forward"] == "pull" else "return"
            second_dir = "return" if first_dir == "forward" else "forward"
            self.set_result_labels("PULL", "PUSH", unit, "Final")
        else:
            first_dir, second_dir = "forward", "return"
            self.set_result_labels("FWD", "RET", unit, "Final")
        samples = (meas or {}).get("samples", {}).get(channel, {})
        for i in range(1, 4):
            self.res[f"pull{i}"].config(text=fmt(samples.get(first_dir, {}).get(f"P{i}")))
            self.res[f"push{i}"].config(text=fmt(samples.get(second_dir, {}).get(f"P{i}")))
        self.res["pull_mean"].config(text=NO_DATA)
        self.res["push_mean"].config(text=NO_DATA)
        final = (meas or {}).get("finals", {}).get(channel)
        self.res["max"].config(text=fmt(final))
        both = [v for d in (first_dir, second_dir) for i in range(1, 4)
                if (v := samples.get(d, {}).get(f"P{i}")) is not None]
        mean = sum(both) / len(both) if both else None   # raw counts: a mean is not whole
        self.res["val"].config(text=NO_DATA if mean is None else
                               f"{mean * scale:.2f}" if scale else f"{mean:.1f}")
        self.judge.config(text=verdict, fg=theme.PASS if verdict == "OK" else theme.FAIL)
        self.last_ok = None              # counted per part by the flow, not per panel
        ch_ng = (meas or {}).get("channel_ng", {}).get(channel)
        lo_hi = (meas or {}).get("limits", {}).get(channel)
        extras = []
        for d, tag in (("forward", "F"), ("return", "R")):
            xs = samples.get(d, {})
            extras.append(f"{tag} {fmt(xs.get('X1'))} / {fmt(xs.get('X2'))}")
        who = f"PLC Channel {channel}" + ("" if mapped else " — cable not mapped")
        limit = "" if ch_ng is None else f" · Ch{channel} limit {'NG' if ch_ng else 'OK'}"
        rng = f" ({lo_hi[0]}..{lo_hi[1]})" if lo_hi else ""
        self.set_source(f"Source: {who} · overall PLC verdict{limit}{rng}\n"
                        f"Extra windows (+1000): {'   '.join(extras)}")
        if meas is None:
            self.set_source(f"Source: {who} · overall PLC verdict - stored samples could not be read")

    def show_pc_result(self, res, source_text):
        """PULL1-3 / PUSH1-3, means, max and OK/NG of a plc.pdf-profile cable test."""
        def fmt(v):
            return NO_DATA if v is None else f"{v:.2f}"

        both = []
        for d in ("pull", "push"):
            vals = list(res.get(d) or [])
            for i in range(3):
                self.res[f"{d}{i + 1}"].config(text=fmt(vals[i]) if i < len(vals) else NO_DATA)
            present = [v for v in vals if v is not None]
            both += present
            self.res[f"{d}_mean"].config(text=fmt(sum(present) / len(present)) if present else NO_DATA)
        self.res["max"].config(text=fmt(res.get("max")))
        val = res.get("val", sum(both) / len(both) if both else None)   # the value the verdict judged
        self.res["val"].config(text=fmt(val))
        verdict = res.get("verdict") or ("OK" if res.get("ok") else "NG")
        self.judge.config(text=verdict if verdict != "INCOMPLETE" else "INCMP",
                          fg={"OK": theme.PASS, "NG": theme.FAIL}.get(verdict, theme.BUSY))
        self.last_ok = None              # counted per part by the controller
        problems = res.get("problems") or []
        counts = res.get("sample_counts") or {}
        at = ""
        if res.get("judge") == "positions" and res.get("positions"):
            at = (" at " + " / ".join(f"{p:g}" for p in res["positions"]) + " mm"
                  + (f" ({res['stroke_source']})" if res.get("stroke_source") else ""))
        self.set_source(f"{source_text} · judge: {res.get('judge')}{at} · samples PULL {counts.get('pull', 0)} / "
                        f"PUSH {counts.get('push', 0)}" + (f"\n{'; '.join(problems)}" if problems else ""))

    def set_live_values(self, load, stroke, load_unit, stroke_unit):
        for key, val, unit in (("load", load, load_unit), ("stroke", stroke, stroke_unit)):
            if val is None:
                self.live[key].config(text=NO_DATA)
            elif isinstance(val, float):
                self.live[key].config(text=f"{val:.2f}")
            else:
                self.live[key].config(text=str(val))
            self.live_units[key].config(text=unit)
        self.live["speed"].config(text=NO_DATA)

    def set_live(self, load=None, stroke=None, speed=None):
        for key, val, fmt in (("load", load, "{:.2f}"), ("stroke", stroke, "{:.2f}"), ("speed", speed, "{:.1f}")):
            self.live[key].config(text=NO_DATA if val is None else fmt.format(val))


class TestConsolePage(tk.Frame):
    SIDES = (("select", "SELECT CABLE", "SL"), ("shift", "SHIFT CABLE", "SH"))

    def __init__(self, master, settings, plc, loadcells, daq=None, returning=False):
        super().__init__(master, bg=theme.BG)
        self.settings = settings
        self.returning = returning               # reopened from another page in this session
        self._unload_model()                     # the operator loads a model each time
        self.plc = plc
        self.loadcells = loadcells
        self.daq = daq
        self.integration = copy.deepcopy(settings["test"]["integration"])
        # "kd" = client reference (plc kd.pdf + plc Auto.pdf): the PLC runs the test cycle
        # (M00029 / D05010, followed like shared_cycle) and ORIGIN is M00050 (kd controller).
        self.shared = self.integration["mode"] in ("shared_cycle", "kd")
        self.pc = self.integration["mode"] == "pc_interface"     # plc.pdf profile
        self.kd = self.integration["mode"] == "kd"               # plc kd.pdf profile (client reference)
        self.ctl = None
        self.sampler = None
        self.monitor = None
        self.flow = None
        self._polling = False
        self._alive = True
        self._hold_until = 0.0

        self.counters = settings["test"]["counters"]
        self._roll_day()
        # Test flow state (see start_flow / on_scan)
        self._claims = {}            # cable ("select" / "shift" / "both") -> traceability code in TBL_SCANS
        self._scanned = {}           # scan_both: cable -> accepted traceability code of this part
        self._arm_sent = False       # PC interface: the last ("arm", info) sent to the controller
        # The open box (lot), as in the FeederCable tester: OK parts counted into it towards
        # the Lot Qty (counters["target"], typed for every model load). no = batch number
        # (numbered on its first part), shown = a full box's count until the next part.
        self._box = {"ok": 0, "shown": None, "no": 0, "reason": "", "last": None}
        self._scan_busy = False      # a label's traceability code is being checked
        self._flow = "idle"
        self._pending = set()            # cables whose test is still running
        self._stop_event = threading.Event()

        self._build_status_bar()
        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, pady=(6, 0))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=theme.BG)
        left.grid(row=0, column=0, sticky="nsew")
        if self.shared or self.pc or self.kd:
            self._build_plc_strip(left)      # left column only, so the side panel keeps its height
        # Measurement view (cable panels + bottom bar) and the Manual Operation view share
        # the left column; the Manual button in the status bar switches between them.
        self.measure_view = tk.Frame(left, bg=theme.BG)
        self.measure_view.pack(fill="both", expand=True)
        panels = tk.Frame(self.measure_view, bg=theme.BG)
        panels.pack(fill="both", expand=True, pady=(0, 6))
        self.panels = []
        for i, (key, title, _) in enumerate(self.SIDES):
            p = CablePanel(panels, title, settings["test"][key])
            p.on_save = lambda: save_settings(self.settings)
            p.grid(row=0, column=i, sticky="nsew", padx=(0, 4) if i == 0 else (4, 0))
            panels.columnconfigure(i, weight=1, uniform="panel")
            self.panels.append(p)
        panels.rowconfigure(0, weight=1)
        self._build_bottom(self.measure_view)
        from .manual_view import ManualView
        self.manual = ManualView(left, self, self.SIDES)       # packed by show_manual()
        self._pc_snap = None

        self._build_side_panel(body).grid(row=0, column=1, sticky="ns", padx=(8, 0))
        self._show_current_model()
        self._show_scan_mode()

        self.bind("<Destroy>", self._on_destroy)
        self._log_buttons(self)
        self.after(200, self._poll)
        self.after(30000, self._watch_day)
        self.after(800, lambda: self._alive and self._check_date())
        self.after(900, lambda: self._alive and getattr(self, "_ng_pending", False) and self._show_ng_popup())
        self._load_model_list()
        if self.kd:
            self._start_kd()
        elif self.shared:
            self._start_shared_cycle()
        elif self.pc:
            self._start_pc_interface()
        else:
            for n, p in enumerate(self.panels):
                p.set_source(f"Source: serial loadcell L{n + 1} (live LOAD) · results: start/done handshake")

    # ------------------------------------------------------------ layout
    def _build_status_bar(self):
        bar = tk.Frame(self, bg=theme.BG)
        bar.pack(fill="x")
        tag = tk.Frame(bar, bg=theme.PANEL, highlightbackground=theme.TITLE_FG, highlightthickness=0)
        tag.pack(side="left")
        self.screen_tag = tk.Label(tag, text="📈  Measurement Screen", bg=theme.PANEL, fg=T.L_TEXT, font=_font(14),
                                   padx=16, pady=6)
        self.screen_tag.pack()
        tk.Frame(tag, bg=theme.TITLE_FG, height=3).pack(fill="x")

        tk.Button(bar, text="Clear Results", command=self.clear_results, bg=T.L_NEUTRAL_BTN, fg="white",
                  activebackground=T.L_NEUTRAL_BTN_DK, activeforeground="white", bd=0, padx=14, pady=5,
                  font=_font(10, True), cursor="hand2").pack(side="right", padx=8)
        self.manual_btn = tk.Button(bar, text="🕹  Manual", command=self.toggle_manual, bg=T.L_NEUTRAL_BTN, fg="white",
                                    activebackground=T.L_NEUTRAL_BTN_DK, activeforeground="white", bd=0, padx=14, pady=5,
                                    font=_font(10, True), cursor="hand2")
        self.manual_btn.pack(side="right", padx=(8, 0))

        self.status = tk.Label(bar, text="System initialization", bg=FIELD_BG, fg=T.L_TEXT, font=_font(11),
                               relief="flat", bd=0, highlightthickness=1, highlightbackground=T.L_BORDER, padx=12, pady=5, anchor="w")
        self.status.pack(side="left", fill="x", expand=True, padx=16)

    # ---------------------------------------------------- shared PLC cycle
    def _build_plc_strip(self, parent):
        """One line of live PLC cycle state above the cable panels."""
        strip = tk.Frame(parent, bg=T.L_SURFACE, highlightbackground=theme.BORDER, highlightthickness=1)
        strip.pack(fill="x", pady=(0, 4))
        self.plc_badge = tk.Label(strip, text="PLC", bg=T.L_SURFACE, fg=theme.MUTED, font=_font(9, True), padx=8)
        self.plc_badge.pack(side="left")
        self.plc_strip = tk.Label(strip, text="Connecting…", bg=T.L_SURFACE, fg=T.L_TEXT_2, font=_font(9),
                                  anchor="w")
        self.plc_strip.pack(side="left", fill="x", expand=True)
        self.plc_mode = tk.Label(strip, text="", bg=T.L_SURFACE, fg=theme.MUTED, font=_font(8, True), padx=8)
        self.plc_mode.pack(side="right")
        if self.kd:                              # second line: X axis / homing (plc kd.pdf)
            axis = tk.Frame(parent, bg=T.L_SURFACE, highlightbackground=theme.BORDER, highlightthickness=1)
            axis.pack(fill="x", pady=(0, 4))
            tk.Label(axis, text="AXIS", bg=T.L_SURFACE, fg=theme.MUTED, font=_font(9, True), padx=8).pack(side="left")
            self.plc_axis = tk.Label(axis, text="Connecting…", bg=T.L_SURFACE, fg=T.L_TEXT_2, font=_font(9),
                                     anchor="w")
            self.plc_axis.pack(side="left", fill="x", expand=True)

    def _start_shared_cycle(self, backend=None, write_blocker=None):
        shared = self.integration["shared"]
        if backend is None:
            mapping = ModbusMapping(shared.get("mapping"))
            backend = ModbusPlcBackend(self.plc, mapping, allow_writes=bool(shared.get("live_start_enabled")))
        mapping = backend.mapping
        mapping_text = "map " + ("verified" if mapping.verified else "UNVERIFIED")
        self.backend = backend
        writes = lambda: bool(getattr(backend, "can_write", False))
        tracker = CycleTracker(start_timeout=float(shared.get("start_timeout", 10.0)))
        self.monitor = SharedCycleMonitor(backend, tracker, can_write=writes,
                                          interval=float(shared.get("poll_interval", 0.25)))
        self.flow = SharedCycleFlow(shared, self, self.monitor, writes, skip_scan=self._skip_scan(),
                                    write_blocker=write_blocker)
        what = "writes" if self.kd else "live start"
        self.plc_mode.config(text=f"{mapping_text} · {what} {'ON' if writes() else 'OFF'}",
                             fg=theme.MUTED if writes() else theme.FAIL)
        assign = panel_assignments(shared, "MT", "both")
        roles = shared.get("direction_role") or {}
        directions_mapped = {roles.get("forward"), roles.get("return")} == {"pull", "push"}
        unit = (shared.get("force_unit") or "") if float(shared.get("force_scale") or 0) else "raw"
        for p in self.panels:                      # labels say what is known, before the first result
            if directions_mapped:
                p.set_result_labels("PULL", "PUSH", unit, "Final")
            else:
                p.set_result_labels("FWD", "RET", unit, "Final")
        for panel_idx, ch, mapped in assign:
            self.panels[panel_idx].set_source(
                f"Source: PLC Channel {ch}" + ("" if mapped else " — cable not mapped") +
                (" · PLC auto cycle (plc Auto.pdf)" if self.kd else " · shared cycle"))
        self._live_assign = assign
        self.monitor.start()
        self.after(100, self._drain_monitor)

    # ============================================ plc.pdf PC-interface profile
    def _start_pc_interface(self):
        from ..plc.event_log import EventLog
        from ..plc.pc_flow import PcController
        from ..plc.pc_link import PcLink
        from ..plc.pc_measure import Sampler
        mp = self.settings["test"]["machine_profile"]
        mapping = make_mapping(mp.get("mapping"))
        backend = ModbusPlcBackend(self.plc, mapping, allow_writes=bool(mp.get("live_writes_enabled")))
        self.pc_log = EventLog(self._result_dir())
        self.pc_log.log("MAPPING", mapping.describe())
        link = PcLink(backend, self.pc_log, owner_confirmed=bool(mp.get("command_owner_confirmed")),
                      internal_enabled=(("auto" if mp.get("internal_bits_enabled") == "auto"
                                         else bool(mp.get("internal_bits_enabled"))) if mapping.verified
                                        else False))
        self.sampler = Sampler(self.loadcells, self.daq, self.settings)
        self.sampler.prepare()             # background: the first DAQmx task takes seconds to open
        cfg = copy.deepcopy(mp)
        cfg["open_home_only_away"] = self.returning     # back from another page: home only axes not at origin
        from .. import db
        from ..result_store import ResultStore
        self.store = ResultStore(
            os.path.join(self._result_dir(), "unsaved_results.json"),
            insert_rows=lambda rows: (db.init_database(), db.insert_test_results(rows))[1],
            make_rows=lambda rec: db.result_rows(rec, rec["part_id"], "PLC pc interface"))
        if self.store.pending():
            self.store.retry()
        self.after(15000, self._retry_saves)
        unverified = [k for k, v in (mp.get("commissioning") or {}).items() if v != "verified"]
        self.ctl = PcController(link, cfg, self.pc_log, self.sampler,
                                interval=float(mp.get("poll_interval", 0.1)), skip_scan=self._skip_scan())
        self.pc_log.log("START", pp.PROFILE_TITLE, version=mp.get("version"),
                        mapping=mapping.describe(), writes=link.write_blocker() or "enabled",
                        unverified=",".join(unverified) or "-")
        m = mp.get("measurement") or {}
        for (key, _t, _s), panel in zip(self.SIDES, self.panels):
            if m.get("force_source", "serial") == "serial":
                src = f"serial loadcell L{(m.get('loadcell') or {}).get(key, '?')}"
            else:
                src = f"NI DAQ {(m.get('daq_force') or {}).get(key, '?')}"
            stroke = (m.get("stroke") or {}).get(key) or "not configured"
            graph = (f" · graph NI DAQ {(m.get('daq_force') or {}).get(key, '?')}"
                     if m.get("graph_force") == "daq" else "")
            panel.set_source(f"Source: {src} · stroke {stroke}{graph} · {pp.PROFILE_TITLE}")
            panel.set_result_labels("PULL", "PUSH", "", "Max")
        values = self.settings["test"].get("plc_params")
        if values and self.settings["test"]["select"].get("model"):
            self.ctl.submit("params", self.settings["test"]["select"]["model"], list(values))
        self.ctl.start()
        self.after(100, self._drain_pc)

    def _show_homing_popup(self, axes, power=False):
        """Modal popup while the axes go to origin after the console opened, or after the PLC
        came back from a power / connection loss (power=True): it grabs the app's input, so
        nothing else can be pressed until homing ends; its STOP cancels it."""
        self._close_homing_popup()
        top = tk.Toplevel(self)
        top.title("Going to origin")
        band = "#1565c0"
        top.configure(bg=band, padx=8, pady=8)               # thick coloured frame, like the alerts
        top.resizable(False, False)
        top.transient(self.winfo_toplevel())
        top.protocol("WM_DELETE_WINDOW", lambda: None)        # cannot be closed while homing
        indic = messagebox._indic_font(top)
        head = tk.Frame(top, bg=band)
        head.pack(fill="x")
        for text, font in (("GOING TO ORIGIN", _font(24, True)), ("முகப்பு நிலைக்குச் செல்கிறது", (indic, 19, "bold")),
                           ("ओरिजिन पर जा रहा है", (indic, 19, "bold"))):
            tk.Label(head, text=text, bg=band, fg="white", font=font).pack(padx=30)
        body = tk.Frame(top, bg=theme.PANEL)
        body.pack(fill="both", expand=True)
        if power:
            for text, font in (("Power restored - the axes were not at origin", _font(16, True)),
                               ("மின்சாரம் திரும்பியது - அச்சுகள் முகப்பு நிலையில் இல்லை", (indic, 15, "bold")),
                               ("बिजली वापस आई - एक्सिस ओरिजिन पर नहीं थे", (indic, 15, "bold"))):
                tk.Label(body, text=text, bg=theme.PANEL, fg=theme.FAIL, font=font, justify="center",
                         wraplength=720).pack(padx=30, pady=(12, 0))
        tk.Label(body, text=f"{' and '.join(axes)} → P2", bg=theme.PANEL, fg=T.L_TEXT,
                 font=_font(18, True)).pack(padx=30, pady=(16, 6))
        for text, font in (("Please wait - the console is locked until homing is complete.", _font(16, True)),
                           ("காத்திருக்கவும் - முகப்பு நிலை முடியும் வரை கன்சோல் பூட்டப்பட்டுள்ளது.",
                            (indic, 15, "bold")),
                           ("कृपया प्रतीक्षा करें - होमिंग पूरी होने तक कंसोल लॉक है।", (indic, 15, "bold"))):
            tk.Label(body, text=text, bg=theme.PANEL, fg=T.L_TEXT, font=font, justify="center",
                     wraplength=720).pack(padx=30, pady=2)
        bar = ttk.Progressbar(body, mode="indeterminate", length=480)
        bar.pack(padx=30, pady=16)
        bar.start(12)
        tk.Button(body, text="STOP   /   நிறுத்து   /   रोकें", command=self.stop_flow, bg=theme.FAIL,
                  fg="white", activebackground=theme.FAIL, activeforeground="white", bd=0, padx=36, pady=12,
                  font=(indic, 18, "bold"), cursor="hand2").pack(pady=(0, 20))
        top.update_idletasks()
        root = self.winfo_toplevel()
        x = root.winfo_rootx() + (root.winfo_width() - top.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        try:
            top.grab_set()                                    # block the rest of the app
        except tk.TclError:                                   # not viewable yet: grab once it is
            top.after(50, lambda: top.winfo_exists() and top.grab_set())
        top.focus_set()
        self._homing_popup = top
        self._set_status("Going to origin - the console is locked until homing is complete", theme.BUSY, 0)

    def _show_remove_cables_popup(self, axes):
        """Before the automatic home on open: the operator must take the cables out of the
        fixture and press OK - only then do the axes move to origin. Modal: nothing else can
        be pressed, and the window cannot be closed without OK."""
        old = getattr(self, "_cables_popup", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        top = tk.Toplevel(self)
        top.title("Remove the cables")
        band = "#e08e00"
        top.configure(bg=band, padx=8, pady=8)
        top.resizable(False, False)
        top.transient(self.winfo_toplevel())
        top.protocol("WM_DELETE_WINDOW", lambda: None)        # only OK closes it
        indic = messagebox._indic_font(top)
        head = tk.Frame(top, bg=band)
        head.pack(fill="x")
        for text, font in (("REMOVE THE CABLES", _font(24, True)),
                           ("கேபிள்களை அகற்றவும்", (indic, 19, "bold")),
                           ("केबल हटाएँ", (indic, 19, "bold"))):
            tk.Label(head, text=text, bg=band, fg="white", font=font).pack(padx=30)
        body = tk.Frame(top, bg=theme.PANEL)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=f"{' and '.join(axes)} will go to origin", bg=theme.PANEL, fg=T.L_TEXT,
                 font=_font(18, True)).pack(padx=30, pady=(16, 6))
        for text, font in (("Take both cables out of the fixture, then press OK.", _font(16, True)),
                           ("இரண்டு கேபிள்களையும் பொருத்தியிலிருந்து எடுத்துவிட்டு, OK அழுத்தவும்.",
                            (indic, 15, "bold")),
                           ("दोनों केबल फिक्स्चर से निकालें, फिर OK दबाएँ।", (indic, 15, "bold"))):
            tk.Label(body, text=text, bg=theme.PANEL, fg=T.L_TEXT, font=font, justify="center",
                     wraplength=720).pack(padx=30, pady=2)

        def ok(_e=None):
            try:
                top.grab_release()
            except tk.TclError:
                pass
            top.destroy()
            self._cables_popup = None
            if self.ctl is not None:
                self.ctl.submit("open_home_ok")
                self._set_status("Cables removed - going to origin", theme.BUSY, 0)

        btn = tk.Button(body, text="OK", command=ok, bg=theme.PASS, fg="white", activebackground=theme.PASS,
                        activeforeground="white", bd=0, padx=60, pady=12, font=_font(20, True), cursor="hand2")
        btn.pack(pady=(16, 20))
        top.bind("<Return>", ok)
        top.update_idletasks()
        root = self.winfo_toplevel()
        x = root.winfo_rootx() + (root.winfo_width() - top.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        try:
            top.grab_set()
        except tk.TclError:
            top.after(50, lambda: top.winfo_exists() and top.grab_set())
        btn.focus_set()
        self._cables_popup = top
        self._set_status("Remove the cables and press OK - the axes then go to origin", theme.BUSY, 0)

    def _close_homing_popup(self, ok=None, messages=()):
        """Close the homing popup; ok False = say why homing did not complete."""
        top, self._homing_popup = getattr(self, "_homing_popup", None), None
        if top is not None and top.winfo_exists():
            try:
                top.grab_release()
            except tk.TclError:
                pass
            top.destroy()
        if ok is True:
            self._set_status("Both axes at origin", theme.PASS, 4)
        elif ok is False:
            text = "\n".join(messages) or "Homing did not complete"
            self._set_status("Homing did not complete - see the message", theme.FAIL, 10)
            messagebox.showerror(
                Tri("Homing did not complete", "முகப்பு நிலைக்குச் செல்லவில்லை", "होमिंग पूरी नहीं हुई"),
                Tri("The axes did not reach the origin (home position).",
                    "அச்சுகள் தொடக்க (முகப்பு) நிலையை அடையவில்லை.",
                    "एक्सिस ओरिजिन (होम पोज़िशन) तक नहीं पहुँचे।", text), parent=self)

    def _pc_info(self):
        t = self.settings["test"]
        conds = {key: panel.read_conditions() for (key, _t, _s), panel in zip(self.SIDES, self.panels)}
        return {"model": t["select"].get("model"), "type": t.get("model_type", ""),
                "part_number": t.get("part_number", ""), "conditions": conds}

    def _drain_pc(self):
        """UI thread: apply what the controller thread produced (it never touches Tk)."""
        if not self._alive or self.ctl is None:
            return
        last = None
        while True:
            try:
                ev = self.ctl.events.get_nowait()
            except _queue.Empty:
                break
            kind = ev[0]
            if kind == "snapshot":
                last = ev
            elif kind == "message":
                self.message(ev[1], ev[2])
            elif kind == "flow":
                self._set_flow(ev[1])
            elif kind == "axis_started":
                n = [k for k, _t, _s in self.SIDES].index(ev[1])
                if self.sampler is not None:
                    self.sampler.captures.pop(ev[1], None)     # the previous part's strokes
                self.panels[n].reset_results()
                self.panels[n].judge.config(text=TESTING, fg=theme.UPDATE)
            elif kind == "axis_result":
                n = [k for k, _t, _s in self.SIDES].index(ev[1])
                self.panels[n].show_pc_result(ev[2], f"Source: {pp.PROFILE_TITLE}")
            elif kind == "part_done":
                self._pc_part_done(ev[1])
            elif kind == "scans_dropped":
                self._scans_dropped()
            elif kind == "arm_block":
                self._arm_block = ev[1]
                if ev[1]:
                    self._set_status(f"Not ready for labels: {ev[1]}", theme.FAIL, 10)
            elif kind == "open_home":
                if ev[1] == "confirm":
                    self._show_remove_cables_popup(ev[2])
                elif ev[1] == "start":
                    self._show_homing_popup(ev[2], power=len(ev) > 3 and ev[3] == "power")
                else:
                    self._close_homing_popup(ev[2], ev[3])
            elif kind == "fault" and ev[1]:
                self._set_status(f"FAULT latched: {ev[1]} - inspect the machine, then STOP to acknowledge",
                                 theme.FAIL, 15)
        while True:
            try:
                sev = self.store.events.get_nowait()
            except _queue.Empty:
                break
            if sev[0] == "saved":
                rec = sev[1]
                if rec.get("counted"):
                    self._count_part(rec)
                self.pc_log.log("SAVED", rec["part_id"], verdict=rec["verdict"], counted=rec.get("counted"))
                if rec["verdict"] in ("OK", "NG"):
                    self._prepare_next_part(rec)
            else:
                self.pc_log.log("SAVE-FAIL", sev[1]["part_id"], error=sev[2])
                self._set_status(f"Part {sev[1]['part_id']} NOT SAVED ({sev[2]}) - retrying; RUN is blocked "
                                 "until it is saved", theme.FAIL, 15)
        if last is not None:
            self._show_pc_status(last[1], last[2])
        self._pc_update_arm()
        self.after(100, self._drain_pc)

    def _console_not_ready(self):
        """Why the console cannot take labels (its own side), or None."""
        t = self.settings["test"]
        model, mtype = t["select"].get("model"), t.get("model_type", "")
        if getattr(self, "_ng_pending", False):
            return self.NG_BOX_TEXT
        if self._skip_scan():
            return "skip_scan is on - press RUN (no labels)"
        if not model:
            return "load a model (Model Change)"
        if mtype not in ("MT", "AT"):
            return f"model {model} has no Type - set MT or AT in Model Settings"
        if self.counters.get("target", 0) <= 0:
            return "enter the Lot Qty (good parts per box)"
        return None

    def _not_ready_reason(self):
        """Why the console is not waiting for a SELECT label, or None."""
        return self._console_not_ready() or getattr(self, "_arm_block", None)

    def _pc_arm_info(self):
        """What the controller arms with (model, type, part number), or None while the
        console is not ready for a part: no model / Type, no target, or skip_scan."""
        if self._console_not_ready():
            return None
        t = self.settings["test"]
        return {"model": t["select"].get("model"), "type": t.get("model_type", ""),
                "part_number": t.get("part_number", "")}

    def _pc_update_arm(self):
        """Auto-arm: once the console is ready (and the axes are home), the controller waits
        for the SELECT label, then the SHIFT label, then starts the part - no RUN needed."""
        info = self._pc_arm_info()
        if info != self._arm_sent:
            self._arm_sent = info
            self.ctl.submit("arm", info)
        if self._flow == "idle":
            self._show_idle_reason()
            if self.scan_entries["select"].cget("state") == "disabled" and not self._skip_scan()                     and self.settings["test"]["select"].get("model"):
                self._outline_scan_box()          # idle again: the SELECT box takes a scan

    def _show_idle_reason(self):
        """Idle: the flow strip says what the console waits for before the SELECT label."""
        why = self._not_ready_reason() if self.pc and not self._skip_scan() else None
        text = f"Not ready: {why}" if why else ("Scan OFF · Press RUN" if self._skip_scan()
                                                 else self.FLOW_TEXT["idle"][0])
        if self.flow_lbl.cget("text") != text:
            self.flow_lbl.config(text=text, fg=theme.FAIL if why else theme.MUTED)

    def _scans_dropped(self):
        """The controller dropped this part's labels (STOP, or the test could not start):
        free their codes so they can be scanned again."""
        self._release_scans(self._claims)
        self._claims, self._scanned = {}, {}
        for e in self.scan_entries.values():
            e.delete(0, "end")
        if self._flow == "scan_both":
            self._set_flow("scan_both")

    # ============================================ plc kd.pdf profile (client reference)
    def _start_kd(self):
        from ..plc.event_log import EventLog
        from ..plc.kd_flow import KdController
        from ..plc.kd_link import KdLink
        from ..plc import kd_profile as kp
        kd_cfg = self.settings["test"].get("kd_profile") or {}
        mapping = make_mapping(self.settings["test"]["machine_profile"].get("mapping"))
        owner = bool(kd_cfg.get("command_owner_confirmed"))
        # One backend for homing (M00050) and the cycle start (M00029); its writes also need ownership.
        backend = ModbusPlcBackend(self.plc, mapping,
                                   allow_writes=bool(kd_cfg.get("live_writes_enabled")) and owner)
        self.pc_log = EventLog(self._result_dir())
        self.pc_log.log("MAPPING", mapping.describe())
        link = KdLink(backend, self.pc_log, owner_confirmed=owner, read_loads=False)
        self.pc_log.log("START", kp.PROFILE_TITLE, writes=link.write_blocker() or "enabled",
                        unresolved=len(kp.UNRESOLVED))
        cfg = copy.deepcopy(kd_cfg)
        cfg["poll_interval"] = max(float(cfg.get("poll_interval") or 0.5), 0.5)   # the cycle monitor polls too
        self.ctl = KdController(link, cfg, self.pc_log)
        self.ctl.start()
        self.after(100, self._drain_kd)
        self._start_shared_cycle(backend=backend, write_blocker=link.write_blocker)

    def _drain_kd(self):
        """UI thread: apply what the kd controller thread produced."""
        if not self._alive or self.ctl is None:
            return
        last = None
        while True:
            try:
                ev = self.ctl.events.get_nowait()
            except _queue.Empty:
                break
            if ev[0] == "snapshot":
                last = ev
            elif ev[0] == "message":
                self.message(ev[1], ev[2])
            elif ev[0] == "fault" and ev[1]:
                self._set_status(f"FAULT latched: {ev[1]} - inspect the machine, then STOP to acknowledge",
                                 theme.FAIL, 15)
        if last is not None:
            self._show_kd_status(last[1], last[2])
        self.after(100, self._drain_kd)

    def _show_kd_status(self, snap, summary):
        if snap is None:
            label = summary.get("link_label") or "PLC status not available"
            why = summary.get("link_error")
            self.plc_axis.config(text=f"{label} - no motion" + (f"   |   {why}" if why else ""))
        else:
            flags = [("BUSY", snap.st("busy")), ("ERR", snap.st("error")), ("HOMED", snap.st("homed")),
                     ("POS-OK", snap.st("pos_complete")), ("LIM+", snap.st("upper_limit")),
                     ("LIM-", snap.st("lower_limit")), ("EMG", snap.st("emergency_stop"))]
            x = "X: " + (" ".join(n for n, v in flags if v) or "-") + f"  pos {snap.position}"
            if snap.st("error"):
                x += f"  err {snap.error_code}"
            hs = snap.home_state if snap.home_state is not None else "n/a"
            home = f"home step D05000={hs}" + (
                f" M00050={int(bool(snap.cmd('M00050')))}" if snap.bits else " (M bits not readable)")
            raw = " ".join(f"{a} {int(bool(v))}" for a, v in snap.inputs.items()) or "P inputs n/a"
            fault = f"   |   FAULT: {summary['fault']}" if summary.get("fault") else ""
            op = f"   |   {summary['op'][0]}: {summary['op'][1]}" if summary.get("op") else ""
            self.plc_axis.config(text=f"{x}   |   {home}   |   raw {raw}{op}{fault}")

    def _retry_saves(self):
        if not self._alive:
            return
        if self.store.pending():
            self.store.retry()
        self.after(15000, self._retry_saves)

    def _prepare_next_part(self, record):
        """Both cables of an OK / NG part are logged (database confirmed): clear the label
        boxes so the console is ready for the next part of the same model. The results,
        graphs and OK / NG stay on screen until the next part starts (after its labels are
        scanned - axis_started clears them)."""
        if self._flow not in ("idle", "scan_both") or self._scanned or \
                (self.ctl is not None and self.ctl.part is not None):
            return                               # a new part already started: leave its screen alone
        for e in self.scan_entries.values():
            e.delete(0, "end")
        model = self.settings["test"]["select"].get("model") or "the model"
        if record["verdict"] == "OK" and getattr(self, "_label_error", None):
            self._set_status(f"Part OK saved - {self._label_error}", theme.FAIL, 15)
            return
        nxt = "scan the SELECT label" if self._flow == "scan_both" else "press RUN"
        if getattr(self, "_ng_pending", False):
            nxt = f"put the part in the NG box, then {nxt}"
        self._set_status(f"Part {record['verdict']} saved - ready for the next {model} part: {nxt}",
                         theme.PASS if record["verdict"] == "OK" else theme.FAIL, 8)

    def _pc_part_done(self, record):
        """A finalized part: its label(s), one CSV line, then the database (counters follow
        the confirmed save). Labels only for an OK part - if either cable fails, none.
        AT: one label per cable (SELECT, then SHIFT); MT: one label for both cables."""
        self._finish_scans(record)
        self._note_part_date()
        self._ng_part_done(record)
        # Lot number = the serial printed as @lotNo@ on the label, stored with the result
        # (record "lot_no_<cable>"; none for a part without labels).
        if record.get("type") == "AT":
            if record.get("verdict") == "OK":
                for cable in ("select", "shift"):
                    record[f"lot_no_{cable}"] = self._print_label({"part_id": record["part_id"], "verdict": "OK", "cable": cable.upper(),
                                       "model": record["model"], "type": record["type"],
                                       "part_number": record.get("part_number", ""),
                                       f"label_{cable}": record.get(f"label_{cable}", ""),
                                       f"trace_{cable}": record.get(f"trace_{cable}", ""),
                                       # both cables' stages: @station1@ and @station2@ on
                                       # each label; @stationNo@ / @stationLoad@ are its own
                                       "stages": list(record.get("stages") or [])},
                                      what=f"Part OK ({cable.upper()} label)")
        else:
            lot_no = self._print_label(dict(record, cable="BOTH"))
            if lot_no:
                for st in record.get("stages") or []:
                    record[f"lot_no_{st.get('stage')}"] = lot_no
                record["lot_no_both"] = lot_no
        try:
            self._append_result_row(record)
        except Exception as exc:
            self._set_status(f"Result file could not be written: {exc}", theme.FAIL, 10)
        self.store.submit(record)

    def _show_pc_status(self, snap, summary):
        self._pc_snap = snap
        self._pc_summary = summary
        self._update_ctl_buttons()
        p = summary["params"]
        badge = {"confirmed": theme.PASS, "writing": theme.UPDATE, "pending": theme.BUSY}.get(p["state"], theme.FAIL)
        if snap is None:
            self.plc_badge.config(fg=theme.FAIL)
            # Port state, PLC answer and register-map validity are different
            # things: say which one failed, with the exact request.
            label = summary.get("link_label") or "PLC status not available"
            why = summary.get("link_error")
            self.plc_strip.config(text=f"{label} - no motion, no results confirmed"
                                       + (f"   |   {why}" if why else ""))
        else:
            parts = []
            for axis in pp.AXES:
                st = lambda n: snap.st(axis, n)
                flags = [("SV", st("servo_on")), ("ALM-OK", st("alarm_normal")), ("PERMIT", st("permitted")),
                         ("PULL", st("pull_active")), ("PUSH", st("push_active")), ("@START", st("at_meas_start")),
                         ("@PULL", st("at_pull")), ("CLAMP-ON", st("clamp_on")), ("ERR", st("axis_error"))]
                parts.append(f"{pp.AXIS_NAME[axis]}: " + (" ".join(n for n, v in flags if v) or "-"))
            raw = (f"raw P0000F {int(bool(snap.common('p0000f_input')))} P0000D "
                   f"{int(bool(snap.common('p0000d_input')))} · M0800A {int(bool(snap.common('m0800a_cond')))} "
                   f"M0800B {int(bool(snap.common('m0800b_cond')))}")
            fault = f"   |   FAULT: {summary['fault']}" if summary.get("fault") else ""
            stop = "   |   app cancelled - machine stop NOT confirmed" if summary.get("stop_state") else ""
            self.plc_badge.config(fg=theme.FAIL if summary.get("fault") else
                                  (theme.UPDATE if self.ctl.busy() else theme.PASS))
            self.plc_strip.config(text="   |   ".join(parts) + f"   |   {raw}{fault}{stop}")
        blocker = summary.get("write_blocker")
        self.plc_mode.config(text=(f"params: {p['state'].replace('_', ' ')}"
                                   + (" · writes OFF" if blocker else "")), fg=badge)
        if self.sampler is not None:
            active = self.sampler.active_axes()
            for (key, _t, _s), panel in zip(self.SIDES, self.panels):
                if key in active and key in self.sampler.latest:
                    load, stroke = self.sampler.latest[key]
                    panel.set_live_values(load, stroke, "", "")
                cap = self.sampler.captures.get(key)
                if cap is not None:
                    panel.draw_capture(cap)

    def _drain_monitor(self):
        """UI thread: take what the monitor thread produced (it never touches Tk)."""
        if not self._alive:
            return
        last = None
        try:
            while True:
                snap, events = self.monitor.queue.get_nowait()
                last = (snap,)
                for ev in events:
                    self.flow.on_event(ev)
                    self.flow.on_global_event(ev)
                    if ev.kind == "connected" and ev.data.get("stale_verdict"):
                        self._set_status(f"PLC connected - a previous {ev.data['stale_verdict']} verdict is "
                                         "still latched; it will not be used for the next part", theme.MUTED, 5)
                    elif ev.kind == "counter_reset":
                        self._set_status("PLC OK/NG counters were reset on the PLC", theme.MUTED, 5)
        except _queue.Empty:
            pass
        if last is not None:
            self._show_plc_snapshot(last[0])
        self.after(100, self._drain_monitor)

    def _show_plc_snapshot(self, s):
        shared = self.integration["shared"]
        if s is None:
            self.plc_badge.config(fg=theme.FAIL)
            self.plc_strip.config(text="PLC not reachable - monitoring paused, no results can be confirmed")
            for panel_idx, _ch, _m in self._live_assign:
                self.panels[panel_idx].set_live_values(None, None, "raw", "raw")
            return
        self.plc_badge.config(fg=theme.PASS if s.step == 0 else theme.UPDATE)
        state = "RUNNING" if s.step else "IDLE"
        verdict = s.verdict_bits or "—"
        self.plc_strip.config(text=(
            f"Step {s.step} {STEP_NAMES.get(s.step, '')} · {state} · Rep {s.rep_count}/{s.rep_target} · "
            f"Ch1 {s.live[1]} · Ch2 {s.live[2]} · Pos {s.position} (raw) · "
            f"latched {verdict} · PLC OK {s.ok_count} NG {s.ng_count} Total {s.total_count}"))
        fscale = float(shared.get("force_scale") or 0)
        pscale = float(shared.get("position_scale") or 0)
        funit = (shared.get("force_unit") or "") if fscale else "raw"
        punit = (shared.get("position_unit") or "") if pscale else "raw"
        pos = s.position * pscale if pscale else s.position
        for panel_idx, ch, _mapped in self._live_assign:
            load = s.live[ch] * fscale if fscale else s.live[ch]
            self.panels[panel_idx].set_live_values(load, pos, funit, punit)

    # ---- callbacks used by plc.part_flow.SharedCycleFlow
    def set_state(self, state):
        self._set_flow(state)

    def message(self, text, level="info"):
        color = {"pass": theme.PASS, "fail": theme.FAIL, "busy": theme.BUSY, "info": theme.UPDATE}.get(level, T.L_TEXT)
        self._set_status(text, color, hold=10 if level == "fail" else 4)

    def clear_panels(self, indices):
        for i in indices:
            self.panels[i].reset_results()
            self.panels[i].judge.config(text=TESTING, fg=theme.UPDATE)

    def show_cycle(self, stage, assignments, ev):
        meas = ev.data.get("measurements")
        for panel_idx, ch, mapped in assignments:
            self.panels[panel_idx].show_plc_channel(ch, meas, ev.data["verdict"], mapped,
                                                    self.integration["shared"])

    def part_done(self, record):
        self.record_part(record)

    def record_part(self, record):
        """One confirmed part: production counters once, and one row in the Saved-to folder."""
        self._finish_scans(record)
        self._note_part_date()
        self._ng_part_done(record)
        self._print_label(record)
        self._count_part(record)
        try:
            self._append_result_row(record)
        except Exception as exc:
            self._set_status(f"Part counted, but the result file could not be written: {exc}", theme.FAIL, 10)
        self._save_result_rows(record)

    def _print_label(self, record, what="Part OK"):
        """An OK part / cable: print the loaded model's PRN template on the label printer
        (worker thread). `what` names it in the status line. Returns the label's lot number
        (the 5-digit @lotNo@ serial, e.g. "00015"), or None when no label is printed."""
        if record.get("verdict") != "OK":
            return None
        from .. import label_printer
        self._label_error = None
        t = self.settings["test"]
        template = (t.get("prn_template") or "").strip()
        printer = (t.get("printer_name") or "").strip() or label_printer.DEFAULT_PRINTER
        if not template:
            self._set_status(f"{what} - no label printed: the model has no PRN Template (Model Settings)",
                             theme.FAIL, 10)
            return None
        record, info = copy.deepcopy(record), dict(t.get("model_info") or {})
        # One serial per printed label, taken here on the UI thread so two labels never share one
        # (a failed print leaves a gap rather than reusing the number). Each model counts its
        # own labels: a new model starts at 00001.
        model = record.get("model") or info.get("MM_MODEL") or ""
        serials = t.setdefault("label_serials", {})
        try:
            serial = int(serials.get(model) or 0) + 1
        except (TypeError, ValueError):
            serial = 1
        if not 0 < serial < 100_000:              # 5 digits: wrap after 99999
            serial = 1
        serials[model] = serial
        try:
            save_settings(self.settings)
        except Exception:
            pass                                  # the label still prints; the count is saved next time
        extra = {"vendor_code": t.get("vendor_code", ""), "machine_id": t.get("machine_id", ""),
                 "serial": serial, "shared": copy.deepcopy(self.integration.get("shared") or {})}

        def worker():
            try:
                label_printer.print_label(template, record, info, printer, extra)
                err = None
            except Exception as exc:
                err = exc
            if self._alive:
                self.after(0, lambda: done(err))

        def done(err):
            log = getattr(self, "pc_log", None)
            if log is not None:
                log.log("LABEL", record.get("part_id", "-"), cable=record.get("cable", "-"),
                        trace=record.get("trace_select") or record.get("trace_shift") or "-",
                        printer=printer, template=template,
                        result="printed" if err is None else f"failed: {err}")
            self._label_error = None if err is None else f"label NOT printed on {printer}: {err}"
            if err is not None:
                self._set_status(f"{what} - {self._label_error}", theme.FAIL, 15)

        threading.Thread(target=worker, daemon=True).start()
        return f"{serial:05d}"

    # ---- lot (box) and lot label, as in the FeederCable tester (friction_tester/lot_label.py)
    def _lot_log(self, text):
        _ui.info(f"lot: {text}")
        log = getattr(self, "pc_log", None)
        if log is not None:
            log.log("LOT", text)

    def _box_count(self):
        b = self._box
        return b["ok"] if b["shown"] is None else b["shown"]

    def _box_text(self):
        qty = self.counters.get("target", 0)
        return f"{self._box_count()}/{qty}" if qty > 0 else str(self._box_count())

    def _switch_allowed(self, var, what):
        """A Test Console switch changes only after a sign-in (Admin page users or the
        recovery account). Cancel or a failed sign-in puts the checkbox back."""
        from .login import ask_login
        want = bool(var.get())
        if ask_login(self, "Test Console", f"{what}: {'ON' if want else 'OFF'}"):
            return True
        var.set(not want)
        self._set_status(f"{what} not changed: sign-in cancelled", theme.BUSY, hold=4)
        return False

    def _toggle_lot_label(self):
        if not self._switch_allowed(self.lot_label_var, "Print lot label"):
            return
        want = bool(self.lot_label_var.get())
        self.settings["test"]["lot_label_enabled"] = want
        save_settings(self.settings)
        self._lot_log(f"lot label printing {'ENABLED' if want else 'DISABLED'}")

    def _start_box(self, reason):
        """Open a new box, counting from zero (a model load, or a full box closed)."""
        self._box.update(ok=0, shown=None, reason=reason, last=None)
        self._show_counters()

    def _new_box_for_model(self, model):
        """A loaded model is a new box (even one that ran earlier): the box count starts from
        0 and the Lot Qty is asked for again - focus goes to it."""
        b, qty = self._box, self.counters.get("target", 0)
        if qty > 0 and 0 < b["ok"] < qty:
            self._lot_log(f"batch {b['no']} closed short - {b['ok']} of {qty}, no lot label")
        self.counters["target"] = 0
        self.target.delete(0, "end")
        self._start_box(f"model {model}")
        self.target.focus_set()

    def short_box(self):
        """Why leaving now abandons a part-filled box, or None (asked on model change, page
        change and program close)."""
        qty, done = self.counters.get("target", 0), self._box["ok"]
        if qty <= 0 or done <= 0 or done >= qty:
            return None
        return f"The box holds {done} of {qty} good parts (batch {self._box['no']})"

    def _confirm_short_box(self, detail, go_text):
        """Ask before a box that is not full is abandoned. True to go ahead.
        detail / go_text: (English, Tamil, Hindi)."""
        short = self.short_box()
        if short is None:
            return True
        end = ("Its parts stay recorded; the box can get a batch label later from the Report page "
               "(PRINT BATCH LABEL).",
               "அதன் பாகங்கள் பதிவில் இருக்கும்; பெட்டிக்கான லேபிளைப் பின்னர் Report பக்கத்தில் "
               "(PRINT BATCH LABEL) அச்சிடலாம்.",
               "इसके पार्ट रिकॉर्ड में रहेंगे; बॉक्स का बैच लेबल बाद में Report पेज से "
               "(PRINT BATCH LABEL) प्रिंट किया जा सकता है।")
        return messagebox.askyesno(
            Tri("Box not full", "பெட்டி நிரம்பவில்லை", "बॉक्स पूरा नहीं भरा"),
            Tri(*(f"{d} {e}\n\n{g}?" for d, e, g in zip(detail, end, go_text)), detail=f"{short}."),
            icon="warning", default="no", parent=self)

    def _count_into_box(self, record):
        """One saved OK part into the open box; a full box opens the lot dialog."""
        b = self._box
        b["ok"] += 1
        b["shown"] = None
        b["last"] = record
        if b["ok"] == 1:                        # numbered on its first part, not when it opened
            b["no"] += 1
            self._lot_log(f"batch {b['no']} started ({b['reason'] or 'new lot'})")
        self._show_counters()
        qty = self.counters.get("target", 0)
        if qty <= 0 or b["ok"] < qty:
            return
        count, batch = b["ok"], b["no"]
        self._lot_log(f"lot quantity reached - batch {batch} full ({count} OK)")
        info = self._lot_info(record, qty, count)
        # The box just closed is counted; the next part goes into the following one. The panel
        # keeps showing the full box until that next part arrives.
        self._start_box(f"previous batch of {count} complete")
        b["shown"] = count
        self._show_counters()
        self._show_lot_dialog(info, batch)

    def _lot_info(self, record, qty, count):
        """What the lot label carries, taken when the box is full."""
        from ..label_scan import label_field
        t = self.settings["test"]
        info = t.get("model_info") or {}
        label = record.get("label_select") or record.get("label_shift") or ""
        return dict(pno=record.get("part_number") or t.get("part_number", ""),
                    model=record.get("model") or info.get("MM_MODEL", ""), alc=info.get("MM_ALC_CODE", ""),
                    vendor_code=(t.get("vendor_code") or "").strip() or label_field(label, "V"), eo_number="",
                    lot_no=record.get("trace_select") or record.get("trace_shift") or label,
                    qty=qty, count=count, emp="", machine_id=t.get("machine_id", ""))

    def _show_lot_dialog(self, info, batch):
        """"Lot quantity reached!" - modal, so the box is closed off before the next test;
        OK (Enter / space) prints the lot label, Escape or the window X does not."""
        from .. import lot_label
        printer = (self.settings["test"].get("lot_printer_name") or "").strip() or lot_label.LOT_PRINTER
        top = self.winfo_toplevel()
        dlg = tk.Toplevel(top)
        dlg.withdraw()
        dlg.title("Lot Complete")
        dlg.configure(bg=self.CARD)
        dlg.resizable(False, False)
        dlg.transient(top)
        tk.Frame(dlg, bg=theme.PASS, height=6).pack(fill="x")
        body = tk.Frame(dlg, bg=self.CARD, padx=44, pady=22)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="\u2714", bg=self.CARD, fg=theme.PASS, font=_font(36, True)).pack()
        tk.Label(body, text="Lot quantity reached!", bg=self.CARD, fg=T.L_TEXT, font=_font(18, True)).pack(pady=(6, 0))
        tk.Label(body, text=f"Batch {batch}  ·  {info['count']} OK  ·  {info['pno']}", bg=self.CARD,
                 fg=theme.MUTED, font=_font(11, True)).pack(pady=(4, 0))
        prn = tk.Label(body, text="", bg=self.CARD, fg=theme.MUTED, font=_font(9), width=58)
        prn.pack(pady=(12, 0))
        state = {"ready": None, "done": False}
        enabled = bool(self.lot_label_var.get())

        def paint(text, fg):
            try:
                if prn.winfo_exists():
                    prn.config(text=text, fg=fg)
            except tk.TclError:
                pass

        if not enabled:
            paint("Lot label printing is off", theme.MUTED)
        else:
            paint(f"Checking {printer}…", theme.MUTED)

            def probe():
                ok = lot_label.printer_online(printer)
                state["ready"] = ok
                if self._alive:
                    self.after(0, lambda: paint(
                        f"{printer} ready — the lot label prints when you press OK" if ok else
                        f"{printer} not available — no lot label will print",
                        theme.PASS if ok else T.L_WARN))
            threading.Thread(target=probe, daemon=True).start()

        def print_now():
            if not enabled:
                self._lot_log(f"batch {batch}: lot label not printed - lot label printing is switched off")
                return

            def work():
                ready = state["ready"]
                if ready is None:
                    ready = lot_label.printer_online(printer)
                if not ready:
                    err = f"'{printer}' is not available"
                else:
                    try:
                        lot_label.print_lot_label(info, printer)
                        err = None
                    except Exception as exc:
                        err = str(exc)
                if self._alive:
                    self.after(0, lambda: printed(err))
            threading.Thread(target=work, daemon=True).start()

        def printed(err):
            if err is None:
                self._lot_log(f"batch {batch}: lot label sent to {printer} (qty {info['qty']}, part {info['pno']}, "
                              f"lot {info['lot_no']})")
                self._set_status(f"Batch {batch} complete - lot label sent to {printer}", theme.PASS, 8)
            else:
                self._lot_log(f"batch {batch}: lot label NOT printed - {err}")
                self._set_status(f"Lot label NOT printed: {err} - print it from the Report page "
                                 "(PRINT BATCH LABEL)", theme.FAIL, 15)

        def close(_e=None, do_print=False):
            if state["done"]:                    # space fires the button and the binding
                return
            state["done"] = True
            try:
                dlg.grab_release()
            except tk.TclError:
                pass
            dlg.destroy()
            if do_print:
                print_now()
            elif enabled:
                self._lot_log(f"batch {batch}: lot dialog dismissed - lot label not printed")
                self._set_status("Lot dialog dismissed - lot label not printed", theme.BUSY, 8)
            self._outline_scan_box()             # the scanner types where the focus is

        btn = tk.Button(body, text="OK", command=lambda: close(do_print=True), bg=theme.PASS, fg="white",
                        activebackground="#256b29", activeforeground="white", bd=0, padx=48, pady=8,
                        font=_font(13, True), cursor="hand2")
        btn.pack(pady=(18, 0))
        dlg.protocol("WM_DELETE_WINDOW", close)
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            dlg.bind(key, lambda _e: close(do_print=True))
        dlg.bind("<Escape>", close)
        dlg.update_idletasks()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        x = top.winfo_rootx() + max(0, (top.winfo_width() - w) // 2)
        y = top.winfo_rooty() + max(0, (top.winfo_height() - h) // 3)
        dlg.geometry(f"+{x}+{y}")
        dlg.deiconify()
        btn.focus_set()
        try:
            dlg.grab_set()
        except tk.TclError:
            pass

    def _count_part(self, record):
        """Production and OK/NG counters for one finished part."""
        self._roll_day()
        c = self.counters
        key = "ok" if record["verdict"] == "OK" else "ng"
        c[f"{key}_day"] += 1
        c[f"{key}_total"] += 1
        c["complete"] += 1
        for cable in record.get("cables", []):
            c[f"saved_{cable}"] += 1
        self._show_counters()
        self._save_counters()
        if record["verdict"] == "OK":
            self._count_into_box(record)

    def _save_result_rows(self, record):
        """Write the part's rows to TBL_TEST_RESULTS on a worker thread."""
        import uuid
        from .. import db
        source = "PLC kd auto cycle" if self.kd else ("PLC shared cycle" if self.shared else
                                                       ("PLC pc interface" if self.pc else "PLC"))
        rows = db.result_rows(record, uuid.uuid4().hex, source)
        result = {}

        def worker():
            try:
                db.init_database()
                result["n"], result["error"] = db.insert_test_results(rows), None
            except Exception as exc:
                result["n"], result["error"] = 0, exc

        def collect():
            if not self._alive:
                return
            if "n" not in result:
                self.after(200, collect)
            elif result["error"] is not None:
                self._set_status(f"Part counted, but saving to {db.RESULTS_TABLE} failed: {result['error']}",
                                 theme.FAIL, 10)

        t = threading.Thread(target=worker, daemon=True)
        self._save_threads = [x for x in getattr(self, "_save_threads", []) if x.is_alive()] + [t]
        t.start()
        self.after(200, collect)

    def _result_dir(self):
        path = self.save_dir.get().strip() or "data"
        if not os.path.isabs(path):
            path = os.path.join(APP_DIR, path)
        os.makedirs(path, exist_ok=True)
        return path

    def _append_result_row(self, record):
        path = os.path.join(self._result_dir(), f"results_{datetime.date.today():%Y%m%d}.csv")
        new = not os.path.exists(path)
        stages = "; ".join(
            f"{s['stage']}={s['verdict']} (PLC OK {s.get('ok_count')}/NG {s.get('ng_count')}, "
            f"finals {s.get('finals')}, {s.get('evidence')})" for s in record["stages"])
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "model", "type", "label_select", "label_shift", "verdict", "verdict_basis",
                            "stages"])
            w.writerow([record["time"], record["model"], record["type"], record["label_select"],
                        record["label_shift"], record["verdict"], record["verdict_basis"], stages])

    def _small_button(self, parent, text, command, bg=T.L_SURFACE_2, fg=T.L_TEXT, width=12):
        return tk.Button(parent, text=text, command=command, bg=bg, fg=fg, activebackground=bg,
                         activeforeground=fg, bd=0, width=width, pady=3, font=_font(9, True), cursor="hand2")

    def _build_bottom(self, parent):
        bottom = tk.Frame(parent, bg=theme.BG)
        bottom.pack(fill="x")
        self.lamps, self.clamps, self.servo_btns = [], [], []
        self._servo_on = [False, False]
        for i, (key, _title, short) in enumerate(self.SIDES):
            cfg = self.settings["test"][key]
            box = tk.Frame(bottom, bg=theme.PANEL, highlightbackground=theme.BORDER, highlightthickness=1)
            box.grid(row=0, column=i, sticky="nsew", padx=(0, 4) if i == 0 else (4, 0))
            bottom.columnconfigure(i, weight=1, uniform="panel")

            # Actuator Control: servo on/off, alarm reset, move origin (PLC bits)
            act = tk.LabelFrame(box, text=" Actuator Control ", bg=theme.PANEL, fg=T.L_TEXT, font=_font(9),
                                bd=1, relief="solid", labelanchor="n", padx=6, pady=3)
            act.pack(side="left", padx=(8, 6), pady=4)
            sbtn = self._small_button(act, "⚙ SERVO ON", lambda k=key, n=i: self.toggle_servo(k, n), width=11)
            sbtn.pack(side="left", padx=(0, 4))
            self.servo_btns.append(sbtn)
            self._small_button(act, "ALARM RESET", lambda k=key: self.plc_pulse(f"alarm_reset_{k}", "Alarm reset"),
                               bg=T.L_NEUTRAL_BTN, fg="white", width=11).pack(side="left", padx=(0, 4))
            self._small_button(act, "↺ Move Origin", lambda k=key: self.plc_pulse(f"origin_{k}", "Move origin"),
                               width=11).pack(side="left")

            sens = tk.Frame(box, bg=theme.PANEL)
            sens.pack(side="left", padx=6, pady=4)
            lamps = {}
            for j, name in enumerate(SENSOR_LAMPS):
                row = tk.Frame(sens, bg=theme.PANEL)
                row.grid(row=j % LAMP_ROWS, column=j // LAMP_ROWS, sticky="w", pady=1, padx=(0, 8))
                cv = tk.Canvas(row, width=16, height=16, bg=theme.PANEL, highlightthickness=0)
                dot = cv.create_oval(2, 2, 14, 14, fill=LAMP_OFF, outline=T.L_BORDER)
                cv.pack(side="left")
                tk.Label(row, text=name, bg=theme.PANEL, fg=T.L_TEXT, font=_font(9)).pack(side="left", padx=3)
                lamps[name] = (cv, dot)
            self.lamps.append(lamps)

            clamp = tk.Frame(box, bg=theme.PANEL)
            clamp.pack(side="left", padx=4)
            tk.Label(clamp, text=f"{short}-Clamp", bg=theme.PANEL, fg=T.L_TEXT, font=_font(9)).pack(anchor="w")
            row = tk.Frame(clamp, bg=theme.PANEL)
            row.pack(anchor="w")
            sp = tk.Spinbox(row, from_=0, to=999999, width=6, justify="center", font=_font(10),
                            bg=FIELD_BG, fg=VALUE_FG, buttonbackground=T.L_SURFACE_2, relief="flat", bd=1, highlightthickness=1, highlightbackground=T.L_BORDER,
                            insertbackground=T.L_TEXT)
            sp.delete(0, "end")
            sp.insert(0, str(cfg.get("clamp_count", 0)))
            sp.pack(side="left")
            tk.Label(row, text="times", bg=theme.PANEL, fg=T.L_TEXT, font=_font(8)).pack(side="left", padx=3)
            self.clamps.append(sp)

        # Machine-wide inputs/outputs (test.machine_lamps), read with the cable lamps;
        # a narrow third column so the window does not get taller.
        self.machine_lamps = {}
        common = self.settings["test"].get("machine_lamps") or {}
        if common:
            box = tk.Frame(bottom, bg=theme.PANEL, highlightbackground=theme.BORDER, highlightthickness=1)
            box.grid(row=0, column=len(self.SIDES), sticky="ns", padx=(8, 0))
            tk.Label(box, text="Machine", bg=theme.PANEL, fg=T.L_TEXT, font=_font(9)).grid(
                row=0, column=0, rowspan=LAMP_ROWS, sticky="n", padx=(6, 2), pady=4)
            for j, name in enumerate(common):
                row = tk.Frame(box, bg=theme.PANEL)
                row.grid(row=j % LAMP_ROWS, column=1 + j // LAMP_ROWS, sticky="w", padx=(6, 6), pady=1)
                cv = tk.Canvas(row, width=16, height=16, bg=theme.PANEL, highlightthickness=0)
                dot = cv.create_oval(2, 2, 14, 14, fill=LAMP_OFF, outline=T.L_BORDER)
                cv.pack(side="left")
                tk.Label(row, text=name, bg=theme.PANEL, fg=T.L_TEXT, font=_font(9)).pack(side="left", padx=3)
                self.machine_lamps[name] = (cv, dot)

    # ------------------------------------------------------- side panel
    # Same card style as the COM Setting page: a title strip with an orange
    # accent, a dark body, large coloured number tiles.
    SIDE_W = 270
    CARD = T.L_SURFACE
    CARD_HEAD = T.L_SURFACE_2
    TILE = T.L_SUNKEN

    def _side_card(self, parent, title, right=None, expand=False):
        """A card with a title strip; `right` builds an optional widget on the strip.
        expand=True: the card takes the panel's spare height."""
        card = tk.Frame(parent, bg=self.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
        card.pack(fill="both" if expand else "x", expand=expand, pady=(0, 4))
        head = tk.Frame(card, bg=self.CARD_HEAD)
        head.pack(fill="x")
        tk.Frame(head, bg=theme.TITLE_FG, width=3).pack(side="left", fill="y")
        tk.Label(head, text=title.upper(), bg=self.CARD_HEAD, fg=T.L_TEXT_2, font=_font(8, True)).pack(
            side="left", padx=8, pady=2)
        if right:
            right(head).pack(side="right", padx=6)
        body = tk.Frame(card, bg=self.CARD)
        body.pack(fill="both" if expand else "x", expand=expand, padx=8, pady=4)
        return body

    def _link(self, parent, text, command, fg=theme.HEADER_FG):
        """A small flat text button for secondary actions (reset, open)."""
        return tk.Button(parent, text=text, command=command, bg=parent["bg"], fg=fg, activebackground=parent["bg"],
                         activeforeground=T.L_PRIMARY_DK, bd=0, font=_font(8, True), cursor="hand2", padx=2, pady=0)

    def _tile(self, parent, caption, value, color, size=18):
        """A number tile: big value with a small caption under it. Returns the value label."""
        t = tk.Frame(parent, bg=self.TILE, highlightbackground=T.L_BORDER_2, highlightthickness=1)
        val = tk.Label(t, text=str(value), bg=self.TILE, fg=color, font=_font(size, True))
        val.pack(pady=(1, 0))
        tk.Label(t, text=caption, bg=self.TILE, fg=theme.MUTED, font=_font(7, True)).pack(pady=(0, 2))
        return t, val

    def _build_side_panel(self, parent):
        side = tk.Frame(parent, bg=theme.BG, width=self.SIDE_W)
        side.pack_propagate(False)
        c = self.counters

        # ---- Test control ------------------------------------------------
        # Packed first so the buttons always keep their place at the foot of the panel.
        ctl = tk.Frame(side, bg=theme.BG)
        ctl.pack(fill="x", side="bottom", pady=(3, 0))
        # The test flow's current step, right above the buttons that drive it
        self.flow_lbl = tk.Label(ctl, text="Press RUN", bg=self.CARD, fg=theme.MUTED, font=_font(9, True),
                                 pady=2, highlightbackground=theme.BORDER, highlightthickness=1)
        self.flow_lbl.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 3))
        # One row: RUN | STOP | ORIGIN
        for col in range(3):
            ctl.columnconfigure(col, weight=1, uniform="ctl")
        self._ctl_btns = {}
        for col, (name, text, cmd, bg, abg) in enumerate((
                ("run", "▶ RUN", self.start_flow, theme.PASS, "#256b29"),
                ("stop", "■ STOP", self.stop_flow, theme.FAIL, "#a61f1f"),
                ("origin", "↺ ORIGIN", lambda: self.plc_pulse("move_origin", "Move origin"), T.L_NEUTRAL_BTN,
                 T.L_NEUTRAL_BTN_DK))):
            b = tk.Button(ctl, text=text, command=cmd, bg=bg, fg="white", activebackground=abg,
                          activeforeground="white", disabledforeground="#e8eaed", bd=0, pady=7,
                          font=_font(11, True), cursor="hand2")
            b.grid(row=1, column=col, sticky="nsew", padx=(0 if col == 0 else 3, 0))
            self._ctl_btns[name] = (b, bg)

        # ---- Model -----------------------------------------------------
        # The loaded model (name / type) in the box, its part number on the title strip
        def part_label(head):
            self.part_lbl = tk.Label(head, text="Part —", bg=self.CARD_HEAD, fg=T.L_TEXT_2, font=_font(8))
            return self.part_lbl

        body = self._side_card(side, "Model", right=part_label)
        self.current_model = tk.Label(body, text=self.settings["test"]["select"].get("model") or "No model loaded",
                                      bg=self.TILE, fg=theme.TITLE_FG, font=_font(12, True), anchor="w",
                                      padx=8, pady=3, highlightbackground=T.L_BORDER_2, highlightthickness=1)
        self.current_model.pack(fill="x", pady=(0, 4))
        # Part number: type or scan it, or pick it from the drop-down list of part numbers,
        # then Enter or MODEL CHANGE loads the model with that part number from the database.
        mrow = tk.Frame(body, bg=self.CARD)
        mrow.pack(fill="x")
        tk.Label(mrow, text="PART NO", bg=self.CARD, fg=theme.MUTED, font=_font(8, True)).pack(side="left")
        self.model_entry = ttk.Combobox(mrow, values=[], font=_font(10), height=15, style="L.TCombobox")
        self.model_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        # While typing, the drop-down narrows to the matching part numbers (those starting
        # with the text first) and a list of them opens under the box: Up / Down pick one,
        # Enter loads it, Escape closes the list.
        self.model_entry.bind("<Return>", self._part_enter)
        self.model_entry.bind("<KP_Enter>", self._part_enter)
        self.model_entry.bind("<KeyRelease>", self._part_typed)
        self.model_entry.bind("<Down>", lambda _e: self._suggest_move(1))
        self.model_entry.bind("<Up>", lambda _e: self._suggest_move(-1))
        self.model_entry.bind("<Escape>", self._hide_suggest)
        self.model_entry.bind("<FocusOut>", self._part_focus_out)
        self.model_entry.bind("<<ComboboxSelected>>", lambda _e: self._hide_suggest())
        self._models, self._parts, self._suggest = [], [], None
        tk.Button(body, text="MODEL CHANGE", command=self.model_change, bg=theme.UPDATE, fg="white",
                  activebackground=T.L_PRIMARY_DK, activeforeground="white", bd=0, pady=4, font=_font(9, True),
                  cursor="hand2").pack(fill="x", pady=(4, 0))

        # ---- Lot (box): Lot Qty / In Box + progress bar (as in FeederCable) -
        body = self._side_card(side, "Lot")
        row = tk.Frame(body, bg=self.CARD)
        row.pack(fill="x")
        row.columnconfigure((0, 1), weight=1, uniform="prod")
        tgt = tk.Frame(row, bg=self.TILE, highlightbackground=T.L_BORDER_2, highlightthickness=1)
        tgt.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
        # Lot Qty: how many good parts make one box. Whole numbers only; asked for on every
        # model load (empty = no test starts).
        self.target = tk.Entry(tgt, width=7, justify="center", font=_font(14, True), bg=self.TILE, fg=T.L_TEXT,
                               relief="flat", bd=0, insertbackground=T.L_TEXT, highlightthickness=1,
                               highlightbackground=self.TILE, highlightcolor=theme.UPDATE)
        digits_only = self.target.register(lambda p: p == "" or (p.isdigit() and len(p) <= 6))
        self.target.configure(validate="key", validatecommand=(digits_only, "%P"))
        if c.get("target"):
            self.target.insert(0, str(c["target"]))
        self.target.bind("<Return>", lambda _e: self.set_target())
        self.target.bind("<KP_Enter>", lambda _e: self.set_target())
        self.target.bind("<FocusOut>", lambda _e: self._discard_target_edit())
        self.target.pack(pady=(1, 0), padx=6, fill="x")
        tk.Label(tgt, text="LOT QTY", bg=self.TILE, fg=theme.MUTED, font=_font(7, True)).pack(pady=(0, 2))
        t, self.lbl_complete = self._tile(row, "IN BOX", "0", T.L_PRIMARY, size=14)
        t.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
        prow = tk.Frame(body, bg=self.CARD)
        prow.pack(fill="x", pady=(4, 0))
        self.progress_lbl = tk.Label(prow, text="", bg=self.CARD, fg=theme.MUTED, font=_font(8, True))
        self.progress_lbl.pack(side="right", padx=(6, 0))
        self.progress = tk.Canvas(prow, height=8, bg=self.TILE, highlightthickness=0)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress.bind("<Configure>", lambda _e: self._draw_progress())
        # Changing it needs a sign-in (_switch_allowed).
        self.lot_label_var = tk.BooleanVar(value=bool(self.settings["test"].get("lot_label_enabled", True)))
        tk.Checkbutton(body, text="Print lot label", variable=self.lot_label_var, command=self._toggle_lot_label,
                       bg=self.CARD, fg=theme.MUTED, activebackground=self.CARD, selectcolor=self.TILE,
                       font=_font(8), bd=0, highlightthickness=0, anchor="w", cursor="hand2").pack(
            fill="x", pady=(2, 0))

        # ---- Results: O.K / N.G, today large, cumulative small -----------
        body = self._side_card(side, "Results")
        row = tk.Frame(body, bg=self.CARD)
        row.pack(fill="x")
        row.columnconfigure((0, 1), weight=1, uniform="res")
        t, ok_day = self._tile(row, "O.K  TODAY", c["ok_day"], theme.PASS, size=16)
        t.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
        t, ng_day = self._tile(row, "N.G  TODAY", c["ng_day"], theme.FAIL, size=16)
        t.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
        # Cumulative counts on the left, the reset links on the right of the same line
        tot = tk.Frame(body, bg=self.CARD)
        tot.pack(fill="x", pady=(3, 0))
        self._link(tot, "↺ TOTAL", lambda: self.reset_counts("total"), fg=T.L_PRIMARY).pack(side="right")
        self._link(tot, "↺ TODAY", lambda: self.reset_counts("day"), fg=T.L_PRIMARY).pack(side="right", padx=(0, 6))
        tk.Label(tot, text="Total", bg=self.CARD, fg=theme.MUTED, font=_font(8)).pack(side="left")
        ok_total = tk.Label(tot, text=str(c["ok_total"]), bg=self.CARD, fg=theme.PASS, font=_font(10, True))
        ok_total.pack(side="left", padx=(8, 0))
        tk.Label(tot, text="/", bg=self.CARD, fg=theme.MUTED, font=_font(9)).pack(side="left", padx=3)
        ng_total = tk.Label(tot, text=str(c["ng_total"]), bg=self.CARD, fg=theme.FAIL, font=_font(10, True))
        ng_total.pack(side="left")
        self.lbl_ok = [ok_day, ok_total]
        self.lbl_ng = [ng_day, ng_total]

        # ---- Saved data --------------------------------------------------
        # Title strip: saved counts per cable, then OPEN
        def saved_head(head):
            f = tk.Frame(head, bg=self.CARD_HEAD)
            self._link(f, "📂 OPEN", self.open_saved, fg=T.L_PRIMARY).pack(side="right", padx=(10, 0))
            self.lbl_saved = []
            for name, value in (("SH", c["saved_shift"]), ("SL", c["saved_select"])):   # SHIFT / SELECT
                lbl = tk.Label(f, text=str(value), bg=self.CARD_HEAD, fg=T.L_TEXT, font=_font(9, True))
                lbl.pack(side="right")
                tk.Label(f, text=name, bg=self.CARD_HEAD, fg=theme.MUTED, font=_font(7, True)).pack(
                    side="right", padx=(8, 3))
                self.lbl_saved.insert(0, lbl)      # keep order: [SELECT, SHIFT]
            return f

        body = self._side_card(side, "Saved", right=saved_head)
        self.save_dir = tk.Entry(body, bg=self.TILE, fg=T.L_TEXT, insertbackground=T.L_TEXT, font=_font(9),
                                 relief="flat", bd=0, highlightthickness=1, highlightbackground=T.L_BORDER_2)
        self.save_dir.insert(0, self.settings["test"]["save_dir"])
        self.save_dir.bind("<FocusOut>", lambda _e: self._save_counters())
        self.save_dir.pack(fill="x", ipady=2)

        # ---- Scan results (barcode scanner input, one per cable) ---------
        def scan_head(head):
            self.scan_var = tk.BooleanVar(value=not self._skip_scan())
            self.scan_switch = tk.Checkbutton(
                head, text="SCAN ON", variable=self.scan_var, command=self._toggle_scan, bg=self.CARD_HEAD,
                fg=theme.PASS, activebackground=self.CARD_HEAD, selectcolor=self.TILE, font=_font(8, True),
                bd=0, highlightthickness=0, cursor="hand2")
            return self.scan_switch

        body = self._side_card(side, "Scan Result", right=scan_head)
        body.columnconfigure(1, weight=1)
        self.scan_entries = {}
        for r, (key, label) in enumerate((("select", "SELECT"), ("shift", "SHIFT"))):
            tk.Label(body, text=label, bg=self.CARD, fg=theme.MUTED, font=_font(8, True), width=7,
                     anchor="w").grid(row=r, column=0, sticky="w", pady=1)
            e = _ScanEntry(body, bg=self.TILE, fg=T.L_TEXT, insertbackground=T.L_TEXT, font=_font(10),
                           relief="flat", bd=0, highlightthickness=1, highlightbackground=T.L_BORDER_2,
                           highlightcolor=theme.UPDATE, disabledbackground=T.L_BORDER_2,
                           disabledforeground=T.L_TEXT, state="disabled")
            e.grid(row=r, column=1, sticky="ew", pady=1, ipady=1)
            # A barcode scanner types the label and ends with Enter.
            e.bind("<Return>", lambda _e, k=key: self.on_scan(k))
            # The 2D label's GS / RS / EOT separators arrive as Ctrl keys, which an Entry ignores.
            e.bind("<Key>", self._scan_control_char)
            self.scan_entries[key] = e

        # ---- Cameras: live Camera 1 and Camera 2 (set up on the Vision page) -----
        # Takes the panel's spare height; the two views share it, stacked or side by side,
        # whichever gives the bigger picture at the current window size.
        from .camera_view import CameraView
        body = self._side_card(side, "Cameras", expand=True)
        self.cameras = [CameraView(body, slot) for slot in (1, 2)]
        self._camera_layout = None
        body.bind("<Configure>", lambda e: self._layout_cameras(e.widget))

        self.after(50, self._draw_progress)
        return side

    def _layout_cameras(self, body, caption=18, gap=4):
        """Stack the two camera views or put them side by side: the one where a 4:3
        picture comes out larger. Re-grids only when the choice changes."""
        w, h = body.winfo_width(), body.winfo_height()
        if w < 10 or h < 10:
            return
        stacked = min(w / 4, (h / 2 - caption - gap) / 3)
        beside = min((w / 2 - gap) / 4, (h - caption) / 3)
        layout = "stacked" if stacked >= beside else "beside"
        if layout == self._camera_layout:
            return
        self._camera_layout = layout
        for i in range(2):
            body.rowconfigure(i, weight=0, uniform="")
            body.columnconfigure(i, weight=0, uniform="")
        for i, view in enumerate(self.cameras):
            if layout == "stacked":
                view.grid(row=i, column=0, sticky="nsew", pady=(0, gap) if i == 0 else 0, padx=0)
                body.rowconfigure(i, weight=1, uniform="cam")
            else:
                view.grid(row=0, column=i, sticky="nsew", padx=(0, gap) if i == 0 else 0, pady=0)
                body.columnconfigure(i, weight=1, uniform="cam")
        if layout == "stacked":
            body.columnconfigure(0, weight=1)
        else:
            body.rowconfigure(0, weight=1)

    def _draw_progress(self):
        """Complete / Target as a bar; full and green once the target is reached."""
        cv = self.progress
        cv.delete("all")
        w = cv.winfo_width()
        target, done = self.counters.get("target", 0), self._box_count()
        self.progress_lbl.config(text=f"batch {max(self._box['no'], 1)}  ·  {done} / {target}"
                                 if target > 0 else "no lot qty")
        if w <= 1 or target <= 0:
            return
        frac = min(done / target, 1.0)
        cv.create_rectangle(0, 0, int(w * frac), 8, fill=theme.PASS if frac >= 1 else T.L_PRIMARY, width=0)

    # ----------------------------------------------------------- actions
    def clear_results(self):
        for p in self.panels:
            p.reset_results()

    def test_in_progress(self):
        """Why closing now would lose a part, or None."""
        state = self.flow.state if self.shared and self.flow else self._flow
        if "_run" in state or state == "run_both":
            return "A test is running"
        if state == "at_scan_shift":
            return "This part's SELECT test is done but its SHIFT test is not"
        return None

    def pending_saves(self):
        """Result rows still being written to the database."""
        return [t for t in getattr(self, "_save_threads", []) if t.is_alive()]

    def shutdown(self):
        """Stop all background work before the devices are closed (app close).

        Only releases are written to the PLC (the controller clears its request
        bits and every PC jog bit on the way out); a running machine cycle is left
        to the machine. Returns the worker threads to wait for. Safe to call twice.
        """
        if getattr(self, "_shut_down", False):
            return []
        self._shut_down = True
        self._alive = False
        self._stop_event.set()
        self._pending.clear()
        for view in getattr(self, "cameras", []):
            view.stop()
        threads = [t for t in (getattr(self, "_poll_thread", None),) if t]
        if self.ctl is not None:
            self.ctl.submit("stop")
            self.ctl.stop_thread()       # its loop releases any request bit on the way out
            if self.ctl._thread:
                threads.append(self.ctl._thread)
        if self.monitor:
            self.monitor.cancel()
            self.monitor.stop()
            if self.monitor._thread:
                threads.append(self.monitor._thread)
        return threads

    # ------------------------------------------------- PLC command bits
    def _command_address(self, command, label):
        """The PLC bit for a button, or None (status says why)."""
        addr = self.settings["test"]["commands"].get(command, "").strip()
        if not addr:
            self._set_status(f"{label}: no PLC address set (settings.json → test.commands.{command})",
                             theme.BUSY)
            return None
        if not self.plc.is_open:
            self._set_status(f"{label}: PLC not connected", theme.FAIL)
            return None
        return addr

    def plc_pulse(self, command, label):
        """Momentary command: set the bit, hold 0.3 s, clear it."""
        _ui.info(f"{label} -> {command}")
        if self.kd:
            if command in ("move_origin", "origin_select", "origin_shift"):
                self.ctl.submit("home")            # one X axis in plc kd.pdf: every ORIGIN homes it
            else:
                self._set_status(f"{label}: not assigned in plc kd.pdf (no PC alarm reset; drive reset is "
                                 "P00003 in the homing sequence) - see docs/plc_kd_profile.md", theme.BUSY, 6)
            return
        if self.pc:
            homes = {"move_origin": "all", "origin_select": "select", "origin_shift": "shift"}
            resets = {"alarm_reset_select": "select", "alarm_reset_shift": "shift"}
            if command in homes:
                self.ctl.submit("home", homes[command])
            elif command in resets:
                self.ctl.submit("alarm_reset", resets[command])
            else:
                self._set_status(f"{label}: not assigned in this PLC program (plc.pdf) - see the unresolved "
                                 "list in docs/plc_pc_interface.md", theme.BUSY, 6)
            return
        addr = self._command_address(command, label)
        if not addr:
            return

        def run():
            try:
                self.plc.write_bit(addr, True)
                time.sleep(0.3)
                self.plc.write_bit(addr, False)
                self.after(0, lambda: self._set_status(f"{label} sent ({addr})", theme.PASS))
            except Exception as exc:
                self.after(0, lambda e=exc: self._set_status(f"{label}: {e}", theme.FAIL))

        threading.Thread(target=run, daemon=True).start()

    # "Servo ON Output" (PLC backup 2026-11-08: P00030 = the ladder's SHIFT drive, P00034 = SELECT), by cable
    SERVO_OUT = {cable: {"shift": "P00030", "select": "P00034"}[drive] for cable, drive in pp.DRIVE_OF.items()}

    def _servo_explanation(self, key, n):
        """PRINTING PROGRAM OLD: the PLC drives servo ON itself (automatic branch, M0700F OFF);
        say what the lamps show instead of offering a button that cannot help."""
        poll = getattr(self, "_last_poll", None) or {}
        sides = poll.get("sides") or []
        fb = (sides[n].get("lamps") or {}).get("Servo") if n < len(sides) else None
        out_addr = self.SERVO_OUT[key]
        names = {str(a).strip().upper(): name for name, a in (self.settings["test"].get("machine_lamps") or {}).items()}
        out = (poll.get("common") or {}).get(names.get(out_addr)) if out_addr in names else None
        axis = pp.AXIS_NAME[key]
        if out and not fb:
            return (f"{axis} servo: the PLC already sends servo ON ({out_addr} ON) but the drive does not confirm "
                    f"it (servo status {pp.STATUS[key]['servo_on'][2]} OFF) - check the servo drive at "
                    "the machine (display, main power, reset after an emergency stop). The app cannot fix this.")
        if out and fb:
            return f"{axis} servo is ON (PLC output {out_addr} and drive status both ON)."
        if out is False:
            return f"{axis} servo OFF ({out_addr} OFF): " + self._servo_blockers(key, poll.get("common") or {}, names)
        return (f"{axis} servo: the PLC switches servo ON itself in this program; servo state not read yet "
                "(PLC lamps not available).")

    def _servo_blockers(self, key, common, names):
        """Why the PLC holds its servo ON output OFF, from the rung (plc.pdf p27-28):
        P00030 = [(M00105 AND M00109) OR (NOT M00105 AND M0700F AND M07007) OR (NOT M00105 AND T0050)]
                 AND P00013 AND P0000D AND P0000F        (SELECT: P00034, M00205, M00209, M0700B, P00017)."""
        snap = getattr(self, "_pc_snap", None)

        def estop(status_name, addr):
            v = snap.common(status_name) if snap is not None else None
            return common.get(names.get(addr)) if v is None and addr in names else v

        why = []
        if estop("p0000f_input", "P0000F") is False:
            why.append("emergency stop TOP is pressed (P0000F OFF) - release it")
        if estop("p0000d_input", "P0000D") is False:
            why.append("emergency stop BOTTOM is pressed (P0000D OFF) - release it")
        alarm_addr = pp.STATUS[key]["alarm_normal"][2]
        if snap is not None and snap.st(key, "alarm_normal") is False:
            why.append(f"the servo drive is in alarm ({alarm_addr} OFF) - clear the alarm at the drive / touch panel")
        sel_addr = pp.SELECTOR[key]
        sel = snap.selector(key) if snap is not None else None
        if sel:
            why.append(f"the touch panel is in touch operation ({sel_addr} ON) - press servo ON on the touch panel, "
                       "or switch touch operation off so the PLC turns the servo on itself")
        if why:
            return "; ".join(why) + "."
        if sel is False:
            return ("emergency stops, drive alarm and touch-operation select are all normal, so the PLC start-up "
                    "timer T0050 has not finished - check the PLC is in RUN (power the PLC off and on).")
        return (f"emergency stops and drive alarm read normal; touch-operation select {sel_addr} cannot be read here. "
                f"Either touch operation is ON at the touch panel (press servo ON there or switch it off), or the "
                "PLC has not finished start-up (T0050) - check the PLC is in RUN.")

    def toggle_servo(self, key, n):
        """Servo ON/OFF: a maintained PLC bit."""
        _ui.info(f"servo toggle -> {key}")
        if self.kd:
            self._set_status("Servo ON/OFF: not assigned in plc kd.pdf (servo ON output P00020 is always ON)",
                             theme.BUSY, 6)
            return
        if self.pc:
            self._set_status(self._servo_explanation(key, n), theme.BUSY, 10)
            return
        label = f"{self.SIDES[n][1]} servo"
        addr = self._command_address(f"servo_{key}", label)
        if not addr:
            return
        turn_on = not self._servo_on[n]

        def run():
            try:
                self.plc.write_bit(addr, turn_on)
            except Exception as exc:
                self.after(0, lambda e=exc: self._set_status(f"{label}: {e}", theme.FAIL))
                return
            self._servo_on[n] = turn_on
            self.after(0, self._show_servo_buttons)
            self.after(0, lambda: self._set_status(f"{label} {'ON' if turn_on else 'OFF'}", theme.PASS))

        threading.Thread(target=run, daemon=True).start()

    def _show_servo_buttons(self):
        for n, btn in enumerate(self.servo_btns):
            on = self._servo_on[n]
            btn.config(text="⚙ SERVO OFF" if on else "⚙ SERVO ON",
                       bg=theme.PASS if on else T.L_SURFACE_2, activebackground=theme.PASS if on else T.L_SURFACE_2,
                       fg="white" if on else T.L_TEXT)

    # ------------------------------------------------------- model set
    def _load_model_list(self):
        """Fill the Model Set list from TBL_MODEL_MASTER (on a worker thread)."""
        # The page is built before the Tk main loop starts, so the worker
        # must not call Tk itself; it leaves the result here and the main
        # thread picks it up.
        result = {}

        def worker():
            try:
                from .. import db
                db.init_database()
                result["rows"], result["error"] = db.list_models(), None
            except Exception as exc:
                result["rows"], result["error"] = [], exc

        def collect():
            if not self._alive:
                return
            if "rows" in result:
                self._show_model_list(result["rows"], result["error"])
            else:
                self.after(100, collect)

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, collect)

    def _show_model_list(self, rows, error):
        if not self._alive:
            return
        self._models = rows
        if error is not None:
            self.model_entry.config(values=[])
            self._set_status(f"Model list not loaded - database unavailable ({error})", theme.FAIL, 8)
            return
        parts = []
        for r in rows:
            p = (r.get("MM_PART_NUMBER") or "").strip()
            if p and p not in parts:
                parts.append(p)
        self._parts = sorted(parts, key=str.upper)
        self.model_entry.config(values=self._parts)

    # ---- PART NO type-ahead: the list narrows and sorts while typing ----
    _SUGGEST_ROWS = 10
    _NAV_KEYS = {"Up", "Down", "Return", "KP_Enter", "Escape", "Tab", "Shift_L", "Shift_R",
                 "Control_L", "Control_R", "Alt_L", "Alt_R", "Left", "Right", "Home", "End"}

    def _part_matches(self, text):
        """Part numbers matching the typed text (case, spaces and dashes ignored): those that
        start with it first, then those that contain it, each in order."""
        from ..db import part_key
        key = part_key(text)
        parts = getattr(self, "_parts", [])
        if not key:
            return list(parts)
        keys = [(p, part_key(p)) for p in parts]
        return ([p for p, k in keys if k.startswith(key)] +
                [p for p, k in keys if key in k and not k.startswith(key)])

    def _part_typed(self, event):
        if event.keysym in self._NAV_KEYS:
            return
        text = self.model_entry.get()
        matches = self._part_matches(text)
        self.model_entry.config(values=matches)
        if text.strip() and matches and not (len(matches) == 1 and matches[0] == text.strip()):
            self._show_suggest(matches)
        else:
            self._hide_suggest()

    def _show_suggest(self, matches):
        e = self.model_entry
        if getattr(self, "_suggest", None) is None:
            top = tk.Toplevel(self)
            top.overrideredirect(True)
            top.attributes("-topmost", True)
            lb = tk.Listbox(top, font=_font(10), activestyle="none", exportselection=False,
                            bg=self.TILE, fg=T.L_TEXT, selectbackground=theme.UPDATE,
                            selectforeground="white", highlightthickness=1,
                            highlightbackground=T.L_BORDER_2, relief="flat", bd=0)
            lb.pack(fill="both", expand=True)
            lb.bind("<ButtonRelease-1>", lambda _e: self._pick_suggest(load=False))
            lb.bind("<Double-Button-1>", lambda _e: self._pick_suggest(load=True))
            self._suggest, self._suggest_lb = top, lb
        lb = self._suggest_lb
        lb.delete(0, "end")
        for p in matches:
            lb.insert("end", p)
        lb.config(height=min(len(matches), self._SUGGEST_ROWS))
        e.update_idletasks()
        self._suggest.geometry(f"{e.winfo_width()}x{lb.winfo_reqheight()}"
                               f"+{e.winfo_rootx()}+{e.winfo_rooty() + e.winfo_height()}")
        self._suggest.deiconify()
        self._suggest.lift()

    def _hide_suggest(self, _event=None):
        if getattr(self, "_suggest", None) is not None:
            self._suggest.withdraw()

    def _suggest_open(self):
        s = getattr(self, "_suggest", None)
        return s is not None and s.winfo_viewable()

    def _suggest_move(self, step):
        """Up / Down walk the suggestions while the cursor stays in PART NO."""
        if not self._suggest_open():
            return None                          # the combobox opens its own list
        lb = self._suggest_lb
        cur = lb.curselection()
        i = (cur[0] + step) if cur else (0 if step > 0 else lb.size() - 1)
        i = max(0, min(lb.size() - 1, i))
        lb.selection_clear(0, "end")
        lb.selection_set(i)
        lb.see(i)
        return "break"

    def _pick_suggest(self, load):
        cur = self._suggest_lb.curselection()
        if cur:
            self.model_entry.delete(0, "end")
            self.model_entry.insert(0, self._suggest_lb.get(cur[0]))
        self._hide_suggest()
        self.model_entry.focus_set()
        self.model_entry.icursor("end")
        if load:
            self.model_change()

    def _part_enter(self, _event=None):
        """Enter: the highlighted suggestion (if any) goes into PART NO, then Model Change."""
        if self._suggest_open() and self._suggest_lb.curselection():
            self._pick_suggest(load=True)
        else:
            self._hide_suggest()
            self.model_change()
        return "break"

    def _part_focus_out(self, _event=None):
        # Later, so a click on a suggestion lands before the list is hidden.
        self.after(200, lambda: self._alive and self.focus_get() is not self.model_entry
                   and self._hide_suggest())

    def model_change(self):
        """Load the model of the entered part number: its SELECT CABLE and SHIFT CABLE conditions."""
        if not self._model_change_allowed():
            self._set_status("Model Change: press STOP first — a test is in progress", theme.BUSY)
            return
        part = self.model_entry.get().strip()
        if not part:
            self._set_status("Model Change: type, scan or pick a part number first", theme.BUSY)
            return
        self.fetch_model(part)

    def _model_change_allowed(self):
        """Idle, or waiting for the labels (any scanned label is dropped by the change)."""
        return self._flow in ("idle", "scan_both")

    def fetch_model(self, part):
        """Fetch the model with this part number (MM_PART_NUMBER; case, spaces and dashes
        ignored) and its specifications from TBL_MODEL_MASTER, then load them."""
        part = (part or "").strip()
        if not part:
            return
        if not self._model_change_allowed():
            self._set_status("Model Change: press STOP first — a test is in progress", theme.BUSY)
            return
        if not self._confirm_short_box(
                ("Changing the model closes this box without a lot label.",
                 "மாடலை மாற்றினால் லாட் லேபிள் இல்லாமல் இந்தப் பெட்டி மூடப்படும்.",
                 "मॉडल बदलने पर यह बॉक्स बिना लॉट लेबल के बंद हो जाएगा।"),
                ("Change model", "மாடலை மாற்றவா", "मॉडल बदलें")):
            self._lot_log("Model change cancelled - the box is still open")
            return
        result = {}

        def worker():
            try:
                from .. import db
                rows = db.get_models_by_part(part)
                # A model without its own label serial yet carries on from its last lot number
                # (unknown -> None: its serial then starts at 1).
                try:
                    result["last_lot"] = db.last_lot_no(rows[0]["MM_MODEL"]) if len(rows) == 1 else None
                except Exception:
                    result["last_lot"] = None
                result["rows"], result["error"] = rows, None
            except Exception as exc:
                result["rows"], result["error"] = [], exc

        def collect():
            if not self._alive:
                return
            if "rows" not in result:
                self.after(100, collect)
                return
            rows = result["rows"]
            if result["error"] is not None:
                messagebox.showerror(Tri("Model error", "மாடல் பிழை", "मॉडल त्रुटि"),
                                     Tri("Could not read the model database.",
                                         "மாடல் தரவுத்தளத்தைப் படிக்க முடியவில்லை.",
                                         "मॉडल डेटाबेस नहीं पढ़ा जा सका।", result["error"]), parent=self)
            elif not rows:
                self._set_status(f"Part number {part} not found", theme.FAIL, hold=6)
                messagebox.showerror(Tri("Part not found", "பாகம் கிடைக்கவில்லை", "पार्ट नहीं मिला"),
                                     Tri("No model in Model Settings has this part number. Check the part number.",
                                         "இந்த பாக எண் கொண்ட மாடல் Model Settings-இல் இல்லை. பாக எண்ணைச் சரிபார்க்கவும்.",
                                         "Model Settings में इस पार्ट नंबर का कोई मॉडल नहीं है। पार्ट नंबर जाँचें।",
                                         f"Part number: {part}"), parent=self)
            elif len(rows) > 1:
                names = ", ".join(r["MM_MODEL"] for r in rows)
                self._set_status(f"Part number {part} is on more than one model ({names})", theme.FAIL, hold=8)
                messagebox.showerror(Tri("Part number on several models", "பல மாடல்களில் ஒரே பாக எண்",
                                         "कई मॉडलों में एक ही पार्ट नंबर"),
                                     Tri("More than one model in Model Settings has this part number. "
                                         "Give each model its own part number in Model Settings.",
                                         "Model Settings-இல் ஒன்றுக்கு மேற்பட்ட மாடல்களில் இந்த பாக எண் உள்ளது. "
                                         "ஒவ்வொரு மாடலுக்கும் தனி பாக எண் கொடுக்கவும்.",
                                         "Model Settings में एक से अधिक मॉडलों में यह पार्ट नंबर है। "
                                         "हर मॉडल को अपना अलग पार्ट नंबर दें।",
                                         f"Part number: {part}\nModels: {names}"), parent=self)
            else:
                self._apply_model(rows[0], result.get("last_lot"))

        self._set_status(f"Fetching part number {part}…", theme.UPDATE)
        threading.Thread(target=worker, daemon=True).start()
        self.after(100, collect)

    def _apply_model(self, row, last_lot=None):
        """Load a fetched model: part number, type and both cables' specifications.
        last_lot: its highest saved lot number, the start of its label serial if it has none."""

        def num(v):
            return None if v is None else float(v)

        for (key, _title, _s), panel, test in zip(self.SIDES, self.panels, ("SELECT", "SHIFT")):
            g = lambda attr: num(row.get(f"MM_{test}_{attr}"))
            cond = {"speed": g("SPEED"), "delay": g("DELAY_TIME"), "stroke": g("STROKE"),
                    "positions": [g("POSITION_1"), g("POSITION_2"), g("POSITION_3")],
                    "load_min": g("LOAD_MIN"), "load_max": g("LOAD_MAX")}
            panel.load_conditions(row["MM_MODEL"], cond)
            panel.reset_results()
        from .. import db
        values = db.plc_params_from_row(row)
        self.settings["test"]["plc_params"] = values
        if self.pc and self.ctl is not None:
            self.ctl.submit("params", row["MM_MODEL"], values)
        if getattr(self, "manual", None) is not None:
            self.manual.refresh_params()
        if self.pc and self.ctl is not None and self._flow == "scan_both":
            self.ctl.submit("arm", None)          # drop labels scanned for the old model; re-armed
            self._arm_sent = None                 # with the new one once its parameters are confirmed
        model_type = (row.get("MM_TYPE") or "").strip().upper()
        self.settings["test"]["model_type"] = model_type
        self.settings["test"]["part_number"] = (row.get("MM_PART_NUMBER") or "").strip()
        self.settings["test"]["prn_template"] = (row.get("MM_PRN_TEMPLATE") or "").strip()
        self.settings["test"]["model_info"] = {k: ("" if row.get(k) is None else str(row.get(k)))
                                               for k in ("MM_MODEL", "MM_TYPE", "MM_PART_NUMBER",
                                                         "MM_CUSTOMER_NAME", "MM_ALC_CODE")}
        serials = self.settings["test"].setdefault("label_serials", {})
        if row["MM_MODEL"] not in serials and last_lot is not None:
            serials[row["MM_MODEL"]] = last_lot
        self._show_current_model()
        save_settings(self.settings)
        self._set_status(f"Model changed to {row['MM_MODEL']}" + (f" ({model_type})" if model_type else ""),
                         theme.PASS)
        self._outline_scan_box()                  # a model is loaded: the SELECT box takes the label
        self._new_box_for_model(row["MM_MODEL"])

    def _unload_model(self):
        """The Test Console opens with no model loaded: the last model's number, type,
        conditions and PLC parameters are cleared (Model Change loads one)."""
        from ..config import DEFAULT_SETTINGS
        t = self.settings["test"]
        for key in ("select", "shift"):
            t[key] = {**t.get(key, {}), **copy.deepcopy(DEFAULT_SETTINGS["test"][key])}
        for key in ("model_type", "part_number", "prn_template"):
            t[key] = ""
        t["model_info"], t["plc_params"] = {}, None
        t.setdefault("counters", {})["target"] = 0  # Lot Qty: typed again for every model load

    def _show_current_model(self):
        t = self.settings["test"]
        model, mtype = t["select"].get("model"), t.get("model_type", "")
        self.current_model.config(text=(f"{model}  ·  {mtype}" if mtype else model) if model else "No model loaded")
        part = t.get("part_number", "")
        self.part_lbl.config(text=f"Part  {part}" if part else "Part —")
        self._hide_suggest()
        self.model_entry.config(values=self._parts)   # the full list again after a load
        self.model_entry.delete(0, "end")
        if model and part:
            self.model_entry.insert(0, part)

    def _parse_label(self, label):
        """Check a scanned label against the loaded model's part number and ALC code.
        Returns label_scan.parse's dict; raises label_scan.ScanError."""
        from .. import label_scan
        t = self.settings["test"]
        info = t.get("model_info") or {}
        return label_scan.parse(label, alc=info.get("MM_ALC_CODE", ""),
                                part=t.get("part_number", "") or info.get("MM_PART_NUMBER", ""))

    def _claim_scan(self, key, label, parsed):
        """Record the traceability code in TBL_SCANS (worker thread); the test starts only
        once the database confirms it was never tested before."""
        from .. import db
        t = self.settings["test"]
        cable = "both" if self._flow == "mt_scan" else key
        trace, flow_at_scan = parsed["trace"], self._flow
        args = (trace, label, t["select"].get("model") or "", t.get("model_type", ""), cable,
                parsed.get("alc", ""))
        result = {}

        def worker():
            try:
                if not getattr(self, "_scan_db_ready", False):
                    db.init_database()
                    self._scan_db_ready = True
                db.claim_trace(*args)
                result["error"] = None
            except Exception as exc:
                result["error"] = exc

        def collect():
            if not self._alive:
                return
            if "error" not in result:
                self.after(50, collect)
                return
            self._scan_busy = False
            err = result["error"]
            if err is None:
                if self._flow != flow_at_scan:       # STOP while the database was asked
                    self._release_scans({cable: trace})
                    self.scan_entries[key].delete(0, "end")
                    return
                self._claims[cable] = trace
                self._log_scan(key, label, trace, "accepted")
                self._dispatch_scan(key, label, trace)
                return
            self.scan_entries[key].delete(0, "end")
            if isinstance(err, db.DuplicateTrace):
                self._log_scan(key, label, trace, "duplicate")
                messagebox.showerror(
                    Tri("Label already tested", "லேபிள் ஏற்கனவே சோதிக்கப்பட்டது", "लेबल पहले ही टेस्ट हो चुका है"),
                    Tri("This label was tested before. The test is not started.",
                        "இந்த லேபிள் முன்பே சோதிக்கப்பட்டது. சோதனை தொடங்கப்படவில்லை.",
                        "यह लेबल पहले टेस्ट हो चुका है। टेस्ट शुरू नहीं हुआ।",
                        f"Traceability code: {trace}\n{err}"), parent=self)
                self._set_status(f"Label refused: {err}", theme.FAIL, 8)
            else:
                self._log_scan(key, label, trace, f"not checked: {err}")
                self._set_status(f"Label not accepted: the traceability check needs the database ({err})",
                                 theme.FAIL, 10)

        self._scan_busy = True
        self._set_status(f"Checking traceability code {trace}…", theme.UPDATE)
        threading.Thread(target=worker, daemon=True).start()
        self.after(50, collect)

    def _log_scan(self, key, label, trace, result):
        log = getattr(self, "pc_log", None)
        if log is not None:
            log.log("SCAN", key.upper(), label=label, trace=trace, result=result)

    def _finish_scans(self, record):
        """The part ended: store each scanned code's result; remove the codes of cables that
        never started testing (they were not tested, so they may be scanned again)."""
        claims, self._claims = dict(self._claims), {}
        if not claims:
            return
        stages = {st["stage"]: st["verdict"] for st in record.get("stages", [])}
        done, unused = [], {}
        for cable, trace in claims.items():
            if cable == "both" and stages:
                done.append((trace, record["verdict"]))
            elif cable in stages:
                done.append((trace, stages[cable]))
            else:
                unused[cable] = trace
        part_uid = record.get("part_id", "")

        def worker():
            from .. import db
            for trace, verdict in done:
                try:
                    db.finish_trace(trace, part_uid, verdict)
                except Exception:
                    _ui.exception(f"scan result for {trace} not stored")

        if done:
            threading.Thread(target=worker, daemon=True).start()
        self._release_scans(unused)

    def _release_scans(self, claims):
        if not claims:
            return

        def worker():
            from .. import db
            for trace in claims.values():
                try:
                    db.release_trace(trace)
                except Exception:
                    _ui.exception(f"untested scan {trace} not removed")

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------- test flow
    # MT and AT (PC interface and stand-alone): scan the SELECT and SHIFT labels (either
    # order) -> both cables are tested at the same time.
    # The shared-cycle / kd PLC flows (plc.part_flow) keep their own states: AT scan SELECT ->
    # SELECT test -> scan SHIFT -> SHIFT test; MT one label -> both.
    # After a part completes the flow waits for the next part's first scan;
    # STOP returns it to idle.
    FLOW_TEXT = {
        "idle": ("Press RUN", theme.MUTED),
        "scan_both": ("Scan SELECT label", theme.TITLE_FG),
        "run_both": ("SELECT + SHIFT testing", theme.UPDATE),
        "at_scan_select": ("AT · Scan SELECT label", theme.TITLE_FG),
        "at_run_select": ("AT · SELECT testing", theme.UPDATE),
        "at_scan_shift": ("AT · Scan SHIFT label", theme.TITLE_FG),
        "at_run_shift": ("AT · SHIFT testing", theme.UPDATE),
        "mt_scan": ("MT · Scan label", theme.TITLE_FG),
        "mt_run": ("MT · Both testing", theme.UPDATE),
    }

    def _set_flow(self, state):
        if state == "scan_both" and self._flow != "scan_both":
            self._scanned = {}                     # a new part: no label scanned yet
        self._flow = state
        text, color = self.FLOW_TEXT[state]
        if self._skip_scan() and state == "at_scan_shift":
            text = "AT · Press RUN for SHIFT"
        if state == "scan_both":
            text = "Scan SHIFT label" if "select" in self._scanned else "Scan SELECT label"
        mtype = self.settings["test"].get("model_type", "")
        if state in ("scan_both", "run_both") and mtype:
            text = f"{mtype} · {text}"
        self.flow_lbl.config(text=text, fg=color)
        self._outline_scan_box()
        self._update_ctl_buttons()

    def _scan_box_expected(self, state=None):
        """The box the operator should scan into next, or None."""
        state = state or self._flow
        if state == "scan_both":
            return next((k for k in ("select", "shift") if k not in self._scanned), None)
        return {"at_scan_select": "select", "at_scan_shift": "shift", "mt_scan": "select"}.get(state)

    def _outline_scan_box(self):
        """Outline the box the operator should scan into next."""
        expect = self._scan_box_expected()
        if self._skip_scan():
            expect = None
        # Not ready yet (idle, PC interface): the SELECT box still takes a scan, so the label is
        # seen and on_scan says why the test cannot start (a disabled box looks like a dead scanner).
        # No model loaded: no box takes a scan and the cursor is left alone (PART NO first).
        loaded = bool(self.settings["test"]["select"].get("model"))
        typing = expect or ("select" if self.pc and self._flow == "idle" and loaded and not self._skip_scan()
                            else None)
        for key, e in self.scan_entries.items():
            # Only the box the flow waits for takes a scan: SHIFT stays disabled until the SELECT
            # label is verified, SELECT once its label is in.
            e.config(highlightbackground=theme.TITLE_FG if key == expect else T.L_BORDER_2,
                     highlightthickness=2 if key == expect else 1,
                     state="normal" if key == typing else "disabled")
        if typing:
            self.scan_entries[typing].focus_set()

    def _first_scan_state(self):
        return "scan_both"

    def set_target(self):
        """Enter in the Target box: store the typed target."""
        text = self.target.get().strip()
        value = int(text) if text.isdigit() else 0
        if value <= 0:
            self._set_status("Lot Qty must be a whole number above 0", theme.FAIL, hold=5)
            return "break"
        self.counters["target"] = value
        self._save_counters()
        self._show_counters()
        self._set_status(f"Lot Qty set: {value} good parts per box", theme.PASS, hold=4)
        # brief green outline to confirm, then hand the focus back to the page
        self.target.config(highlightbackground=theme.PASS, highlightcolor=theme.PASS)
        self.after(900, lambda: self.target.config(highlightbackground=self.TILE, highlightcolor=theme.UPDATE)
                   if self._alive else None)
        self.focus_set()
        self._outline_scan_box()                 # Enter moves on to the SELECT box
        return "break"

    def _discard_target_edit(self):
        """Leaving the box without Enter: show the stored target again."""
        stored = self.counters.get("target", 0)
        shown = self.target.get().strip()
        if shown != (str(stored) if stored else ""):
            self.target.delete(0, "end")
            if stored:
                self.target.insert(0, str(stored))
            self._set_status("Lot Qty not changed: type the number and press Enter to set it", theme.BUSY, hold=5)

    def _model_is_loaded(self, source="RUN"):
        """A test needs a loaded model. Warn with a pop-up when there is none (one at a time)."""
        if self.settings["test"]["select"].get("model"):
            return True
        self._set_status(f"{source}: load a model first (Model Change)", theme.FAIL, hold=6)
        if not getattr(self, "_no_model_popup", False):
            self._no_model_popup = True
            try:
                messagebox.showwarning(
                    Tri("No model loaded", "மாடல் ஏற்றப்படவில்லை", "कोई मॉडल लोड नहीं है"),
                    Tri("No model is loaded. Load a model with Model Change before starting the test.",
                        "எந்த மாடலும் ஏற்றப்படவில்லை. சோதனையைத் தொடங்கும் முன் Model Change மூலம் "
                        "ஒரு மாடலை ஏற்றவும்.",
                        "कोई मॉडल लोड नहीं है। टेस्ट शुरू करने से पहले Model Change से मॉडल लोड करें।"),
                    parent=self)
            finally:
                self._no_model_popup = False
        return False

    def _check_start_button(self, common):
        """The machine's Start button and NG box input, read with the machine lamps (each acts
        on a press, OFF -> ON; one already ON when the page opens does nothing).
        Start = RUN: it starts the test when the console waits for RUN (no model loaded:
        a pop-up says so). NG box: confirms the last NG part was put in the NG box."""
        ng = common.get("NG box")
        was_ng, self._ngbox_was = getattr(self, "_ngbox_was", None), ng
        if ng and was_ng is False and getattr(self, "_ng_pending", False):
            self.after_idle(self._ng_part_boxed)
        pressed = common.get("Start")
        was, self._start_was = getattr(self, "_start_was", None), pressed
        if not (pressed and was is False):
            return
        if self._flow == "idle":
            if self._model_is_loaded("Start button"):
                self.after_idle(self.start_flow)
        elif self._flow == "at_scan_shift" and self._skip_scan():
            self.after_idle(self.start_flow)     # AT, scan off: Start runs the SHIFT stage

    # ---- NG part: the next test waits until the part is put in the NG box (input P0001A)
    NG_BOX_TEXT = "NG part: put it in the NG box"

    @property
    def _ng_pending(self):
        """Kept in settings (test.ng_box_pending), so leaving the page or restarting the
        program does not clear it."""
        return bool(self.settings["test"].get("ng_box_pending"))

    @_ng_pending.setter
    def _ng_pending(self, value):
        self.settings["test"]["ng_box_pending"] = bool(value)
        try:
            save_settings(self.settings)
        except Exception as exc:
            _ui.warning(f"NG box state not saved: {exc}")

    def _ng_part_done(self, record):
        """A finished NG part blocks the next test until the NG box input turns ON."""
        if record.get("verdict") != "NG":
            return
        cables = [st["stage"].upper() for st in record.get("stages") or []
                  if st.get("stage") in ("select", "shift") and st.get("verdict") == "NG"]
        self.settings["test"]["ng_box_cables"] = cables      # saved with ng_box_pending below
        self._ng_pending = True
        log = getattr(self, "pc_log", None)
        if log is not None:
            log.log("NG_BOX", record.get("part_id", "-"), result="waiting for the NG box",
                    ng=",".join(cables) or "-")
        self._show_ng_popup()

    def _ng_part_boxed(self):
        if not getattr(self, "_ng_pending", False):
            return
        self._ng_pending = False
        log = getattr(self, "pc_log", None)
        if log is not None:
            log.log("NG_BOX", "-", result="NG part put in the NG box")
        self._close_ng_popup()
        for e in self.scan_entries.values():         # empty scan boxes for the next part
            try:
                e.delete(0, "end")
            except tk.TclError:
                pass
        self._set_status("NG part put in the NG box - ready for the next part", theme.PASS, 6)

    def _show_ng_popup(self):
        """NG part: a red pop-up that stays until the NG reset / NG box input (P0001A) turns ON
        (_ng_part_boxed closes it). It has no button and cannot be closed by hand; it does not
        lock the rest of the console (STOP, pages), and the next test is blocked meanwhile."""
        old = getattr(self, "_ng_popup", None)
        if old is not None and old.winfo_exists():
            old.lift()
            return
        top = tk.Toplevel(self)
        top.title("NG part")
        band = theme.FAIL
        top.configure(bg=band, padx=8, pady=8)
        top.resizable(False, False)
        top.transient(self.winfo_toplevel())
        top.protocol("WM_DELETE_WINDOW", lambda: None)        # only NG reset closes it
        indic = messagebox._indic_font(top)
        head = tk.Frame(top, bg=band)
        head.pack(fill="x")
        for text, font in (("NG PART", _font(30, True)), ("NG பாகம்", (indic, 22, "bold")),
                           ("NG पार्ट", (indic, 22, "bold"))):
            tk.Label(head, text=text, bg=band, fg="white", font=font).pack(padx=40)
        body = tk.Frame(top, bg=theme.PANEL)
        body.pack(fill="both", expand=True)
        cables = self.settings["test"].get("ng_box_cables") or []
        if cables:                                            # which cable failed: SELECT / SHIFT / both
            row = tk.Frame(body, bg=theme.PANEL)
            row.pack(pady=(16, 4))
            tk.Label(row, text="NG cable:", bg=theme.PANEL, fg=T.L_TEXT, font=_font(18, True)).pack(side="left")
            for cable in cables:
                tk.Label(row, text=f" {cable} ", bg=band, fg="white", font=_font(26, True),
                         padx=10).pack(side="left", padx=(10, 0))
        for text, font in (("Put the part in the NG box, then press NG RESET.", _font(17, True)),
                           ("பாகத்தை NG பெட்டியில் போட்டு, NG RESET அழுத்தவும்.", (indic, 16, "bold")),
                           ("पार्ट को NG बॉक्स में डालें, फिर NG RESET दबाएँ।", (indic, 16, "bold"))):
            tk.Label(body, text=text, bg=theme.PANEL, fg=T.L_TEXT, font=font, justify="center",
                     wraplength=720).pack(padx=30, pady=(10, 2))
        tk.Label(body, text="The next test starts only after NG RESET.", bg=theme.PANEL, fg=theme.MUTED,
                 font=_font(12)).pack(padx=30, pady=(10, 18))
        top.update_idletasks()
        root = self.winfo_toplevel()
        x = root.winfo_rootx() + (root.winfo_width() - top.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        top.lift()
        self._ng_popup = top

    def _close_ng_popup(self):
        top, self._ng_popup = getattr(self, "_ng_popup", None), None
        if top is not None:
            try:
                top.destroy()
            except tk.TclError:
                pass

    def _ng_block(self, source="RUN"):
        """True (with a message) while the last NG part is not in the NG box yet."""
        if not getattr(self, "_ng_pending", False):
            return False
        self._set_status(f"{source} blocked - {self.NG_BOX_TEXT} first", theme.FAIL, hold=8)
        return True

    def _target_is_set(self):
        """RUN needs a Lot Qty. Warn with a pop-up when it is missing."""
        if self.counters.get("target", 0) > 0:
            return True
        messagebox.showwarning(
            Tri("Lot Qty not set", "லாட் அளவு அமைக்கப்படவில்லை", "लॉट मात्रा सेट नहीं है"),
            Tri("Enter the Lot Qty (how many good parts make one box) before testing.",
                "சோதிக்கும் முன் Lot Qty-ஐ (ஒரு பெட்டிக்கு எத்தனை நல்ல பாகங்கள்) உள்ளிடவும்.",
                "टेस्ट से पहले Lot Qty (एक बॉक्स में कितने अच्छे पार्ट) डालें।"), parent=self)
        self.target.focus_set()
        self._set_status("RUN: enter the Lot Qty first", theme.FAIL, hold=6)
        return False

    def start_flow(self):
        """RUN: arm the flow for the loaded model's type."""
        if self._flow == "idle" and (self._ng_block() or not (self._model_is_loaded() and self._target_is_set())):
            return
        if self._flow == "idle":
            try:                             # typed (manual) conditions must be in range too
                for panel in self.panels:
                    panel.read_conditions()
            except ValueError as exc:
                messagebox.showerror(
                    Tri("Test Condition", "சோதனை நிபந்தனை", "टेस्ट कंडीशन"),
                    Tri("A test condition is out of range. Correct it, then press RUN.",
                        "ஒரு சோதனை நிபந்தனை வரம்புக்கு வெளியே உள்ளது. அதைச் சரிசெய்து, பின் RUN அழுத்தவும்.",
                        "एक टेस्ट कंडीशन सीमा से बाहर है। उसे ठीक करें, फिर RUN दबाएँ।", exc), parent=self)
                self._set_status(f"RUN blocked: {exc}", theme.FAIL, hold=6)
                return
        if self.shared:
            t = self.settings["test"]
            if self.flow.run(t["select"].get("model"), t.get("model_type", ""), t.get("part_number", "")):
                for e in self.scan_entries.values():
                    e.delete(0, "end")
            return
        if self.pc:
            why = self._date_problem() if self._flow == "idle" else None
            if why:
                self._date_popup(why)
                return
            if self._flow == "idle" and self.store.pending():
                self.store.retry()
                self._set_status(f"RUN blocked: {len(self.store.pending())} finished part(s) not saved yet - "
                                 "retrying the database", theme.FAIL, 8)
                return
            if self._flow == "idle":
                for e in self.scan_entries.values():
                    e.delete(0, "end")
            self.ctl.submit("run", self._pc_info())
            return
        if self._skip_scan() and self._flow == "at_scan_shift":
            self._set_flow("at_run_shift")         # skip scan: RUN starts the SHIFT stage
            self._start_cable_tests([1])
            return
        if self._flow != "idle":
            self._set_status("A test is already in progress — press STOP to cancel it", theme.BUSY)
            return
        t = self.settings["test"]
        model, mtype = t["select"].get("model"), t.get("model_type", "")
        if not model:
            self._set_status("RUN: load a model first (Model Change)", theme.FAIL)
            return
        if mtype not in ("MT", "AT"):
            self._set_status(f"RUN: model {model} has no Type — set MT or AT in Model Settings, "
                             "then Model Change again", theme.FAIL)
            return
        self._stop_event.clear()
        for e in self.scan_entries.values():
            e.delete(0, "end")
        if self._skip_scan():
            self._set_flow("run_both")
            self._start_cable_tests([0, 1])
            return
        self._set_flow(self._first_scan_state())
        self._set_status(f"{model} ({mtype}): scan the SELECT and SHIFT labels", theme.PASS)

    def _skip_scan(self):
        """SCAN OFF (test.skip_scan): RUN starts the test without label scans."""
        return bool(self.settings["test"].get("skip_scan"))

    def _busy_for_scan_switch(self):
        """Why the scan mode cannot change now, or None (only between parts)."""
        if self._flow not in ("idle", "scan_both") or self._pending or self._scanned:
            return "a part is in progress"
        if self.pc and self.ctl is not None and (self.ctl.part is not None or self.ctl.routines):
            return "a part is in progress"
        return None

    def _toggle_scan(self):
        """SCAN ON: the SELECT then SHIFT label starts the part (RUN not used).
        SCAN OFF: RUN starts the part with no labels; RUN and STOP are enabled."""
        want_scan = bool(self.scan_var.get())
        why = self._busy_for_scan_switch()
        if why:
            self.scan_var.set(not want_scan)
            self._set_status(f"Scan mode not changed: {why} - finish or STOP it first", theme.BUSY, hold=5)
            return
        if not self._switch_allowed(self.scan_var, "Label scan"):
            return
        if self._busy_for_scan_switch():       # a part started while the sign-in was open
            self.scan_var.set(not want_scan)
            self._set_status("Scan mode not changed: a part started - finish or STOP it first", theme.BUSY, hold=5)
            return
        skip = not want_scan
        self.settings["test"]["skip_scan"] = skip
        save_settings(self.settings)
        if self.pc and self.ctl is not None:
            self.ctl.submit("skip_scan", skip)
        elif self.shared and self.flow is not None:
            self.flow.skip_scan = skip
        log = getattr(self, "pc_log", None)
        if log is not None:
            log.log("SCAN", "ENABLED" if want_scan else "DISABLED - RUN starts the part without labels")
        if self._flow == "scan_both":
            self._set_flow("idle")
        for e in self.scan_entries.values():
            e.delete(0, "end")
        self._show_scan_mode()
        self._set_status("Scan ENABLED - scan the SELECT label, then the SHIFT label" if want_scan
                         else "Scan DISABLED - press RUN to start a part (no labels)", theme.PASS, hold=5)

    def _show_scan_mode(self):
        on = not self._skip_scan()
        self.scan_switch.config(text="SCAN ON" if on else "SCAN OFF", fg=theme.PASS if on else theme.FAIL)
        self._outline_scan_box()
        self._update_ctl_buttons()

    def _stop_needed(self):
        """Something STOP must be able to cancel or acknowledge (also with SCAN ON)."""
        if self._flow not in ("idle", "scan_both") or self._pending:
            return True
        s = getattr(self, "_pc_summary", None) if self.pc else None
        if s and (s.get("fault") or s.get("routines") or s.get("ops") or s.get("jogs") or s.get("stale")
                  or s.get("stop_state") or s.get("flow") not in (None, "idle", "scan_both")):
            return True
        return bool(self.pc and self.ctl is not None and self.ctl.part is not None)

    def _update_ctl_buttons(self):
        """SCAN OFF: RUN and STOP enabled. SCAN ON: the labels start the part, so RUN is off,
        and STOP is off too unless there is a test, operation or fault for it to stop."""
        btns = getattr(self, "_ctl_btns", None)
        if not btns:
            return
        # Only the PC interface arms itself from the labels; the other modes need RUN to
        # start waiting for them, so RUN and STOP stay on there.
        manual = self._skip_scan() or not self.pc
        for name, on in (("run", manual), ("stop", manual or self._stop_needed())):
            b, bg = btns[name]
            want = "normal" if on else "disabled"
            if b.cget("state") != want:
                b.config(state=want, bg=bg if on else T.L_BORDER_2, cursor="hand2" if on else "arrow")

    def stop_flow(self):
        """STOP: cancel the flow and tell the machine to stop (if configured)."""
        if self.shared:
            self.flow.stop()             # app flow only - no stop command is sent to the PLC
            if self.kd:
                self.ctl.submit("stop")  # cancels an ORIGIN request the PLC has not taken yet
            return
        if self.pc:
            self.ctl.submit("stop")      # releases requests; neither PLC program has a PC stop command
            return
        if self._flow == "idle":
            self.plc_pulse("test_stop", "Test stop")
            return
        self._stop_event.set()
        self._pending.clear()
        for p in self.panels:
            if p.judge.cget("text") == TESTING:
                p.judge.config(text="– – –", fg=T.L_TEXT_3)
        self._set_flow("idle")
        self._set_status("Test stopped", theme.BUSY)
        if self.settings["test"]["commands"].get("test_stop", "").strip() and self.plc.is_open:
            self.plc_pulse("test_stop", "Test stop")

    @staticmethod
    def _scan_control_char(event):
        """Keep a label's GS / RS / EOT separator in the scan box (label_scan.fields)."""
        if event.char in ("\x1d", "\x1e", "\x04"):
            if event.widget.cget("state") == "normal":
                event.widget.insert("insert", event.char)
            return "break"
        return None

    def on_scan(self, key):
        """A label was scanned (or typed + Enter) into the SELECT or SHIFT box. The test
        starts only from a label that holds the loaded model's part number and ALC code
        (label_scan.py) and whose traceability code was never tested before (TBL_SCANS)."""
        from ..label_scan import ScanError, WrongPart
        entry = self.scan_entries[key]
        label = entry.get().strip()
        if hasattr(entry, "cget") and entry.cget("state") == "disabled":
            want = self._scan_box_expected() if self._flow == "scan_both" else None
            if want:
                why = f"scan the {want.upper()} label first"
            elif self._flow == "idle":
                why = self._not_ready_reason() or "press RUN"
            else:
                why = "a test is running" if "run" in self._flow else "this box is not taking a label now"
            _ui.info(f"scan {key.upper()} ignored (box disabled): {why}")
            self._set_status(f"{key.upper()} box is not taking a label: {why}", theme.FAIL, hold=8)
            return
        if not label:
            return
        _ui.info(f"scan {key.upper()}: {label!r}")
        if self._flow == "scan_both":
            expect = self._scan_box_expected()
        else:
            expect = {"at_scan_select": "select", "at_scan_shift": "shift", "mt_scan": key}.get(self._flow)
        if expect != key or self._skip_scan():
            if not self._skip_scan():                # a wrong part is reported even when not expected
                try:
                    self._parse_label(label)
                except WrongPart as exc:
                    self._wrong_part(key, label, exc)
                    return
                except ScanError:
                    pass
            if self.pc and self._flow == "idle" and not self._skip_scan():
                self._not_ready_popup(key, label)
                return
            self._dispatch_scan(key, label, "")      # not expected here: the flow says why
            return
        if self._scan_busy:
            self._set_status("Still checking the last label - wait a moment", theme.BUSY)
            return
        if self._flow == "scan_both" and key == "shift":       # this label starts the test
            why = self._shift_scan_blocker()
            if why:
                self._log_scan(key, label, "-", f"not taken: {why}")
                self.scan_entries[key].delete(0, "end")
                self._set_status(f"SHIFT label not taken: {why}", theme.FAIL, hold=8)
                return
        try:
            parsed = self._parse_label(label)
        except WrongPart as exc:
            self._wrong_part(key, label, exc)
            return
        except ScanError as exc:
            self._log_scan(key, label, "-", f"rejected: {exc}")
            messagebox.showerror(_WRONG_LABEL,
                                 Tri("The scanned label is not accepted. The test is not started.",
                                     "ஸ்கேன் செய்த லேபிள் ஏற்கப்படவில்லை. சோதனை தொடங்கப்படவில்லை.",
                                     "स्कैन किया गया लेबल स्वीकार नहीं हुआ। टेस्ट शुरू नहीं हुआ।",
                                     f"Scanned: {label}\n{exc}"), parent=self)
            self.scan_entries[key].delete(0, "end")
            self._set_status(f"Label rejected: {exc}", theme.FAIL, hold=6)
            return
        why = self._date_problem(parsed["trace"])
        if why:
            self._log_scan(key, label, parsed["trace"], f"rejected: PC date wrong - {why}")
            self.scan_entries[key].delete(0, "end")
            self._date_popup(why)
            return
        if self._flow == "scan_both" and parsed["trace"] in self._scanned.values():
            self._log_scan(key, label, parsed["trace"], "rejected: the other cable's label")
            messagebox.showerror(_WRONG_LABEL,
                                 Tri("This is the other cable's label. Each cable has its own label.",
                                     "இது மற்ற கேபிளின் லேபிள். ஒவ்வொரு கேபிளுக்கும் தனி லேபிள் உண்டு.",
                                     "यह दूसरी केबल का लेबल है। हर केबल का अपना लेबल होता है।",
                                     f"Traceability code: {parsed['trace']}"), parent=self)
            self.scan_entries[key].delete(0, "end")
            self._set_status("Label rejected: the other cable's label", theme.FAIL, hold=6)
            return
        if (self.settings["test"].get("scan") or {}).get("unique_trace", False):
            self._claim_scan(key, label, parsed)
        else:
            self._log_scan(key, label, parsed["trace"], "accepted (uniqueness not checked)")
            self._dispatch_scan(key, label, parsed["trace"])

    def _not_ready_popup(self, key, label):
        """A label scanned while the console is not ready for a part: say why, clear the box."""
        why = self._not_ready_reason() or "the machine is not ready yet (see the status line)"
        self._log_scan(key, label, "-", f"not ready: {why}")
        messagebox.showwarning(
            Tri("Not ready", "தயாராக இல்லை", "तैयार नहीं"),
            Tri("The label was read, but the test cannot start yet. Fix the problem below, then scan the "
                "SELECT label again.",
                "லேபிள் படிக்கப்பட்டது, ஆனால் சோதனை இன்னும் தொடங்க முடியாது. கீழே உள்ள பிரச்சனையைச் "
                "சரிசெய்து, SELECT லேபிளை மீண்டும் ஸ்கேன் செய்யவும்.",
                "लेबल पढ़ लिया गया, पर टेस्ट अभी शुरू नहीं हो सकता। नीचे दी गई समस्या ठीक करें, फिर "
                "SELECT लेबल दोबारा स्कैन करें।", why), parent=self)
        self.scan_entries[key].delete(0, "end")
        self._set_status(f"Label not taken - not ready: {why}", theme.FAIL, hold=10)

    def _wrong_part(self, key, label, exc):
        """The label is not the loaded model's part: pop-up, clear the box, no test."""
        t = self.settings["test"]
        model = t["select"].get("model") or "-"
        self._log_scan(key, label, "-", f"wrong part: {exc}")
        lines = []
        names = {"part number": "part", "ALC code": "alc"}
        for name, expected in exc.missing:
            found = exc.on_label.get(names.get(name, ""), "")
            lines.append(f"{name.capitalize()}: expected {expected}" + (f", label has {found}" if found else ""))
        k = key.upper()
        messagebox.showerror(
            Tri("Wrong part", "தவறான பாகம்", "गलत पार्ट"),
            Tri(f"WRONG PART SCANNED ({k} label). This label is not for the loaded model {model}. The test is "
                "not started. Scan the correct part, or load its model (Model Change).",
                f"தவறான பாகம் ஸ்கேன் செய்யப்பட்டது ({k} லேபிள்). இந்த லேபிள் ஏற்றப்பட்ட மாடல் {model}-க்கு "
                "உரியது அல்ல. சோதனை தொடங்கப்படவில்லை. சரியான பாகத்தை ஸ்கேன் செய்யவும், அல்லது அதன் "
                "மாடலை ஏற்றவும் (Model Change).",
                f"गलत पार्ट स्कैन हुआ ({k} लेबल)। यह लेबल लोड किए गए मॉडल {model} का नहीं है। टेस्ट शुरू "
                "नहीं हुआ। सही पार्ट स्कैन करें, या उसका मॉडल लोड करें (Model Change)।",
                "\n".join(lines)), parent=self)
        self.scan_entries[key].delete(0, "end")
        self._set_status(f"Wrong part scanned - not model {model}", theme.FAIL, hold=8)
        if self._flow == "scan_both":
            self._outline_scan_box()

    def _shift_scan_blocker(self):
        """Why the SHIFT label (which starts the test) cannot be taken now, or None."""
        if getattr(self, "_ng_pending", False):
            return self.NG_BOX_TEXT
        if self.pc and self.store.pending():
            self.store.retry()
            return f"{len(self.store.pending())} finished part(s) not saved yet - retrying the database"
        try:
            self._pc_info()
        except ValueError as exc:
            return f"test conditions: {exc}"
        return None

    def _dispatch_scan(self, key, label, trace):
        """Hand a label to the part flow."""
        if self._flow == "scan_both" and trace:
            self._scanned[key] = trace           # this cable's label is in; outline the other box
            self._set_flow("scan_both")
        if self._flow == "mt_scan":
            for e in self.scan_entries.values():   # MT: one label for both cables
                if e.get().strip() != label:
                    e.delete(0, "end")
                    e.insert(0, label)
        if self.shared or self.pc:
            if self.pc:
                if self._flow == "scan_both" and key == "shift" and trace:
                    self.ctl.submit("scan", key, label, trace, self._pc_info())   # starts the part
                else:
                    self.ctl.submit("scan", key, label, trace)
            else:
                self.flow.scan(key, label)
            return
        state = self._flow
        if state == "scan_both":
            if not trace:
                want = self._scan_box_expected()
                self._set_status(f"Scan the {want.upper()} label" if want else "Both labels scanned",
                                 theme.BUSY)
            elif len(self._scanned) == 2:
                self._set_flow("run_both")
                self._start_cable_tests([0, 1])
            else:
                other = "SHIFT" if key == "select" else "SELECT"
                self._set_status(f"{key.upper()} label accepted - scan the {other} label", theme.PASS)
        elif state == "at_scan_select" and key == "select":
            self._set_flow("at_run_select")
            self._start_cable_tests([0])
        elif state == "at_scan_shift" and key == "shift":
            self._set_flow("at_run_shift")
            self._start_cable_tests([1])
        elif state == "mt_scan":
            self._set_flow("mt_run")
            self._start_cable_tests([0, 1])
        elif state == "idle":
            self._set_status("Press RUN before scanning", theme.BUSY)
        else:
            expected = {"at_scan_select": "SELECT", "at_scan_shift": "SHIFT"}.get(state)
            self._set_status(f"Scan the {expected} label" if expected else "Test running — wait for it to finish",
                             theme.BUSY)

    def _start_cable_tests(self, cables):
        self._pending = set(cables)
        names = " + ".join(self.SIDES[n][1] for n in cables)
        self._set_status(f"{names} test running…", theme.UPDATE)
        if self._uses_test_run(cables):
            for n in cables:
                self.panels[n].reset_results()
                self.panels[n].judge.config(text=TESTING, fg=theme.UPDATE)
            self._run_machine_cycle(cables)
            return
        for n in cables:
            if self._flow == "idle":          # an earlier start failed and aborted the flow
                return
            panel = self.panels[n]
            panel.reset_results()
            panel.judge.config(text=TESTING, fg=theme.UPDATE)
            self._run_cable_test(n)

    def _run_cable_test(self, n):
        """Start one cable's test on the machine and wait for it to finish.

        PLC handshake (settings.json → test.commands): pulse start_<cable>,
        then wait for done_<cable> to turn ON.
        """
        key, name = self.SIDES[n][0], self.SIDES[n][1]
        cmds = self.settings["test"]["commands"]
        start, done = cmds.get(f"start_{key}", "").strip(), cmds.get(f"done_{key}", "").strip()
        if not start or not done:
            self._abort_flow(f"{name}: PLC start/done bits are not set "
                             f"(settings.json → test.commands.start_{key} / done_{key})")
            return
        if not self.plc.is_open:
            self._abort_flow(f"{name}: PLC not connected")
            return
        stop = self._stop_event

        def run():
            try:
                self.plc.write_bit(start, True)
                time.sleep(0.3)
                self.plc.write_bit(start, False)
                deadline = time.monotonic() + 300
                while not stop.is_set():
                    if self.plc.read_bits([done])[0][1] is True:
                        self.after(0, lambda: self._cable_test_finished(n))
                        return
                    if time.monotonic() > deadline:
                        self.after(0, lambda: self._abort_flow(f"{name}: no 'done' signal within 5 minutes"))
                        return
                    time.sleep(0.1)
            except Exception as exc:
                self.after(0, lambda e=exc: self._abort_flow(f"{name}: {e}"))

        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------- RUN through test_run (M00029)
    def _uses_test_run(self, cables):
        """True when RUN should start the machine with test.commands.test_run:
        it is set and none of these cables has its own start/done bits."""
        cmds = self.settings["test"]["commands"]
        if not cmds.get("test_run", "").strip():
            return False
        key = lambda n, kind: cmds.get(f"{kind}_{self.SIDES[n][0]}", "").strip()
        return not any(key(n, "start") or key(n, "done") for n in cables)

    def _run_machine_cycle(self, cables):
        """One pulse of test_run starts ONE ladder cycle (both channels), so an
        MT part gets one pulse and each AT stage one. The end of the cycle is
        read from the ladder (step D05010 back to 0 with one OK or NG counter
        increment, as in shared-cycle mode).

        The pulse is written only through the explicit Modbus mapping, and only
        when it is verified and live start is enabled: with the legacy
        word*16+bit assumption M00029 and the output P00029 land on the same
        coil (docs/plc_shared_cycle.md). Nothing is retried.
        """
        addr = self.settings["test"]["commands"]["test_run"].strip()
        shared = self.settings["test"]["integration"]["shared"]
        if not self.plc.is_open:
            self._abort_flow(f"RUN ({addr}): PLC not connected")
            return
        mapping = ModbusMapping(shared.get("mapping"))
        backend = ModbusPlcBackend(self.plc, mapping, allow_writes=bool(shared.get("live_start_enabled")))
        if not backend.can_write:
            missing = [w for w, ok in (("the Modbus address mapping is verified", mapping.verified),
                                       ("live start is enabled", shared.get("live_start_enabled"))) if not ok]
            self._abort_flow(
                f"RUN: {addr} was not written — PLC writes stay blocked until "
                f"{' and '.join(missing)} (settings.json → test.integration.shared: mapping.verified, "
                f"live_start_enabled). Under the unverified mapping {addr} and P00029 are the same coil.")
            return
        tracker = CycleTracker(start_timeout=float(shared.get("start_timeout", 10.0)))
        stop = self._stop_event
        names = " + ".join(self.SIDES[n][1] for n in cables)

        def snapshot():
            try:
                return read_snapshot(backend)
            except Exception:
                return None

        def run():
            try:
                tracker.observe(snapshot())               # baseline: current counters and step
                if not tracker.connected:
                    raise RuntimeError("PLC state could not be read")
                if tracker.last.step != 0:
                    raise RuntimeError(f"machine is already in a cycle (step {tracker.last.step}) — "
                                       "wait for it to finish")
                tracker.arm(names)
                backend.write_bit(addr, True)
                time.sleep(0.3)
                backend.write_bit(addr, False)
            except Exception as exc:
                self.after(0, lambda e=exc: self._abort_flow(f"RUN ({addr}): {e}"))
                return
            deadline = time.monotonic() + 300
            while not stop.is_set():
                for ev in tracker.observe(snapshot()):
                    if ev.kind == "completed":
                        ok = ev.data["verdict"] == "OK"
                        self.after(0, lambda o=ok: self._machine_cycle_finished(cables, o))
                        return
                    if ev.kind in ("ended_without_result", "start_timeout", "ambiguous"):
                        self.after(0, lambda m=ev.message: self._abort_flow(f"{names}: {m}"))
                        return
                if time.monotonic() > deadline:
                    self.after(0, lambda: self._abort_flow(f"{names}: cycle did not finish within 5 minutes"))
                    return
                time.sleep(0.25)

        threading.Thread(target=run, daemon=True).start()

    def _machine_cycle_finished(self, cables, ok):
        """The PLC's overall verdict for the cycle applies to every cable it tested."""
        for n in cables:
            panel = self.panels[n]
            panel.last_ok = ok
            panel.judge.config(text="OK" if ok else "NG", fg=theme.PASS if ok else theme.FAIL)
        for n in cables:
            self._cable_test_finished(n)

    def _cable_test_finished(self, n):
        if not self._alive or n not in self._pending or self._stop_event.is_set():
            return
        self._pending.discard(n)
        panel = self.panels[n]
        if panel.last_ok is not None:          # a result was measured for this cable
            self.record_result(n, panel.last_ok)
        elif panel.judge.cget("text") == TESTING:
            panel.judge.config(text="DONE", fg=theme.MUTED)
        if self._flow == "at_run_select":
            self._set_flow("at_scan_shift")
            self._set_status("SELECT CABLE done — " + ("press RUN for the SHIFT stage" if self._skip_scan()
                                                         else "scan the SHIFT label"), theme.PASS)
        elif self._pending:
            return                              # MT: waiting for the other cable
        else:
            for e in self.scan_entries.values():
                e.delete(0, "end")
            if self._skip_scan():
                self._set_flow("idle")          # next part only on the next RUN
                self._set_status("Part complete — press RUN for the next part", theme.PASS)
            else:
                self._set_flow(self._first_scan_state())
                self._set_status("Part complete — scan the next label", theme.PASS)

    def _abort_flow(self, message):
        self._stop_event.set()
        self._pending.clear()
        for p in self.panels:
            if p.judge.cget("text") == TESTING:
                p.judge.config(text="– – –", fg=T.L_TEXT_3)
        self._set_flow("idle")
        self._set_status(message, theme.FAIL, hold=15)

    # -------------------------------------------------------- counters
    def _roll_day(self):
        """Start the day counts again when the date has changed. True when it rolled."""
        today = datetime.date.today().isoformat()
        if self.counters.get("date") and today < str(self.counters["date"]):
            return False                  # the PC date went back: keep the counts (see _date_problem)
        if self.counters.get("date") != today:
            self.counters.update(date=today, ok_day=0, ng_day=0)
            return True
        return False

    def _watch_day(self):
        """O.K / N.G TODAY go back to 0 at midnight even with the console left open
        (otherwise yesterday's counts stay on screen until the next part)."""
        if not self._alive:
            return
        if self._roll_day():
            self._show_counters()
            self._save_counters()
        self._check_date()
        self.after(30000, self._watch_day)

    # ------------------------------------------------------------ PC date check
    def _date_problem(self, trace=None):
        """Why the PC's date cannot be today's real date (clock_check.py), or None."""
        t = self.settings["test"]
        if not t.get("date_check", True):
            return None
        latest = clock_check.later(t.get("latest_date", ""), self.counters.get("date", ""))
        return clock_check.problem(datetime.date.today(), trace, latest)

    def _check_date(self):
        """Console open and every 30 s: pop up once per problem while the PC date is wrong."""
        why = self._date_problem()
        if why and why != getattr(self, "_date_warned", None):
            self._date_warned = why
            self._date_popup(why)
        elif not why:
            self._date_warned = None

    def _note_part_date(self):
        """A part was saved today: remember the latest date seen (the check's reference)."""
        t = self.settings["test"]
        latest = clock_check.later(t.get("latest_date", ""), datetime.date.today().isoformat())
        if latest != t.get("latest_date"):
            t["latest_date"] = latest
            try:
                save_settings(self.settings)
            except Exception:
                pass

    def _date_popup(self, why):
        """The PC date is wrong: say so (English, Tamil, Hindi); the test does not start.
        DATE & TIME SETTINGS opens the Windows page to correct it."""
        self._set_status(f"PC date is wrong - no test: {why}", theme.FAIL, 15)
        top = tk.Toplevel(self)
        top.title("PC date is wrong")
        band = theme.FAIL
        top.configure(bg=band, padx=8, pady=8)
        top.resizable(False, False)
        top.transient(self.winfo_toplevel())
        indic = messagebox._indic_font(top)
        head = tk.Frame(top, bg=band)
        head.pack(fill="x")
        for text, font in (("PC DATE IS NOT TODAY'S DATE", _font(24, True)),
                           ("கணினி தேதி இன்றைய தேதி அல்ல", (indic, 19, "bold")),
                           ("कंप्यूटर की तारीख आज की तारीख नहीं है", (indic, 19, "bold"))):
            tk.Label(head, text=text, bg=band, fg="white", font=font).pack(padx=30)
        body = tk.Frame(top, bg=theme.PANEL)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=why, bg=theme.PANEL, fg=T.L_TEXT, font=_font(15, True), justify="center",
                 wraplength=720).pack(padx=30, pady=(16, 8))
        for text, font in (("Correct the date in Windows, then scan the label again. The test is not started.",
                            _font(15, True)),
                           ("Windows-இல் தேதியைச் சரிசெய்து, லேபிளை மீண்டும் ஸ்கேன் செய்யவும். சோதனை தொடங்கப்படவில்லை.",
                            (indic, 14, "bold")),
                           ("Windows में तारीख ठीक करें, फिर लेबल दोबारा स्कैन करें। टेस्ट शुरू नहीं हुआ।",
                            (indic, 14, "bold"))):
            tk.Label(body, text=text, bg=theme.PANEL, fg=T.L_TEXT, font=font, justify="center",
                     wraplength=720).pack(padx=30, pady=2)

        def close(_e=None):
            try:
                top.grab_release()
            except tk.TclError:
                pass
            top.destroy()

        def open_settings():
            try:
                os.startfile("ms-settings:dateandtime")
            except Exception as exc:
                self._set_status(f"Could not open the Windows date settings: {exc}", theme.FAIL, 8)
            close()

        row = tk.Frame(body, bg=theme.PANEL)
        row.pack(pady=(16, 20))
        tk.Button(row, text="DATE & TIME SETTINGS", command=open_settings, bg=T.L_PRIMARY, fg="white",
                  activebackground=T.L_PRIMARY, activeforeground="white", bd=0, padx=24, pady=12,
                  font=_font(16, True), cursor="hand2").pack(side="left", padx=8)
        ok = tk.Button(row, text="OK", command=close, bg=T.L_NEUTRAL_BTN, fg="white",
                       activebackground=T.L_NEUTRAL_BTN, activeforeground="white", bd=0, padx=40, pady=12,
                       font=_font(16, True), cursor="hand2")
        ok.pack(side="left", padx=8)
        top.bind("<Return>", close)
        top.protocol("WM_DELETE_WINDOW", close)
        top.update_idletasks()
        root = self.winfo_toplevel()
        x = root.winfo_rootx() + (root.winfo_width() - top.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        try:
            top.grab_set()
        except tk.TclError:
            top.after(50, lambda: top.winfo_exists() and top.grab_set())
        ok.focus_set()

    def _show_counters(self):
        c = self.counters
        for lbl, v in zip(self.lbl_ok + self.lbl_ng + self.lbl_saved + [self.lbl_complete],
                          (c["ok_day"], c["ok_total"], c["ng_day"], c["ng_total"],
                           c["saved_select"], c["saved_shift"], self._box_text())):
            lbl.config(text=str(v))
        self._draw_progress()

    def _save_counters(self):
        # The target is only changed by set_target() (Enter in the Target box).
        self._draw_progress()
        self.settings["test"]["save_dir"] = self.save_dir.get().strip() or "data"
        save_settings(self.settings)

    def reset_counts(self, which):
        if which == "day":
            text = Tri("Reset today's O.K/N.G counts to 0?", "இன்றைய O.K/N.G எண்ணிக்கையை 0 ஆக்கவா?",
                       "आज की O.K/N.G गिनती 0 करें?")
        else:
            text = Tri("Reset the cumulative O.K/N.G counts to 0?", "மொத்த O.K/N.G எண்ணிக்கையை 0 ஆக்கவா?",
                       "कुल O.K/N.G गिनती 0 करें?")
        if not messagebox.askyesno(Tri("Reset counts", "எண்ணிக்கையை மீட்டமை", "गिनती रीसेट"), text,
                                   icon="warning", default="no", parent=self):
            return
        self.counters.update({f"ok_{which}": 0, f"ng_{which}": 0})
        self._show_counters()
        self._save_counters()

    def record_result(self, n, ok):
        """Count one finished test on cable n (0 = SELECT, 1 = SHIFT).

        The test sequence calls this after saving a result.
        """
        self._roll_day()
        c = self.counters
        key = "ok" if ok else "ng"
        c[f"{key}_day"] += 1
        c[f"{key}_total"] += 1
        c["saved_select" if n == 0 else "saved_shift"] += 1
        c["complete"] += 1
        self._show_counters()
        self._save_counters()

    def open_saved(self):
        """OPEN: show the 'Saved to' folder in Explorer."""
        path = self.save_dir.get().strip() or "data"
        if not os.path.isabs(path):
            path = os.path.join(APP_DIR, path)
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except Exception as exc:
            self._set_status(f"OPEN: {exc}", theme.FAIL)
            return
        self._save_counters()

    # ----------------------------------------------------------- polling
    def _on_destroy(self, event):
        if event.widget is self:
            self.shutdown()          # backstop: normally the app has already done this

    def _log_buttons(self, widget):
        """Print every button press on this page to the terminal."""
        for w in widget.winfo_children():
            if isinstance(w, tk.Button):
                w.bind("<ButtonRelease-1>", self._log_click, add="+")
            self._log_buttons(w)

    def _log_click(self, event):
        w = event.widget
        try:
            # Tk only runs the command if the pointer is still on an enabled button.
            if str(w["state"]) == "disabled" or w.winfo_containing(event.x_root, event.y_root) is not w:
                return
            _ui.info(f"button {w['text'].strip()!r}")
            self._last_status = None      # print the press's result even if it repeats the last message
        except Exception:
            pass

    # ------------------------------------------------------- manual view
    def manual_shown(self):
        return getattr(self, "manual", None) is not None and self.manual.winfo_ismapped()

    def show_manual(self):
        self.measure_view.pack_forget()
        self.manual.refresh_params()
        self.manual.pack(fill="both", expand=True)
        self.screen_tag.config(text="🕹  Manual Operation")
        self.manual_btn.config(text="📈  Measurement")

    def jog(self, axis, op, repeat=False):
        """Manual view: start / refresh (op) or stop (None) a PC jog. Returns False if not sent."""
        if not (self.pc and self.ctl is not None):
            if op is not None and not repeat:
                self._set_status(f"{pp.AXIS_NAME[axis]} jog: PC jog exists only in the PRINTING PROGRAM OLD "
                                 "profile (mode pc_interface)", theme.BUSY, 5)
            return False
        self.ctl.submit("jog", axis, op)
        return True

    def show_measurement(self):
        self.manual.jog_release()
        self.manual.pack_forget()
        self.measure_view.pack(fill="both", expand=True)
        self.screen_tag.config(text="📈  Measurement Screen")
        self.manual_btn.config(text="🕹  Manual")

    def toggle_manual(self):
        if self.manual_shown():
            self.show_measurement()
        else:
            self.show_manual()

    def _set_status(self, text, color=T.L_TEXT, hold=3):
        """Show an action's message; polling won't overwrite it for `hold` seconds."""
        if text and text != getattr(self, "_last_status", None):
            _status.info(text)
        self._last_status = text
        self.status.config(text=text, fg=color)
        self._hold_until = time.monotonic() + hold

    def _poll(self):
        """Every POLL_MS, read the connected devices on a worker thread."""
        if not self._alive:
            return
        snapshot, self._poll_snapshot = getattr(self, "_poll_snapshot", None), None
        if snapshot is not None:           # what the worker read: applied here, on the UI thread
            self._apply(snapshot)
        if not self._polling:
            self._polling = True
            self._poll_thread = threading.Thread(target=self._poll_worker, daemon=True)
            self._poll_thread.start()
        self.after(POLL_MS, self._poll)

    def _poll_worker(self):
        snapshot = {"missing": [], "sides": [], "common": {}}
        try:
            if not self.plc.is_open and not self.shared:
                snapshot["missing"].append("PLC")      # shared mode: the PLC strip shows it
            m = self.settings["test"]["machine_profile"].get("measurement") or {}
            ni = self.sampler is not None and m.get("force_source", "serial") == "daq"
            for i, (key, _t, _s) in enumerate(self.SIDES):
                side = {"load": None, "stroke": None, "lamps": {}}
                lc = self.loadcells[i]
                capturing = self.sampler is not None and key in self.sampler.active_axes()
                if capturing:
                    side["capturing"] = True           # the capture owns the readouts
                elif ni:                               # load (and stroke) from the NI card
                    try:
                        side["load"], side["stroke"] = self.sampler.read_once(key)[:2]
                    except Exception:
                        if "NI card" not in snapshot["missing"]:
                            snapshot["missing"].append("NI card")
                elif lc.is_open:
                    try:
                        side["load"] = lc.read()[2]
                    except Exception:
                        pass
                else:
                    snapshot["missing"].append(lc.name.split(" (")[0])
                snapshot["sides"].append(side)
            if self.plc.is_open:
                self._read_sensor_lamps(snapshot["sides"], snapshot["common"])
        finally:
            self._poll_snapshot = snapshot     # the worker never touches Tk: _poll applies it
            self._polling = False

    def _lamp_backend(self):
        """Read-only view of the P inputs through machine_profile.mapping (bit_read area, FC02)."""
        if getattr(self, "_lamp_be", None) is None:
            mapping = make_mapping(self.settings["test"]["machine_profile"].get("mapping"))
            self._lamp_be = ModbusPlcBackend(self.plc, mapping, allow_writes=False)
        return self._lamp_be

    def _read_sensor_lamps(self, sides, common=None):
        """All lamps (both cables + machine row) in as few Modbus reads as the mapping allows
        (worker thread). Each value goes into side["lamps"] or `common`."""
        try:
            wanted = []        # (target dict, name, address)
            for (key, _t, _s), side in zip(self.SIDES, sides):
                cfg = self.settings["test"][key]
                for name, setting in SENSOR_LAMPS.items():
                    addr = str(cfg.get(setting, "")).strip().upper()
                    if addr:
                        wanted.append((side["lamps"], name, addr))
            if common is not None:
                for name, addr in (self.settings["test"].get("machine_lamps") or {}).items():
                    addr = str(addr or "").strip().upper()
                    if addr:
                        wanted.append((common, name, addr))
            if not wanted:
                return
            bits = self._lamp_backend().read_bits(sorted({a for _t, _n, a in wanted}))
            for target, name, addr in wanted:
                target[name] = bool(bits[addr])
        except Exception as exc:
            if str(exc) != getattr(self, "_lamp_error", None):
                _ui.warning(f"sensor lamps not read: {exc}")
            self._lamp_error = str(exc)
        else:
            self._lamp_error = None

    def _apply(self, snap):
        if not self._alive:
            return
        self._last_poll = snap
        for i, side in enumerate(snap["sides"]):
            if not self.shared and not side.get("capturing"):   # shared: the PLC monitor owns them
                self.panels[i].set_live(load=side["load"], stroke=side.get("stroke"))
            for name, (cv, dot) in self.lamps[i].items():
                cv.itemconfig(dot, fill=LAMP_ON if side["lamps"].get(name) else LAMP_OFF)
        for name, (cv, dot) in getattr(self, "machine_lamps", {}).items():
            cv.itemconfig(dot, fill=LAMP_ON if snap.get("common", {}).get(name) else LAMP_OFF)
        if snap.get("common"):
            self._check_start_button(snap["common"])
        if self.manual_shown():
            latest = getattr(self.sampler, "latest", None) or {}
            strokes = {k: v[1] for k, v in latest.items() if isinstance(v, (tuple, list)) and len(v) > 1}
            self.manual.update_view(snap["sides"], self._pc_snap, strokes)
        if time.monotonic() < self._hold_until:
            return   # keep the last action's message on screen for a moment
        if snap["missing"]:
            self.status.config(text="Not connected: " + ", ".join(snap["missing"]), fg=theme.FAIL)
        else:
            self.status.config(text="Ready", fg=theme.PASS)
