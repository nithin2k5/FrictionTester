"""Colours, fonts and ttk styling shared by every page.

Light industrial theme: a cool light work area, white panels with blue-tinted
title strips, and dark text; strong colour is kept for state and action -
green OK, red NG / alarm, amber warning / busy, blue for the primary action.
The header and sidebar are a navy navigation frame around the work area, with
an INFAC-red line under the header and the open page's tile filled blue.
"""

from tkinter import ttk

FONT = "Arial"

# Text size choices (COM Setting page, settings ui.text_scale): label -> factor. Every font
# is a point size, so one Tk scaling factor set at start-up enlarges all of them.
TEXT_SCALES = {"100%": 1.0, "115%": 1.15, "130%": 1.3}


def text_scale_label(scale):
    """The TEXT_SCALES label nearest to a stored factor."""
    try:
        scale = float(scale)
    except (TypeError, ValueError):
        scale = 1.0
    return min(TEXT_SCALES, key=lambda k: abs(TEXT_SCALES[k] - scale))


def apply_text_scale(root, scale):
    """Enlarge every font by `scale` (before any widget is made: Tk keeps a font's size
    once it has been used). Unknown values fall back to 100 %."""
    factor = TEXT_SCALES[text_scale_label(scale)]
    if factor != 1.0:
        root.tk.call("tk", "scaling", float(root.tk.call("tk", "scaling")) * factor)
    return factor

L_BG = "#e8edf4"            # work area behind the panels
L_SURFACE = "#ffffff"       # panels, cards, dialogs
L_SURFACE_2 = "#e2ebf7"     # card title strips, table headings, idle tiles
L_SUNKEN = "#f4f7fb"        # read-only value boxes
L_BORDER = "#c2cedc"        # panel and field edges
L_BORDER_2 = "#d6dfea"      # dividers inside a panel
L_TEXT = "#18273a"          # main text and values
L_TEXT_2 = "#43546a"        # labels
L_TEXT_3 = "#7b8a9c"        # hints, units, disabled
L_PRIMARY = "#1769d6"       # primary action / focus / selection
L_PRIMARY_DK = "#0f4fa8"
L_SELECT = "#cfe1fa"        # selected row
L_OK = "#1f8a3a"
L_NG = "#d32f2f"
L_WARN = "#b26a00"          # amber text on light ground
L_WARN_BG = "#fff4e0"
L_NEUTRAL_BTN = "#4a6184"
L_NEUTRAL_BTN_DK = "#3a4e6d"   # secondary buttons, pressed
L_HEADING = "#1f3b5c"       # table headings and title strips: navy, to match the frame
ACCENT = "#c00000"          # INFAC red: the line under the header
# Navigation frame (header + sidebar): navy so the work area stands out
NAV_BG = "#0f2a4a"
NAV_TILE = "#18395f"
NAV_FG = "#dce7f4"
NAV_DIM = "#8ea6c3"

# Role names used by the pages (via `from .theme import light as theme`)
BG = L_BG                   # page background
PANEL = L_SURFACE           # panel / card
BORDER = L_BORDER
BAND = (L_SURFACE, L_SUNKEN)    # alternating table rows
BAND_HOVER = L_SELECT
HEADER_FG = L_HEADING       # table column headings
TITLE_FG = L_PRIMARY        # section captions / accent bars
ENTRY_BG = L_SURFACE
MUTED = L_TEXT_3
PASS = L_OK
FAIL = L_NG
BUSY = L_WARN
SAVE = L_OK
UPDATE = L_PRIMARY
TEST_IDLE = L_TEXT
TEXT = L_TEXT
TEXT_2 = L_TEXT_2


class light:
    """The role names above as a namespace: pages import `from .theme import light as theme`."""
    BG, PANEL, BORDER, BAND, BAND_HOVER = BG, PANEL, BORDER, BAND, BAND_HOVER
    HEADER_FG, TITLE_FG, ENTRY_BG, MUTED = HEADER_FG, TITLE_FG, ENTRY_BG, MUTED
    PASS, FAIL, BUSY, SAVE, UPDATE, TEST_IDLE = PASS, FAIL, BUSY, SAVE, UPDATE, TEST_IDLE
    FONT, TEXT, TEXT_2 = FONT, TEXT, TEXT_2


def apply_style(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    # Drop-downs (the default and L.TCombobox look the same)
    for name in ("TCombobox", "L.TCombobox"):
        style.configure(name, fieldbackground=L_SURFACE, background=L_SURFACE_2, foreground=L_TEXT,
                        bordercolor=L_BORDER, arrowcolor=L_TEXT_2, lightcolor=L_SURFACE, darkcolor=L_SURFACE,
                        insertcolor=L_TEXT, padding=2)
        style.map(name,
                  fieldbackground=[("readonly", L_SURFACE), ("disabled", L_SURFACE_2)],
                  selectbackground=[("readonly", L_SURFACE)], selectforeground=[("readonly", L_TEXT)],
                  foreground=[("disabled", L_TEXT_3)], bordercolor=[("focus", L_PRIMARY)])
    # Tables
    style.configure("L.Treeview", background=L_SURFACE, fieldbackground=L_SURFACE, foreground=L_TEXT,
                    bordercolor=L_BORDER, rowheight=26, font=(FONT, 10))
    style.configure("L.Treeview.Heading", background=L_SURFACE_2, foreground=L_HEADING, bordercolor=L_BORDER,
                    relief="flat", font=(FONT, 10, "bold"))
    style.map("L.Treeview", background=[("selected", L_SELECT)], foreground=[("selected", L_TEXT)])
    style.map("L.Treeview.Heading", background=[("active", L_BORDER_2)])
    # Scrollbars (the defaults and the L. names look the same)
    for name in ("Vertical.TScrollbar", "Horizontal.TScrollbar", "L.Vertical.TScrollbar", "L.Horizontal.TScrollbar"):
        style.configure(name, background=L_SURFACE_2, troughcolor=L_BG, bordercolor=L_BORDER,
                        arrowcolor=L_TEXT_2, lightcolor=L_SURFACE_2, darkcolor=L_SURFACE_2)

    # Drop-down list colours
    root.option_add("*TCombobox*Listbox.background", L_SURFACE)
    root.option_add("*TCombobox*Listbox.foreground", L_TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", L_SELECT)
    root.option_add("*TCombobox*Listbox.selectForeground", L_TEXT)
