"""Load and save connection settings as JSON."""

import json
from copy import deepcopy
from pathlib import Path

from .paths import APP_ROOT

SETTINGS_FILE = Path(APP_ROOT) / "settings.json"

# settings.json layout version. 2 = machine profile "PRINTING PROGRAM OLD"
# (plc.pdf, PC word interface) is this machine's integration.
# 3 = profile v2: measurement rules, stroke completion, MT gate, commissioning status.
# 7 = NI card load cells scaled 10 kgf/V (measured on the machine against the serial indicator).
# 9 = drive lamps (Servo / Drive OK / Origin) re-read from the drive that moves each cable.
# 11 = a test starts only from a scanned label (skip_scan off), traceability codes unique.
# 12 = labels: ISO 15434 2D code, part number + ALC code checked, T field = traceability code.
# 13 = traceability uniqueness check (test.scan.unique_trace) turned off for now.
# 14 = both axes may run together (machine_profile.mt_parallel_verified true): MT and AT test both cables at once.
# 15 = test.machine_id (lot label MC ID) 2 when blank; editable on the COM Setting page.
# 16 = ALARM RESET enabled: machine_profile.timeouts.alarm_reset_pulse 0.5 s when it was unset.
SETTINGS_VERSION = 16
ALARM_RESET_PULSE_S = 0.5

LOADCELL_KGF_PER_V = 10.0      # indicator analogue output on the NI card: ~0.197 V at 1.97 kgf
LVDT_MM_PER_V = 10.0           # LVDT output on the NI card: 10 V over 100 mm

DEFAULT_SETTINGS = {
    "settings_version": SETTINGS_VERSION,
    # Text size of the whole program (COM Setting page): 1.0 = 100 %, 1.15, 1.3. Read at start-up.
    "ui": {"text_scale": 1.0},
    # LS XGB over RS232, Modbus RTU
    "plc": {
        "port": "",
        "baudrate": 9600,
        "station_id": 1,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "timeout": 1.0,
        "test_bits": "P0000, P0001, M0000",
        "reg_address": "D0000",
        "reg_points": 2,
    },
    # Two KOMEIN AM-50LW indicators on RS232. "id": the indicator's ID (F-40):
    # 0 = stream mode, 1-99 = command mode (ID01P ...), "auto" = detect on connect.
    "loadcells": [
        {"port": "", "baudrate": 9600, "id": "auto"},
        {"port": "", "baudrate": 9600, "id": "auto"},
    ],
    # Test Console conditions per cable (empty until a model is loaded or they
    # are typed in), plus the PLC bits for its sensor lamps (XGB addresses —
    # adjust to the machine's I/O list).
    "test": {
        "select": {"model": "", "speed": None, "delay": None, "stroke": None, "positions": [None, None, None],
                   "load_min": None, "load_max": None, "clamp_count": 0, "spike_limit": None,
                   # PLC backup 2026-11-08: P00007 SL Extension SOL End, P00006 Home, P0000A SL Product Detection
                   "forward_sensor": "P00007", "backward_sensor": "P00006", "part_sensor": "P000A",
                   # SELECT axis inputs, PRINTING PROGRAM OLD (plc.pdf; docs/plc_pc_interface.md).
                   # Drive inputs by cable (pc_profile.DRIVE_OF, machine 2026-11-12): the SELECT
                   # cable is moved by the ladder's SHIFT drive -> P00013 / P00010 / origin P00012.
                   "clamp_on_sensor": "P00009", "clamp_off_sensor": "P00008",
                   "drive_ok_input": "P00013", "servo_input": "P00010", "origin_input": "P00012"},
        "shift": {"model": "", "speed": None, "delay": None, "stroke": None, "positions": [None, None, None],
                  "load_min": None, "load_max": None, "clamp_count": 0, "spike_limit": None,
                  "forward_sensor": "P0001", "backward_sensor": "P0000", "part_sensor": "P000B",
                  # SHIFT axis inputs, PRINTING PROGRAM OLD (plc.pdf). Drive inputs by cable: the
                  # SHIFT cable is moved by the ladder's SELECT drive -> P00017 / P00014 / origin P00016.
                  "clamp_on_sensor": "P00003", "clamp_off_sensor": "P00002",
                  "drive_ok_input": "P00017", "servo_input": "P00014", "origin_input": "P00016"},
        # Machine-wide lamps under the two cable panels: label -> P address (bit_read area,
        # FC02). Emergency inputs are ON = healthy (permission in plc.pdf); P00030 / P00034
        # are the ladder's SH / SL "Servo ON Output" (PLC backup 2026-11-08), named here by the
        # cable that drive moves (pc_profile.DRIVE_OF): P00030 -> SELECT, P00034 -> SHIFT,
        # SELECT first as on screen (left panel). P0001A is the NG box input.
        "machine_lamps": {"E-stop top": "P0000F", "E-stop bottom": "P0000D", "Start": "P0000E",
                          "SL servo out": "P00030", "SH servo out": "P00034", "NG box": "P0001A"},
        # Sensor lamps: cylinder forward/backward and part presence per cable,
        # from the machine I/O list (also P000E START, P000F emergency stop).
        # Read through machine_profile.mapping (bit_read area, FC02 for P inputs).
        # PLC bits the Test Console buttons write (XGB addresses, e.g. "M0100").
        # Empty = not configured: the button only reports that. Fill these in
        # from the machine's I/O list.
        "commands": {
            "servo_select": "", "alarm_reset_select": "", "origin_select": "",
            "servo_shift": "", "alarm_reset_shift": "", "origin_shift": "",
            # test_run: used by RUN in "independent" mode when no start_<cable>
            # bit is set. Empty: the earlier M00029 start belonged to a different
            # PLC program and is not part of this machine's profile.
            "test_run": "", "test_stop": "", "move_origin": "",
            # Test flow handshake per cable: the app pulses start_<cable> to
            # begin that cable's test and waits for done_<cable> to turn ON.
            "start_select": "", "done_select": "",
            "start_shift": "", "done_shift": "",
        },
        # true = RUN starts the test without scanning labels (bench use only: no label
        # check, no traceability; AT: press RUN again for the SHIFT stage).
        "skip_scan": False,
        # Scanned labels (friction_tester/label_scan.py): the label must hold the loaded
        # model's part number and ALC code; its T field is the traceability code, which must
        # never have been tested before (TBL_SCANS).
        # unique_trace false = skip that check (no database needed for it).
        # TEMPORARILY false (settings v13): labels are not checked against TBL_SCANS.
        "scan": {"unique_trace": False},
        "model_type": "",          # MT or AT of the loaded model (set by Model Change)
        "part_number": "",         # part number of the loaded model (checked on the label)
        # Label printing: an OK part prints the loaded model's PRN Template (Model Settings)
        # as a RAW job on this Windows printer. Blank template = no label.
        "printer_name": "FTM_PRINTER",
        "prn_template": "",        # PRN Template of the loaded model (set by Model Change)
        # Lot (box) label, as in FeederCable (friction_tester/lot_label.py): prn_templates/LOTPRN.prn
        # on its own printer; the Test Console's "Print lot label" box switches it.
        "lot_printer_name": "LOTPRINTER",
        "lot_label_enabled": True,
        "machine_id": "2",         # @machineID@ on the lot label (COM Setting page)
        # @vendorCode@ on the part label (COM Setting page); blank = the scanned label's V field
        "vendor_code": "",
        "ng_box_pending": False,   # an NG part not yet put in the NG box (P0001A): next test blocked
        "ng_box_cables": [],       # ... and its NG cable(s), SELECT / SHIFT, named on the NG pop-up
        "label_serial": 0,         # before per-model serials: the one machine-wide last @lotNo@ (no longer used)
        # Last @lotNo@ / @traceabilityCode@ printed, per model (MM_MODEL -> 5-digit serial, +1 per
        # part label): a new model starts at 00001. A model with no entry yet carries on from its
        # highest lot number in TBL_TEST_RESULTS (read at Model Change).
        "label_serials": {},
        # PC date check (clock_check.py): no test while the PC date is behind a scanned label's
        # date or the latest day a part was saved on (latest_date, kept by the app).
        "date_check": True,
        "latest_date": "",
        "model_info": {},          # customer / ALC code of the loaded model, for the label fields
        # How the Test Console talks to the PLC.
        #   "kd":           client's updated reference "plc kd.pdf" (NLF, X axis):
        #                   ORIGIN = M00050, moves M00030-M00034, status D00500..
        #                   (docs/plc_kd_profile.md, settings in kd_profile below)
        #   "pc_interface": plc.pdf "PRINTING PROGRAM OLD", PC word
        #                   interface D04100-D04102 / D04000-D04020 / D04200-D04213
        #                   (docs/plc_pc_interface.md, settings in machine_profile below)
        #   "independent":  per-cable start_<cable>/done_<cable> handshake above
        #   "shared_cycle": a different ladder ("NEW NLF MC KOREA", M00029 / D05010;
        #                   docs/plc_shared_cycle.md) - not this machine's program
        "integration": {
            "mode": "kd",
            "shared": {
                # Writing M00029 needs BOTH live_start_enabled and mapping.verified.
                "live_start_enabled": False,
                "poll_interval": 0.25,
                "start_timeout": 10.0,
                # XG5000 area -> Modbus table/offset. Default = the legacy driver's
                # assumption; NOT verified against the PLC's Cnet Modbus settings.
                "mapping": {
                    "verified": False,
                    "areas": {
                        "P": {"table": "coils", "base": 0},
                        "M": {"table": "coils", "base": 0},
                        "D": {"table": "holding_registers", "base": 0},
                    },
                },
                # Machine facts the ladder does not establish - set when confirmed:
                # AT: the operator loads one cable at a time, one PLC cycle per cable
                # (confirmed by the user 2026-11-07).
                "at_cable_selection": "operator_fixture",   # "" or "operator_fixture"
                "mt_one_cycle_tests_both": False,
                # From the printout labels (plc kd.pdf / plc Auto.pdf): D00030 "Select Load
                # Cell", D00130 "Shift Load Cell"; step 50 samples "PULL1-3" -> return = pull.
                "channel_cable": {"1": "select", "2": "shift"},
                "direction_role": {"forward": "push", "return": "pull"},
                "force_scale": 0.0, "force_unit": "",       # 0 = show raw PLC counts
                "position_scale": 0.0, "position_unit": "",
            },
        },
        # plc kd.pdf profile (friction_tester/plc/kd_profile.py). Uses the Cnet
        # mapping in machine_profile.mapping (one PLC channel). Nothing is written
        # until mapping.verified, live_writes_enabled and command_owner_confirmed.
        "kd_profile": {
            "live_writes_enabled": False,
            "command_owner_confirmed": False,     # no HMI drives M00030-M00034 / M00050
            "poll_interval": 0.2,
            "timeouts": {"freshness": 1.0, "accept": 3.0, "home": 60.0, "move": 30.0},
        },
        # PRINTING PROGRAM OLD profile (friction_tester/plc/pc_profile.py).
        # Nothing is written to the PLC until mapping.verified, live_writes_enabled
        # and command_owner_confirmed are all true (see the commissioning table in
        # docs/plc_pc_interface.md).
        "machine_profile": {
            "id": "printing_program_old_pc_words",
            "version": 2,
            # Commissioning facts - "unverified" until checked on the machine.
            "commissioning": {
                "program_installed": "unverified",   # PRINTING PROGRAM OLD.xgwx is on the PLC
                "protocol_mapping": "unverified",     # protocol, station, serial, D/M Modbus mapping, word order
                "native_m_reads": "unverified",       # M00051/52/61/62, M00105/M00205, M0204x/M0214x
                "stop_behavior": "unverified",        # no PC stop command in this program
                "sensor_assignment": "unverified",    # loadcell/LVDT per cable, polarity
                "unit_scaling": "unverified",         # counts per mm, speed units, force calibration
                "fixture_sequence": "unverified",
                "measurement_rules": "unverified",
                "mt_concurrency": "unverified",
            },
            # XGB built-in Cnet Modbus server areas (plc/modbus_map.py CnetAreaMap).
            # These bases equal the client project's Modbus settings (plc kd All.pdf
            # p134, Internal Cnet CH2 RS485, station 1, Modbus RTU server: read bit
            # P00000, write bit M00000, read word D00000, write word D00000). CH1 RS232
            # is "XGT server", station 0. Set verified only after targeted reads match
            # XG5000's device monitor on the live PLC (docs/xg5000_modbus_verification.md).
            "mapping": {
                "schema": "xgb_cnet_areas",
                "verified": False,
                "verified_note": "",
                "cnet_areas": {
                    "bit_read": {"plc_base": "P00000", "accessible_count": None},    # FC02
                    "bit_write": {"plc_base": "M00000", "accessible_count": None},   # FC01, FC05/15
                    "word_read": {"plc_base": "D00000", "accessible_count": None},   # FC04
                    "word_write": {"plc_base": "D00000", "accessible_count": None},  # FC03, FC06/16
                },
                "word_read_order": ["word_read", "word_write"],
            },
            "live_writes_enabled": True,
            "command_owner_confirmed": True,      # no other program writes D04100-D04102
            # native M reads: True / False / "auto" (checked at connection: M0800/M0801 = D04003/D04004)
            "internal_bits_enabled": "auto",
            # PULL/PUSH completion: "internal_flags" (M00051/52/61/62, needs native M reads) or
            # "position_fallback" (target compare + in-position + ladder step timing) - select the
            # fallback only after validating it on the machine.
            "stroke_completion": "auto",          # "auto" = internal_flags if M reads work, else fallback
            "mt_parallel_verified": True,         # SHIFT and SELECT may move together (settings v14)
            "home_before_test": "if_not_referenced",   # "never" | "if_not_referenced" | "always"
            "result_hold_s": 2.0,                 # s after SHIFT before the part is logged and the console reset
            "home_on_open": True,                 # home both axes once when the Test Console connects
            "confirm_home_on_open": True,         # ... only after the operator confirms the cables are removed (OK)
            "home_on_reconnect": True,            # PLC back after a power / link loss: home axes not at origin
            "servo_off_on_close": True,           # closing turns servo OFF so the axes move by hand
            # Status names (pc_profile.STATUS) that must be ON before a cable routine, e.g.
            # ["clamp_on"]. Empty = no fixture check configured (shown in the result evidence).
            "fixture_checks": {"select": [], "shift": []},
            "poll_interval": 0.1,
            "timeouts": {
                "freshness": 1.0, "echo": 1.5, "accept": 3.0, "stroke": 30.0, "home": 60.0,
                "meas_start": 8.0, "release": 3.0, "power_up": 20.0, "meas_dwell": 1.0, "meas_settle": 0.5,
                "stroke_min_hold": 1.5, "params": 3.0, "params_settle": 0.5, "part": 600.0,
                "alarm_reset_pulse": ALARM_RESET_PULSE_S,   # s; the IAI drives reset on the ON edge
                "alarm_reset_check": 3.0,
            },
            "measurement": {
                "force_source": "serial",          # "serial" (KOMEIN) or "daq"
                "graph_force": "result",           # graph load: "result" (same as force_source) or "daq"
                "loadcell": {"select": 1, "shift": 2},
                "daq_force": {"select": "Loadcell 1", "shift": "Loadcell 2"},
                "stroke": {"select": "", "shift": ""},   # DAQ sensor name of the LVDT, "" = none
                # Auto zero: before a test's first stroke the load now (result and NI graph) becomes
                # zero for that test. A reading beyond auto_zero_max (load units) is not zeroed.
                "auto_zero": True,
                "auto_zero_max": 1.0,
                "calibration": {
                    "select": {"scale": 1.0, "offset": 0.0, "unit": "", "verified": False},
                    "shift": {"scale": 1.0, "offset": 0.0, "unit": "", "verified": False},
                },
                # Evaluation rules - all must be set, otherwise every result is INCOMPLETE:
                "judge": "",                       # "peak" | "strokes" | "positions"
                "force_sign": "",                  # "absolute" | "signed"
                "limit_bounds": "",                # "inclusive" | "exclusive"
                "min_samples": 3,                  # valid samples per stroke direction
                "strokes_per_test": 1,             # PULL+PUSH pairs per cable routine
            },
        },
        # Counters on the right-hand panel; day counts reset when the date changes.
        "counters": {
            "date": "", "ok_day": 0, "ng_day": 0, "ok_total": 0, "ng_total": 0,
            "target": 0, "complete": 0, "saved_select": 0, "saved_shift": 0,
        },
        "save_dir": "data",
    },
    # NI USB-6210: one entry per analog sensor. In Differential mode channel
    # aiN uses pins AIN (+) and AI(N+8) (-), e.g. Loadcell 1 on AI0 / AI8.
    # value = volts * scale + offset  -> shown in `unit` (offset is in `unit`, not volts).
    "daq": {
        "device": "",
        "terminal_config": "Differential",
        "sample_rate": 1000.0,
        "samples_per_channel": 100,
        "sensors": [
            {"name": "Loadcell 1", "channel": "ai0", "range": "±10 V", "scale": LOADCELL_KGF_PER_V, "offset": 0.0, "unit": "kgf"},
            {"name": "Loadcell 2", "channel": "ai1", "range": "±10 V", "scale": LOADCELL_KGF_PER_V, "offset": 0.0, "unit": "kgf"},
            {"name": "LVDT 1", "channel": "ai2", "range": "±10 V", "scale": LVDT_MM_PER_V, "offset": 0.0, "unit": "mm"},
            {"name": "LVDT 2", "channel": "ai3", "range": "±10 V", "scale": LVDT_MM_PER_V, "offset": 0.0, "unit": "mm"},
        ],
    },
}


def daq_value(sensor, volts):
    """Engineering value of an NI sensor row: volts x scale + offset (offset in the row's unit)."""
    return volts * float(sensor.get("scale", 1.0)) + float(sensor.get("offset", 0.0))


def _merge(defaults, loaded):
    """Recursively overlay loaded values on defaults, ignoring unknown keys.

    An empty dict default is a free-form map (e.g. test.label_serials, model -> serial):
    every saved key in it is kept."""
    result = deepcopy(defaults)
    for key, value in loaded.items():
        if key not in result:
            continue
        if result[key] == {} and isinstance(value, dict):
            result[key] = deepcopy(value)
        elif isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _merge(result[key], value)
        elif isinstance(result[key], list) and isinstance(value, list):
            # Same length as the defaults; each dict item merged over its default.
            result[key] = [
                _merge(d, value[i]) if i < len(value) and isinstance(d, dict) and isinstance(value[i], dict) else d
                for i, d in enumerate(result[key])
            ]
        else:
            result[key] = value
    return result


def migrate(loaded):
    """Bring a settings.json from an earlier version up to SETTINGS_VERSION.

    Keeps every user setting; changes only what the new machine profile
    replaces, and records what it changed under "migrated".
    """
    version = int(loaded.get("settings_version", 1) or 1)
    notes = []
    if version < 2:
        test = loaded.setdefault("test", {})
        integ = test.setdefault("integration", {})
        old_mode = integ.get("mode", "independent")
        if old_mode not in ("pc_interface", "kd"):
            integ["mode"] = "pc_interface"
            notes.append(f"integration.mode {old_mode} -> pc_interface (plc.pdf profile)")
        cmds = test.get("commands") or {}
        if str(cmds.get("test_run", "")).strip().upper() == "M00029":
            cmds["test_run"] = ""
            notes.append("commands.test_run M00029 removed (belonged to a different PLC program)")
        loaded["settings_version"] = 2
        version = 2
    if version < 3:
        meas = (((loaded.get("test") or {}).get("machine_profile") or {}).get("measurement") or {})
        if meas.get("judge") == "peak":
            meas["judge"] = ""
            notes.append("measurement.judge 'peak' (an earlier default, not a confirmed rule) cleared")
        loaded["settings_version"] = 3
        version = 3
    if version < 4:
        mp = (loaded.get("test") or {}).get("machine_profile")
        if isinstance(mp, dict) and isinstance(mp.get("mapping"), dict) and "cnet_areas" not in mp["mapping"]:
            old = mp["mapping"]
            mp["mapping"] = {
                "schema": "xgb_cnet_areas", "verified": False,
                "verified_note": "",
                "cnet_areas": {
                    "bit_read": {"plc_base": "P00000", "accessible_count": None},
                    "bit_write": {"plc_base": "M00000", "accessible_count": None},
                    "word_read": {"plc_base": "D00000", "accessible_count": None},
                    "word_write": {"plc_base": "D00000", "accessible_count": None},
                },
                "word_read_order": ["word_read", "word_write"],
            }
            notes.append("machine_profile.mapping converted to the XGB Cnet-area schema (candidate bases, "
                         f"verified=false; was verified={bool(old.get('verified'))}, areas="
                         f"{sorted((old.get('areas') or {}).keys())}): confirm against the XG5000 read-back")
        loaded["settings_version"] = 4
        version = 4
    if version < 5:
        integ = (loaded.get("test") or {}).get("integration")
        if isinstance(integ, dict) and integ.get("mode") == "pc_interface":
            integ["mode"] = "kd"
            notes.append("integration.mode pc_interface -> kd (client's updated reference program plc kd.pdf)")
        loaded["settings_version"] = 5
        version = 5
    if version < 6:
        shared = ((loaded.get("test") or {}).get("integration") or {}).get("shared")
        if isinstance(shared, dict):
            filled = []
            if not shared.get("at_cable_selection"):
                shared["at_cable_selection"] = "operator_fixture"
                filled.append("at_cable_selection=operator_fixture")
            cc = shared.get("channel_cable")
            if not isinstance(cc, dict) or not any(cc.values()):
                shared["channel_cable"] = {"1": "select", "2": "shift"}
                filled.append("channel_cable 1=select 2=shift")
            dr = shared.get("direction_role")
            if not isinstance(dr, dict) or not any(dr.values()):
                shared["direction_role"] = {"forward": "push", "return": "pull"}
                filled.append("direction_role forward=push return=pull")
            if filled:
                notes.append("integration.shared: " + ", ".join(filled) +
                             " (AT one cable at a time; channels/directions from the plc Auto.pdf labels)")
        loaded["settings_version"] = 6
        version = 6
    if version < 7:
        scaled = []
        for sen in (loaded.get("daq") or {}).get("sensors") or []:
            # only a row still at the uncalibrated default (1 kgf/V); a scale set on the machine is kept
            if (isinstance(sen, dict) and str(sen.get("name", "")).startswith("Loadcell")
                    and sen.get("scale", 1.0) == 1.0):
                sen["scale"] = LOADCELL_KGF_PER_V
                scaled.append(sen["name"])
        if scaled:
            notes.append(f"daq {', '.join(scaled)}: scale 1 -> {LOADCELL_KGF_PER_V:g} kgf/V "
                         "(indicator analogue output, +/-10 V = +/-100 kgf)")
        loaded["settings_version"] = 7
        version = 7
    if version < 8:
        scaled = []
        for sen in (loaded.get("daq") or {}).get("sensors") or []:
            # only a row still at the uncalibrated default (1 mm/V); a scale set on the machine is kept
            if (isinstance(sen, dict) and str(sen.get("name", "")).startswith("LVDT")
                    and sen.get("scale", 1.0) == 1.0):
                sen["scale"] = LVDT_MM_PER_V
                scaled.append(sen["name"])
        if scaled:
            notes.append(f"daq {', '.join(scaled)}: scale 1 -> {LVDT_MM_PER_V:g} mm/V (LVDT 10 V over 100 mm)")
        loaded["settings_version"] = 8
        version = 8
    if version < 9:
        # A saved settings.json holds the drive lamp addresses of the version that saved it,
        # which would hide the corrected defaults: these are wiring, so reset them.
        for cable in ("select", "shift"):
            cfg = (loaded.get("test") or {}).get(cable)
            if not isinstance(cfg, dict):
                continue
            changed = []
            for key in ("servo_input", "drive_ok_input", "origin_input"):
                new = DEFAULT_SETTINGS["test"][cable][key]
                if key in cfg and cfg[key] != new:
                    changed.append(f"{key} {cfg[key]} -> {new}")
                    cfg[key] = new
            if changed:
                notes.append(f"test.{cable}: " + ", ".join(changed) + " (drive that moves the cable)")
        loaded["settings_version"] = 9
        version = 9
    if version < 10:
        # The NI rows' offset was in volts, subtracted before the scale; it is now in the row's
        # unit, added after it. offset = -offset_v * scale gives the same reading.
        moved = []
        for sen in (loaded.get("daq") or {}).get("sensors") or []:
            if isinstance(sen, dict) and "offset_v" in sen:
                old = float(sen.pop("offset_v") or 0.0)
                sen["offset"] = round(-old * float(sen.get("scale", 1.0)), 6) + 0.0
                if old:
                    moved.append(f"{sen.get('name', '?')} {old:g} V -> {sen['offset']:g} {sen.get('unit', '')}".rstrip())
        if moved:
            notes.append("daq offset now in the row's unit: " + ", ".join(moved))
        loaded["settings_version"] = 10
    if version < 11:
        t = loaded.get("test")
        if isinstance(t, dict):
            if t.get("skip_scan"):
                notes.append("test.skip_scan turned off: a test now starts only from a scanned label")
            t["skip_scan"] = False
            t.pop("label_rule", None)        # replaced by test.scan.formats
        loaded["settings_version"] = 11
    if version < 12:
        scan = (loaded.get("test") or {}).get("scan")
        if isinstance(scan, dict) and scan.pop("formats", None) is not None:
            notes.append("test.scan.formats removed: a label is checked for the model's part number "
                         "and ALC code, its T field is the traceability code")
        loaded["settings_version"] = 12
    if version < 13:
        scan = (loaded.get("test") or {}).get("scan")
        if isinstance(scan, dict) and scan.get("unique_trace", True):
            notes.append("test.scan.unique_trace turned off for now: a traceability code may be tested again")
            scan["unique_trace"] = False
        loaded["settings_version"] = 13
    if version < 14:
        mp = (loaded.get("test") or {}).get("machine_profile")
        if isinstance(mp, dict) and not mp.get("mt_parallel_verified"):
            notes.append("machine_profile.mt_parallel_verified turned on: both cables are tested together")
            mp["mt_parallel_verified"] = True
        loaded["settings_version"] = 14
    if version < 15:
        t = loaded.get("test")
        if isinstance(t, dict) and not str(t.get("machine_id", "2")).strip():
            notes.append("test.machine_id set to 2 (the lot label's MC ID)")
            t["machine_id"] = "2"
        loaded["settings_version"] = 15
    if version < 16:
        tm = ((loaded.get("test") or {}).get("machine_profile") or {}).get("timeouts")
        if isinstance(tm, dict) and not tm.get("alarm_reset_pulse"):
            notes.append(f"timeouts.alarm_reset_pulse set to {ALARM_RESET_PULSE_S:g} s: ALARM RESET is enabled")
            tm["alarm_reset_pulse"] = ALARM_RESET_PULSE_S
        loaded["settings_version"] = 16
    if notes:
        loaded["migrated"] = notes
    return loaded


def load_settings(path=SETTINGS_FILE):
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = migrate(json.load(f))
        settings = _merge(DEFAULT_SETTINGS, loaded)
        if loaded.get("migrated"):
            settings["migrated"] = loaded["migrated"]
    except (FileNotFoundError, json.JSONDecodeError):
        settings = deepcopy(DEFAULT_SETTINGS)
    return settings


def save_settings(settings, path=SETTINGS_FILE):
    """Write the settings atomically: to a temporary file next to it, then swapped in.
    settings.json is saved after every part, so a power cut in the middle of a plain
    rewrite would leave a cut-off file, and load_settings would fall back to the defaults
    (COM ports, calibration, counters all lost)."""
    import os
    import time
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:          # Windows: another program (antivirus, editor) has it open
            if attempt == 4:
                raise
            time.sleep(0.05)
