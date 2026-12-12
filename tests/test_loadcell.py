"""KOMEIN AM-50LW frame parsing (no hardware)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from friction_tester.devices.loadcell import IndicatorError, parse_frame  # noqa: E402


def test_frames_from_the_manual_and_the_machine():
    assert parse_frame("ST,NT,+01234.5") == 1234.5
    assert parse_frame("ID,01,+0012.5", 1) == 12.5
    assert parse_frame("ID001,+0000.01", 1) == 0.01          # seen on the machine (joined ID)


def test_wrong_id_error_and_garbage_are_refused():
    with pytest.raises(IndicatorError, match="expected 01"):
        parse_frame("ID002,+0000.01", 1)
    with pytest.raises(IndicatorError, match="error"):
        parse_frame("ST,ER,+0000.00")
    for bad in ("XX,1", "ID001,abc", "garbage"):
        with pytest.raises(IndicatorError):
            parse_frame(bad, 1)


class FakeIndicator:
    """Answers "ID<nn>P" only for its own ID, like an AM-50LW in command mode."""

    def __init__(self, dev_id):
        self.dev_id, self.out, self.is_open = dev_id, [], True

    def reset_input_buffer(self):
        self.out.clear()

    def write(self, data):
        text = data.decode("ascii")
        if text == f"ID{self.dev_id:02d}P":
            self.out.append(f"ID{self.dev_id:03d},+0001.50\r\n".encode("ascii"))

    def readline(self):
        return self.out.pop(0) if self.out else b""


def test_find_id_uses_factory_id_when_l2_is_set_to_01():
    from friction_tester.devices.loadcell import Loadcell
    lc = Loadcell(2)
    lc._ser = FakeIndicator(1)
    assert lc._find_id() == 1
    lc.device_id = 1
    sent, raw, value = lc.read()
    assert sent == "ID01P" and value == 1.5


def test_find_id_prefers_own_number_and_falls_back_to_it():
    from friction_tester.devices.loadcell import Loadcell
    lc = Loadcell(2)
    lc._ser = FakeIndicator(2)
    assert lc._find_id() == 2
    lc._ser = FakeIndicator(42)          # nothing in 01-09 answers
    assert lc._find_id() == 2


def test_given_id_is_used_without_probing():
    from friction_tester.devices import loadcell as lcmod
    assert lcmod.parse_id("auto") is None and lcmod.parse_id("") is None and lcmod.parse_id(None) is None
    assert lcmod.parse_id("00 stream") == 0 and lcmod.parse_id("05") == 5 and lcmod.parse_id(7) == 7
    import pytest
    with pytest.raises(ValueError):
        lcmod.parse_id(150)


class _StreamPort:
    is_open = True

    def __init__(self, lines):
        self.lines = list(lines)

    def reset_input_buffer(self):
        pass

    def readline(self):
        return (self.lines.pop(0) + "\r\n").encode() if self.lines else b""


def _stream_cell(lines):
    from friction_tester.devices import loadcell as lcmod
    lc = lcmod.Loadcell(2)
    lc._ser, lc.device_id = _StreamPort(lines), 0
    return lc


def test_stream_read_skips_a_cut_off_line():
    """The machine's L2 gave 'T,-0000.20' (the tail of 'ST,NT,-0000.20'): skip it, use the next."""
    lc = _stream_cell(["T,-0000.20", "ST,NT,-0000.30"])
    assert lc.read() == (None, "ST,NT,-0000.30", -0.3)
    with pytest.raises(IndicatorError, match="error"):
        _stream_cell(["0.20", "ST,ER,+0000.00"]).read()           # an error frame is not skipped
    with pytest.raises(IndicatorError, match="Unrecognised"):
        _stream_cell(["T,1", "T,2", "T,3", "T,4", "ST,NT,+0000.10"]).read()   # never a whole frame


class _Streamer:
    """An AM-50LW that streams ST frames whatever is written to it; the first line after a
    buffer reset is cut off, as on the machine's L2."""
    is_open = True

    def __init__(self):
        self.lines, self.writes = [], []

    def reset_input_buffer(self):
        self.lines = [".20", "ST,NT,-0000.20", "ST,NT,-0000.30"]

    def write(self, data):
        self.writes.append(data)

    def readline(self):
        return (self.lines.pop(0) + "\n").encode() if self.lines else b""


def test_a_streaming_indicator_with_a_cut_off_first_line_is_not_taken_for_command_mode():
    from friction_tester.devices.loadcell import Loadcell
    lc = Loadcell(2)
    lc._ser = _Streamer()
    assert lc._is_streaming()                      # one cut-off line no longer hides the stream
    lc._ser.lines = ["ST,NT,-0000.20"]
    assert lc._find_id() == 2 and lc._ser.writes   # a stream frame is no answer to ID02P (falls back)
    lc.device_id = 2                               # even if it ended up in command mode:
    assert lc.read()[1:] == ("ST,NT,-0000.20", -0.2)


def test_unstable_frames_are_readings_and_overload_is_an_error():
    """The machine's L2 sends US,NT,... (unstable) while the load changes during a stroke."""
    assert parse_frame("US,NT,+0000.30") == 0.3 and parse_frame("US,NT,-0000.40", None) == -0.4
    with pytest.raises(IndicatorError, match="error"):
        parse_frame("US,ER,+0000.00")
    with pytest.raises(IndicatorError, match="overload"):
        parse_frame("OL,NT,+9999.99")
    lc = _stream_cell(["US,NT,-0000.40"])
    assert lc.read()[2] == -0.4


def test_ni_block_with_one_sample_per_channel():
    """Samples = 1: nidaqmx gives a number per channel, not a list - still read as lists."""
    from friction_tester.devices.ni_daq import NIDaq

    class Task:
        def __init__(self, data):
            self.data = data

        def read(self, **_k):
            return self.data

        def stop(self):
            pass

    daq = NIDaq()
    daq._cfg = {"samples_per_channel": 1, "sample_rate": 1000.0}
    daq._task, daq._channels = Task([0.5, 1.5]), ["ai0", "ai1"]
    assert daq.read_block() == {"ai0": [0.5], "ai1": [1.5]}
    daq._task, daq._channels = Task(0.25), ["ai0"]
    assert daq.read_average() == {"ai0": 0.25}
    daq._cfg["samples_per_channel"] = 2
    daq._task, daq._channels = Task([[1.0, 3.0], [2.0, 4.0]]), ["ai0", "ai1"]
    assert daq.read_average() == {"ai0": 2.0, "ai1": 3.0}


def test_reopen_closes_the_port_and_connects_again_with_the_last_settings(monkeypatch):
    """What an app restart does for an indicator that went silent on an open port."""
    from friction_tester.devices import loadcell as lcmod
    from friction_tester.devices import ports
    opened = []

    class _Port(_StreamPort):
        baudrate = 9600

        def close(self):
            self.is_open = False

    def fake_open(port, baud):
        opened.append((port, baud))
        return _Port(["ST,NT,+0000.10"] * 8)

    monkeypatch.setattr(lcmod, "open_port", fake_open)
    monkeypatch.setattr(lcmod, "serial", object())
    monkeypatch.setattr(ports, "check_free", lambda *a: None)
    lc = lcmod.Loadcell(2)
    lc.connect({"port": "COM7", "baudrate": 9600, "id": "auto"})
    first = lc._ser
    assert lc.reopen() == "stream mode"
    assert opened == [("COM7", 9600), ("COM7", 9600)] and lc._ser is not first and not first.is_open
    assert lc.read()[2] == 0.1
    lc.disconnect()


def test_reopen_before_any_connect_is_refused():
    from friction_tester.devices.loadcell import Loadcell
    with pytest.raises(RuntimeError, match="not connected"):
        Loadcell(2).reopen()
