"""FrictionTester entry point:  python main.py"""

import atexit
import os
import signal
import sys
import tkinter as tk

from friction_tester import console_log, single_instance
from friction_tester.config import load_settings
from friction_tester.devices import Loadcell, NIDaq, XGBPlc
from friction_tester.paths import APP_ROOT
from friction_tester.ui import App, theme
from friction_tester.ui import alert as messagebox
from friction_tester.ui.alert import Tri


def main():
    os.chdir(APP_ROOT)                  # FrictionTester.exe started from a shortcut or another folder
    console_log.setup()
    if not single_instance.acquire():
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(
            Tri("Friction Tester", "Friction Tester", "Friction Tester"),
            Tri("Friction Tester is already running. Use the open window (check the taskbar).",
                "Friction Tester ஏற்கனவே இயங்குகிறது. திறந்துள்ள சாளரத்தைப் பயன்படுத்தவும் "
                "(டாஸ்க்பாரைப் பார்க்கவும்).",
                "Friction Tester पहले से चल रहा है। खुली हुई विंडो इस्तेमाल करें (टास्कबार देखें)।",
                "If no window is visible, an earlier copy is stuck in the background holding the COM "
                "ports: open Task Manager → Details, end python.exe / pythonw.exe, then start the app "
                "again."), parent=r)
        r.destroy()
        return

    root = tk.Tk()
    try:                                # window and taskbar icon (the .exe also has it built in)
        root.iconbitmap(default=os.path.join(APP_ROOT, "FrictionTester.ico"))
    except tk.TclError:
        pass
    settings = load_settings()
    theme.apply_text_scale(root, (settings.get("ui") or {}).get("text_scale", 1.0))
    plc, daq = XGBPlc(), NIDaq()
    loadcells = [Loadcell(1), Loadcell(2)]
    app = App(root, settings, plc, daq, loadcells)

    # Closing (window X) is App.close(): stop page work, then
    # release PLC, loadcells and NI DAQ, then destroy the window.
    # Backstops so the ports are freed however the process ends:
    atexit.register(app.release_devices)                   # normal interpreter exit / errors
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):          # Ctrl+C, kill, console window closed
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_a: root.after(0, app.close, True))
    _keep_signals_alive(root)

    try:
        root.mainloop()
    finally:
        app.release_devices()
    _end_process()


def _keep_signals_alive(root):
    """Tk's mainloop blocks Python signal handlers; wake the interpreter regularly."""
    root.after(500, _keep_signals_alive, root)


def _end_process():
    """Everything is released by now. A worker thread stuck inside a serial or
    DAQmx driver call can stop Python's normal exit and leave a window-less
    process holding the COM ports, so end the process directly."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(0)


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        # FrictionTester.exe has no terminal window: an error at start-up is shown in a
        # pop-up, otherwise the program would just not appear
        try:
            main()
        except Exception:
            import traceback
            try:
                err = tk.Tk()
                err.withdraw()
                messagebox.showerror(
                    Tri("Friction Tester", "Friction Tester", "Friction Tester"),
                    Tri("Friction Tester could not start.", "Friction Tester தொடங்க முடியவில்லை.",
                        "Friction Tester शुरू नहीं हो सका।", traceback.format_exc()[-1500:]), parent=err)
                err.destroy()
            except Exception:
                pass
            raise
    else:
        main()
