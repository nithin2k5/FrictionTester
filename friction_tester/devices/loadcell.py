"""KOMEIN AM-50LW digital indicator (loadcell) on RS232, standard protocol.

Port: 8 data bits, no parity, 1 stop bit; 2400-57600 baud (indicator F-41).
The indicator's ID Number (F-40) picks the mode:

* ID 000 - stream mode. The indicator sends continuously:
      ST,NT,+01234.5<CR><LF>     (NT = normal, ER = error)
  The header is ST while the reading is stable and US while it is changing (the
  machine's L2 sends US,NT,... during a stroke) - both are readings. OL = overload.
* ID 01-99 - command mode. The PC sends ID<nn><cmd> with no terminator:
      P = send current value   Z = zero   H = hold   R = release hold
  and the indicator answers a P with:
      ID,01,+01234.5<CR><LF>     (some units: ID001,+01234.5<CR><LF>)

The data field is 8 characters including the sign; the decimal point is
wherever the indicator's F-00 setting puts it, so the number is used as sent.

The ID is set per loadcell on the COM Port page (settings loadcells[i].id:
0 = stream, 1-99 = command mode). With "auto" the app listens for stream
frames on connect, and if none arrive it finds the ID by polling: first the
loadcell number (L1 = 01, L2 = 02), then 01 (factory setting), then 02-09.
Each indicator has its own RS232 port, so two indicators may share an ID.
"""

import re
import threading
import time

from . import ports

try:
    import serial
except ImportError:  # pragma: no cover - reported in the UI
    serial = None

MODEL = "KOMEIN AM-50LW"
BAUD_RATES = [2400, 4800, 9600, 19200, 38400, 57600]
STREAM_ID = 0
STREAM_HEADS = ("ST", "US")   # stream-frame headers: stable / unstable (changing) reading
STREAM_TRIES = 4      # stream mode: lines read for one whole frame (cut-off lines are skipped)

CMD_READ, CMD_ZERO, CMD_HOLD, CMD_RELEASE = "P", "Z", "H", "R"


class IndicatorError(Exception):
    pass


def parse_frame(line, expected_id=None):
    """Parse one AM-50LW line. Returns the reading as a float.

    Raises IndicatorError for an error frame, a reply from another ID, or a
    line that isn't a recognisable frame.
    """
    fields = [f.strip() for f in line.strip().split(",")]
    # Some AM-50LW units join the ID to the header: "ID001,+0000.01" (seen on the machine,
    # 2026-11-07) instead of the manual's "ID,01,+0000.01".
    joined = re.match(r"^ID(\d{1,3})$", fields[0].upper()) if len(fields) == 2 else None
    if joined:
        fields = ["ID", joined.group(1), fields[1]]
    if len(fields) < 3:
        raise IndicatorError(f"Unrecognised frame: {line!r}")
    head, mid, data = fields[0].upper(), fields[1].upper(), fields[2]
    if head == "OL":
        raise IndicatorError("Indicator reports overload (OL)")
    if head in STREAM_HEADS:
        if mid == "ER":
            raise IndicatorError("Indicator reports an error (ER) — check overload / sensor")
    elif head == "ID":
        if expected_id is not None and mid.isdigit() and int(mid) != expected_id:
            raise IndicatorError(f"Reply from ID {mid}, expected {expected_id:02d}")
    else:
        raise IndicatorError(f"Unrecognised frame: {line!r}")
    try:
        return float(data)
    except ValueError:
        raise IndicatorError(f"Bad data field {data!r} in {line!r}")


PortBusyError = ports.PortBusyError


def parse_id(value):
    """Settings "id" -> 0..99, or None for automatic detection ("auto", "", None)."""
    if value is None or str(value).strip().lower() in ("", "auto"):
        return None
    n = int(str(value).strip().split()[0])
    if not 0 <= n <= 99:
        raise ValueError(f"Indicator ID must be 00-99 (got {value})")
    return n


def open_port(port, baudrate, tries=3, wait=0.7):
    """Open an 8N1 port. "Access is denied" is retried a few times (Windows can
    hold a just-closed port for a moment), then reported in plain words."""
    for attempt in range(tries):
        try:
            return serial.Serial(port=port, baudrate=baudrate, bytesize=8, parity="N", stopbits=1,
                                 timeout=0.5, write_timeout=0.5)
        except serial.SerialException as exc:
            if not ports.is_access_denied(exc):
                raise
            if attempt == tries - 1:
                raise ports.busy_error(port) from exc
            time.sleep(wait)


class Loadcell:
    """One AM-50LW indicator."""

    def __init__(self, number):
        self.number = number          # position on the machine (L1, L2)
        self.port = ""
        self.device_id = 1
        self._ser = None
        self._lock = threading.Lock()         # one command/reply at a time
        self._conn_lock = threading.Lock()    # one connect/disconnect at a time

    @property
    def name(self):
        return f"Loadcell {self.number:02d} (L{self.number})"

    @property
    def stream_mode(self):
        return self.device_id == STREAM_ID

    @staticmethod
    def available():
        return serial is not None

    @property
    def is_open(self):
        return self._ser is not None and self._ser.is_open

    def connect(self, cfg):
        """Open the port and work out the indicator's mode.

        There is no ID setting on the page (as in the EOL tester): if the
        indicator is already streaming ST frames it is in stream mode,
        otherwise it is polled in command mode with its loadcell number as
        the ID (L1 -> ID01P, L2 -> ID02P).
        """
        if serial is None:
            raise RuntimeError("pyserial is not installed (pip install pyserial)")
        if not cfg["port"]:
            raise ValueError("Select a COM port")
        # One open at a time: the startup auto-connect and the COM Setting
        # CONNECT button use the same object. A second caller waits here and
        # then finds the port already open instead of opening it twice
        # (which Windows refuses with "Access is denied").
        self._cfg = dict(cfg)                 # for reopen()
        with self._conn_lock:
            want = parse_id(cfg.get("id"))
            if (self.is_open and self.port == cfg["port"]
                    and self._ser.baudrate == int(cfg["baudrate"])
                    and (want is None or want == self.device_id)):
                return
            self._close()
            ports.check_free(cfg["port"], self.name)
            self._ser = open_port(cfg["port"], int(cfg["baudrate"]))
            self.port = cfg["port"]
            ports.claim(self.port, self.name)
            try:
                if want is not None:                  # ID given on the COM Port page
                    self.device_id = want
                else:
                    self.device_id = STREAM_ID if self._is_streaming() else self._find_id()
            except Exception:
                self._close()
                raise

    def _is_streaming(self):
        """True if a stream-mode frame (ST,...) arrives among the next few lines. One line
        is not enough: the first after the buffer reset may be cut off ('T,-0000.20'),
        and a streaming indicator taken for command mode fails every read."""
        self._ser.reset_input_buffer()
        for _ in range(STREAM_TRIES):
            line = self._ser.readline().decode("ascii", errors="replace").strip()
            if not line:
                return False                       # silent for a read timeout: not streaming
            if line.upper().startswith(tuple(h + "," for h in STREAM_HEADS)):
                return True
        return False

    PROBE_IDS = (1, 2, 3, 4, 5, 6, 7, 8, 9)

    def _find_id(self):
        """Command mode: the first ID that answers a P (own number, then 01, then 02-09).

        Falls back to the loadcell number if none answers, so reads report "No response".
        """
        for dev in [self.number] + [i for i in self.PROBE_IDS if i != self.number]:
            self._ser.reset_input_buffer()
            self._ser.write(f"ID{dev:02d}{CMD_READ}".encode("ascii"))
            raw = self._ser.readline().decode("ascii", errors="replace").strip()
            if not raw:
                continue
            if not raw.upper().startswith("ID"):    # a streamed ST frame is no answer to a P
                continue
            try:
                parse_frame(raw, dev)
            except IndicatorError:
                continue
            return dev
        return self.number

    @property
    def mode_text(self):
        return "stream mode" if self.stream_mode else f"command mode, ID {self.device_id:02d}"

    def reopen(self):
        """Close the port and connect again with the last settings, the mode worked out
        again - what restarting the app does. For an indicator that stopped answering
        on a port that is still open. Returns mode_text."""
        cfg = getattr(self, "_cfg", None)
        if not cfg:
            raise RuntimeError(f"{self.name} is not connected")
        self.disconnect()
        self.connect(cfg)
        return self.mode_text

    def disconnect(self):
        with self._conn_lock:
            # Let a read in progress finish (≤ 1 s) so the port isn't closed under it.
            got = self._lock.acquire(timeout=1.0)
            try:
                self._close()
            finally:
                if got:
                    self._lock.release()

    def _close(self):
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None
                ports.release(self.port, self.name)

    def _require_open(self):
        if not self.is_open:
            raise RuntimeError(f"{self.name} is not connected")

    def _command(self, cmd):
        """Send ID<nn><cmd>; returns the text sent."""
        if self.stream_mode:
            raise RuntimeError("Commands need command mode — set the indicator ID (F-40) to 01–99")
        text = f"ID{self.device_id:02d}{cmd}"
        self._ser.reset_input_buffer()
        self._ser.write(text.encode("ascii"))
        return text

    def read(self):
        """Get one reading. Returns (sent command or None, raw line, value)."""
        self._require_open()
        with self._lock:
            self._require_open()                  # may have been closed while waiting
            if self.stream_mode:
                self._ser.reset_input_buffer()     # drop what is buffered: take a fresh frame
                sent = None
            else:
                sent = self._command(CMD_READ)
            # Take the first whole frame. A cut-off line gets through after the buffer reset
            # (the machine's L2 gave 'T,-0000.20', the tail of 'ST,NT,-0000.20'), and an
            # indicator that streams anyway answers a P with stream frames, so lines that
            # are not a whole frame are skipped. An error frame (ST,ER) or a reply from
            # another ID still raises.
            expect = None if self.stream_mode else self.device_id
            raw, partial = "", None
            for _ in range(STREAM_TRIES):
                raw = self._ser.readline().decode("ascii", errors="replace").strip()
                if not raw:
                    break
                try:
                    return sent, raw, parse_frame(raw, expect)
                except IndicatorError as exc:
                    if not str(exc).startswith(("Unrecognised frame", "Bad data field")):
                        raise
                    partial = exc
        if partial:
            raise partial
        raise TimeoutError("No response received — check port, baud rate and indicator ID (F-40)")

    def zero(self):
        return self._simple(CMD_ZERO)

    def hold(self):
        return self._simple(CMD_HOLD)

    def release(self):
        return self._simple(CMD_RELEASE)

    def _simple(self, cmd):
        self._require_open()
        with self._lock:
            self._require_open()
            sent = self._command(cmd)
            time.sleep(0.1)
            # The manual defines no reply for Z/H/R; drop anything that came back.
            self._ser.reset_input_buffer()
        return sent
