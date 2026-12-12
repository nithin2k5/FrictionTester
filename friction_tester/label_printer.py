"""Print a model's .prn label template on a Windows printer (raw, no driver rendering).

The .prn file is sent byte for byte through the spooler as a RAW job, so it must
already be in the printer's language (ZPL, TSPL, EPL, ...). Before sending, these
placeholders are replaced if the template contains them (others are left as is):

    {MODEL} {TYPE} {PART_NUMBER} {CUSTOMER} {ALC_CODE}
    {LABEL} {LABEL_SELECT} {LABEL_SHIFT} {VERDICT}
    {TRACE} {TRACE_SELECT} {TRACE_SHIFT} (traceability code from the scanned label)
    {CABLE} (SELECT / SHIFT for an AT cable's label, BOTH for an MT part's one label)
    {DATE} (YYYY-MM-DD) {TIME} (HH:MM:SS) {DATETIME} {YYYYMMDD} {HHMMSS}

and the same @style@ names as the lot label (lot_label.py):

    @partNumber@ @modelName@ @alcCode@ @vendorCode@ @machineID@ @machineID_NoAlphabet@
    @lotNo@ / @traceabilityCode@  5-digit label serial (test.label_serials, per model, +1 per label)
    @station1@ / @station2@       final load of the SELECT / SHIFT cable, 2 decimals
    @stationNo@ / @stationLoad@   this label's cable: 1 + SELECT load, 2 + SHIFT load (AT);
                                  blank on an MT part's one label
    @stationName@                 this label's station: "Station 1" (SELECT) / "Station 2" (SHIFT)
                                  (AT); blank on MT
    @ddMMyy@ @YYMMDD@ @HH:mm:ss@
"""

import ctypes
import datetime
import os
import re
import sys
from ctypes import wintypes

from .label_scan import label_field
from .paths import app_path

DEFAULT_PRINTER = "FTM_PRINTER"
CABLES = ("select", "shift")
PRN_DIR = app_path("prn_templates")


def station_values(record, shared=None):
    """{"select": load, "shift": load}: each cable's final load in this record.
    PC-interface results: the value the verdict judged ("val"). PLC cycle results
    (kd / shared cycle): the PLC's final per channel, mapped to a cable by
    channel_cable and scaled by force_scale (raw counts when it is 0)."""
    shared = shared or {}
    scale = float(shared.get("force_scale") or 0)
    cable_ch = {v: int(k) for k, v in (shared.get("channel_cable") or {}).items() if v in CABLES}
    out = {}
    for st in record.get("stages") or []:
        stage = st.get("stage")
        res = st.get("result") or {}
        if stage in CABLES and res.get("val") is not None:
            out[stage] = res["val"]
        finals = {int(k): v for k, v in (st.get("finals") or {}).items()}
        for cable in CABLES:
            if stage in CABLES and stage != cable:
                continue
            v = finals.get(cable_ch.get(cable, CABLES.index(cable) + 1))
            if v is not None:
                out[cable] = v * scale if scale else v
    return out


def fields(record, model_row=None, extra=None):
    """Placeholder values for one finished part. extra: vendor_code, machine_id,
    serial (label serial number), shared (integration.shared, for PLC finals)."""
    row = model_row or {}
    extra = extra or {}
    now = datetime.datetime.now()
    s = lambda v: "" if v is None else str(v).strip()
    label_select, label_shift = s(record.get("label_select")), s(record.get("label_shift"))
    trace_select, trace_shift = s(record.get("trace_select")), s(record.get("trace_shift"))
    values = {
        "MODEL": s(record.get("model") or row.get("MM_MODEL")),
        "TYPE": s(record.get("type") or row.get("MM_TYPE")),
        "PART_NUMBER": s(record.get("part_number") or row.get("MM_PART_NUMBER")),
        "CUSTOMER": s(row.get("MM_CUSTOMER_NAME")),
        "ALC_CODE": s(row.get("MM_ALC_CODE")),
        "LABEL": label_select or label_shift,
        "LABEL_SELECT": label_select, "LABEL_SHIFT": label_shift,
        "TRACE": trace_select or trace_shift,
        "TRACE_SELECT": trace_select, "TRACE_SHIFT": trace_shift,
        "CABLE": s(record.get("cable")),
        "VERDICT": s(record.get("verdict")),
        "DATE": f"{now:%Y-%m-%d}", "TIME": f"{now:%H:%M:%S}", "DATETIME": f"{now:%Y-%m-%d %H:%M:%S}",
        "YYYYMMDD": f"{now:%Y%m%d}", "HHMMSS": f"{now:%H%M%S}",
    }
    machine = s(extra.get("machine_id"))
    serial = f"{int(extra['serial']):05d}" if str(extra.get("serial", "")).strip() else ""
    loads = station_values(record, extra.get("shared"))
    load = lambda c: "" if loads.get(c) is None else f"{loads[c]:.2f}"
    own = s(record.get("cable")).lower()
    own = own if own in CABLES else ""     # the cable this label is for (AT), else none
    label = values["LABEL"]
    if not label:
        label = s(record.get("label_select") or record.get("label_shift"))
    values.update({
        "@partNumber@": values["PART_NUMBER"], "@modelName@": values["MODEL"],
        "@alcCode@": values["ALC_CODE"],
        "@vendorCode@": s(extra.get("vendor_code")) or (label_field(label, "V") if label else ""),
        "@lotNo@": serial, "@traceabilityCode@": serial,
        "@ddMMyy@": f"{now:%d%m%y}", "@YYMMDD@": f"{now:%y%m%d}", "@HH:mm:ss@": f"{now:%H:%M:%S}",
        "@station1@": load("select"), "@station2@": load("shift"),
        "@stationNo@": own and str(CABLES.index(own) + 1), "@stationLoad@": own and load(own),
        "@stationName@": own and f"Station {CABLES.index(own) + 1}",
        "@machineID@": machine, "@machineID_NoAlphabet@": machine.lstrip(
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"),
    })
    return values


def render(data, values):
    """Replace the {KEY} and @key@ placeholders in the template bytes. @key@ names
    match in any letter case (@Station2@ = @station2@), as label designers type them."""
    for key, value in values.items():
        if key.startswith("@"):
            data = re.sub(re.escape(key.encode("ascii")), lambda _m, v=value: v.encode("utf-8"),
                          data, flags=re.IGNORECASE)
        else:
            data = data.replace(("{" + key + "}").encode("ascii"), value.encode("utf-8"))
    return data


def template_path(name):
    if not name:
        raise ValueError("no PRN template is set for this model (Model Settings)")
    path = name if os.path.isabs(name) else os.path.join(PRN_DIR, name)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"PRN template not found: {path}")
    return path


def print_label(template, record, model_row=None, printer=DEFAULT_PRINTER, extra=None):
    """Fill the template for this part and send it to the printer. Raises on failure."""
    with open(template_path(template), "rb") as f:
        data = render(f.read(), fields(record, model_row, extra))
    send_raw(printer or DEFAULT_PRINTER, data, f"FTM label {record.get('model') or ''}".strip())


# ------------------------------------------------------------------ Windows spooler (RAW)
class _DOC_INFO_1(ctypes.Structure):
    _fields_ = [("pDocName", wintypes.LPWSTR), ("pOutputFile", wintypes.LPWSTR),
                ("pDatatype", wintypes.LPWSTR)]


def send_raw(printer, data, doc_name="FTM label"):
    if sys.platform != "win32":
        raise OSError("label printing needs the Windows print spooler")
    ws = ctypes.WinDLL("winspool.drv", use_last_error=True)
    ws.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
    ws.StartDocPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_DOC_INFO_1)]
    ws.StartDocPrinterW.restype = wintypes.DWORD
    ws.WritePrinter.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    for fn in ("StartPagePrinter", "EndPagePrinter", "EndDocPrinter", "ClosePrinter"):
        getattr(ws, fn).argtypes = [wintypes.HANDLE]

    def fail(what):
        raise OSError(f"{what} failed for printer {printer!r}: {ctypes.FormatError(ctypes.get_last_error())}")

    handle = wintypes.HANDLE()
    if not ws.OpenPrinterW(printer, ctypes.byref(handle), None):
        fail("OpenPrinter")
    try:
        doc = _DOC_INFO_1(doc_name, None, "RAW")
        if not ws.StartDocPrinterW(handle, 1, ctypes.byref(doc)):
            fail("StartDocPrinter")
        try:
            if not ws.StartPagePrinter(handle):
                fail("StartPagePrinter")
            buf = ctypes.create_string_buffer(data, len(data))
            written = wintypes.DWORD()
            ok = ws.WritePrinter(handle, buf, len(data), ctypes.byref(written))
            ws.EndPagePrinter(handle)
            if not ok:
                fail("WritePrinter")
            if written.value != len(data):
                raise OSError(f"printer {printer!r} took {written.value} of {len(data)} bytes")
        finally:
            ws.EndDocPrinter(handle)
    finally:
        ws.ClosePrinter(handle)
