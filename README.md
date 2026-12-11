# FrictionTester

Tkinter desktop app for a friction tester driven by a PLC (RS232), two loadcell indicators
(RS232) and an NI USB-6210 DAQ. OK parts get a label from the Windows printer `FTM_PRINTER`.

## Setup

1. Install the [NI-DAQmx driver](https://www.ni.com/en/support/downloads/drivers/download.ni-daq-mx.html) (required for the USB-6210).
2. Install the app (Git Bash, in this folder; run it again after every update):
   ```
   bash install.sh                  # options: --no-database  --no-shortcut  --no-exe
   ```
   It creates `venv/`, installs `requirements.txt`, creates / migrates the MySQL tables
   (`init_db.py`), checks the NI-DAQmx driver and the `FTM_PRINTER` printer, builds
   **`FrictionTester.exe`** (PyInstaller, a few minutes; it sits in this folder next to its
   `_internal/` folder and uses the same `settings.json`, `data/` and templates) and puts a
   **Friction Tester** shortcut to it on the desktop. `settings.json`, `data/` and the database are kept.
3. Run: the desktop shortcut or `FrictionTester.exe`; from source: `run.bat` (or `python main.py`).
4. Tests (no hardware; the PLC cycle runs against a ladder model in `tests/plc_simulator.py`, which
   the app itself never uses): `python -m pytest tests -q`
5. Database (MySQL; connection at the top of `friction_tester/db.py`). The app creates the database
   and tables on first use; to set them up beforehand, or to check the connection:
   ```
   python init_db.py                          # create database `friction` + all tables, list them
   python init_db.py --check                  # only test the connection and list the tables
   python init_db.py --admin E1001 "Kumar"    # also add / reset a sign-in user (password prompted)
   ```
   Safe to re-run: existing data is kept and older tables are migrated.
6. Label printer: install it in Windows under the name `FTM_PRINTER` and put the `.prn` label files
   in `prn_templates/` (see [Label printing](#label-printing)).

## PLC profile: plc kd.pdf (client's updated reference)

`test.integration.mode = "kd"` (the default) follows the client's reference program `plc kd.pdf`
(NEW NLF MC KOREA MODIFY 09_06_25.xgwx, one X axis) and its automatic cycle `plc Auto.pdf`:
ORIGIN = M00050 with the PLC's homing state D05000; RUN = software start M00029, the PLC runs the
test (step D05010) and the app takes the verdict M0000C/M0000D and results. Writes stay off until
the PLC's Cnet Modbus areas are verified. Details and open
items: [docs/plc_kd_profile.md](docs/plc_kd_profile.md); read-only check: `python tools/plc_diag.py`.
Everything in the full project printout (`plc kd All.pdf`: hardware, parameters, Cnet, comment
table, both programs): [docs/nlf_project_reference.md](docs/nlf_project_reference.md).

## PLC profile: PRINTING PROGRAM OLD

`test.integration.mode = "pc_interface"` drives the XG5000 program *PRINTING PROGRAM
OLD.xgwx* (`plc.pdf`) through its PC word interface: commands D04100–D04102, echoes D04000–D04002,
status D04003–D04005, parameters D04200–D04213 (echo D04007–D04020). Address map with page
references, handshakes, commissioning settings and the unresolved machine items:
[docs/plc_pc_interface.md](docs/plc_pc_interface.md); all settings with defaults:
[docs/settings.example.json](docs/settings.example.json).

**Nothing is written to the PLC** until `test.machine_profile.mapping.verified`, `live_writes_enabled`
and `command_owner_confirmed` are all true. PULL/PUSH completion needs native M reads
(`internal_bits_enabled`) unless `stroke_completion = "position_fallback"` is chosen after validation;
testing (MT and AT: both cables together) needs `mt_parallel_verified`; results stay INCOMPLETE until `measurement.judge`, `force_sign` and
`limit_bounds` are set. Until then the Test Console monitors and explains what is missing.

- **Machine test**: on the machine PC run `python tools/enable_machine_test.py` (backs up
  `settings.json`, turns PLC writes, native M reads and commissioning evaluation rules on; MT and alarm
  reset stay off). `--show` prints the values, `--disable` turns writes off again.
- **Cable routine**: fixture checks (configurable) → home if not referenced → measurement-start
  positioning → PULL / PUSH with force acquisition → evaluation.
- **MT and AT**: (armed automatically) SELECT label → SHIFT label → both routines together → one part.
- **Model parameters**: Model Settings → *PLC Parameters*; sent when both axes are idle, confirmed by
  readback, frozen for the active part.
- **STOP** cancels the application sequence and clears its requests; the screen says *machine stop NOT
  confirmed* — this program has no PC stop command. Use the machine's emergency stop.
- **Faults** (timeouts, disconnects, drive faults) latch: RUN is refused until the machine is
  inspected and STOP acknowledges the fault.
- **ORIGIN / Move Origin** run the home handshake; **ALARM RESET** sends one pulse of
  `timeouts.alarm_reset_pulse` (0.5 s; null / 0 disables it) through the PLC's local/PC arbitration.
- **Results**: OK / NG are counted; INCOMPLETE / ABORTED are saved with reasons and not counted. Parts are
  saved idempotently with a backlog file; counters change on the confirmed save; RUN waits while a
  part is unsaved.
- **Next part**: once an OK / NG part is confirmed saved, the panels, graphs and scan boxes clear
  and the status asks for the next part of the same model; INCOMPLETE / ABORTED parts stay on
  screen so their reasons can be read.
- **Labels**: the model's part number and ALC code must be on the label; the `T` field is the
  traceability code, which must be new (`TBL_SCANS`, `test.scan.unique_trace`).
- Log: `<Saved to>/plc_events_YYYYMMDD.log`.

Settings from earlier versions are migrated on load (kept; changes listed under `"migrated"`).

### Other ladder (not this machine): shared cycle

`"shared_cycle"` belongs to a different program ("NEW NLF MC KOREA": M00029 start, step D05010,
verdict M0000C/M0000D) — see [docs/plc_shared_cycle.md](docs/plc_shared_cycle.md). `"independent"`
keeps the generic per-cable start/done handshake.

## Test Console

Opens at startup; saved devices are connected automatically in the background.
Laid out like the LabVIEW *Friction Test Machine* measurement screen:

- **SELECT CABLE** (Loadcell 01) and **SHIFT CABLE** (Loadcell 02), each with TEST CONDITION
  (speed, delay, stroke, positions 1–3, LOAD min ~ max), TEST RESULTS (PULL1–3, PUSH1–3, means,
  Max, OK/NG — OK when every |reading| is within the LOAD range), a Load vs Stroke graph
  (zoom / Fit / pan) and live LOAD (from the loadcell), STROKE and SPEED (no source yet).
- Bottom bar per cable: **Actuator Control** (SERVO ON/OFF, ALARM RESET, Move Origin),
  Forward/Backward/Part sensor lamps (P inputs in `settings.json` → `test.<cable>.forward_sensor / backward_sensor / part_sensor`, read through `machine_profile.mapping`)
  and the clamp counter.
- Right-hand panel, as on the LabVIEW screen:
  - **Model Set** — models from `TBL_MODEL_MASTER`; select one and press **Model Change** to load
    its SELECT CABLE and SHIFT CABLE conditions into the two panels.
  - **Saved to** folder (default `data/`, opened by **OPEN**) and **Saved Number** per cable.
  - **Lot** (Lot Qty / In Box, the open box's progress, "Print lot label") and **O.K/N.G Counter** (A day / Cumulative, each
    with **Del**). Day counts reset at the date change. `record_result()` updates them.
  - **Scan Result** — SELECT and SHIFT text boxes for the scanned barcodes.
  - **Test Run, Test Stop, Move Origin** (RUN / STOP / ORIGIN).

### Closing

The window's X runs the shutdown, in order: if a part is mid-test (a cycle running,
or an AT part with SELECT done and SHIFT not) it asks first; then the PLC monitor, live polling and
test flow are stopped; reads in progress get a moment to finish and result rows still being written
to `TBL_TEST_RESULTS` up to 10 s; then the PLC, both loadcells and the NI DAQ task are released,
each on its own with a time limit, so one stuck driver can't keep the others open; then the
window closes and the process ends. Nothing is written to the PLC on close; a running machine cycle
is left to the machine. Ctrl+C, closing the console window and Python exiting on an error release the
devices too.
- The status box lists any device that isn't connected.

### Test results table

Each confirmed part is saved to MySQL table **`TBL_TEST_RESULTS`** (created automatically), one row
per PLC test cycle: an AT part gives two rows (`TR_STAGE` = SELECT, SHIFT), an MT part one (BOTH).
Rows of one part share `TR_PART_UID`.

In the *PRINTING PROGRAM OLD* profile each row is one cable: `TR_CH1_FWD_1..3` = PULL 1–3,
`TR_CH1_RET_1..3` = PUSH 1–3, `TR_CH1_FINAL` = largest judged value, `TR_CH1_LIMIT_NG` = 1 when the
cable is NG (CH2 unused); `TR_DETAIL` holds the judgement, problems and sample counts.

| Columns | Content |
|---|---|
| `TR_DATETIME`, `TR_MODEL`, `TR_MODEL_TYPE`, `TR_PART_NUMBER` | when and what was tested |
| `TR_STAGE`, `TR_LABEL`, `TR_STAGE_RESULT` | the cycle, the label scanned for it, the PLC's overall verdict for that cycle |
| `TR_CH1_FWD_1..3`, `TR_CH1_RET_1..3`, `TR_CH2_…` | PLC stored samples at positions 1–3, raw counts |
| `TR_CH1_FINAL`, `TR_CH2_FINAL`, `TR_CH1_LIMIT_NG`, `TR_CH2_LIMIT_NG` | PLC final values (D01250 / D01253) and channel limit flags |
| `TR_LOT_VALUE` | the part's lot: its SELECT label |
| `TR_LOT_RESULT` | the part's result: OK only if every cycle of the part is OK |
| `TR_SOURCE`, `TR_DETAIL` | where the result came from (PLC / PLC shared cycle); full JSON (extra windows, limits, PLC counters, evidence) |

### Report page

**Report** in the sidebar shows `TBL_TEST_RESULTS`: filter by date range, model, label / lot and
lot result (OK / NG), see the part summary (parts, OK, NG, yield, PLC cycles), click a row for its
readings against the LOAD limits, the reason it was NG / INCOMPLETE and a small preview of its
stored Load-Stroke graph (click the preview to enlarge it), and **EXPORT CSV** to save the filtered
rows.

### Loading a model

Type or scan a part number into **PART NO** and press Enter (or pick it in the list and press
MODEL CHANGE). The app fetches the model with that part number (`MM_PART_NUMBER`; case, spaces and
hyphens ignored) from `TBL_MODEL_MASTER`: model, Type and the SELECT / SHIFT test conditions. Unknown
part numbers show a "Part not found" pop-up; a part number on more than one model shows a pop-up
naming those models and nothing is loaded. While typing, the list narrows to the matching part
numbers (those starting with the typed text first) and opens under the box: Up / Down pick one,
Enter loads it, Escape closes the list. Every scanned label
must contain the loaded part number (spaces and hyphens ignored); a label for another part shows a
"Wrong label" pop-up and no test starts. RUN also needs a part number and a Lot Qty.

### Test flow (by model Type)

Load a model with **Model Change** (its Type, MT or AT, comes from Model Settings) and set the
Lot Qty. **No RUN is needed**: once the Test Console is open, the axes are home (home on open), the
parameters are confirmed and nothing else blocks a part, the SELECT box is outlined and focused.

- **MT and AT** — scan the **SELECT** label → the SHIFT box is outlined and focused → scan the
  **SHIFT** label → SELECT and SHIFT CABLE tests start **at the same time** → part complete when
  both finish → the SELECT box is focused again for the next part. Nothing moves until both labels
  are accepted; an axis away from origin is homed after the SHIFT label, then the test starts.
- The SHIFT box is refused before the SELECT label; the second label must not be the first one's.
- RUN still works: it arms the flow (useful after the Lot Qty is set) and reports why it cannot.
- PC interface mode only; the shared-cycle / kd modes (PLC runs the cycle) keep AT one cable at a time.

A label (ISO 15434 2D code: `[)>` `06`, `V` supplier, `P` part number, `S` ALC code, `T`
traceability code, `C` values) is accepted only if it holds the loaded model's **part number and ALC
code** (case, dashes and spaces ignored) and its **traceability code** (the `T` field) was never tested before (`TBL_SCANS`; refused
whatever the earlier result was). Labels print only when both cables are OK: AT prints two (SELECT,
SHIFT), MT one label for the part.

Bench use only: `test.skip_scan = true` starts tests from RUN with no label (MT: RUN → both; AT:
RUN → SELECT, RUN again → SHIFT); results are saved with an empty label.

After a part completes the flow waits for the next part's SELECT label. Scans in the wrong box or
while a test is running are refused with a message. **STOP** cancels the part or the scanned
labels (their codes are freed) and the flow waits for a SELECT label again (pulses `test_stop` if
set). While it waits for labels, ORIGIN, alarm reset and jog work. Model Change is blocked while a flow is active.

Each cable test uses a PLC handshake set in `settings.json` → `test.commands`: the app pulses
`start_select` / `start_shift` and waits (up to 5 min) for `done_select` / `done_shift` to turn ON.
Until these addresses are set, the flow stops at the first test with a message saying so.

**Temporary RUN address — `test.commands.test_run = M00029`** (the ladder's start request; see
`TEMPORARY_COMMANDS` in `friction_tester/config.py`, used while the saved value is blank). When a
cable has no `start_` / `done_` bits, RUN starts the machine with it instead: **one** 0.3 s pulse per
machine cycle (MT: one for both cables; AT: one per stage), and the end of the cycle is read from the
ladder (step D05010 back to 0 with one OK or NG counter increment; the PLC's verdict is the result).
The pulse is written only when `test.integration.shared.mapping.verified` and `live_start_enabled`
are both true — under the unverified mapping M00029 and the output P00029 are the same Modbus coil —
otherwise the flow stops with a message and nothing is written. Nothing is retried; a cycle that
ends without a counted result is not recorded. **ORIGIN** (`move_origin`) has no address yet.

The machine buttons (Servo, Alarm Reset, Move Origin, Test Run, Test Stop) write PLC bits set in
`settings.json` → `test.commands` (e.g. `"test_run": "M0100"`). They are empty by default; until
an address is set, the button only reports that in the status box.

The automatic test sequence (recording PULL/PUSH) is not implemented yet;
`CablePanel.show_results()`, `set_live()` and `plot` are where it will report.

### Label printing

When a part is judged **OK**, the PRN Template of the loaded model (Model Settings) is sent as a RAW
print job to the Windows printer in `test.printer_name` (default **`FTM_PRINTER`**); NG, INCOMPLETE
and ABORTED parts print nothing. The code is in `friction_tester/label_printer.py` (Windows spooler
through `ctypes`, no extra package).

- The `.prn` file must already be in the printer's language (ZPL, TSPL, EPL…); it is sent byte for
  byte after these placeholders are filled in, if present: `{MODEL}` `{TYPE}` `{PART_NUMBER}`
  `{CUSTOMER}` `{ALC_CODE}` `{LABEL}` `{LABEL_SELECT}` `{LABEL_SHIFT}` `{VERDICT}` `{DATE}` `{TIME}`
  `{DATETIME}` `{YYYYMMDD}` `{HHMMSS}`.
- The template is taken when the model is loaded with **Model Change** — after setting or changing a
  model's template, load the model again.
- Printing runs on a worker thread. A failure (printer missing or offline, file not found) or a model
  without a template is shown in the status line; each print is logged as `LABEL` in the event log.

### Lot (box) and lot label (as in the FeederCable tester)

`friction_tester/lot_label.py`, template `prn_templates/LOTPRN.prn` (35 x 25 mm TSPL, copied from
FeederCable), printer **`LOTPRINTER`** (`test.lot_printer_name`) - its own printer and stock, so a lot
label is never read as a part label.

- **Lot Qty** (how many good parts make one box) is typed for **every Model Change** (the box is
  emptied on load; focus goes to it, Enter moves on to the SELECT box). No test starts without it.
- **In Box** counts saved OK parts into the open box (`x/qty`); a model load starts a fresh box from 0,
  nothing is carried over. A batch is numbered on its first part.
- Box full: a modal **"Lot quantity reached!"** dialog. **OK** (Enter / space) prints the lot label;
  Escape or the window X does not (logged). The panel keeps showing the full box until the next part.
- **Print lot label** (Lot card) switches the lot label off / on (saved; needs a sign-in).
- **SCAN ON / OFF** (Scan Result card): OFF lets RUN start a part without labels and enables RUN / STOP (saved; needs a sign-in, only between parts).
- A Model Change, leaving the Test Console or closing the program with a part-filled box asks first.
- **Report page - PRINT BATCH LABEL**: for a box left part-filled. Type one model in the Model filter
  and the BOX QTY; the label takes the model's part number / ALC and the lot of its newest OK part in
  the filtered dates.
- Placeholders: `@partNumber@` `@modelName@` `@alcCode@` `@vendorCode@` (the scanned label's V field)
  `@eoNumber@` `@lotNo@` (the box's last traceability code) `@serialNo@` `@lotQty@` `@lotCount@`
  `@empCode@` `@machineID@` (`test.machine_id`, default 2 - Machine ID on the COM Setting page) `@machineID_NoAlphabet@` `@ddMMyy@` `@dd/MM/yy@` `@HH:mm:ss@`.
  Each lot event is logged as `LOT`.

## Admin

Opening **Admin**, **Model Settings** or **COM Setting** shows a sign-in screen first (every time;
Cancel goes back to the previous page). The Test Console and Report need no sign-in.

The Admin page (as in the FeederCable tester) manages the operator accounts in `TBL_ADMIN`:
Employee ID, Name, Password, Designation, Department, with Save / Update, Delete and Clear. Passwords
are stored only as salted PBKDF2 hashes; when editing a user, leave Password empty to keep it. Every
sign-in attempt (page, employee, result, reason) is recorded in `TBL_LOGIN_HISTORY` and shown on the
Admin page. A user can also be added, or a forgotten password reset, from the PC with
`python init_db.py --admin E1001 "Name"`. A built-in recovery account (hash in `friction_tester/auth.py`) always works, so the
machine is never locked out when there are no users yet or the database is down.

## Model Settings

Models are stored in MySQL table **`TBL_MODEL_MASTER`** (database `friction` on the local MySQL
server). The connection (host, port, user, password, database) is set at the top of
`friction_tester/db.py`. The database and table are created automatically on first open.

| Column | Field |
|---|---|
| `MM_MODEL` (unique) | Model |
| `MM_TYPE` | Type — MT or AT (drop-down) |
| `MM_PART_NUMBER` | Part Number |
| `MM_CUSTOMER_NAME` | Customer Name |
| `MM_ALC_CODE` | ALC Code |
| `MM_PRN_TEMPLATE` | PRN Template — chosen from the `.prn` files in `prn_templates/`; printed for every OK part ([Label printing](#label-printing)) |
| `MM_SELECT_SPEED`, `MM_SHIFT_SPEED` | SELECT CABLE / SHIFT CABLE test condition — Speed, mm/Sec |
| `MM_SELECT_DELAY_TIME`, `MM_SHIFT_DELAY_TIME` | Delay Time, Sec |
| `MM_SELECT_STROKE`, `MM_SHIFT_STROKE` | Stroke, mm |
| `MM_SELECT_POSITION_1/2/3`, `MM_SHIFT_POSITION_1/2/3` | Position 1–3, mm |
| `MM_SELECT_LOAD_MIN/MAX`, `MM_SHIFT_LOAD_MIN/MAX` | LOAD min ~ max, kgf |

A table made by an earlier version is updated automatically, keeping its data: a single test
condition or "condition 1" becomes SELECT CABLE, "condition 2" becomes SHIFT CABLE, and the
old Test Cable / Saved to / Date / Test Result columns are dropped.

The top of the page has three boxes — Model Information, SELECT CABLE and SHIFT CABLE (each
condition laid out like the Test Console: Speed / Delay / Stroke beside Position 1–3, LOAD
underneath). The model list is below, searchable by model, part number, customer or ALC code.
Empty fields are stored as NULL.

Buttons:
- On opening, the form is locked and only **NEW** is available.
- **NEW** clears and unlocks the form. **SAVE** adds the model; if that model name already exists
  it asks before overwriting.
- Clicking a model in the list opens it for editing (the Model name is locked — it is the key).
  **SAVE** updates it, **DELETE** removes it (with confirmation) and locks the form again.
- All buttons are disabled while a database operation is running.

## COM Setting page

One card per device group on the left, the communication log on the right. Every row has the
same columns (Device, COM Port, Baud Rate, ID, actions, status) and a coloured status label.
**Rescan Ports** refreshes COM ports and NI devices; **Save** writes `settings.json` next to
`main.py` (git-ignored, machine-specific).

**PLC – LS XGB (RS232, Modbus RTU 8N1),** as in the EOL tester. CONNECT opens the port and checks
the PLC answers (coil 0, three tries). TEST reads the *Test bits* (XGB bit addresses such as
`P0000`, `M0010`; coil = word × 16 + hex bit, so `M0067` → 103). *Register* + READ reads D
registers (`D0001`, N points) and shows raw values plus 32-bit float in both word orders.

**Loadcells L1 / L2 – KOMEIN AM-50LW indicators (RS232, 8N1, 2400–57600 baud).** No station ID
on the page (as in the EOL tester). CONNECT detects the mode:

- If the indicator is streaming (F-40 = `000`), TEST takes the next `ST,NT,+01234.5` frame
  (`ER` is reported as an error); ZERO is unavailable.
- Otherwise it is polled in command mode with the loadcell number as ID: TEST sends `ID01P` (L1) /
  `ID02P` (L2) and parses `ID,01,+01234.5`; ZERO sends `ID01Z`. Set F-40 on the indicators to
  `001` and `002` to match.

If a COM port (PLC or loadcell) is refused ("Access is denied"), another program has it open —
usually LabVIEW (the old Friction Test program) or NI MAX holding it through NI-VISA; close them,
including from the system tray. Otherwise it is an earlier FrictionTester stuck in the background
(Task Manager → Details → end `python.exe` / `pythonw.exe`); failing that, replug the USB-serial
adapter or restart the PC. Only one copy of the app can run (a second start shows "already running"),
and a port used twice inside the app (e.g. PLC and a loadcell both on COM11) is reported by name. The
saved PLC and loadcells are connected at startup in the background; COM Setting shows those
connections once they finish, and pressing CONNECT meanwhile waits for them instead of opening the
port again.

**NI DAQ – NI USB-6210 analog inputs.** Device (prefers a 6210), wiring mode, sample rate and
samples per reading, then one row per sensor: **Loadcell 1, Loadcell 2, LVDT 1, LVDT 2**. Each row
picks a channel and shows the screw-terminal pins it uses (Differential: `ai0` → `AI0+ / AI8−`,
`ai1` → `AI1 / AI9`, …; RSE: `AIn / AI GND`; NRSE: `AIn / AI SENSE`), plus input range, scale
(units per volt), offset (V) and unit. TEST reads that sensor; TEST ALL reads all four in one
acquisition. Reading = (volts − offset) × scale, shown with the raw voltage.

Defaults: Loadcell 1 = AI0/AI8, Loadcell 2 = AI1/AI9 (scale 10 kgf/V), LVDT 1 = AI2/AI10, LVDT 2 = AI3/AI11
(scale 10 mm/V: 10 V over 100 mm). A saved LVDT row still at the old default 1.0 is moved to 10 on load;
a scale set by hand is kept.
