"""The lot (box) label, as in the FeederCable tester.

The operator types a Lot Qty (how many good parts make one box) for each part
load; the Test Console counts OK parts into the open box and, when it is full,
asks with a "Lot quantity reached!" dialog - OK prints this label. The Report
page prints it too, for a box left part-filled (PRINT BATCH LABEL).

The label goes to its own printer (Windows name LOTPRINTER, settings
test.lot_printer_name), on its own stock, so it is never read as a part label.
prn_templates/LOTPRN.prn is a plain printer-language (TSPL) template; these
@placeholders@ are replaced before it is sent (all optional):

    @partNumber@  @modelName@  @alcCode@  @vendorCode@  @eoNumber@
    @lotNo@       @serialNo@   @lotQty@   @lotCount@    @empCode@
    @machineID@   @machineID_NoAlphabet@
    @ddMMyy@      @dd/MM/yy@   @HH:mm:ss@
"""

import ctypes
import datetime
import os
import re
import sys
from ctypes import wintypes

from .label_printer import PRN_DIR, send_raw

LOT_PRINTER = "LOTPRINTER"
LOT_TEMPLATE = "LOTPRN.prn"


def serial_no(lot_no):
    """The serial at the end of a lot number: 0000118 for 261023I1G1A0000118."""
    m = re.search(r"\d+$", lot_no or "")
    return m.group(0) if m else ""


def fields(info, now=None):
    """The @placeholder@ values for one lot label. info: pno, model, alc, vendor_code,
    eo_number, lot_no, qty, count, emp, machine_id."""
    now = now or datetime.datetime.now()
    s = lambda k: "" if info.get(k) is None else str(info.get(k)).strip()
    machine = s("machine_id")
    return {
        "@partNumber@": s("pno"), "@modelName@": s("model"), "@alcCode@": s("alc"),
        "@vendorCode@": s("vendor_code"), "@eoNumber@": s("eo_number"),
        "@lotNo@": s("lot_no"), "@serialNo@": serial_no(s("lot_no")),
        "@lotQty@": s("qty"), "@lotCount@": s("count"), "@empCode@": s("emp"),
        "@machineID@": machine, "@machineID_NoAlphabet@": machine.lstrip(
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"),
        "@ddMMyy@": now.strftime("%d%m%y"), "@dd/MM/yy@": now.strftime("%d/%m/%y"),
        "@HH:mm:ss@": now.strftime("%H:%M:%S"),
    }


def render(text, values):
    for key, value in values.items():
        text = text.replace(key, value)
    return text


def template_path(name=LOT_TEMPLATE):
    path = name if os.path.isabs(name) else os.path.join(PRN_DIR, name)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"lot label template not found: {path}")
    return path


def print_lot_label(info, printer=LOT_PRINTER, template=LOT_TEMPLATE):
    """Fill LOTPRN.prn for this box and send it to the lot printer. Raises on failure."""
    with open(template_path(template), encoding="latin-1") as f:
        text = render(f.read(), fields(info))
    send_raw(printer or LOT_PRINTER, text.encode("latin-1", "replace"),
             f"FTM lot label {info.get('pno') or ''}".strip())


# ------------------------------------------------------------------ printer presence
class _PRINTER_INFO_2(ctypes.Structure):
    _fields_ = [("pServerName", wintypes.LPWSTR), ("pPrinterName", wintypes.LPWSTR),
                ("pShareName", wintypes.LPWSTR), ("pPortName", wintypes.LPWSTR),
                ("pDriverName", wintypes.LPWSTR), ("pComment", wintypes.LPWSTR),
                ("pLocation", wintypes.LPWSTR), ("pDevMode", ctypes.c_void_p),
                ("pSepFile", wintypes.LPWSTR), ("pPrintProcessor", wintypes.LPWSTR),
                ("pDatatype", wintypes.LPWSTR), ("pParameters", wintypes.LPWSTR),
                ("pSecurityDescriptor", ctypes.c_void_p), ("Attributes", wintypes.DWORD),
                ("Priority", wintypes.DWORD), ("DefaultPriority", wintypes.DWORD),
                ("StartTime", wintypes.DWORD), ("UntilTime", wintypes.DWORD),
                ("Status", wintypes.DWORD), ("cJobs", wintypes.DWORD), ("AveragePPM", wintypes.DWORD)]


_WORK_OFFLINE = 0x400                  # PRINTER_ATTRIBUTE_WORK_OFFLINE ("Use Printer Offline")
_STATUS_BAD = 0x2 | 0x80 | 0x400000   # PRINTER_STATUS_ERROR | OFFLINE | NOT_AVAILABLE


def printer_online(name=LOT_PRINTER):
    """True when a printer by this name is installed and usable (not set offline or in
    error) - installed is not the same as usable."""
    if sys.platform != "win32" or not name:
        return False
    ws = ctypes.WinDLL("winspool.drv", use_last_error=True)
    handle = wintypes.HANDLE()
    if not ws.OpenPrinterW(ctypes.c_wchar_p(name), ctypes.byref(handle), None):
        return False
    try:
        needed = wintypes.DWORD()
        ws.GetPrinterW(handle, 2, None, 0, ctypes.byref(needed))
        if not needed.value:
            return False
        buf = ctypes.create_string_buffer(needed.value)
        if not ws.GetPrinterW(handle, 2, buf, needed, ctypes.byref(needed)):
            return False
        info = ctypes.cast(buf, ctypes.POINTER(_PRINTER_INFO_2)).contents
        return not (info.Attributes & _WORK_OFFLINE) and not (info.Status & _STATUS_BAD)
    finally:
        ws.ClosePrinter(handle)
