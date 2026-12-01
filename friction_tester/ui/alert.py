"""Big, high-visibility pop-ups in English, Tamil and Hindi.

A drop-in for tkinter.messagebox (showerror / showwarning / showinfo / askyesno):
pages import it as `from . import alert as messagebox`. The window has a thick
coloured frame, a flashing title band (red error, orange warning, blue info),
large text and large buttons, so it is seen from the machine.

A message is either a plain str (shown as English only) or a Tri: English,
Tamil and Hindi text plus an untranslated detail (codes, numbers, error text).
A Tri *is* the English str (with the detail after it), so logs and tests that
compare or search the text keep working.
"""

import tkinter as tk
import tkinter.font as tkfont

from . import theme as T


class Tri(str):
    """English text (the str value) with Tamil and Hindi versions and an untranslated detail."""

    def __new__(cls, en, ta="", hi="", detail=""):
        detail = str(detail or "").strip()
        self = super().__new__(cls, en + (f"\n\n{detail}" if detail else ""))
        self.en, self.ta, self.hi, self.detail = en, ta, hi, detail
        return self


# kind -> (band colour, flash colour, icon)
_KINDS = {
    "error": ("#c62828", "#7f0000", "✖"),      # ✖
    "warning": ("#e65100", "#9a3400", "⚠"),    # ⚠
    "info": ("#1565c0", "#1565c0", "ℹ"),       # ℹ (no flashing)
    "question": ("#1565c0", "#1565c0", "?"),
}
_BUTTONS = {
    "ok": ("OK", "சரி", "ठीक है"),
    "yes": ("YES", "ஆம்", "हाँ"),
    "no": ("NO", "இல்லை", "नहीं"),
}
_LANG_TAGS = (("en", "ENGLISH"), ("ta", "தமிழ்"), ("hi", "हिन्दी"))


def _indic_font(root):
    """A font with Tamil and Devanagari glyphs (Nirmala UI on Windows 10/11)."""
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        families = set()
    for name in ("Nirmala UI", "Latha", "Mangal"):
        if name in families:
            return name
    return T.FONT


def _parts(title, message):
    title = title if isinstance(title, Tri) else Tri(str(title or ""))
    if isinstance(message, Tri):
        return title, message
    return title, Tri(str(message or ""))


def _dialog(kind, title, message, buttons, default, parent):
    root = parent if parent is not None else tk._default_root
    if root is None:
        root = tk.Tk()
        root.withdraw()
    title, msg = _parts(title, message)
    band, flash, icon = _KINDS[kind]
    indic = _indic_font(root)
    wrap = max(420, min(860, root.winfo_screenwidth() - 260))
    result = {"value": None}

    top = tk.Toplevel(root)
    top.withdraw()
    top.title(title.en or "Message")
    top.configure(bg=band, padx=8, pady=8)                 # thick coloured frame
    top.resizable(False, False)
    try:
        top.transient(root.winfo_toplevel())
    except tk.TclError:
        pass
    inner = tk.Frame(top, bg=T.L_SURFACE)
    inner.pack(fill="both", expand=True)

    # Title band: big icon + the title in each language
    head = tk.Frame(inner, bg=band)
    head.pack(fill="x")
    flashing = [head]
    ic = tk.Label(head, text=icon, bg=band, fg="white", font=(T.FONT, 44, "bold"), padx=18)
    ic.pack(side="left")
    flashing.append(ic)
    titles = tk.Frame(head, bg=band)
    titles.pack(side="left", fill="x", expand=True, pady=12, padx=(0, 18))
    flashing.append(titles)
    for text, font in ((title.en.upper(), (T.FONT, 24, "bold")), (title.ta, (indic, 19, "bold")),
                       (title.hi, (indic, 19, "bold"))):
        if text:
            lbl = tk.Label(titles, text=text, bg=band, fg="white", font=font, anchor="w",
                           justify="left", wraplength=wrap - 120)
            lbl.pack(fill="x")
            flashing.append(lbl)

    # The message in each language, each with its language tag
    body = tk.Frame(inner, bg=T.L_SURFACE, padx=24, pady=14)
    body.pack(fill="both", expand=True)
    rows = [(key, tag, getattr(msg, key)) for key, tag in _LANG_TAGS if getattr(msg, key)]
    for i, (key, tag, text) in enumerate(rows):
        if i:
            tk.Frame(body, bg=T.L_BORDER_2, height=2).pack(fill="x", pady=8)
        row = tk.Frame(body, bg=T.L_SURFACE)
        row.pack(fill="x")
        if len(rows) > 1:
            tk.Label(row, text=tag, bg=band, fg="white", font=(indic, 10, "bold"), width=9,
                     pady=3).pack(side="left", anchor="n", padx=(0, 14), pady=4)
        font = (T.FONT, 18, "bold") if key == "en" else (indic, 17, "bold")
        tk.Label(row, text=text, bg=T.L_SURFACE, fg=T.L_TEXT, font=font, justify="left",
                 anchor="w", wraplength=wrap - (130 if len(rows) > 1 else 0)).pack(side="left", fill="x")
    if msg.detail:
        box = tk.Frame(body, bg=T.L_SUNKEN, highlightthickness=2, highlightbackground=band,
                       padx=14, pady=10)
        box.pack(fill="x", pady=(14, 0))
        tk.Label(box, text=msg.detail, bg=T.L_SUNKEN, fg=T.L_TEXT, font=(T.FONT, 15),
                 justify="left", anchor="w", wraplength=wrap - 40).pack(fill="x")

    # Big buttons, labelled in all three languages
    bar = tk.Frame(inner, bg=T.L_SURFACE_2, pady=14)
    bar.pack(fill="x")
    widgets = {}

    def finish(value):
        result["value"] = value
        try:
            top.grab_release()
        except tk.TclError:
            pass
        top.destroy()

    for name in buttons:
        en, ta, hi = _BUTTONS[name]
        if name == "no":
            colour = T.L_NEUTRAL_BTN
        elif name == "yes" and kind in ("warning", "error"):
            colour = band
        else:
            colour = T.L_PRIMARY if kind in ("info", "question") else band
        b = tk.Button(bar, text=f"{en}   /   {ta}   /   {hi}", command=lambda n=name: finish(n),
                      bg=colour, fg="white", activebackground=colour, activeforeground="white",
                      font=(indic, 16, "bold"), bd=0, padx=28, pady=12, cursor="hand2",
                      highlightthickness=4, highlightbackground=T.L_SURFACE_2, highlightcolor=T.L_TEXT)
        b.pack(side="left", expand=True, padx=16)
        widgets[name] = b

    cancel = "no" if "no" in buttons else buttons[0]
    top.protocol("WM_DELETE_WINDOW", lambda: finish(cancel))
    top.bind("<Escape>", lambda _e: finish(cancel))
    top.bind("<Return>", lambda _e: finish(default))
    top.bind("<KP_Enter>", lambda _e: finish(default))

    # Centre on the app window (or the screen) and bring to the front
    top.update_idletasks()
    w, h = top.winfo_reqwidth(), top.winfo_reqheight()
    try:
        host = root.winfo_toplevel()
        if host.winfo_viewable():
            x = host.winfo_rootx() + (host.winfo_width() - w) // 2
            y = host.winfo_rooty() + (host.winfo_height() - h) // 3
        else:
            raise tk.TclError
    except tk.TclError:
        x, y = (top.winfo_screenwidth() - w) // 2, (top.winfo_screenheight() - h) // 3
    top.geometry(f"+{max(0, x)}+{max(0, y)}")
    top.deiconify()
    top.attributes("-topmost", True)
    top.lift()
    try:
        top.grab_set()
    except tk.TclError:
        pass
    widgets.get(default, widgets[buttons[0]]).focus_force()

    # Errors and warnings: beep and flash the title band until answered
    if kind in ("error", "warning"):
        top.bell()
        if kind == "error":
            top.after(250, lambda: top.winfo_exists() and top.bell())

        def blink(on=True):
            if not top.winfo_exists():
                return
            for wdg in flashing:
                wdg.configure(bg=flash if on else band)
            top.configure(bg=flash if on else band)
            top.after(450, blink, not on)

        top.after(450, blink)

    top.wait_window()
    return result["value"]


def showerror(title=None, message=None, parent=None, **_kw):
    _dialog("error", title, message, ("ok",), "ok", parent)
    return "ok"


def showwarning(title=None, message=None, parent=None, **_kw):
    _dialog("warning", title, message, ("ok",), "ok", parent)
    return "ok"


def showinfo(title=None, message=None, parent=None, **_kw):
    _dialog("info", title, message, ("ok",), "ok", parent)
    return "ok"


def askyesno(title=None, message=None, parent=None, icon=None, default="yes", **_kw):
    kind = {"warning": "warning", "error": "error"}.get(icon, "question")
    return _dialog(kind, title, message, ("yes", "no"), default if default in ("yes", "no") else "yes",
                   parent) == "yes"
