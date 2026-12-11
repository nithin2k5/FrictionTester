"""Test controller for the PRINTING PROGRAM OLD profile (plc.pdf).

One background thread owns everything that talks to the PLC: it polls the
interface block, runs the axis handshakes (axis_ops), executes each cable
routine, coordinates the AT/MT part flow and transfers/verifies parameters.
The Tk thread only submits commands and reads `events`.

Cable routine: fixture checks (configured) -> home if needed (configured) ->
verified measurement-start positioning -> PULL / PUSH strokes (acquisition
armed before each request, window closed at completion) -> back to origin ->
evaluation. On the model's positions: HOME (P2) -> P1 -> P3 -> P1 -> HOME (P2).

Back to origin: the PLC's HOME request is a driver origin search (the axis runs
to the far end to find the home sensor), and the program has no PC command to
position on the origin. So the routine sets that axis' Measurement start to 0
(D02018 / D02118 = origin D02000 / D02100), runs the measurement-start
positioning (straight to origin) and writes the real value back, each write
confirmed by the echo + params_settle. A routine that ends before the restore
leaves the parameters "pending": they are written again once both axes are idle.

Part flow (application requirement - the PDF does not define barcodes):
  AT: RUN -> SELECT label -> SELECT routine -> SHIFT label -> SHIFT routine -> one part
  MT: RUN -> one label -> both routines together (only when mt_parallel_verified)
Each part is frozen at RUN (model, type, conditions, parameters, rules) and
carries a run token; anything from an older token is ignored. A part ends
exactly once as OK, NG (counted), INCOMPLETE or ABORTED (saved with reasons,
not counted). Faults latch: RUN is refused until the operator acknowledges
with STOP while the machine is idle.
"""

import datetime
import math
import queue
import threading
import time

from . import pc_profile as pp
from .axis_ops import OpBlocked, make_op
from .modbus_errors import ModbusRequestError, PlcExceptionResponse, PlcNoResponse, PlcNotOpen
from .modbus_map import MappingError
from .pc_link import WriteBlocked, validate_params

# Link health, from the last poll/attach. Only "ok" carries usable machine status.
LINK_STATES = {
    "ok": "PLC status fresh",
    "starting": "PLC not polled yet",
    "port_closed": "PLC port not open",
    "no_response": "PLC not responding",
    "map_invalid": "PLC responding, but the PC-interface registers are not readable",
    "config": "Modbus area mapping does not reach the PC-interface registers",
    "error": "PLC read failed",
}


def classify_link_error(exc):
    """LINK_STATES key for an exception raised by a poll or attach."""
    if isinstance(exc, PlcNotOpen):
        return "port_closed"
    if isinstance(exc, PlcNoResponse):
        return "no_response"
    if isinstance(exc, PlcExceptionResponse):
        return "map_invalid"
    if isinstance(exc, (MappingError, ModbusRequestError)):
        return "config"
    return "error"

ORIGIN = 1_000_000            # D02000 / D02100 initial value [p1]
RESULT_HOLD_S = 2.0           # s the SHIFT result stays on screen before the part is logged and reset
STOP_TEXT = ("Application sequence cancelled. Machine stop NOT confirmed - this PLC program has no PC stop "
             "command and no verified abort procedure; a stroke that has started finishes by itself. Use the "
             "machine's emergency stop to stop motion.")


# ------------------------------------------------------------------ evaluation
def _interp(points, pos):
    """Linear interpolation of load at stroke `pos` from (stroke, load) points
    sorted by stroke; None if pos is outside the covered stroke range."""
    pts = sorted(points)
    for (s0, l0), (s1, l1) in zip(pts, pts[1:]):
        if s0 <= pos <= s1:
            return l0 if s1 == s0 else l0 + (l1 - l0) * (pos - s0) / (s1 - s0)
    return None


CAPTURE_FRACTION = 0.9   # the outer capture points lie at 90 % of each half stroke


def capture_positions(stroke, positions=None):
    """The stroke positions where PULL1-3 / PUSH1-3 are read, on the graph's axis (the
    stroke runs -stroke/2 .. +stroke/2): the model's Position 1-3 when it has them, or
    -(stroke/2 x 90 %), 0, +(stroke/2 x 90 %) when it has none (22 mm -> -9.9 / 0 / +9.9).
    Empty when neither is available."""
    given = [p for p in positions or [] if p is not None]
    if given:
        return given
    if not stroke or stroke <= 0:
        return []
    p = round(stroke / 2 * CAPTURE_FRACTION, 3)
    return [-p, 0.0, p]


def centre_lvdt(pull, push, half):
    """LVDT readings of a PULL and its PUSH -> the centred stroke axis: the PULL start is
    -half and the pull direction is positive, whatever the LVDT's zero and polarity.
    A PUSH without its PULL starts at +half and runs negative. Returns (pull_x, push_x)."""
    if pull:
        ref, start = pull[0], -half
        sign = -1.0 if pull[-1] < ref else 1.0
    elif push:
        ref, start = push[0], half
        sign = -1.0 if push[-1] > ref else 1.0
    else:
        return [], []
    return tuple([round(start + sign * (v - ref), 3) for v in raw] for raw in (pull, push))


def within_stroke(xs, ys, half):
    """Graph points (xs, ys) inside the stroke, -half..+half on the centred axis.

    The PLC moves the PULL target D00490 (1 mm) past the Stroke while M0700F is OFF
    (PULL target = start + Stroke x 100 + D00490), so a 30 mm Stroke physically runs
    -15 -> +16. The graph shows the Stroke alone: points past either end are left out,
    every point that stays is at its real position, and where the trace crosses -half or
    +half a point is put exactly on it (the load interpolated), so the trace reaches the
    end instead of stopping at the last point inside. Judging (stroke_points) is not
    cut - it reads the full trace. Returns (xs, ys)."""
    inside = lambda x: -half - 1e-6 <= x <= half + 1e-6
    out_x, out_y = [], []
    for i, (x, y) in enumerate(zip(xs, ys)):
        if i and inside(x) != inside(xs[i - 1]):
            x0, y0 = xs[i - 1], ys[i - 1]
            edge = half if max(x, x0) > half else -half
            if abs(x0 - edge) > 1e-6 and abs(x - edge) > 1e-6:     # not already a point on the edge
                f = (edge - x0) / (x - x0)
                out_x.append(edge)
                out_y.append(y0 + f * (y - y0))
        if inside(x):
            out_x.append(x)
            out_y.append(y)
    return out_x, out_y


def lvdt_summary(samples, settle_s=0.3):
    """One stroke's LVDT readings for the event log, or None without any: first / last
    reading, travel, and how far it still moved in the last `settle_s` of the capture
    (the axis still moving when the capture ended, vs. a settled LVDT that reads short)."""
    pts = [(s[0], s[2]) for s in samples or [] if len(s) > 2 and s[2] is not None]
    if not pts:
        return None
    t_end = pts[-1][0]
    tail = [v for t, v in pts if t >= t_end - settle_s]
    vals = [v for _t, v in pts]
    return (f"LVDT {pts[0][1]:.2f} -> {pts[-1][1]:.2f} mm, travel {abs(pts[-1][1] - pts[0][1]):.2f} mm "
            f"(range {max(vals) - min(vals):.2f}), moved {max(tail) - min(tail):.2f} mm in the last "
            f"{settle_s:g} s, {len(pts)} samples over {t_end - pts[0][0]:.2f} s")


def join_at_turn(pull, push, half, close=False):
    """Connect a PULL trace to its PUSH at the turn (+half), like one continuous LabVIEW
    trace: the PULL runs on to +half at its last load and the PUSH starts there, from the
    PULL's end load to its own first load. With `close` (the PUSH has ended) the loop is
    closed at -half too: the PUSH runs on to -half at its last load and ends at the PULL's
    first load. pull / push are (xs, ys) already cut to the stroke; only joined once the
    PUSH has points. Returns (pull, push)."""
    (px, py), (qx, qy) = pull, push
    if not (px and py and qx and qy):
        return pull, push
    px, py = list(px), list(py)
    if px[-1] < half:
        px.append(half)
        py.append(py[-1])
    head_x, head_y = [half], [py[-1]]
    if qx[0] < half:
        head_x.append(half)
        head_y.append(qy[0])
    qx, qy = head_x + list(qx), head_y + list(qy)
    if close:
        if qx[-1] > -half:
            qx.append(-half)
            qy.append(qy[-1])
        if px[0] <= -half + 1e-6:                     # the PULL starts at -half: end the PUSH on it
            qx.append(-half)
            qy.append(py[0])
    return (px, py), (qx, qy)


TRACE_COLOR = {"pull": "#1565c0", "push": "#d84315"}   # PULL / PUSH trace colours (graphs, spikes)
GRAPH_PER_MM = 1.5       # graph points per mm of stroke: each is the mean of its samples


def bin_samples(samples, per_mm=GRAPH_PER_MM):
    """(lvdt, load) samples -> [(lvdt, load)]: one point per 1/per_mm mm bin of the LVDT
    reading, in the order the bins were first reached, the mean of the bin's samples
    (the same smoothing the Test Console graph draws). The list ends at the last
    sample's position with the last bin's mean load: a bin's mean position lies short
    of where the stroke really ended, a single sample's load is noise."""
    bins, out = {}, []
    for stroke, load in samples:
        key = math.floor(stroke * per_mm)
        if key not in bins:
            bins[key] = len(out)
            out.append([stroke, load, 1])
        else:
            p = out[bins[key]]
            p[2] += 1
            p[0] += (stroke - p[0]) / p[2]
            p[1] += (load - p[1]) / p[2]
    points = [(s, l) for s, l, _n in out]
    if len(samples) > 1 and samples[-1][0] != points[-1][0]:
        points.append((samples[-1][0], points[-1][1]))
    return points


def graph_curve(pull, push, stroke, per_mm=GRAPH_PER_MM):
    """The Load-Stroke graph of one PULL / PUSH as the Test Console draws it, for storing
    with the result: samples [(t, load, lvdt), ...] -> {"pull": [[x, load]], "push": [...]}
    on the centred stroke axis (centre_lvdt), GRAPH_PER_MM averaged points per mm, cut
    to the Stroke (within_stroke). Without a Stroke condition the LVDT readings are kept
    as read; samples without an LVDT reading are left out."""
    raw = {d: bin_samples([(s[2], s[1]) for s in samples or [] if s[1] is not None and s[2] is not None], per_mm)
           for d, samples in (("pull", pull), ("push", push))}
    out = {}
    if stroke:
        xs = centre_lvdt([p[0] for p in raw["pull"]], [p[0] for p in raw["push"]], stroke / 2)
        for d, x_d in zip(("pull", "push"), xs):
            out[d] = within_stroke(x_d, [p[1] for p in raw[d]], stroke / 2)
        out["pull"], out["push"] = join_at_turn(out["pull"], out["push"], stroke / 2, close=True)
    else:
        out = {d: ([p[0] for p in raw[d]], [p[1] for p in raw[d]]) for d in ("pull", "push")}
    return {d: [[round(x, 3), round(y, 4)] for x, y in zip(*out[d])] for d in ("pull", "push")}


def spike_peaks(series, limit):
    """Spikes: each excursion of a trace past the spike limit (|load| > limit, so a PUSH
    below zero is checked against -limit), as (name, x, load) at its peak. A trace that
    goes past the limit and comes back counts once however long it stays past it.
    series: [(name, xs, loads), ...]. No limit (None / 0) = no spikes."""
    if not limit:
        return []
    limit = abs(limit)
    out = []
    for name, xs, ys in series:
        peak = None
        for x, y in zip(xs, ys):
            if y is not None and abs(y) > limit:
                if peak is None or abs(y) > abs(peak[2]):
                    peak = (name, x, y)
            elif peak is not None:
                out.append(peak)
                peak = None
        if peak is not None:
            out.append(peak)
    return out


def curve_spikes(curve, limit):
    """Spikes of a stored graph ({"pull": [[x, load]], "push": [...]}) as
    [{"dir": "pull", "x": mm, "load": kgf, "color": "#1565c0"}, ...] - the points the graph
    marks, each with the colour of its trace (TRACE_COLOR)."""
    series = [(d, [p[0] for p in curve.get(d) or []], [p[1] for p in curve.get(d) or []])
              for d in ("pull", "push")]
    return [{"dir": d, "x": x, "load": y, "color": TRACE_COLOR[d]} for d, x, y in spike_peaks(series, limit)]


def lvdt_follows(readings, expected):
    """True when the LVDT readings moved at least half of the travel the axis was
    commanded (`expected`, mm). False = the LVDT does not follow the axis: not wired,
    wrong NI channel, or not scaled to mm."""
    return bool(readings) and max(readings) - min(readings) >= 0.5 * expected


def stroke_points(pull, push, stroke):
    """Samples [(t, load, lvdt), ...] of one PULL / PUSH -> ({"pull": [(x, load)],
    "push": [...]}, source, problem) on the centred stroke axis. The LVDT is the only
    stroke source: source "lvdt" and problem None when it was read and followed the
    stroke; otherwise no points, source None and the reason (no LVDT reading, or the
    reading did not follow the axis: not wired, wrong NI channel, not scaled to mm).

    The axis is centred on every LVDT reading, also those taken while the load cell gave
    no reading: the stroke start is the first LVDT reading (axis at rest), not the first
    one that came with a load - a late first load (L2 in stream mode) would otherwise
    shift the axis and leave an outer position "not covered". Only samples with a load
    reading become points; no load is filled in."""
    lv = {"pull": [s for s in pull if s[2] is not None], "push": [s for s in push if s[2] is not None]}
    none = {"pull": [], "push": []}
    if not (lv["pull"] or lv["push"]):
        return none, None, "no LVDT reading"
    moved = [s[2] for s in (lv["pull"] or lv["push"])]
    if not lvdt_follows(moved, stroke):
        return none, None, (f"the LVDT reading moved only {max(moved) - min(moved):.2f} of "
                            f"{stroke:g} mm")
    xs = centre_lvdt([s[2] for s in lv["pull"]], [s[2] for s in lv["push"]], stroke / 2)
    return ({d: [(xi, s[1]) for xi, s in zip(x, lv[d]) if s[1] is not None]
             for d, x in zip(("pull", "push"), xs)}, "lvdt", None)


def evaluate_axis(strokes, cond, mcfg):
    """strokes: [{"pull": [(t, load, stroke)], "push": [...]}, ...].

    Rules (machine_profile.measurement), all required - none is chosen silently:
      judge:        "peak"      PULL / PUSH = largest-magnitude load of the last stroke
                    "strokes"   PULL1-3 / PUSH1-3 = peak of strokes 1-3 (repeated strokes)
                    "positions" PULL1-3 / PUSH1-3 = load of the last stroke at the model's
                                Position 1-3, or at -(stroke/2 x 90 %), 0, +(stroke/2 x 90 %) when
                                the model has none (capture_positions), linear interpolation
                                on the centred
                                stroke axis of the graph (stroke_points: the LVDT; no
                                LVDT stroke = INCOMPLETE)
      force_sign:   "absolute" (compare |load|) or "signed" (compare load as delivered)
      limit_bounds: "inclusive" (min <= v <= max) or "exclusive" (min < v < max)
      min_samples:  valid samples needed per stroke direction
    Val = the mean of all PULL and PUSH values (after force_sign). The verdict judges Val
    alone: OK when Val is within the LOAD limits, NG when it is outside, or INCOMPLETE
    (rule not configured, limits missing, too few or invalid samples, position not
    covered - every value is needed for Val).
    """
    judge, sign, bounds = mcfg.get("judge") or "", mcfg.get("force_sign") or "", mcfg.get("limit_bounds") or ""
    min_n = int(mcfg.get("min_samples", 3) or 1)
    lo, hi = cond.get("load_min"), cond.get("load_max")
    incomplete, ng = [], []
    positions, stroke_source = [], None
    if judge not in ("peak", "strokes", "positions"):
        incomplete.append("measurement.judge is not configured")
    if sign not in ("absolute", "signed"):
        incomplete.append("measurement.force_sign is not configured")
    if bounds not in ("inclusive", "exclusive"):
        incomplete.append("measurement.limit_bounds is not configured")
    if lo is None or hi is None:
        incomplete.append("LOAD limits are not set")
    f = abs if sign == "absolute" else (lambda v: v)

    def valid(samples):
        return [s for s in samples or [] if s[1] is not None]

    peaks = {"pull": [], "push": []}
    for i, s in enumerate(strokes):
        for d in ("pull", "push"):
            v = valid(s.get(d))
            if len(v) < min_n:
                incomplete.append(f"{d.upper()} stroke {i + 1}: {len(v)} valid samples (< {min_n})")
                peaks[d].append(None)
            else:
                peaks[d].append(f(max((x[1] for x in v), key=abs)))
    values = {"pull": [None], "push": [None]}
    if judge == "peak":
        values = {d: [peaks[d][-1] if peaks[d] else None] for d in values}
    elif judge == "strokes":
        values = {d: peaks[d][:3] for d in values}
    elif judge == "positions":
        if not cond.get("stroke"):
            incomplete.append("judge = positions but the Stroke condition is empty")
        else:
            positions = capture_positions(cond["stroke"], cond.get("positions"))
            if not positions:
                incomplete.append("judge = positions but the model has no Position 1-3 and the Stroke "
                                  "is not above 0 mm")
        last = strokes[-1] if strokes else {}
        points, no_stroke = {"pull": [], "push": []}, None
        if positions:
            points, stroke_source, no_stroke = stroke_points(last.get("pull") or [], last.get("push") or [],
                                                             cond["stroke"])
        for d in values:
            pts = points[d]
            if positions and len(pts) < min_n:
                incomplete.append(f"{d.upper()}: no stroke data for positional sampling"
                                  + (f" ({no_stroke})" if no_stroke else ""))
            vals = []
            for p in positions:
                v = _interp(pts, p) if len(pts) >= 2 else None
                if v is None and len(pts) >= min_n:
                    incomplete.append(f"{d.upper()}: position {p:g} mm not covered by the stroke data "
                                      f"({min(x for x, _ in pts):.1f} .. {max(x for x, _ in pts):.1f} mm, "
                                      f"{stroke_source})")
                vals.append(None if v is None else f(v))
            values[d] = vals or [None]
    for d in values:
        for i, v in enumerate(values[d]):
            tag = f"{d.upper()}{i + 1 if len(values[d]) > 1 else ''}"
            if v is None and not incomplete:
                incomplete.append(f"{tag}: no value")
    all_vals = [v for d in values for v in values[d] if v is not None]
    val = sum(all_vals) / len(all_vals) if all_vals else None
    if not incomplete and val is not None and lo is not None and hi is not None and bounds:
        inside = lo <= val <= hi if bounds == "inclusive" else lo < val < hi
        if not inside:
            ng.append(f"Val {val:.3f} outside {lo}..{hi} ({bounds})")
    verdict = "INCOMPLETE" if incomplete else ("NG" if ng else "OK")
    # The stored graph is the one the Test Console drew: its graph samples (the NI card load
    # with graph_force = "daq"), else the result samples
    drawn = (strokes[-1].get("graph") or {}) if strokes else {}
    gsrc = {d: drawn.get(d) or (strokes[-1].get(d) if strokes else None) for d in ("pull", "push")}
    curve = dict(graph_curve(gsrc["pull"], gsrc["push"], cond.get("stroke"))
                 if strokes else {"pull": [], "push": []},
                 stroke=cond.get("stroke"), positions=positions, limits=[lo, hi])
    # Spikes on the drawn graph past the cable's Spike limit (Test Console): logged, not judged
    spike_limit = abs(cond["spike_limit"]) if cond.get("spike_limit") else None
    spikes = curve_spikes(curve, spike_limit)
    curve.update(spike_limit=spike_limit, spikes=spikes)
    graph = {}
    for d in ("pull", "push"):
        pts = valid(strokes[-1].get(d)) if strokes else []
        step = max(1, len(pts) // 200)
        t0 = pts[0][0] if pts else 0
        graph[d] = [(round(x[0] - t0, 4), x[1], x[2]) for x in pts[::step]]
    return {
        "ok": verdict == "OK", "verdict": verdict,
        "judge": judge, "positions": positions, "stroke_source": stroke_source, "force_sign": sign, "limit_bounds": bounds, "min_samples": min_n,
        "pull": values["pull"], "push": values["push"],
        "max": max(all_vals, key=abs, default=None),
        "val": val,                    # mean of the PULL and PUSH values: what the verdict judges
        "sample_counts": {d: sum(len(valid(s.get(d))) for s in strokes) for d in ("pull", "push")},
        "invalid_counts": {d: sum(len(s.get(d) or []) - len(valid(s.get(d))) for s in strokes)
                           for d in ("pull", "push")},
        "problems": incomplete + ng,
        "limits": [lo, hi],
        "graph": graph,
        "spike_limit": spike_limit,
        "spike_count": None if spike_limit is None else len(spikes),
        "spikes": spikes,
        # the drawn Load-Stroke graph of the last stroke, stored in TBL_TEST_GRAPHS (Report page)
        "curve": curve,
    }


def derived_targets(values, m0700f_on):
    """PLC targets the ladder derives from a parameter set [p20-22] (for validation
    only - the app never applies D00490 itself)."""
    d00490 = 0 if m0700f_on else 100
    out = {}
    for axis in pp.AXES:
        v = {k: values[pp.param_index(axis, k)] for k in pp.PARAM_KEYS}
        start = ORIGIN - v["meas_start"] * 10
        out[axis] = {"start": start, "pull": start + v["pull_travel"] * 100 + d00490,
                     "left_limit": ORIGIN + v["limit_left"] * 100, "right_limit": ORIGIN - v["limit_right"] * 100}
    return out


def target_problems(targets):
    probs = []
    for axis, t in targets.items():
        if not t["right_limit"] <= t["start"] <= t["pull"] <= t["left_limit"]:
            probs.append(f"{pp.AXIS_NAME[axis]}: targets outside the limits (right {t['right_limit']} <= start "
                         f"{t['start']} <= PULL {t['pull']} <= left {t['left_limit']} required)")
    return probs


# ------------------------------------------------------------------ one cable routine
class CableRoutine:
    def __init__(self, axis, test_id, cond, mcfg, sampler, ctl):
        self.axis, self.test_id, self.cond, self.mcfg, self.sampler, self.ctl = axis, test_id, cond, mcfg, sampler, ctl
        self.plan = None
        self.step = 0
        self.op = None
        self.capture = None
        self.defer_since = None         # waiting for a fresh poll before the next request
        self.reading_since = None       # waiting for the capture's first load / LVDT reading
        self.read_errors = set()        # why force reads failed during this routine
        self.strokes = []
        self.evidence = []
        self.result = None
        self.state = "ready"
        self.meta = sampler.describe(axis) if hasattr(sampler, "describe") else {}

    def build_plan(self, snap):
        st = lambda n: snap.st(self.axis, n)
        checks = (self.ctl.cfg.get("fixture_checks") or {}).get(self.axis) or []
        for name in checks:
            if st(name) is not True:
                raise OpBlocked(f"{pp.AXIS_NAME[self.axis]}: fixture check '{name}' is not ON")
        if not checks:
            self.evidence.append("fixture checks not configured")
        plan = []
        home = self.ctl.cfg.get("home_before_test", "if_not_referenced")
        if home == "always" or (home == "if_not_referenced" and st("origin_complete") is not True):
            plan.append("home")
        observable = snap.meas_step(self.axis) is not None
        if not observable and not plan and st("at_meas_start") and st("pos_complete"):
            self.evidence.append("already on the measurement-start compare and in position; sequence not "
                                 "observable - no positioning requested")
        else:
            plan.append("meas_start")
        n = max(1, int(self.mcfg.get("strokes_per_test", 1)))
        # HOME (P2) -> P1 (measurement start) -> P3 (PULL) -> P1 (PUSH) -> HOME (P2).
        # Back to origin by positioning, not by HOME (an origin search) - see the module doc.
        # With Measurement start 0, P1 is the origin already.
        back = [] if self.ctl.start_value(self.axis) == 0 else ["zero_start", "to_origin", "restore_start"]
        self.plan = plan + ["pull", "push"] * n + back

    def close_capture(self):
        if self.capture is None:
            return None
        cap = self.capture
        samples = self.sampler.stop(cap)
        self.capture = None
        # what the Test Console graph drew (the NI card load when graph_force = "daq"): the
        # stored Report graph is built from these, not from the result samples
        self.last_graph = list(getattr(cap, "graph", None) or [])
        if getattr(cap, "last_error", None):
            self.read_errors.add(f"{cap.kind.upper()} read error: {cap.last_error}")
        return samples

    def stroke_done(self, kind, samples):
        graph = getattr(self, "last_graph", None) or []
        if kind == "pull":
            self.strokes.append({"pull": samples or [], "push": [], "graph": {"pull": graph, "push": []}})
        else:
            if not self.strokes:
                self.strokes.append({"pull": [], "push": [], "graph": {"pull": [], "push": []}})
            self.strokes[-1]["push"] = samples or []
            self.strokes[-1].setdefault("graph", {"pull": [], "push": []})["push"] = graph


# ------------------------------------------------------------------ controller
class PcController:
    def __init__(self, link, cfg, log, sampler, interval=0.1, clock=time.monotonic, skip_scan=False):
        self.link, self.cfg, self.log, self.sampler = link, cfg, log, sampler
        self.interval, self.clock, self.skip_scan = interval, clock, skip_scan
        self.timeouts = cfg.get("timeouts") or {}
        # "internal_flags", "position_fallback", or "auto": the PLC's completion flags when
        # native M reads are verified, otherwise target compare + in-position
        self.completion = cfg.get("stroke_completion", "internal_flags")
        self.events = queue.Queue()
        self.commands = queue.Queue()
        self.connected = False
        self.link_error = None          # why the last read/attach failed (None = fine)
        self.link_state = "starting"    # LINK_STATES key
        self.snap = None
        self.stale = []
        self.pending_release = set()
        self.manual = {}
        self.jogs = {}                  # axis -> {"op", "bit", "last"}: PC jog bits the app holds
        self.routines = {}
        self.flow = "idle"
        self.part = None
        self.fault = None
        self.stop_state = ""
        self.deferred_params = None
        # Home both axes once, on the first good status read after the Test Console opens
        self.home_on_open = bool(cfg.get("home_on_open", False))
        # The Test Console was reopened from another page (not the app's first open): the
        # automatic home skips the axes already at origin
        self.open_home_only_away = bool(cfg.get("open_home_only_away", False))
        # Before that home the operator must confirm the cables are removed: the axes wait
        # ("open_home", "confirm", [axes]) until the UI sends ("open_home_ok",).
        # open_home_confirm = the axes waiting for that OK (empty = none).
        self.confirm_home_on_open = bool(cfg.get("confirm_home_on_open", False))
        self.open_home_confirm = []
        # After the PLC link drops and returns (power cut): home the axes that are not at origin.
        # recover_home = the time the link came back while that check is still due (None = not due).
        self.home_on_reconnect = bool(cfg.get("home_on_reconnect", False))
        self.recover_home = None
        # Closing hands the servo off (M0700F ON, enables OFF) so the axes move freely by hand;
        # connecting hands it back to the PLC's automatic branch. connected_at: last attach time.
        self.servo_off_on_close = bool(cfg.get("servo_off_on_close", False))
        self.connected_at = None
        self._recover_waiting = None    # last "waiting for ..." reason reported (once each)
        self.pending_run = None         # RUN waiting for both axes to reach origin
        # Auto-arm (the Test Console sends ("arm", info) while a model and target are set): when
        # idle - open homing done, no fault, no operation - the flow waits for the SELECT label,
        # then the SHIFT label, and the part starts by itself. scans: box -> (label, trace).
        self.arm_info = None
        self.scans = {}
        self._arm_blocked = None        # why the flow is not armed (reported once per reason)
        # Axes still homing from the automatic home on open, and the end message of each that
        # finished: the UI blocks the console between the "open_home" start and end events.
        self.open_homing, self._open_home_done = set(), []
        self.params = {"state": "not_confirmed", "values": None, "model": None, "message": "no model loaded"}
        # Back to origin (module doc): axes whose Measurement start is 0 in the PLC right now,
        # and the write of such a change still waiting for its echo (None = none).
        self.origin_zeroed = set()
        self.swap = None
        self._seq = 0
        self._stop = threading.Event()
        self._thread = None

    # ============================================================ public
    def submit(self, *cmd):
        self.commands.put(cmd)

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop_thread(self):
        self._stop.set()

    def busy(self):
        return (bool(self.routines) or bool(self.manual) or bool(self.jogs)
                or self.flow not in ("idle", "scan_both") or self.pending_run is not None)

    @property
    def tests(self):                  # kept for callers of the first version
        return self.routines

    # ============================================================ loop
    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                self.log.log("ERROR", f"controller: {exc!r}")
                self._latch(f"controller error: {exc}")
            self._stop.wait(self.interval)
        self._release_everything("application closing")
        # The PLC has no PC watchdog: a jog bit left ON keeps the axis jogging after the
        # app is gone. Clear every jog bit actually ON in the PLC, not only the ones held here.
        try:
            cleared = self.link.clear_all_jogs("application closing: jog release")
            if cleared:
                self.log.log("JOG", "released on close",
                             bits=",".join(pp.m_address(700, i, n) for i, n in cleared))
        except Exception as exc:
            self.log.log("RELEASE-FAIL", f"application closing: jogs: {exc}")
        if self.servo_off_on_close:
            try:
                self.link.set_bits_fresh(pp.SERVO_FREE, "application closing: servo OFF (M0700F ON, M07007/M0700B OFF)")
                self.log.log("SERVO", "OFF on close - axes free to move by hand")
            except Exception as exc:
                self.log.log("RELEASE-FAIL", f"application closing: servo off: {exc}")

    def _emit(self, kind, *data):
        self.events.put((kind,) + data)

    def _msg(self, text, level="info"):
        self._emit("message", text, level)

    def _latch(self, reason):
        if self.fault is None:
            self.fault = reason
            self.log.log("FAULT", reason)
            self._emit("fault", reason)

    def poll_once(self):
        now = self.clock()
        while True:
            try:
                cmd = self.commands.get_nowait()
            except queue.Empty:
                break
            self._handle(cmd, now)
        try:
            snap = self.link.read(now)
        except Exception as exc:
            snap = None
            if self.connected:
                self.log.log("DISCONNECT", str(exc))
            self._link_failed(exc, "status read")
        self._connection(snap, now)
        self.snap = snap
        if self.home_on_open and self.connected and snap is not None:
            self._home_on_open(now)
        if self.recover_home is not None and self.connected and snap is not None:
            self._home_after_link_loss(snap, now)
        self._check_jogs(now)
        self._check_params(snap, now)
        self._check_swap(snap, now)
        for axis, op in list(self.manual.items()):
            self._apply(op.observe(snap, now), op)
            if op.result:
                self._op_ended(op)
                del self.manual[axis]
                self._msg(op.message, "pass" if op.result == "done" else "fail")
                if op.result == "failed" and op.kind != "alarm_reset":
                    self._latch(op.message)
                if axis in self.open_homing:
                    self._open_home_finished(axis, op.result == "done", op.message)
        if self.pending_run is not None and not self.manual:
            self._start_pending_run(now)
        self._check_arm()
        for r in list(self.routines.values()):
            self._advance(r, snap, now)
        self._advance_flow(now)
        self._emit("snapshot", snap, self.status_summary())

    # ------------------------------------------------------------ connection
    def _connection(self, snap, now):
        if snap is None:
            if self.connected:
                for axis, held in list(self.jogs.items()):      # cannot write now: drop on return
                    self.pending_release.add(held["bit"])
                    self.log.log("JOG", f"{pp.AXIS_NAME[axis]} link lost while jogging - released on reconnection")
                if self.jogs:
                    self._msg("PLC connection lost while jogging - the PLC keeps jogging until a soft limit or "
                              "until the link returns (the bit is released then)", "fail")
                self.jogs.clear()
                self.connected = False
                self.link.words = None
                if self.home_on_reconnect:
                    self.recover_home = "lost"           # checked when the link returns
                    self._recover_waiting = None
                if self.busy():
                    self._latch("PLC connection lost during operation - machine state unknown")
                self._msg("PLC connection lost - running operations are not confirmed and will not be "
                          "re-sent; the machine is not assumed stopped", "fail")
            return
        if not self.connected:
            try:
                stale = self.link.attach()
            except Exception as exc:
                self._link_failed(exc, f"command-word read {pp.CMD_WORDS[0]}-{pp.CMD_WORDS[-1]}")
                return
            self.connected = True
            self.connected_at = now
            self._servo_back_to_plc()
            if self.link_error:
                self.log.log("LINK-OK", "PLC reads work again", was=self.link_error)
            self.link_error = None
            ours = [s for s in stale if pp.MOTION_BITS[s] in self.pending_release]
            self.stale = [s for s in stale if s not in ours]
            if self.stale:
                names = ", ".join(pp.command_name(a, o) for a, o in self.stale)
                self._msg(f"PC request bits are ON in the PLC: {names}. They are not re-sent; inspect the machine "
                          "and press STOP to release them.", "fail")
            self.log.log("CONNECT", "", stale=len(self.stale), pending_release=len(self.pending_release))
            if self.link.internal_mode == "auto" and not self.link.internal_enabled:
                try:
                    ok, detail = self.link.verify_internal()
                except Exception as exc:
                    ok, detail = False, f"bit read failed: {exc}"
                self.log.log("M-READ", detail, ok=ok)
                self._msg(f"M-area reads verified ({detail}) - stroke end from the PLC's completion flags"
                          if ok else f"M-area reads not usable: {detail} - stroke end from "
                          f"{self._completion()}", "pass" if ok else "busy")
        self.link_state = "ok"
        if self.pending_release and self.link.words is not None:
            try:
                self.link.set_bits({b: False for b in self.pending_release}, "release after failed/cancelled op")
                self.pending_release.clear()
            except WriteBlocked:
                self.pending_release.clear()
            except Exception as exc:
                self.log.log("RELEASE-FAIL", str(exc))

    def _link_failed(self, exc, what):
        state = classify_link_error(exc)
        why = f"{what}: {exc}"
        if why != self.link_error:                # log each new reason once, not every poll
            self.log.log("LINK-FAIL", why, state=state)
        self.link_state, self.link_error = state, why

    def _not_connected(self):
        label = LINK_STATES.get(self.link_state, "PLC not connected")
        return f"{label} - {self.link_error}" if self.link_error else label

    def _status_age(self):
        return None if self.snap is None else max(0.0, self.clock() - self.snap.time)

    def _apply(self, changes, op):
        if not changes:
            return
        try:
            self.link.set_bits(changes, op.name)
        except Exception as exc:
            self.pending_release.update(k for k, v in changes.items() if not v)
            if not op.result:
                op.result, op.message = "failed", f"{op.name}: command write failed ({exc})"
                op.measure_end = True
            self.log.log("WRITE-FAIL", f"{op.name}: {exc}")

    def _op_ended(self, op):
        if op.needs_release:
            self.pending_release.add((op.idx, op.n))

    def _can_move(self):
        # Link/register problems first: they are the root cause, and enabling
        # writes would not get past them.
        if not self.connected or self.snap is None:
            return self._not_connected()
        age = self._status_age()
        if age is not None and age > float(self.timeouts.get("freshness", 1.0)):
            return f"PLC status is stale ({age:.1f} s old) - no motion until a fresh poll succeeds"
        blocker = self.link.write_blocker()
        if blocker:
            return blocker
        if self.stale:
            return "PC request bits left ON in the PLC - inspect the machine and press STOP to release them"
        return None

    def _start_op(self, op, now):
        why = self._can_move()
        if why:
            return why
        try:
            changes = op.start(self.snap, now)
        except OpBlocked as exc:
            return str(exc)
        self._apply(changes, op)
        if op.result:
            self._op_ended(op)
            return op.message
        return None

    # ------------------------------------------------------------ parameters
    def _check_params(self, snap, now):
        p = self.params
        if snap is None:
            if p["state"] in ("writing", "settling", "confirmed"):
                p.update(state="not_confirmed", message="connection lost - parameters not confirmed")
                self.log.log("PARAMS", p["message"])
            return
        if p["state"] == "pending" and not self.busy() and all(snap.axis_idle(a) for a in pp.AXES):
            self._write_params(now)
        elif p["state"] == "writing":
            if snap.param_echo == p["values"]:
                p.update(state="settling", t=now, message="echo matches; waiting for the PLC calculations")
            elif now - p["t"] > float(self.timeouts.get("params", 3.0)):
                p.update(state="not_confirmed", message="readback D04007-D04020 did not match in time")
                self.log.log("PARAMS", p["message"], echo=snap.param_echo, sent=p["values"])
                self._msg(f"PLC parameters not confirmed: {p['message']}", "fail")
        elif p["state"] == "settling":
            if snap.param_echo != p["values"]:
                p.update(state="not_confirmed", message="echo changed while settling")
            elif now - p["t"] >= float(self.timeouts.get("params_settle", 0.5)):
                p.update(state="confirmed", message="echo verified (derived targets checked against the ladder "
                                                    "formulas, not read back)")
                self.log.log("PARAMS", "confirmed", model=p["model"])
                self._msg(f"PLC parameters for {p['model']} confirmed by readback", "pass")
        elif (p["state"] == "confirmed" and self.swap is None
              and snap.param_echo != self._start_values(self.origin_zeroed)):
            p.update(state="not_confirmed", message="parameter echo changed in the PLC")
            self.log.log("PARAMS", p["message"], echo=snap.param_echo)
            self._msg("PLC parameters changed in the PLC - not confirmed any more", "fail")

    def _write_params(self, now):
        p = self.params
        try:
            self.link.write_params(p["values"])
        except Exception as exc:
            p.update(state="not_confirmed", message=f"write failed: {exc}")
            self.log.log("PARAMS", p["message"])
            self._msg(f"PLC parameters not confirmed: {exc}", "fail")
            return
        self.origin_zeroed = set()             # the full set holds every real Measurement start
        p.update(state="writing", t=now, message="written, waiting for the echo")

    # ------------------------------------------------------------ back to origin
    def start_value(self, axis):
        """The model's Measurement start of the axis (the words the part runs with)."""
        return self.params["values"][pp.param_index(axis, "meas_start")]

    def _start_values(self, zeroed):
        """The model's parameter words with the Measurement start of the `zeroed` axes set to 0."""
        values = list(self.params["values"] or [])
        for axis in zeroed:
            values[pp.param_index(axis, "meas_start")] = 0
        return values

    def _swap_step(self, r, kind, snap, now):
        """zero_start / restore_start of a cable routine: write the changed Measurement start."""
        zeroed = (self.origin_zeroed | {r.axis}) if kind == "zero_start" else (self.origin_zeroed - {r.axis})
        if zeroed == self.origin_zeroed:
            r.step += 1
            return
        if self.swap is not None or self.params["state"] != "confirmed" or snap is None:
            return                              # wait (another write in flight); the stage timeout applies
        # D04200-D04213 is one write: only while no other axis is moving and both are idle.
        if any(o is not r and o.op is not None for o in self.routines.values()):
            return
        if any(not snap.axis_idle(a) for a in pp.AXES if a == r.axis or a in self.routines):
            return                              # still settling / the other routine is between steps
        busy = [pp.AXIS_NAME[a] for a in pp.AXES if not snap.axis_idle(a)]
        if busy:                                # an axis no routine owns any more (it failed) is not idle
            note = (f"back to origin skipped: {' and '.join(busy)} not idle - the parameter words cannot be "
                    "written" + ("" if kind == "zero_start" else "; they are rewritten once both axes are idle"))
            r.evidence.append(note)
            self._msg(f"{pp.AXIS_NAME[r.axis]} {note}", "busy")
            r.step = len(r.plan)
            return
        what =(f"{pp.AXIS_NAME[r.axis]} Measurement start 0 (target = origin)" if kind == "zero_start"
                else f"{pp.AXIS_NAME[r.axis]} Measurement start restored")
        why = self._can_move()
        values = self._start_values(zeroed)
        if not why:
            try:
                self.link.write_params(values)
            except Exception as exc:
                why = f"write failed: {exc}"
        if why:
            self._swap_failed(r, f"{what} not written: {why}")
            return
        self.swap = {"routine": r, "what": what, "values": values, "zeroed": zeroed, "state": "writing", "t": now}
        r.state = "swapping"

    def _check_swap(self, snap, now):
        s = self.swap
        if s is None:
            owners = {r.axis for r in self.routines.values()}
            if self.origin_zeroed - owners and self.params["state"] == "confirmed":
                # A routine ended (failure / STOP) between TO-ORIGIN and the restore.
                self._params_restore("a routine ended with Measurement start 0 in the PLC")
            return
        r = s["routine"]
        if r is not None and self.routines.get(r.axis) is not r:
            s["routine"] = r = None             # routine gone: finish this write, the restore follows
        if snap is None:
            self._swap_failed(r, f"{s['what']}: connection lost - not confirmed")
        elif s["state"] == "writing":
            if snap.param_echo == s["values"]:
                s.update(state="settling", t=now)
            elif now - s["t"] > float(self.timeouts.get("params", 3.0)):
                self._swap_failed(r, f"{s['what']}: readback D04007-D04020 did not match in time")
        elif snap.param_echo != s["values"]:
            self._swap_failed(r, f"{s['what']}: echo changed while settling")
        elif now - s["t"] >= float(self.timeouts.get("params_settle", 0.5)):
            self.swap = None
            self.origin_zeroed = s["zeroed"]
            self.log.log("PARAMS", s["what"], zeroed=",".join(sorted(s["zeroed"])) or "-")
            if r is not None:
                r.evidence.append(f"{s['what']} (echo verified)")
                r.step += 1
                r.state = "ready"

    def _swap_failed(self, r, message):
        self.swap = None
        self._params_restore(message)
        if r is not None:
            self._fail_routine(r, message)

    def _params_restore(self, why):
        """Write the model's full parameter set again once both axes are idle (_check_params)."""
        self.params.update(state="pending", message=f"rewriting the model's parameters ({why})")
        self.log.log("PARAMS", "restore requested", why=why)

    def _request_params(self, model, values):
        problems = validate_params(values)
        if not problems:
            m0700f = bool(self.snap and self.snap.echo_bit(0, 15))
            problems = target_problems(derived_targets(values, m0700f))
        if problems:
            self.params = {"state": "not_confirmed", "values": None, "model": model, "message": "; ".join(problems)}
            self._msg(f"PLC parameters for {model} not valid: {problems[0]}", "fail")
            return
        blocker = self.link.write_blocker()
        self.params = {"state": "not_confirmed" if blocker else "pending", "values": list(values),
                       "model": model, "message": blocker or "waiting for both axes to be idle"}
        self.log.log("PARAMS", "requested", model=model, blocked=blocker or "-")

    # ------------------------------------------------------------ UI commands
    def _handle(self, cmd, now):
        kind = cmd[0]
        if kind == "params":
            if self.part is not None:
                self.deferred_params = (cmd[1], cmd[2])
                self._msg("Model parameters are frozen for the active part - applied after it ends", "busy")
                return
            self._request_params(cmd[1], cmd[2])
        elif kind == "run":
            self._cmd_run(cmd[1], now)
        elif kind == "scan":
            self._cmd_scan(cmd[1], cmd[2], now, cmd[3] if len(cmd) > 3 else "", cmd[4] if len(cmd) > 4 else None)
        elif kind == "arm":
            self._cmd_arm(cmd[1])
        elif kind == "skip_scan":
            self._cmd_skip_scan(bool(cmd[1]))
        elif kind == "open_home_ok":
            self._open_home_confirmed(now)
        elif kind == "stop":
            self._cmd_stop(now)
        elif kind in ("home", "alarm_reset"):
            for axis in (pp.AXES if cmd[1] == "all" else [cmd[1]]):
                self._cmd_manual(kind, axis, now)
        elif kind == "jog":
            self._cmd_jog(cmd[1], cmd[2], now)

    # ------------------------------------------------------------ jog
    # Hold-to-jog (PC jog bits M07014-M0701B, plc.pdf p17-19): the PLC jogs while the
    # bit is ON and stops when it drops; it does not watch the PC link (M00010 unused),
    # so the app holds a bit only while the operator holds the button. The UI repeats
    # ("jog", axis, op) while the button is down and sends ("jog", axis, None) on
    # release; without a repeat for timeouts.jog_hold seconds the bit is dropped.
    def _jog_hold(self):
        return float(self.timeouts.get("jog_hold", 0.6))

    def _jog_blocker(self, axis, op):
        a = pp.AXIS_NAME[axis]
        if axis in self.manual or axis in self.routines or self.part is not None:
            return "a part or operation is active"
        if self.fault:
            return f"fault latched ({self.fault}) - acknowledge with STOP first"
        why = self._can_move()
        if why:
            return why
        snap = self.snap
        if not snap.st(axis, "servo_on"):
            return f"{a} servo is not ON ({pp.STATUS[axis]['servo_on'][2]})"
        if not snap.st(axis, "alarm_normal"):
            return f"{a} drive alarm"
        if snap.st(axis, "axis_error"):
            return f"{a} axis error"
        limit = "limit_left" if "left" in op else "limit_right"
        if snap.st(axis, limit):
            return f"{a} {limit.replace('_', ' ')} reached"
        return None

    def _cmd_jog(self, axis, op, now):
        if op is None:
            self._jog_release(axis, "button released")
            return
        held = self.jogs.get(axis)
        if held and held["op"] == op:
            held["last"] = now                     # refresh while the button is held
            return
        if op not in pp.JOG_OPS:
            self._msg(f"unknown jog {op!r}", "fail")
            return
        why = self._jog_blocker(axis, op)
        if why:
            self._jog_release(axis, "refused")
            self._msg(f"{pp.AXIS_NAME[axis]} jog not started: {why}", "fail")
            return
        changes = {pp.COMMANDS[axis][o]: (o == op) for o in pp.JOG_OPS}
        try:
            self.link.set_bits(changes, f"{pp.AXIS_NAME[axis]} {op}")
        except Exception as exc:
            self.pending_release.update(pp.COMMANDS[axis][o] for o in pp.JOG_OPS)
            self.jogs.pop(axis, None)
            self._msg(f"{pp.AXIS_NAME[axis]} jog not started: {exc}", "fail")
            return
        self.jogs[axis] = {"op": op, "bit": pp.COMMANDS[axis][op], "last": now}
        self.log.log("JOG", f"{pp.AXIS_NAME[axis]} {op}", bit=pp.command_name(axis, op))

    def _jog_release(self, axis, reason):
        held = self.jogs.pop(axis, None)
        if held is None:
            return
        try:
            self.link.set_bits({held["bit"]: False}, f"{pp.AXIS_NAME[axis]} jog release ({reason})")
        except Exception as exc:
            self.pending_release.add(held["bit"])
            self.log.log("RELEASE-FAIL", f"jog {axis}: {exc}")
        self.log.log("JOG", f"{pp.AXIS_NAME[axis]} released", reason=reason)

    def _check_jogs(self, now):
        for axis, held in list(self.jogs.items()):
            if now - held["last"] > self._jog_hold():
                self._jog_release(axis, "no refresh from the button")
                self._msg(f"{pp.AXIS_NAME[axis]} jog stopped: the button stopped refreshing", "busy")

    def _cmd_manual(self, kind, axis, now):
        a = pp.AXIS_NAME[axis]
        if axis in self.manual or axis in self.routines or self.part is not None:
            self._msg(f"{a} {kind.replace('_', ' ')} refused: a part or operation is active", "busy")
            return
        if kind == "home" and self.fault:
            self._msg(f"{a} home refused: fault latched ({self.fault}) - acknowledge with STOP first", "fail")
            return
        op = make_op(axis, kind, test_id="manual", timeouts=self.timeouts, log=self.log)
        why = self._start_op(op, now)
        if why:
            self._msg(f"{a} {kind.replace('_', ' ')} not started: {why}", "fail")
            return
        self.manual[axis] = op
        self._msg(f"{op.name}…", "busy")

    def _start_pending_run(self, now):
        """Homing for a waiting RUN has ended: start the test if both axes are at origin."""
        info, self.pending_run = self.pending_run, None
        away = [pp.AXIS_NAME[a] for a in pp.AXES
                if self.snap is None or self.snap.st(a, "origin_complete") is not True]
        if self.fault or away:
            why = self.fault or f"{' and '.join(away)} not at origin"
            self._msg(f"Test not started: {why}", "fail")
            self._drop_scans()
            return
        self.log.log("PART", "both axes at origin - starting the waiting RUN")
        self._start_part(info, now)

    def _completion(self):
        """The stroke completion source in use now."""
        if self.completion == "auto":
            return "internal_flags" if self.link.internal_enabled else "position_fallback"
        return self.completion

    def _servo_back_to_plc(self):
        """The servo was handed off when the app last closed (M0700F ON in the adopted
        command words): clear M0700F and the enables so the PLC's automatic branch turns
        servo ON again before anything moves."""
        words = self.link.words
        if not words or not (words[0] >> pp.MANUAL_BRANCH[1]) & 1:
            return
        try:
            self.link.set_bits_fresh(pp.SERVO_AUTO, "servo back to the PLC (M0700F OFF)")
        except Exception as exc:
            self.log.log("SERVO", f"could not hand the servo back: {exc}")
            self._msg(f"Servo is OFF from the last close and could not be switched back on: {exc}", "fail")
            return
        self.log.log("SERVO", "handed back to the PLC on connect")
        self._msg("Servo switched back on (it was released when the app closed)", "busy")

    def _servo_starting(self, snap, now, since):
        """True while the drives have not reported servo ON yet, up to timeouts.power_up after `since`."""
        return (since is not None and now - since < float(self.timeouts.get("power_up", 20.0))
                and not all(snap.st(a, "servo_on") is True for a in pp.AXES))

    def _home_on_open(self, now):
        """One automatic home of both axes after the Test Console opens (home_on_open).

        Tried once on the first good status read; not repeated after a reconnect.
        Skipped (and reported) if PC request bits were found ON in the PLC; every
        other refusal comes from the normal home checks.
        When the Test Console was reopened from another page (open_home_only_away), only
        the axes not at origin are homed - none when both are already there.
        """
        if self.snap is not None and self._servo_starting(self.snap, now, self.connected_at):
            return                                    # servo coming back on: home once it is ON
        self.home_on_open = False
        if self.stale:
            self._msg("Automatic home on open skipped: PC request bits are ON in the PLC - "
                      "press STOP, then ORIGIN", "fail")
            return
        if self.link.write_blocker():
            self._msg(f"Automatic home on open skipped: {self.link.write_blocker()}", "busy")
            return
        axes = list(pp.AXES)
        if self.open_home_only_away and self.snap is not None:
            axes = [a for a in pp.AXES if self.snap.st(a, "origin_complete") is not True]
            if not axes:
                self.log.log("HOME", "Test Console reopened - both axes at origin, not homed again")
                self._msg("Both axes at origin - no home needed", "pass")
                return
        if self.confirm_home_on_open:
            self.open_home_confirm = axes
            self.log.log("HOME", "home on open waits for the operator: remove the cables, OK",
                         axes=",".join(axes))
            self._emit("open_home", "confirm", [pp.AXIS_NAME[a] for a in pp.AXES if a in axes])
            return
        self._start_open_home(axes, now)

    def _open_home_confirmed(self, now):
        """The operator pressed OK on "remove the cables": home the axes that waited for it.
        The PLC is checked again first - the state may have changed while the popup was up."""
        axes, self.open_home_confirm = self.open_home_confirm, []
        if not axes:
            return
        why = None
        if not self.connected:
            why = "PLC not connected"
        elif self.stale:
            why = "PC request bits are ON in the PLC - press STOP, then ORIGIN"
        elif self.link.write_blocker():
            why = self.link.write_blocker()
        if why:
            self._msg(f"Automatic home on open skipped: {why}", "fail")
            return
        self.log.log("HOME", "operator confirmed the cables are removed")
        self._start_open_home(axes, now)

    def _start_open_home(self, axes, now):
        self.log.log("HOME", "automatic home on open", axes=",".join(axes))
        for axis in axes:
            self._cmd_manual("home", axis, now)
        self.open_homing = {a for a in axes if a in self.manual}
        self._open_home_done = []
        if self.open_homing:
            self._emit("open_home", "start", [pp.AXIS_NAME[a] for a in pp.AXES if a in self.open_homing])

    def _home_after_link_loss(self, snap, now):
        """The PLC link came back after it was lost (power cut, PLC restart, cable): make
        sure both axes are at origin, and home the ones that are not (home_on_reconnect).

        Waits - reporting each reason once - while an operation or part is still active,
        a fault is latched or PC request bits were found ON (STOP clears those), and,
        for up to timeouts.power_up seconds, until the drives report servo ON.
        """
        if self.recover_home == "lost":
            self.recover_home = now                   # the link is back from here
            self.log.log("HOME", "PLC link back - checking origin")
        why = None
        if self.busy() or self.open_homing or self.open_home_confirm:
            why = "an operation from before the power loss is still active - press STOP"
        elif self.fault:
            why = f"fault latched ({self.fault}) - inspect the machine and press STOP"
        elif self.stale:
            why = "PC request bits are ON in the PLC - press STOP"
        elif self._servo_starting(snap, now, self.recover_home):
            why = "the servo drives are starting"
        if why:
            if why != self._recover_waiting:
                self._recover_waiting = why
                self._msg(f"PLC back after a power / connection loss: origin check waits - {why}", "busy")
            return
        self.recover_home, self._recover_waiting = None, None
        away = [a for a in pp.AXES if snap.st(a, "origin_complete") is not True]
        if not away:
            self.log.log("HOME", "PLC link back - both axes at origin")
            self._msg("PLC back after a power / connection loss - both axes at origin", "pass")
            return
        blocker = self.link.write_blocker()
        if blocker:
            self._msg(f"PLC back: {' and '.join(pp.AXIS_NAME[a] for a in away)} not at origin and "
                      f"cannot be homed - {blocker}", "fail")
            return
        self.log.log("HOME", "PLC link back - homing the axes not at origin", axes=",".join(away))
        for axis in away:
            self._cmd_manual("home", axis, now)
        self.open_homing = {a for a in away if a in self.manual}
        self._open_home_done = []
        if self.open_homing:
            self._emit("open_home", "start", [pp.AXIS_NAME[a] for a in pp.AXES if a in self.open_homing],
                       "power")

    def _open_home_finished(self, axis, ok, message):
        """One axis of the automatic home on open ended; the last one ends the homing:
        ("open_home", "end", all_ok, [messages])."""
        self.open_homing.discard(axis)
        self._open_home_done.append((ok, message))
        if not self.open_homing:
            done, self._open_home_done = self._open_home_done, []
            self._emit("open_home", "end", all(ok for ok, _m in done), [m for _ok, m in done])

    def _cmd_stop(self, now):
        if self.open_home_confirm:
            self.open_home_confirm = []
            self._msg("Automatic home on open cancelled by STOP - press ORIGIN to home", "busy")
        if self.open_homing:
            for axis in list(self.open_homing):
                self._open_home_finished(axis, False, f"{pp.AXIS_NAME[axis]} home cancelled by STOP")
        if self.pending_run is not None:
            self.pending_run = None
            self._msg("Waiting RUN cancelled", "busy")
        self._drop_scans()
        for axis in list(self.jogs):
            self._jog_release(axis, "STOP")
        cancelled = []
        for axis, op in list(self.manual.items()):
            self._apply(op.cancel(now), op)
            self._op_ended(op)
            cancelled.append(op.name)
        self.manual.clear()
        for r in list(self.routines.values()):
            if r.op and not r.op.result:
                self._apply(r.op.cancel(now), r.op)
                self._op_ended(r.op)
                cancelled.append(r.op.name)
            r.close_capture()
        self.routines.clear()
        if self.part is not None and "pending" in self.part:
            self._finalize(*self.part["pending"][:2])     # measured and judged: log it now, not ABORTED
        elif self.part is not None:
            self._finalize("ABORTED", ["stopped by the operator"] + [f"{n} cancelled" for n in cancelled])
        self._set_flow("idle")
        if cancelled:
            self.stop_state = STOP_TEXT
            self._msg(STOP_TEXT, "busy")
            return
        if self.stale and self.link.words is not None:
            try:
                self.link.set_bits({pp.MOTION_BITS[s]: False for s in self.stale}, "operator release")
                self._msg("Left-over PC request bits released", "pass")
                self.stale = []
            except Exception as exc:
                self._msg(f"Could not release the request bits: {exc}", "fail")
                return
        if self.fault:
            why = self._recovery_blocker()
            if why:
                self._msg(f"Fault not cleared: {why}", "fail")
                return
            self.log.log("FAULT", "acknowledged by the operator", fault=self.fault)
            self._msg(f"Fault acknowledged: {self.fault}", "pass")
            self.fault = None
            self._emit("fault", None)
        self.stop_state = ""
        self._msg("Application flow idle", "busy")

    def _recovery_blocker(self):
        if not self.connected or self.snap is None:
            return self._not_connected()
        for axis in pp.AXES:
            if self.snap.st(axis, "pull_active") or self.snap.st(axis, "push_active"):
                return f"{pp.AXIS_NAME[axis]} sequence still active"
            if self.snap.st(axis, "axis_error"):
                return f"{pp.AXIS_NAME[axis]} positioning error"
        return None

    def run_blocker(self, info):
        if self.fault:
            return f"Fault latched: {self.fault} - inspect the machine, then press STOP to acknowledge"
        if self.open_home_confirm:
            return "Remove the cables and press OK on the pop-up - the axes then go to origin"
        if not info.get("model"):
            return "RUN: load a model first (Model Change)"
        if info.get("type") not in ("MT", "AT"):
            return f"RUN: model {info['model']} has an invalid Type ({info.get('type') or 'none'})"
        if not self.cfg.get("mt_parallel_verified"):
            return ("Both cables are tested together, which needs both axes to run at the same time - "
                    "not verified on this machine (machine_profile.mt_parallel_verified)")
        why = self._can_move()
        if why:
            return why
        p = self.params
        if p["state"] != "confirmed" or p["model"] != info["model"]:
            return f"Parameters not confirmed for {info['model']}: {p['message']}"
        return None

    def _cmd_arm(self, info):
        """The Test Console's auto-arm: info (model, type, part number) while the console is
        ready for a part, None when not (no model / target, skip_scan)."""
        self.arm_info = info or None
        if self.arm_info is None and self.flow == "scan_both" and self.part is None:
            self._drop_scans()
            self._set_flow("idle")

    def _cmd_skip_scan(self, skip):
        """SCAN ON / OFF from the Test Console (only between parts). Turning scanning off
        drops labels already scanned for a part that has not started."""
        if self.part is not None:
            self._msg("Scan mode not changed: a part is active", "busy")
            return
        self.skip_scan = skip
        self.log.log("SCAN", "skip_scan " + ("ON - RUN starts the part" if skip else "OFF - labels start the part"))
        if skip and self.flow == "scan_both":
            self._drop_scans()
            self._set_flow("idle")

    def _arm_blocker(self):
        """Why the armed flow cannot wait for labels now, or None."""
        if self.fault:
            return f"Fault latched: {self.fault} - inspect the machine, then press STOP to acknowledge"
        if not self.connected:
            return "PLC not connected"
        if self.open_home_confirm:
            return "Remove the cables and press OK on the pop-up - the axes then go to origin"
        if self.open_homing or self.manual or self.pending_run is not None:
            return "Waiting for the axes / operation to finish - the label scan starts after it"
        return self.run_blocker(self.arm_info)

    def _check_arm(self):
        """Idle and armed: wait for the SELECT label once nothing blocks a part (the open
        homing has ended, no fault, no operation, parameters confirmed). Returns the reason
        when it cannot."""
        if self.arm_info is None or self.skip_scan or self.flow != "idle" or self.part is not None:
            return None
        why = self._arm_blocker()
        if why:
            if why != self._arm_blocked:
                self._arm_blocked = why
                self.log.log("ARM", f"waiting: {why}")
                self._emit("arm_block", why)
            return why
        if self._arm_blocked:
            self._emit("arm_block", None)
        self._arm_blocked = None
        self.scans = {}
        self._set_flow("scan_both")
        self._msg(f"{self.arm_info.get('model', '')} ({self.arm_info.get('type', '')}): "
                  "scan the SELECT label", "pass")
        return None

    def _drop_scans(self):
        """Forget the labels scanned for a part that did not start (the UI frees their codes)."""
        if self.scans:
            self.log.log("SCAN", "dropped", boxes=",".join(self.scans))
            self.scans = {}
            self._emit("scans_dropped")

    def _cmd_run(self, info, now):
        if self.part is not None and "pending" in self.part:
            self._msg("RUN refused: the last part is being logged - press RUN again in a moment", "busy")
            return
        if self.part is not None and self.routines:
            names = " + ".join(pp.AXIS_NAME[a] for a in self.routines)
            self._msg(f"RUN ignored: the part is already active - the {names} test is still running, "
                      "wait for it to finish (STOP cancels the part)", "busy")
            return
        if self.part is not None or any(op.kind != "home" for op in self.manual.values()):
            self._msg("RUN refused: a part or operation is already active - press STOP to cancel it", "busy")
            return
        if not self.skip_scan:            # RUN arms the flow; the SHIFT label starts the part
            if self.flow == "scan_both":
                want = "SHIFT" if "select" in self.scans else "SELECT"
                self._msg(f"Waiting for the labels - scan the {want} label", "busy")
                return
            self.arm_info = info
            why = self._check_arm()
            if why:
                self._msg(why, "fail")
            return
        self._start_part(info, now)

    def _start_part(self, info, now):
        """Start a part (both cables together) with the labels in self.scans: home first if
        an axis is away from origin (the part starts by itself when both are home)."""
        if self.part is not None or any(op.kind != "home" for op in self.manual.values()):
            self._msg("Test not started: a part or operation is active - press STOP to cancel it", "fail")
            self._drop_scans()
            return
        # Both axes must be at origin first: home the ones that are not, and start when both are.
        away = [a for a in pp.AXES if self.snap is None or self.snap.st(a, "origin_complete") is not True]
        if self.manual or away:
            for axis in away:
                if axis not in self.manual:
                    self._cmd_manual("home", axis, now)
            if any(a not in self.manual for a in away):
                self._msg("RUN not started: an axis is not at origin and could not be homed", "fail")
                return
            self.pending_run = info
            names = " and ".join(pp.AXIS_NAME[a] for a in self.manual)
            self._msg(f"Waiting for {names} to reach origin - the test starts when both are home", "busy")
            return
        why = self.run_blocker(info)
        if why:
            self._msg(why, "fail")
            self._drop_scans()
            return
        self._seq += 1
        frozen = dict(info, params=list(self.params["values"]), measurement=dict(self.cfg.get("measurement") or {}))
        scans, self.scans = self.scans, {}
        self.part = {"id": f"P{self._seq:05d}-{datetime.datetime.now():%Y%m%d%H%M%S}", "info": frozen,
                     "labels": {b: v[0] for b, v in scans.items()},
                     "traces": {b: v[1] for b, v in scans.items()}, "results": {}, "failed": {}, "evidence": {}, "acq": {},
                     "t0": now, "started": datetime.datetime.now().isoformat(timespec="seconds")}
        self.stop_state = ""
        self.log.log("PART", "armed", part=self.part["id"], model=info["model"], type=info["type"])
        self._start_stage(["select", "shift"], "run_both", now)

    def _cmd_scan(self, box, label, now, trace="", info=None):
        """A checked label (the UI parsed it and made sure its traceability code is new).
        MT and AT: the SELECT label, then the SHIFT label; the SHIFT label starts both cables
        together (info: the console's model and test conditions at that moment)."""
        s = self.flow
        if s == "scan_both" and box in ("select", "shift"):
            if len(self.scans) == 2:
                self._msg("Both labels scanned - the test starts when both axes are at origin", "busy")
                return
            want = "shift" if "select" in self.scans else "select"
            if box != want:
                self._msg("Scan the SELECT label first" if want == "select"
                          else "SELECT label already scanned - scan the SHIFT label", "busy")
                return
            if box == "shift" and trace and self.scans["select"][1] == trace:
                self._msg("Scan refused: that is the SELECT cable's label", "fail")
                return
            self.scans[box] = (label, trace)
            self.log.log("SCAN", box.upper(), trace=trace or "-")
            if box == "select":
                self._msg("SELECT label accepted - scan the SHIFT label", "pass")
                return
            info = info or self.arm_info
            if not info or "conditions" not in info:
                self._msg("Test not started: no model / test conditions from the console", "fail")
                self._drop_scans()
                return
            self._start_part(info, now)
        elif s == "idle":
            self._msg("Scan refused: press RUN first", "busy")
        elif s == "run_both":
            self._msg("Scan refused: a test is running", "busy")
        else:
            self._msg(f"Scan refused: wrong field ({box})", "busy")

    # ------------------------------------------------------------ flow
    def _set_flow(self, state):
        if state != self.flow:
            self.flow = state
            self.log.log("FLOW", state)
        self._emit("flow", state)

    def _start_stage(self, axes, run_state, now):
        info = self.part["info"]
        # The part timeout starts with the test: the wait for the label scans is not machine time.
        self.part["t0"] = now
        self._set_flow(run_state)
        prepare = getattr(self.sampler, "prepare", None)
        if prepare:                     # open the NI card now, not inside the first PULL stroke
            prepare()
        for axis in axes:
            tid = f"{self.part['id']}-{axis}"
            self.routines[axis] = CableRoutine(axis, tid, info["conditions"][axis], info["measurement"],
                                               self.sampler, self)
            self._emit("axis_started", axis)
        self._msg(" + ".join(pp.AXIS_NAME[a] for a in axes) + " routine running…", "info")

    def _fail_routine(self, r, message):
        r.close_capture()
        r.result = {"failed": message}
        r.state = "failed"

    def _advance(self, r, snap, now):
        if self.part is None or not r.test_id.startswith(self.part["id"]):
            del self.routines[r.axis]              # stale run token
            return
        if r.state == "ready" and r.op is None:
            if r.plan is None:
                try:
                    if snap is None:
                        raise OpBlocked(self._not_connected())
                    r.build_plan(snap)
                except OpBlocked as exc:
                    self._fail_routine(r, str(exc))
            if r.state == "ready" and r.step >= len(r.plan):
                r.result = evaluate_axis(r.strokes, r.cond, r.mcfg)
                if r.result["verdict"] == "INCOMPLETE" and r.read_errors:
                    r.result["problems"] = r.result["problems"] + sorted(r.read_errors)
                r.state = "done"
                self.log.log("EVALUATE", f"{pp.AXIS_NAME[r.axis]}: {r.result['verdict']}", test=r.test_id,
                             problems="; ".join(r.result["problems"]) or "-")
            elif r.state == "ready" and r.plan[r.step] in ("zero_start", "restore_start"):
                self._swap_step(r, r.plan[r.step], snap, now)
            elif r.state == "ready":
                kind = r.plan[r.step]
                if self._wait_fresh(r, kind):
                    return
                op = make_op(r.axis, kind, test_id=r.test_id, timeouts=self.timeouts, log=self.log,
                             completion=self._completion())
                if kind in ("pull", "push") and r.capture is None:   # acquisition armed before the request
                    r.capture = self.sampler.start(r.axis, kind, r.test_id, len(r.strokes) + (kind == "pull"))
                    z = getattr(r.capture, "zero", None)
                    if z:
                        self.log.log("ZERO", f"{pp.AXIS_NAME[r.axis]}: "
                                     + ", ".join(f"{k} {v:+.3f}" for k, v in z["zero"].items()),
                                     test=r.test_id, notes="; ".join(z["notes"]) or "-")
                    if self._wait_fresh(r, kind):          # zeroing took the snapshot past freshness
                        return
                if kind in ("pull", "push") and self._wait_first_reading(r, kind):
                    return
                r.defer_since = r.reading_since = None
                why = self._start_op(op, now)
                if why:
                    self._fail_routine(r, f"{op.name} not started: {why}")
                else:
                    r.op = op
                    r.state = "running"
        elif r.state == "running":
            op = r.op
            self._apply(op.observe(snap, now), op)
            if op.measure_end and r.capture is not None and op.kind in ("pull", "push"):
                samples = r.close_capture()               # window ends at completion, not at the release
                lv = lvdt_summary(samples)
                if lv:
                    self.log.log("STROKE", f"{pp.AXIS_NAME[r.axis]} {op.kind.upper()}: {lv}", test=r.test_id,
                                 stroke=r.cond.get("stroke"))
                if op.result in (None, "done"):
                    r.stroke_done(op.kind, samples)
            if op.result:
                self._op_ended(op)
                r.evidence.extend(f"{op.name}: {e}" for e in op.evidence)
                if op.result != "done":
                    self._fail_routine(r, op.message)
                else:
                    r.op = None
                    r.step += 1
                    r.state = "ready"
        if r.state in ("done", "failed"):
            del self.routines[r.axis]
            self._routine_finished(r)

    def _wait_fresh(self, r, kind):
        """True: leave this request for the next poll. One poll handles both axes in turn,
        so with SELECT + SHIFT together the first axis's loadcell zero and command write
        can age the snapshot past `freshness` before the second axis gets its turn - a
        fresh read is one poll away, so wait for it instead of failing the part. Only a
        snapshot that stays stale for `stale_wait` seconds (default 3 x freshness) lets
        the request go ahead and be refused by _can_move()."""
        age = self._status_age()
        fresh = float(self.timeouts.get("freshness", 1.0))
        if not self.connected or age is None or age <= fresh:
            return False
        t = self.clock()
        if r.defer_since is None:
            r.defer_since = t
            self.log.log("WAIT", f"{pp.AXIS_NAME[r.axis]} {kind.upper()}: status {age:.1f} s old - "
                         "request held for the next poll", test=r.test_id)
        return t - r.defer_since < float(self.timeouts.get("stale_wait", 3 * fresh))

    def _wait_first_reading(self, r, kind):
        """True: leave the PULL / PUSH request for the next poll - the capture has no reading
        yet (load, and LVDT when the cable has one). A stream-mode load cell (L2) gives its
        first reading a frame or two after the capture starts; requested at once, the axis
        would already be moving and the stroke's start not measured. Held at most
        `first_reading` s (default 1.0), then requested anyway and logged. Only timing:
        no reading is changed or filled in."""
        ready = getattr(self.sampler, "has_reading", None)
        if ready is None or r.capture is None or ready(r.capture):
            return False
        t = self.clock()
        if r.reading_since is None:
            r.reading_since = t
        limit = float(self.timeouts.get("first_reading", 1.0))
        if t - r.reading_since < limit:
            return True
        self.log.log("WAIT", f"{pp.AXIS_NAME[r.axis]} {kind.upper()}: no load/LVDT reading within {limit:g} s "
                     "of the capture start - stroke requested anyway", test=r.test_id)
        r.evidence.append(f"{kind.upper()}: no first reading within {limit:g} s")
        return False

    def _routine_finished(self, r):
        part = self.part
        part["evidence"][r.axis] = r.evidence
        part["acq"][r.axis] = r.meta
        if r.state == "failed":
            part["failed"][r.axis] = r.result["failed"]
            self._latch(f"{pp.AXIS_NAME[r.axis]}: {r.result['failed']}")
            self._msg(f"{pp.AXIS_NAME[r.axis]}: {r.result['failed']}", "fail")
        else:
            part["results"][r.axis] = r.result
            self._emit("axis_result", r.axis, r.result)

    def _advance_flow(self, now):
        part = self.part
        if part is None:
            return
        limit = float(self.timeouts.get("part", 600.0))
        if now - part["t0"] > limit and self.routines:
            for r in list(self.routines.values()):
                if r.op and not r.op.result:
                    self._apply(r.op.cancel(now, "part timeout"), r.op)
                    self._op_ended(r.op)
                r.close_capture()
                part["failed"][r.axis] = f"part timeout ({limit:g} s)"
            self.routines.clear()
            self._latch(f"part timeout ({limit:g} s)")
        if self.routines or self.flow != "run_both":
            return
        if "pending" in part:              # SHIFT done: the result stays on screen for the hold
            if now >= part["pending"][2]:
                self._finalize(*part["pending"][:2])
            return
        if part["failed"]:
            verdict, reasons = "INCOMPLETE", [f"{pp.AXIS_NAME[a]}: {m}" for a, m in part["failed"].items()]
        else:
            verdicts = [part["results"][c]["verdict"] for c in ("select", "shift")]
            if "INCOMPLETE" in verdicts:
                verdict = "INCOMPLETE"
                reasons = [f"{pp.AXIS_NAME[c]}: {p}" for c in ("select", "shift")
                           for p in part["results"][c]["problems"]
                           if part["results"][c]["verdict"] == "INCOMPLETE"]
            else:
                verdict, reasons = ("OK" if verdicts == ["OK", "OK"] else "NG"), []
        # After both cables the part is held RESULT_HOLD_S (machine_profile.result_hold_s) before it is
        # logged and the console reset, so the operator sees both results first.
        hold = float(self.cfg.get("result_hold_s", RESULT_HOLD_S) or 0.0)
        if hold <= 0:
            self._finalize(verdict, reasons)
            return
        part["pending"] = (verdict, reasons, now + hold)
        self.log.log("HOLD", f"part {verdict} - logged in {hold:g} s", part=part["id"])
        self._msg(f"Part {verdict} - logging and resetting for the next test in {hold:g} s",
                  "pass" if verdict == "OK" else "fail")

    def _finalize(self, verdict, reasons):
        """End the active part exactly once."""
        part, self.part = self.part, None
        if part is None:
            return
        info = part["info"]
        counted = verdict in ("OK", "NG")
        stages = []
        for c in ("select", "shift"):
            if c in part["results"]:
                res = part["results"][c]
                stages.append({"stage": c, "verdict": res["verdict"], "result": res})
            elif c in part["failed"]:
                stages.append({"stage": c, "verdict": "ERROR", "result": {"problems": [part["failed"][c]]}})
        record = {
            "profile": pp.PROFILE_ID, "part_id": part["id"],
            "time": datetime.datetime.now().isoformat(timespec="seconds"), "started": part["started"],
            "model": info["model"], "type": info["type"], "part_number": info.get("part_number", ""),
            "label_select": part["labels"].get("select", ""), "label_shift": part["labels"].get("shift", ""),
            "trace_select": part.get("traces", {}).get("select", ""),
            "trace_shift": part.get("traces", {}).get("shift", ""),
            "verdict": verdict, "counted": counted, "reasons": reasons,
            "verdict_basis": "app judgement of measured loads per cable (machine_profile.measurement)",
            "stages": stages, "cables": [s["stage"] for s in stages if s["verdict"] in ("OK", "NG")],
            "snapshot": {"conditions": info["conditions"], "params": info["params"],
                         "measurement": info["measurement"]},
            "evidence": part["evidence"], "acquisition": part["acq"],
        }
        self._set_flow("idle")
        self.log.log("PART", "finalized", part=part["id"], verdict=verdict, counted=counted,
                     reasons="; ".join(reasons) or "-")
        self._emit("part_done", record)
        level = "pass" if verdict == "OK" else "fail"
        if counted:
            nxt = "press RUN for the next part" if self.skip_scan else "press RUN and scan the next part"
            self._msg(f"Part complete - {verdict}. {nxt}", level)
        else:
            self._msg(f"Part {verdict} - saved with reasons, not counted: {'; '.join(reasons)[:200]}", level)
        if self.deferred_params:
            model, values = self.deferred_params
            self.deferred_params = None
            self._request_params(model, values)

    def _release_everything(self, reason):
        for r in self.routines.values():          # stop a measuring stroke's loadcell / NI capture
            try:
                r.close_capture()
            except Exception as exc:
                self.log.log("RELEASE-FAIL", f"{reason}: capture: {exc}")
        changes = {held["bit"]: False for held in self.jogs.values()}
        self.jogs.clear()
        for op in list(self.manual.values()) + [r.op for r in self.routines.values() if r.op]:
            if op and op.needs_release:
                changes[(op.idx, op.n)] = False
        changes.update({b: False for b in self.pending_release})
        if changes and self.link.words is not None:
            try:
                self.link.set_bits(changes, reason)
            except Exception as exc:
                self.log.log("RELEASE-FAIL", f"{reason}: {exc}")

    # ------------------------------------------------------------ display
    def status_summary(self):
        return {
            "connected": self.connected, "link_error": self.link_error, "link_state": self.link_state,
            "link_label": LINK_STATES.get(self.link_state, ""), "status_age": self._status_age(), "flow": self.flow, "params": dict(self.params),
            "ops": {a: (op.name, op.state) for a, op in self.manual.items()},
            "jogs": {a: held["op"] for a, held in self.jogs.items()},
            "routines": {a: (r.op.name if r.op else "", r.op.state if r.op else r.state)
                         for a, r in self.routines.items()},
            "stale": list(self.stale), "fault": self.fault, "stop_state": self.stop_state,
            "write_blocker": self.link.write_blocker(), "completion": self._completion(),
        }
