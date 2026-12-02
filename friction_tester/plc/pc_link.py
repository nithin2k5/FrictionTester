"""The PC word interface of the PRINTING PROGRAM OLD profile (plc.pdf).

PcLink is the ONLY writer of D04100-D04102 in this app. Every bit change goes
through set_bits(), under one lock: the current value of all three command
words is kept here and only the word that changes is written, so one axis'
request never clears the other axis' bits (SHIFT and SELECT share D04101 and
D04102). The ladder copies D0410x -> M070x every scan and echoes M070x ->
D0400x, which is what the operations check.

Reads take the whole interface block D04000-D04020 in one request (command
echoes, status words, parameter echoes), plus the internal completion bits
M00051/52/61/62 when their mapping has been verified and enabled.
"""

import threading
import time
from dataclasses import dataclass, field

from . import pc_profile as pp


@dataclass
class PcSnapshot:
    time: float
    echo: list                     # D04000..D04002 (M0700..M0702 as seen by the PLC)
    status: list                   # D04003..D04005
    param_echo: list               # D04007..D04020
    internal: dict = field(default_factory=dict)   # {"M00051": bool, ...} or {}

    def st(self, axis, name):
        idx, n, _src = pp.STATUS[axis][name]
        return pp.bit(self.status, idx, n)

    def common(self, name):
        idx, n, _src = pp.COMMON_STATUS[name]
        return pp.bit(self.status, idx, n)

    def echo_bit(self, idx, n):
        return pp.bit(self.echo, idx, n)

    def complete_bit(self, axis, op):
        """M00051/52/61/62 when read, else None."""
        return self.internal.get(pp.INTERNAL_COMPLETE[axis].get(op, ""), None)

    def selector(self, axis):
        """M00105 / M00205 (ON = local branch) when read, else None."""
        return self.internal.get(pp.SELECTOR[axis])

    def meas_step(self, axis):
        """Active step of the measurement-start chain (-1 = idle), None if not read."""
        bits = [self.internal.get(a) for a in pp.MEAS_STEP_BITS[axis]]
        if any(b is None for b in bits):
            return None
        on = [k for k, b in enumerate(bits) if b]
        return on[0] if on else -1

    def axis_idle(self, axis):
        """No PULL/PUSH sequence active and motion permitted (home not running)."""
        return (self.st(axis, "pull_active") is False and self.st(axis, "push_active") is False
                and self.st(axis, "permitted") is True)


def read_snapshot(backend, internal_enabled=False, now=None):
    """One poll. Raises on a communication error."""
    start, count = pp.READ_BLOCK
    words = backend.read_words(start, count)
    if len(words) < count:
        raise RuntimeError(f"short read: {len(words)} of {count} words")
    internal = {}
    if internal_enabled:
        addrs = [a for axis in pp.AXES for a in pp.INTERNAL_COMPLETE[axis].values()]
        addrs += list(pp.SELECTOR.values())
        addrs += [a for axis in pp.AXES for a in pp.MEAS_STEP_BITS[axis]]
        internal = dict(backend.read_bits(addrs))
    return PcSnapshot(time=time.monotonic() if now is None else now,
                      echo=list(words[0:3]), status=list(words[3:6]), param_echo=list(words[7:21]),
                      internal=internal)


class WriteBlocked(Exception):
    pass


class PcLink:
    def __init__(self, backend, log, owner_confirmed=False, internal_enabled=False):
        self.backend = backend
        self.log = log
        self.owner_confirmed = owner_confirmed
        # True / False, or "auto": enabled once verify_internal() proves FC01 reaches the M area
        self.internal_mode = internal_enabled
        self.internal_enabled = internal_enabled is True
        self.words = None              # last command words written/adopted, None = unknown
        self.uncertain = False         # a command write failed: the PLC's words are unknown
        self._lock = threading.Lock()

    # ------------------------------------------------------------ reading
    def read(self, now=None):
        return read_snapshot(self.backend, self.internal_enabled, now)

    def verify_internal(self, tries=3):
        """Prove that native bit reads reach the M area (internal_bits_enabled = "auto").

        The ladder copies M0800 -> D04003 and M0801 -> D04004 every scan (p31), so
        the 32 bits read as M08000-M0801F must equal those two status words.
        Returns (ok, detail); on success internal reads are switched on.
        """
        addrs = [f"M{w:04d}{b:X}" for w in (800, 801) for b in range(16)]
        detail = "not checked"
        for _ in range(tries):
            before = self.backend.read_words("D04003", 2)
            bits = self.backend.read_bits(addrs)
            after = self.backend.read_words("D04003", 2)
            if list(before) != list(after):
                detail = "status changed during the check"
                continue                      # inputs moved between the reads - try again
            words = [sum(int(bool(bits.get(addrs[16 * i + b]))) << b for b in range(16)) for i in range(2)]
            if words != list(before):
                detail = (f"M0800/M0801 read {words[0]:#06x}/{words[1]:#06x}, D04003/D04004 = "
                          f"{before[0]:#06x}/{before[1]:#06x} - bit reads do not reach the M area")
                return False, detail
            if not any(words):
                detail = "M0800/M0801 and D04003/D04004 are all 0 - inconclusive"
                continue
            self.internal_enabled = True
            return True, f"M0800/M0801 = D04003/D04004 = {words[0]:#06x}/{words[1]:#06x}"
        return False, detail

    # ------------------------------------------------------------ writing
    @property
    def can_write(self):
        return bool(getattr(self.backend, "can_write", False)) and self.owner_confirmed

    def write_blocker(self):
        """Why the app may not write the interface words (None if it may)."""
        if not getattr(self.backend, "mapping", None) or not self.backend.mapping.verified:
            return ("PLC writes are off: the Modbus area mapping is not verified against the PLC's live "
                    "Cnet settings (machine_profile.mapping.verified - see docs/xg5000_modbus_verification.md)")
        if not getattr(self.backend, "allow_writes", False):
            return "PLC writes are off: machine_profile.live_writes_enabled is false"
        if not self.owner_confirmed:
            return ("PLC writes are off: command-word ownership is not confirmed - no other program may "
                    "write D04100-D04102 (machine_profile.command_owner_confirmed)")
        return None

    def attach(self):
        """Adopt the PLC's current D04100-D04102 as the starting point.

        Returns the motion-request bits found ON (left by an earlier session or
        another writer). They are reported, never re-sent and never cleared
        without the operator.
        """
        with self._lock:
            self.words = [int(w) for w in self.backend.read_words(pp.CMD_WORDS[0], 3)]
            self.uncertain = False
        stale = [(axis, op) for (axis, op), (idx, n) in pp.MOTION_BITS.items()
                 if (self.words[idx] >> n) & 1]
        self.log.log("ATTACH", "command words adopted",
                     words=" ".join(f"{w:04X}" for w in self.words),
                     stale=",".join(f"{a}.{o}" for a, o in stale) or "-")
        return stale

    def set_bits(self, changes, reason=""):
        """changes: {(word index, bit): bool}. Writes only the words that change."""
        blocker = self.write_blocker()
        if blocker:
            raise WriteBlocked(blocker)
        with self._lock:
            if self.words is None:
                raise WriteBlocked("command words not read yet (no PLC connection)")
            new = list(self.words)
            for (idx, n), on in changes.items():
                new[idx] = (new[idx] | (1 << n)) if on else (new[idx] & ~(1 << n) & 0xFFFF)
            for idx in range(3):
                if new[idx] != self.words[idx]:
                    try:
                        self.backend.write_words(pp.CMD_WORDS[idx], [new[idx]])
                    except Exception as exc:
                        self.uncertain = True
                        self.log.log("WRITE-FAIL", reason, word=pp.CMD_WORDS[idx], value=f"{new[idx]:04X}",
                                     error=exc)
                        raise
                    self.log.log("WRITE", reason, word=pp.CMD_WORDS[idx],
                                 old=f"{self.words[idx]:04X}", new=f"{new[idx]:04X}")
                    self.words[idx] = new[idx]

    def clear_all_jogs(self, reason=""):
        """Re-read D04100-D04102 from the PLC and clear every PC jog bit that is ON,
        whoever set it (this session, a crashed one, a lost link). Releasing a
        hold-to-jog bit only ever stops motion. Returns the bits cleared."""
        blocker = self.write_blocker()
        if blocker:
            raise WriteBlocked(blocker)
        jog_bits = {pp.COMMANDS[axis][op] for axis in pp.AXES for op in pp.JOG_OPS}
        with self._lock:
            words = [int(w) for w in self.backend.read_words(pp.CMD_WORDS[0], 3)]
            on = sorted(b for b in jog_bits if (words[b[0]] >> b[1]) & 1)
            for idx in range(3):
                new = words[idx]
                for i, n in on:
                    if i == idx:
                        new &= ~(1 << n) & 0xFFFF
                if new != words[idx]:
                    self.backend.write_words(pp.CMD_WORDS[idx], [new])
                    self.log.log("WRITE", reason or "clear jogs", word=pp.CMD_WORDS[idx],
                                 old=f"{words[idx]:04X}", new=f"{new:04X}")
                    words[idx] = new
            self.words = words
            self.uncertain = False
        return on

    def set_bits_fresh(self, changes, reason=""):
        """Like set_bits, but re-reads D04100-D04102 from the PLC first (for bits the app
        does not otherwise track). Returns True if a word was written."""
        blocker = self.write_blocker()
        if blocker:
            raise WriteBlocked(blocker)
        wrote = False
        with self._lock:
            words = [int(w) for w in self.backend.read_words(pp.CMD_WORDS[0], 3)]
            for idx in range(3):
                new = words[idx]
                for (i, n), on in changes.items():
                    if i == idx:
                        new = (new | (1 << n)) if on else (new & ~(1 << n) & 0xFFFF)
                if new != words[idx]:
                    self.backend.write_words(pp.CMD_WORDS[idx], [new])
                    self.log.log("WRITE", reason, word=pp.CMD_WORDS[idx],
                                 old=f"{words[idx]:04X}", new=f"{new:04X}")
                    words[idx] = new
                    wrote = True
            self.words = words
            self.uncertain = False
        return wrote

    def requested(self, idx, n):
        return self.words is not None and bool((self.words[idx] >> n) & 1)

    def write_params(self, values):
        """D04200-D04213 in one write (callers make sure both axes are idle)."""
        blocker = self.write_blocker()
        if blocker:
            raise WriteBlocked(blocker)
        if len(values) != 14:
            raise ValueError("14 parameter words expected")
        self.backend.write_words(pp.PARAM_WORDS[0], [int(v) for v in values])
        self.log.log("PARAM-WRITE", "", values=",".join(str(int(v)) for v in values))


def validate_params(values):
    """values: list of 14 (int or None) in D04200 order. Returns list of problems."""
    problems = []
    for i, ((axis, key, label, _dst, _sc), v) in enumerate(zip(pp.PARAMS, values)):
        name = f"{pp.AXIS_NAME[axis]} {label}"
        if v is None:
            problems.append(f"{name} is empty")
            continue
        if not isinstance(v, int) or isinstance(v, bool):
            problems.append(f"{name} must be a whole number")
        elif not 0 <= v <= pp.param_max(key):
            problems.append(f"{name} must be 0..{pp.param_max(key)} (got {v})")
    return problems
