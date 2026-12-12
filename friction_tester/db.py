"""MySQL access for the Friction Tester (same server conventions as the
EOL and FeederCable testers: local MySQL, pure-Python driver).

Connection settings are the constants below. Call init_database() once at
start-up to create the database and tables.

TBL_MODEL_MASTER holds one row per model:

    Model, Type (MT / AT), Part Number, Customer Name, ALC Code, PRN Template,
    then the test conditions of the two tests, SELECT CABLE and SHIFT CABLE,
    with the same attributes — Speed, Delay Time, Stroke, Position 1-3,
    LOAD (min ~ max) — as MM_SELECT_<attr> and MM_SHIFT_<attr>.
"""

import re
from contextlib import contextmanager

try:
    import mysql.connector
except ImportError:  # pragma: no cover - reported in the UI
    mysql = None

# Database connection
HOST = "localhost"
PORT = 3306
USER = "root"
PASSWORD = "root"
DATABASE = "friction"

TABLE = "TBL_MODEL_MASTER"

# Model details: (column, label, SQL type)
HEADER_FIELDS = [
    ("MM_MODEL", "Model", "VARCHAR(100) NOT NULL UNIQUE"),
    ("MM_TYPE", "Type", "VARCHAR(10)"),                 # MT / AT
    ("MM_PART_NUMBER", "Part Number", "VARCHAR(100)"),
    ("MM_CUSTOMER_NAME", "Customer Name", "VARCHAR(255)"),
    ("MM_ALC_CODE", "ALC Code", "VARCHAR(100)"),
    ("MM_PRN_TEMPLATE", "PRN Template", "VARCHAR(255)"),
]

# One test's condition: (attribute, label, unit, SQL type), stored once per
# test as MM_<TEST>_<attribute>.
CONDITION_FIELDS = [
    ("SPEED", "Speed", "mm/Sec", "DECIMAL(10,2)"),
    ("DELAY_TIME", "Delay Time", "Sec", "DECIMAL(10,2)"),
    ("STROKE", "Stroke", "mm", "DECIMAL(10,2)"),
    ("POSITION_1", "Position 1", "mm", "DECIMAL(10,2)"),
    ("POSITION_2", "Position 2", "mm", "DECIMAL(10,2)"),
    ("POSITION_3", "Position 3", "mm", "DECIMAL(10,2)"),
    ("LOAD_MIN", "LOAD min", "kgf", "DECIMAL(10,3)"),
    ("LOAD_MAX", "LOAD max", "kgf", "DECIMAL(10,3)"),
]

# Allowed position range (mm), checked in Model Settings and the Test Console
POSITION_1_MIN = -30.0          # Position 1 may not be set below this
POSITION_3_MAX = 30.0           # Position 3 may not be set above this


def check_positions(name, p1, p3):
    """Raise ValueError if Position 1 / Position 3 are outside the allowed range."""
    if p1 is not None and p1 < POSITION_1_MIN:
        raise ValueError(f"{name}: Position 1 must not be below {POSITION_1_MIN:g} mm (entered {p1:g})")
    if p3 is not None and p3 > POSITION_3_MAX:
        raise ValueError(f"{name}: Position 3 must not be above {POSITION_3_MAX:g} mm (entered {p3:g})")
# The two tests: (key used in column names, display name)
TESTS = (("SELECT", "SELECT CABLE"), ("SHIFT", "SHIFT CABLE"))
TEST_KEYS = [key for key, _ in TESTS]


def cond_col(test, attr):
    """Column for one condition attribute of a test, e.g. cond_col('SHIFT', 'SPEED') -> MM_SHIFT_SPEED."""
    return f"MM_{test}_{attr}"


# PLC parameter words per test, sent to D04200-D04213 (plc.pdf profile). Raw
# 16-bit words as the PLC receives them - the ladder scales them x100 (x10 for
# the measurement start) into positioning counts; units are machine calibration.
# (attribute, label, profile key)
PLC_PARAM_FIELDS = [
    ("PLC_JOG_LOW", "Low jog speed", "jog_low"),
    ("PLC_JOG_HIGH", "High jog speed", "jog_high"),
    ("PLC_SPEED", "Operating speed", "speed"),
    ("PLC_PULL_TRAVEL", "PULL travel", "pull_travel"),
    ("PLC_LIMIT_LEFT", "Left limit", "limit_left"),
    ("PLC_LIMIT_RIGHT", "Right limit", "limit_right"),
    ("PLC_MEAS_START", "Measurement start", "meas_start"),
]

# Every data column in table order: (column, label, unit, SQL type)
FIELDS = [(c, label, "", sql) for c, label, sql in HEADER_FIELDS] + [
    (cond_col(key, attr), f"{name} {label}", unit, sql)
    for key, name in TESTS for attr, label, unit, sql in CONDITION_FIELDS
] + [
    (cond_col(key, attr), f"{name} PLC {label}", "word", "INT")
    for key, name in TESTS for attr, label, _k in PLC_PARAM_FIELDS
]
COLUMNS = [f[0] for f in FIELDS]
LABELS = {f[0]: f[1] for f in FIELDS}
NUMERIC = {cond_col(key, attr) for key in TEST_KEYS for attr, *_ in CONDITION_FIELDS}
PLC_INT = {cond_col(key, attr) for key in TEST_KEYS for attr, *_ in PLC_PARAM_FIELDS}


LIMIT_MARGIN = 2.0              # mm between the stroke end (Stroke/2) and the PLC travel limit


def travel_limit(stroke):
    """PLC travel limit (whole mm either side of home) for a stroke: Stroke/2 + 2 mm,
    rounded up - outside the PULL end (Stroke/2 + 1 mm). None without a stroke."""
    import math
    return None if stroke is None else math.ceil(stroke / 2 + LIMIT_MARGIN)


def plc_params_from_row(row):
    """The 14 parameter words of a model in D04200 order (int or None).

    Taken from each cable's test condition; a stored PLC word is used only
    where the condition field is empty. With the ladder formulas (p20-22)
        start       D02018 = D02000 - S x 10    ->  S = Stroke / 2 x 10
        PULL target D02004 = start + T x 100    ->  T = Stroke
        left limit  D02014 = D02000 + L x 100   ->  L = Stroke / 2 + 2 mm, rounded up
        right limit D02016 = D02000 - R x 100   ->  R = Stroke / 2 + 2 mm, rounded up
    The start is centred automatically: the test runs from -Stroke/2 to
    +Stroke/2 (+1 mm the PLC adds), so it covers both sides of home, and the
    travel limits sit just outside it (travel_limit).
    Position 1-3 are NOT sent to the PLC: they are the stroke positions where
    PULL1-3 / PUSH1-3 are read (pc_flow.capture_positions), inside the stroke.
    Operating speed = Speed; high jog speed = Speed; low jog speed = half of it.
    A value that comes out negative is left as is, so the parameter check rejects it.
    """
    from .plc import pc_profile as pp
    row = row or {}
    attr_of = {k: attr for attr, _l, k in PLC_PARAM_FIELDS}

    def num(axis, attr):
        v = row.get(cond_col(axis.upper(), attr))
        return None if v is None else float(v)

    out = []
    for axis, key, *_r in pp.PARAMS:
        speed = num(axis, "SPEED")
        derived = {
            "speed": speed,
            "jog_high": speed,
            "jog_low": None,
            "pull_travel": num(axis, "STROKE"),
            "limit_left": travel_limit(num(axis, "STROKE")),
            "limit_right": travel_limit(num(axis, "STROKE")),
            "meas_start": None if num(axis, "STROKE") is None else num(axis, "STROKE") / 2 * 10,
        }[key]
        v = derived if derived is not None else num(axis, attr_of[key])
        out.append(None if v is None else int(round(v)))
    for axis in pp.AXES:
        speed = out[pp.param_index(axis, "speed")]
        out[pp.param_index(axis, "jog_low")] = None if speed is None else max(1, round(speed / 2))
    return out

SCHEMA = (f"CREATE TABLE IF NOT EXISTS {TABLE} (ID INT AUTO_INCREMENT PRIMARY KEY, "
          + ", ".join(f"{c} {sql}" for c, _l, _u, sql in FIELDS) + ")")

# Columns from earlier versions, renamed with their data kept:
#   MM_<attr>      (single condition)  -> MM_SELECT_<attr>
#   MM_C1_<attr>   (condition 1)       -> MM_SELECT_<attr>
#   MM_C2_<attr>   (condition 2)       -> MM_SHIFT_<attr>
RENAMED_COLUMNS = {}
for _attr, _l, _u, _sql in CONDITION_FIELDS:
    RENAMED_COLUMNS[f"MM_{_attr}"] = (cond_col("SELECT", _attr), _sql)
    RENAMED_COLUMNS[f"MM_C1_{_attr}"] = (cond_col("SELECT", _attr), _sql)
    RENAMED_COLUMNS[f"MM_C2_{_attr}"] = (cond_col("SHIFT", _attr), _sql)
RETIRED_COLUMNS = ["MM_TEST_CABLE", "MM_SAVED_TO", "MM_DATE", "MM_TEST_RESULT"]


def available():
    return mysql is not None


def _connect(with_database=True):
    if mysql is None:
        raise RuntimeError("mysql-connector-python is not installed (pip install mysql-connector-python)")
    args = {"host": HOST, "port": PORT, "user": USER, "password": PASSWORD,
            "use_pure": True, "connection_timeout": 5}
    if with_database:
        args["database"] = DATABASE
    return mysql.connector.connect(**args)


@contextmanager
def cursor(commit=False, dictionary=False):
    conn = _connect()
    try:
        cur = conn.cursor(dictionary=dictionary)
        try:
            yield cur
            if commit:
                conn.commit()
        finally:
            cur.close()
    finally:
        conn.close()


def init_database():
    """Create the database and TBL_MODEL_MASTER if they don't exist."""
    conn = _connect(with_database=False)
    try:
        cur = conn.cursor()
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DATABASE}`")
        cur.close()
    finally:
        conn.close()
    with cursor(commit=True) as cur:
        cur.execute(SCHEMA)
        _migrate(cur)
        cur.execute(RESULTS_SCHEMA)
        cur.execute(GRAPHS_SCHEMA)
        _migrate_results(cur)
        cur.execute(ADMIN_SCHEMA)
        cur.execute(LOGIN_HISTORY_SCHEMA)
        cur.execute(SCANS_SCHEMA)


# ------------------------------------------------------------- test results
# One row per PLC test cycle (stage) of a completed part. An AT part gives
# two rows (SELECT, SHIFT), an MT part one row (BOTH); the rows of one part
# share TR_PART_UID, TR_LOT_VALUE and TR_LOT_RESULT.
#
# Values are the PLC's raw stored samples per channel (the channel -> cable
# and forward/return -> pull/push mapping is configuration, not stored as
# fact); TR_DETAIL keeps the full record as JSON (extra windows, limits,
# channel limit flags, PLC counters, completion evidence, scale/unit).
RESULTS_TABLE = "TBL_TEST_RESULTS"

_CH_COLS = [f"TR_CH{ch}_{d}_{i}" for ch in (1, 2) for d in ("FWD", "RET") for i in (1, 2, 3)]
RESULT_COLUMNS = (
    ["TR_PART_UID", "TR_DATETIME", "TR_MODEL", "TR_MODEL_TYPE", "TR_PART_NUMBER",
     "TR_STAGE", "TR_LABEL", "TR_STAGE_RESULT"]
    + _CH_COLS
    + ["TR_CH1_FINAL", "TR_CH2_FINAL", "TR_CH1_LIMIT_NG", "TR_CH2_LIMIT_NG",
       "TR_LOT_VALUE", "TR_LOT_RESULT", "TR_SOURCE", "TR_DETAIL",
       "TR_SPIKE_LIMIT", "TR_SPIKE_COUNT", "TR_SPIKES", "TR_LOT_NO"]
)
# Large JSON columns: not read by the result list
BULK_COLUMNS = ("TR_DETAIL", "TR_SPIKES")
# Spikes (Test Console Spike limit, PC profile): the limit (kgf), how many times the graph
# went past it, and each marked spike [{"dir": "pull", "x": mm, "load": kgf, "color": "#1565c0"}]
# (JSON; the colour is the trace's: PULL blue, PUSH orange).
# Added after the first release: _migrate_results adds them to an existing table.
SPIKE_COLUMNS = {"TR_SPIKE_LIMIT": "DECIMAL(14,3)", "TR_SPIKE_COUNT": "INT", "TR_SPIKES": "JSON"}
# Lot number: the 5-digit serial printed as @lotNo@ on this cable's part label (AT: each cable
# its own; MT: the one label's on both rows). Blank when no label printed (NG / INCOMPLETE).
# Added after the first release: _migrate_results adds it to an existing table.
LOT_NO_COLUMNS = {"TR_LOT_NO": "VARCHAR(16)"}

RESULTS_SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS {RESULTS_TABLE} (
        ID INT AUTO_INCREMENT PRIMARY KEY,
        TR_PART_UID VARCHAR(40) NOT NULL,
        TR_DATETIME DATETIME NOT NULL,
        TR_MODEL VARCHAR(100),
        TR_MODEL_TYPE VARCHAR(10),
        TR_PART_NUMBER VARCHAR(100),
        TR_STAGE VARCHAR(10),
        TR_LABEL VARCHAR(255),
        TR_STAGE_RESULT VARCHAR(10),
        {", ".join(f"{c} DECIMAL(14,3)" for c in _CH_COLS)},
        TR_CH1_FINAL DECIMAL(14,3),
        TR_CH2_FINAL DECIMAL(14,3),
        TR_CH1_LIMIT_NG TINYINT(1),
        TR_CH2_LIMIT_NG TINYINT(1),
        TR_LOT_VALUE VARCHAR(255),
        TR_LOT_RESULT VARCHAR(10),
        TR_SOURCE VARCHAR(50),
        TR_DETAIL JSON,
        TR_SPIKE_LIMIT DECIMAL(14,3),
        TR_SPIKE_COUNT INT,
        TR_SPIKES JSON,
        TR_LOT_NO VARCHAR(16),
        TR_CREATED TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        KEY idx_tr_part (TR_PART_UID),
        KEY idx_tr_lot (TR_LOT_VALUE),
        KEY idx_tr_lot_no (TR_LOT_NO),
        KEY idx_tr_datetime (TR_DATETIME)
    )
"""

# The Load-Stroke graph of a result row, as the Test Console drew it: one row per
# TBL_TEST_RESULTS row that has a graph (a SELECT / SHIFT cable of the PC profile),
# written in the same transaction and deleted with it. TG_GRAPH = {"pull": [[x, load]],
# "push": [...], "stroke", "positions", "limits"}.
GRAPHS_TABLE = "TBL_TEST_GRAPHS"

GRAPHS_SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS {GRAPHS_TABLE} (
        ID INT AUTO_INCREMENT PRIMARY KEY,
        TG_RESULT_ID INT NOT NULL,
        TG_PART_UID VARCHAR(40) NOT NULL,
        TG_STAGE VARCHAR(10),
        TG_GRAPH JSON NOT NULL,
        TG_CREATED TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uq_tg_result (TG_RESULT_ID),
        KEY idx_tg_part (TG_PART_UID),
        CONSTRAINT fk_tg_result FOREIGN KEY (TG_RESULT_ID) REFERENCES {RESULTS_TABLE} (ID) ON DELETE CASCADE
    )
"""


def _pc_result_rows(record, part_uid, source):
    """Rows for the plc.pdf profile: one per cable. CH1 holds that cable's own
    values (FWD = PULL 1-3, RET = PUSH 1-3, FINAL = largest value judged,
    LIMIT_NG = 1 when the cable is NG); CH2 is unused."""
    import json
    rows = []
    for st in record["stages"]:
        res = st.get("result") or {}
        row = {
            "TR_PART_UID": part_uid,
            "TR_DATETIME": record["time"].replace("T", " "),
            "TR_MODEL": record.get("model"), "TR_MODEL_TYPE": record.get("type"),
            "TR_PART_NUMBER": record.get("part_number"),
            "TR_STAGE": st["stage"].upper(),
            "TR_LABEL": record.get("label_shift") if st["stage"] == "shift" else record.get("label_select"),
            "TR_STAGE_RESULT": st.get("verdict"),
            "TR_CH1_FINAL": res.get("max"), "TR_CH2_FINAL": None,
            "TR_CH1_LIMIT_NG": None if res.get("ok") is None else int(not res["ok"]),
            "TR_CH2_LIMIT_NG": None,
            "TR_LOT_VALUE": record.get("label_select") or record.get("label_shift"),
            "TR_LOT_RESULT": record.get("verdict"),
            "TR_SOURCE": source,
            "TR_SPIKE_LIMIT": res.get("spike_limit"), "TR_SPIKE_COUNT": res.get("spike_count"),
            "TR_SPIKES": (json.dumps(res.get("spikes") or [], default=str)
                          if res.get("spike_limit") is not None else None),
            "TR_LOT_NO": record.get(f"lot_no_{st['stage']}") or None,
        }
        for ch in (1, 2):
            for d in ("FWD", "RET"):
                for i in (1, 2, 3):
                    row[f"TR_CH{ch}_{d}_{i}"] = None
        for d, key in (("FWD", "pull"), ("RET", "push")):
            for i, v in enumerate((res.get(key) or [])[:3]):
                row[f"TR_CH1_{d}_{i + 1}"] = v
        curve = res.get("curve")
        # not a TBL_TEST_RESULTS column: insert_test_results writes it to TBL_TEST_GRAPHS
        row["GRAPH"] = json.dumps(curve, default=str) if curve and (curve.get("pull") or curve.get("push")) else None
        row["TR_DETAIL"] = json.dumps({
            "profile": record.get("profile"), "part_id": record.get("part_id"), "started": record.get("started"),
            "verdict_basis": record.get("verdict_basis"), "counted": record.get("counted"),
            "reasons": record.get("reasons"), "result": {k: v for k, v in res.items() if k != "curve"},
            "snapshot": record.get("snapshot"),
            "evidence": (record.get("evidence") or {}).get(st["stage"]),
            "acquisition": (record.get("acquisition") or {}).get(st["stage"])}, default=str)
        rows.append(row)
    if not rows:                     # aborted before any cable ran: one row keeps the reason
        rows.append({c: None for c in RESULT_COLUMNS})
        rows[0].update({"TR_PART_UID": part_uid, "TR_DATETIME": record["time"].replace("T", " "),
                        "TR_MODEL": record.get("model"), "TR_MODEL_TYPE": record.get("type"),
                        "TR_PART_NUMBER": record.get("part_number"), "TR_STAGE": "PART",
                        "TR_LABEL": record.get("label_select") or record.get("label_shift"),
                        "TR_STAGE_RESULT": record.get("verdict"), "TR_LOT_RESULT": record.get("verdict"),
                        "TR_LOT_VALUE": record.get("label_select") or record.get("label_shift"),
                        "TR_SOURCE": source,
                        "TR_DETAIL": json.dumps({"part_id": record.get("part_id"), "reasons": record.get("reasons"),
                                                 "snapshot": record.get("snapshot")}, default=str)})
    return rows


def result_rows(record, part_uid, source):
    """TBL_TEST_RESULTS rows (dicts) for one completed part record from the part flow."""
    import json
    if record.get("profile") == "printing_program_old_pc_words":
        return _pc_result_rows(record, part_uid, source)
    rows = []
    for st in record["stages"]:
        meas = st.get("measurements") or {}
        samples = meas.get("samples") or {}
        finals = meas.get("finals") or {}
        flags = meas.get("channel_ng") or {}
        stage = st["stage"].upper()
        label = record.get("label_shift") if st["stage"] == "shift" else record.get("label_select")
        row = {
            "TR_PART_UID": part_uid,
            "TR_DATETIME": record["time"].replace("T", " "),
            "TR_MODEL": record.get("model"),
            "TR_MODEL_TYPE": record.get("type"),
            "TR_PART_NUMBER": record.get("part_number"),
            "TR_STAGE": stage,
            "TR_LABEL": label,
            "TR_STAGE_RESULT": st.get("verdict"),
            "TR_CH1_FINAL": finals.get(1), "TR_CH2_FINAL": finals.get(2),
            "TR_CH1_LIMIT_NG": None if flags.get(1) is None else int(bool(flags.get(1))),
            "TR_CH2_LIMIT_NG": None if flags.get(2) is None else int(bool(flags.get(2))),
            "TR_LOT_VALUE": record.get("label_select") or record.get("label_shift"),
            "TR_LOT_RESULT": record.get("verdict"),
            "TR_SOURCE": source,
            "TR_SPIKE_LIMIT": None, "TR_SPIKE_COUNT": None, "TR_SPIKES": None,   # no graph in this profile
            "TR_LOT_NO": record.get(f"lot_no_{st['stage']}") or record.get("lot_no_both") or None,
        }
        for ch in (1, 2):
            for d, key in (("FWD", "forward"), ("RET", "return")):
                for i in (1, 2, 3):
                    row[f"TR_CH{ch}_{d}_{i}"] = samples.get(ch, {}).get(key, {}).get(f"P{i}")
        detail = {k: v for k, v in st.items() if k != "measurements"}
        detail["measurements"] = {
            "samples": {str(ch): v for ch, v in samples.items()},
            "finals": {str(k): v for k, v in finals.items()},
            "limits": {str(k): v for k, v in (meas.get("limits") or {}).items()},
            "channel_ng": {str(k): v for k, v in flags.items()},
        }
        detail["verdict_basis"] = record.get("verdict_basis")
        row["TR_DETAIL"] = json.dumps(detail, default=str)
        rows.append(row)
    return rows


def insert_test_results(rows):
    """Insert the rows of one part, and their graphs (a row's "GRAPH", JSON text) into
    TBL_TEST_GRAPHS, in a single transaction.

    Idempotent per part: if rows with this TR_PART_UID already exist (a retry
    after a lost acknowledgement), nothing is inserted and 0 is returned.
    """
    if not rows:
        return 0
    sql = (f"INSERT INTO {RESULTS_TABLE} ({', '.join(RESULT_COLUMNS)}) "
           f"VALUES ({', '.join(['%s'] * len(RESULT_COLUMNS))})")
    graph_sql = (f"INSERT INTO {GRAPHS_TABLE} (TG_RESULT_ID, TG_PART_UID, TG_STAGE, TG_GRAPH) "
                 f"VALUES (%s, %s, %s, %s)")
    with cursor(commit=True) as cur:
        cur.execute(f"SELECT COUNT(*) FROM {RESULTS_TABLE} WHERE TR_PART_UID = %s FOR UPDATE",
                    (rows[0]["TR_PART_UID"],))
        if cur.fetchone()[0]:
            return 0
        for r in rows:                       # one by one: each graph needs its result row's ID
            cur.execute(sql, [r.get(c) for c in RESULT_COLUMNS])
            if r.get("GRAPH"):
                cur.execute(graph_sql, (cur.lastrowid, r["TR_PART_UID"], r.get("TR_STAGE"), r["GRAPH"]))
        return len(rows)


# ------------------------------------------------------------- scanned labels
# One row per traceability code ever scanned for a test. TS_TRACE is unique: a code
# that is in the table was tested before (OK, NG or incomplete) and is refused. A row
# is written when the scan is accepted (TS_RESULT "TESTING"), and its result when the
# part ends; a scan whose cable never started testing (STOP first) is removed again.
SCANS_TABLE = "TBL_SCANS"

SCANS_SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS {SCANS_TABLE} (
        ID INT AUTO_INCREMENT PRIMARY KEY,
        TS_TRACE VARCHAR(191) NOT NULL,
        TS_LABEL VARCHAR(255) NOT NULL,
        TS_MODEL VARCHAR(100),
        TS_MODEL_TYPE VARCHAR(10),
        TS_CABLE VARCHAR(10),
        TS_ALC_CODE VARCHAR(100),
        TS_PART_UID VARCHAR(40),
        TS_RESULT VARCHAR(12) NOT NULL DEFAULT 'TESTING',
        TS_SCANNED DATETIME NOT NULL,
        TS_UPDATED TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        UNIQUE KEY uq_ts_trace (TS_TRACE),
        KEY idx_ts_scanned (TS_SCANNED)
    )
"""


class DuplicateTrace(Exception):
    """The traceability code was scanned for a test before; .row is that scan."""

    def __init__(self, trace, row):
        self.trace, self.row = trace, row or {}
        when = self.row.get("TS_SCANNED")
        super().__init__(f"traceability code {trace} was already tested"
                         + (f" on {when:%Y-%m-%d %H:%M}" if hasattr(when, "strftime") else "")
                         + (f" ({self.row.get('TS_CABLE', '').upper()} {self.row.get('TS_RESULT')})"
                            if self.row.get("TS_RESULT") else ""))


def claim_trace(trace, label, model="", model_type="", cable="", alc=""):
    """Record a scanned traceability code; raises DuplicateTrace if it is already there.
    The unique key makes the check and the insert one step."""
    import datetime
    with cursor(commit=True, dictionary=True) as cur:
        try:
            cur.execute(f"INSERT INTO {SCANS_TABLE} (TS_TRACE, TS_LABEL, TS_MODEL, TS_MODEL_TYPE, TS_CABLE, "
                        f"TS_ALC_CODE, TS_SCANNED) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (trace, label, model, model_type, cable, alc, datetime.datetime.now()))
        except mysql.connector.IntegrityError:
            cur.execute(f"SELECT * FROM {SCANS_TABLE} WHERE TS_TRACE = %s", (trace,))
            raise DuplicateTrace(trace, cur.fetchone())


def finish_trace(trace, part_uid, result):
    with cursor(commit=True) as cur:
        cur.execute(f"UPDATE {SCANS_TABLE} SET TS_PART_UID = %s, TS_RESULT = %s WHERE TS_TRACE = %s",
                    (part_uid, result, trace))


def release_trace(trace):
    """Remove a scan whose cable was never tested (STOP before it started)."""
    with cursor(commit=True) as cur:
        cur.execute(f"DELETE FROM {SCANS_TABLE} WHERE TS_TRACE = %s AND TS_RESULT = 'TESTING'", (trace,))


def list_scans(limit=500):
    with cursor(dictionary=True) as cur:
        cur.execute(f"SELECT * FROM {SCANS_TABLE} ORDER BY ID DESC LIMIT %s", (int(limit),))
        return cur.fetchall()


def _migrate_results(cur):
    """Bring a TBL_TEST_RESULTS made by an earlier version up to date: add the spike
    columns, and move graphs stored in a TR_GRAPH column to TBL_TEST_GRAPHS, dropping
    the column (run after GRAPHS_SCHEMA)."""
    cur.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s", (DATABASE, RESULTS_TABLE))
    existing = {r[0].upper() for r in cur.fetchall()}
    previous = "TR_DETAIL"
    for column, sql in {**SPIKE_COLUMNS, **LOT_NO_COLUMNS}.items():
        if column not in existing:
            cur.execute(f"ALTER TABLE {RESULTS_TABLE} ADD COLUMN {column} {sql} AFTER {previous}")
            if column in LOT_NO_COLUMNS:
                cur.execute(f"ALTER TABLE {RESULTS_TABLE} ADD KEY idx_tr_lot_no ({column})")
        previous = column
    if "TR_GRAPH" in existing:
        cur.execute(f"INSERT IGNORE INTO {GRAPHS_TABLE} (TG_RESULT_ID, TG_PART_UID, TG_STAGE, TG_GRAPH) "
                    f"SELECT ID, TR_PART_UID, TR_STAGE, TR_GRAPH FROM {RESULTS_TABLE} WHERE TR_GRAPH IS NOT NULL")
        cur.execute(f"ALTER TABLE {RESULTS_TABLE} DROP COLUMN TR_GRAPH")


def _json_value(v):
    """A JSON column as read by the driver (text, bytes or already parsed) -> Python, or None."""
    import json
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        v = v.decode("utf-8")
    try:
        return json.loads(v) if isinstance(v, str) else v
    except ValueError:
        return None


def get_test_graph(row_id):
    """The stored Load-Stroke graph of one TBL_TEST_RESULTS row (from TBL_TEST_GRAPHS):
    {"pull": [[x, load]], "push": [...], "stroke", "positions", "limits"}, or None when
    the row has none."""
    with cursor() as cur:
        cur.execute(f"SELECT TG_GRAPH FROM {GRAPHS_TABLE} WHERE TG_RESULT_ID = %s", (int(row_id),))
        row = cur.fetchone()
    return _json_value(row[0]) if row else None


def get_test_record(row_id):
    """What the Report page shows for one TBL_TEST_RESULTS row beyond the list columns:
    {"detail": TR_DETAIL (limits, positions, problems, ...), "graph": its stored graph}
    (either None when missing)."""
    with cursor() as cur:
        cur.execute(f"SELECT r.TR_DETAIL, g.TG_GRAPH FROM {RESULTS_TABLE} r "
                    f"LEFT JOIN {GRAPHS_TABLE} g ON g.TG_RESULT_ID = r.ID WHERE r.ID = %s", (int(row_id),))
        row = cur.fetchone()
    if not row:
        return {"detail": None, "graph": None}
    return {"detail": _json_value(row[0]), "graph": _json_value(row[1])}


def _migrate(cur):
    """Bring a TBL_MODEL_MASTER made by an earlier version up to date."""
    cur.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s", (DATABASE, TABLE))
    existing = {r[0].upper() for r in cur.fetchall()}
    # Old single condition -> condition 1, keeping the data
    for old, (new, sql) in RENAMED_COLUMNS.items():
        if old in existing and new not in existing:
            cur.execute(f"ALTER TABLE {TABLE} CHANGE COLUMN {old} {new} {sql}")
            existing.discard(old)
            existing.add(new)
    # Any other missing column, placed after its neighbour in table order
    previous = "ID"
    for column, _label, _unit, sql in FIELDS:
        if column not in existing:
            sql = sql.replace(" NOT NULL UNIQUE", "")   # MM_MODEL always exists already
            cur.execute(f"ALTER TABLE {TABLE} ADD COLUMN {column} {sql} AFTER {previous}")
        previous = column
    for column in RETIRED_COLUMNS:
        if column in existing:
            cur.execute(f"ALTER TABLE {TABLE} DROP COLUMN {column}")


# ------------------------------------------------------------------ models
SEARCH_COLUMNS = ["MM_MODEL", "MM_PART_NUMBER", "MM_CUSTOMER_NAME", "MM_ALC_CODE"]


def list_models(search=""):
    sql = f"SELECT ID, {', '.join(COLUMNS)} FROM {TABLE}"
    args = ()
    if search:
        sql += " WHERE " + " OR ".join(f"{c} LIKE %s" for c in SEARCH_COLUMNS)
        args = tuple(f"%{search}%" for _ in SEARCH_COLUMNS)
    sql += " ORDER BY MM_MODEL"
    with cursor(dictionary=True) as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def get_model(model):
    with cursor(dictionary=True) as cur:
        cur.execute(f"SELECT ID, {', '.join(COLUMNS)} FROM {TABLE} WHERE MM_MODEL = %s", (model,))
        return cur.fetchone()


def part_key(part):
    """A part number as compared on the Test Console: letters and digits only, upper case
    (43790-BM400, 43790 bm400 and 43790BM400 are the same part)."""
    return re.sub(r"[^0-9A-Z]", "", (part or "").upper())


def get_models_by_part(part):
    """The models whose MM_PART_NUMBER is this part number (case, spaces and dashes
    ignored), ordered by MM_MODEL. More than one means the part number is ambiguous."""
    key = part_key(part)
    if not key:
        return []
    with cursor(dictionary=True) as cur:
        cur.execute(f"SELECT ID, {', '.join(COLUMNS)} FROM {TABLE} "
                    f"WHERE MM_PART_NUMBER IS NOT NULL AND MM_PART_NUMBER <> '' ORDER BY MM_MODEL")
        return [r for r in cur.fetchall() if part_key(r.get("MM_PART_NUMBER")) == key]


def save_model(row):
    """Insert a new model, or update it if MM_MODEL already exists.

    Only the columns present in row are written; an existing model keeps
    the values of the others (e.g. the PLC parameter words, not on the form).
    """
    cols = [c for c in COLUMNS if c in row]
    values = [row[c] for c in cols]
    updates = ", ".join(f"{c} = VALUES({c})" for c in cols if c != "MM_MODEL")
    sql = (f"INSERT INTO {TABLE} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
           f"ON DUPLICATE KEY UPDATE {updates}")
    with cursor(commit=True) as cur:
        cur.execute(sql, values)


def delete_model(model):
    with cursor(commit=True) as cur:
        cur.execute(f"DELETE FROM {TABLE} WHERE MM_MODEL = %s", (model,))
        return cur.rowcount


def last_lot_no(model):
    """The highest lot number (@lotNo@ serial) saved for this model, 0 if none: where a
    model's own label serial carries on from when it has no counter yet (see
    test_console._next_lot_no)."""
    with cursor() as cur:
        cur.execute(f"SELECT MAX(CAST(TR_LOT_NO AS UNSIGNED)) FROM {RESULTS_TABLE} "
                    f"WHERE TR_MODEL = %s AND TR_LOT_NO REGEXP '^[0-9]+$'", (model,))
        row = cur.fetchone()
    return int(row[0]) if row and row[0] is not None else 0


PART_RESULTS = ("OK", "NG", "INCOMPLETE", "ABORTED")


def list_test_results(date_from=None, date_to=None, model="", text="", lot_result="", limit=2000, stage=""):
    """TBL_TEST_RESULTS rows (newest first) for the Report page.

    date_from / date_to: datetime.date, inclusive. text matches the label or
    lot value. lot_result: "" (all) or one of PART_RESULTS (the part's result).
    stage: "" (all) or a TR_STAGE such as "SELECT" / "SHIFT".
    """
    import datetime as _dt
    where, args = [], []
    if date_from:
        where.append("TR_DATETIME >= %s")
        args.append(_dt.datetime.combine(date_from, _dt.time.min))
    if date_to:
        where.append("TR_DATETIME < %s")
        args.append(_dt.datetime.combine(date_to + _dt.timedelta(days=1), _dt.time.min))
    if model:
        where.append("TR_MODEL LIKE %s")
        args.append(f"%{model}%")
    if text:
        where.append("(TR_LABEL LIKE %s OR TR_LOT_VALUE LIKE %s OR TR_LOT_NO LIKE %s)")
        args += [f"%{text}%", f"%{text}%", f"%{text}%"]
    if lot_result in PART_RESULTS:
        where.append("TR_LOT_RESULT = %s")
        args.append(lot_result)
    if stage:
        where.append("TR_STAGE = %s")
        args.append(stage)
    sql = (f"SELECT ID, {', '.join(c for c in RESULT_COLUMNS if c not in BULK_COLUMNS)} FROM {RESULTS_TABLE}"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY TR_DATETIME DESC, ID DESC LIMIT %s")
    args.append(int(limit))
    with cursor(dictionary=True) as cur:
        cur.execute(sql, args)
        return cur.fetchall()


# ------------------------------------------------------------- users / logins
# Operator accounts for the pages behind a sign-in (Admin, Model Settings,
# COM Setting), as in the FeederCable tester. Passwords are stored only as a
# salted PBKDF2-SHA256 hash (AD_SALT + AD_PWD_HASH), never as text.
ADMIN_TABLE = "TBL_ADMIN"
LOGIN_HISTORY_TABLE = "TBL_LOGIN_HISTORY"

ADMIN_SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS {ADMIN_TABLE} (
        AD_ENO VARCHAR(50) PRIMARY KEY,
        AD_ENAME VARCHAR(100),
        AD_SALT CHAR(32) NOT NULL,
        AD_PWD_HASH CHAR(64) NOT NULL,
        AD_DESIG VARCHAR(100),
        AD_DEPT VARCHAR(100),
        AD_CREATED TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        AD_MODIFIED TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    )
"""

LOGIN_HISTORY_SCHEMA = f"""
    CREATE TABLE IF NOT EXISTS {LOGIN_HISTORY_TABLE} (
        ID INT AUTO_INCREMENT PRIMARY KEY,
        LH_DATETIME DATETIME NOT NULL,
        LH_PAGE VARCHAR(50),
        LH_ENO VARCHAR(50),
        LH_ENAME VARCHAR(100),
        LH_RESULT VARCHAR(10),
        LH_REASON VARCHAR(200),
        KEY idx_lh_datetime (LH_DATETIME)
    )
"""


def list_users():
    with cursor(dictionary=True) as cur:
        cur.execute(f"SELECT AD_ENO, AD_ENAME, AD_DESIG, AD_DEPT FROM {ADMIN_TABLE} ORDER BY AD_ENO")
        return cur.fetchall()


def get_user(eno):
    with cursor(dictionary=True) as cur:
        cur.execute(f"SELECT * FROM {ADMIN_TABLE} WHERE AD_ENO = %s", (eno,))
        return cur.fetchone()


def save_user(eno, ename, desig, dept, salt=None, pwd_hash=None):
    """Insert or update a user. salt/pwd_hash None on update = keep the current password."""
    with cursor(commit=True) as cur:
        cur.execute(f"SELECT AD_ENO FROM {ADMIN_TABLE} WHERE AD_ENO = %s", (eno,))
        if cur.fetchone():
            if pwd_hash:
                cur.execute(f"UPDATE {ADMIN_TABLE} SET AD_ENAME=%s, AD_DESIG=%s, AD_DEPT=%s, AD_SALT=%s, "
                            f"AD_PWD_HASH=%s WHERE AD_ENO=%s", (ename, desig, dept, salt, pwd_hash, eno))
            else:
                cur.execute(f"UPDATE {ADMIN_TABLE} SET AD_ENAME=%s, AD_DESIG=%s, AD_DEPT=%s WHERE AD_ENO=%s",
                            (ename, desig, dept, eno))
            return "updated"
        if not pwd_hash:
            raise ValueError("A new user needs a password")
        cur.execute(f"INSERT INTO {ADMIN_TABLE} (AD_ENO, AD_ENAME, AD_SALT, AD_PWD_HASH, AD_DESIG, AD_DEPT) "
                    f"VALUES (%s, %s, %s, %s, %s, %s)", (eno, ename, salt, pwd_hash, desig, dept))
        return "added"


def delete_user(eno):
    with cursor(commit=True) as cur:
        cur.execute(f"DELETE FROM {ADMIN_TABLE} WHERE AD_ENO = %s", (eno,))
        return cur.rowcount


def record_login(page, eno, ename, ok, reason=""):
    import datetime as _dt
    with cursor(commit=True) as cur:
        cur.execute(f"INSERT INTO {LOGIN_HISTORY_TABLE} (LH_DATETIME, LH_PAGE, LH_ENO, LH_ENAME, LH_RESULT, LH_REASON) "
                    f"VALUES (%s, %s, %s, %s, %s, %s)",
                    (_dt.datetime.now().replace(microsecond=0), page, eno, ename,
                     "SUCCESS" if ok else "FAILED", reason[:200]))


def list_login_history(limit=200):
    with cursor(dictionary=True) as cur:
        cur.execute(f"SELECT LH_DATETIME, LH_PAGE, LH_ENO, LH_ENAME, LH_RESULT, LH_REASON FROM {LOGIN_HISTORY_TABLE} "
                    f"ORDER BY LH_DATETIME DESC, ID DESC LIMIT %s", (int(limit),))
        return cur.fetchall()
