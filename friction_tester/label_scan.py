"""Scanned cable labels: check the label against the loaded model, find the traceability code.

The cable labels are ISO/IEC 15434 format 06 2D codes (Hyundai / Kia style):

    [)> RS 06 GS VT007 GS P43790BM400 GS SP367M400 GS T261023I1G1A0000118 GS C67.1,... RS EOT

    V...  supplier code
    P...  part number          (43790BM400)
    S...  ALC code             (P367M400)
    T...  traceability code    (261023 I1G1 A 0000118: date YYMMDD, 4M, A/@, serial)
    C...  measured values

Check: the loaded model's part number AND ALC code (Model Settings) must both be found in
the label (the model number is not checked). Letters are compared without regard to case,
and anything but letters and digits is ignored, so part number 43790-BM400 matches P43790BM400.

Traceability code: the T field (without the T). A keyboard-wedge scanner may drop the
GS / RS / EOT control characters; the T field is then found by its layout
T + YYMMDD + 4 characters + A/@ + 7 characters.
"""

import re

GS, RS, EOT = "\x1d", "\x1e", "\x04"
_SEP = re.compile("[\x1d\x1e\x04]")
_TRACE = re.compile(r"T(\d{6}[0-9A-Z]{4}[A@][0-9A-Z]{7})")


class ScanError(ValueError):
    pass


class WrongPart(ScanError):
    """The label does not hold the loaded model's part number / ALC code."""

    def __init__(self, message, missing, on_label):
        super().__init__(message)
        self.missing = missing        # [(name, expected value)] not found on the label
        self.on_label = on_label      # {"part": ..., "alc": ...} read from the P / S fields ("" = unknown)


def _norm(text):
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def fields(label):
    """The label's data fields (header '[)>' and '06' left out), or [] when the scanner
    dropped the separators."""
    text = (label or "").strip()
    if text.startswith("[)>"):
        text = text[3:]
    if not _SEP.search(text):
        return []
    parts = [p.strip() for p in _SEP.split(text) if p.strip()]
    if parts and parts[0] == "06":
        parts = parts[1:]
    return parts


def label_field(label, ident):
    """A data field's value by its identifier (P part number, S ALC code, ...), or ""."""
    for f in fields(label):
        if f[:1].upper() == ident.upper() and len(f) > 1:
            return f[1:].strip()
    return ""


def trace_code(label):
    """The traceability code (the T field without its T), or "" when there is none."""
    parts = fields(label)
    if parts:
        for f in parts:
            if f[:1].upper() == "T" and len(f) > 1:
                return f[1:].strip()
        return ""
    m = _TRACE.search((label or "").upper())
    return m.group(1) if m else ""


def parse(label, alc="", part=""):
    """Check a scanned label against the loaded model. Returns {"trace", "alc", "part"};
    raises ScanError."""
    label = (label or "").strip()
    if not label:
        raise ScanError("empty label")
    alc, part = (alc or "").strip(), (part or "").strip()
    checks = (("part number", part), ("ALC code", alc))
    missing = [n for n, v in checks if not _norm(v)]
    if missing:
        raise ScanError(f"the loaded model has no {' / '.join(missing)} to check the label against "
                        "(Model Settings)")
    text = _norm(label)
    missing = [(n, v) for n, v in checks if _norm(v) not in text]
    if missing:
        raise WrongPart("the label does not hold the loaded model's "
                        + " and ".join(f"{n} {v}" for n, v in missing), missing,
                        {"part": label_field(label, "P"), "alc": label_field(label, "S")})
    trace = trace_code(label)
    if not trace:
        raise ScanError("no traceability code (T field) on the label")
    return {"trace": trace, "alc": alc, "part": part}
