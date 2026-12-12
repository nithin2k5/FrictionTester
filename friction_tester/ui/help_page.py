"""Help page - the operator manual for the Friction Tester.

Laid out like FeederCable's manual: a contents list with a search box on the
left, a scrolling chapter on the right, Previous / Next underneath. Each
chapter is data - a list of typed blocks - so adding to the manual means
adding entries to CHAPTERS, not writing widget code.

Block types:
    ("h",     text)                 heading inside a chapter
    ("p",     text)                 paragraph
    ("steps", [text, ...])          numbered procedure
    ("bul",   [text, ...])          bullet list
    ("kv",    [(term, text), ...])  definition list
    ("tbl",   [headers], [rows])    table
    ("pre",   text)                 fixed-width diagram
    ("note",  text)                 informational callout
    ("warn",  text)                 warning callout
"""

import tkinter as tk
from tkinter import ttk

from . import theme as T
from .theme import light as theme      # light industrial theme

BG, PANEL, HEADER = theme.BG, theme.PANEL, T.L_SURFACE_2
LINE, TXT, DIM, BODY = theme.BORDER, T.L_TEXT, T.L_TEXT_3, T.L_TEXT_2
ACCENT, BLUE, WARN = theme.TITLE_FG, T.L_PRIMARY, "#e08e00"
ROW_BG = (T.L_SURFACE, T.L_SUNKEN)
CALLOUT_BG = T.L_SUNKEN
CHIP_BG = T.L_SELECT     # step numbers / selected chapter
PLACEHOLDER = "Search the manual…"


CHAPTERS = [
("About This Machine", [
    ("p", "The Friction Tester measures how hard it is to pull and push the inner wire of a gear "
          "cable. A part has two cables - SELECT and SHIFT - and each one has its own servo axis "
          "and its own loadcell. The axis moves the cable end back and forth while the force is "
          "recorded, and the force at three points of the stroke is judged against the model's LOAD limits."),
    ("h", "What is connected"),
    ("kv", [
        ("PLC", "LS XGB (PRINTING PROGRAM OLD). Runs both servo axes; the PC sends it the test "
                "parameters and the PULL / PUSH / home requests."),
        ("Loadcells", "Two KOMEIN AM-50LW indicators on RS232 - Loadcell 1 = SELECT, "
                      "Loadcell 2 = SHIFT. Their readings are the test results."),
        ("NI card", "NI USB-6210. Loadcell and LVDT signals for the graph "
                    "(load against stroke)."),
        ("Barcode scanner", "Types the cable label into the Scan Result box (ends with Enter). "
                            "A test starts only from a scanned label."),
        ("Label printer", "Windows printer named FTM_PRINTER. Prints the model's PRN label "
                          "for every OK part (AT: one per cable, MT: one)."),
        ("Database", "MySQL: the models (TBL_MODEL_MASTER), every test result (TBL_TEST_RESULTS), "
                     "every scanned traceability code (TBL_SCANS) and the user accounts (TBL_ADMIN, "
                     "TBL_LOGIN_HISTORY)."),
    ]),
    ("h", "Pages"),
    ("kv", [
        ("Test Console", "Load a model, run tests, see results, the graph and the counters."),
        ("Model Settings", "Create and edit models (sign-in needed)."),
        ("Report", "Look up and export saved test results."),
        ("Admin", "User accounts and the sign-in history (sign-in needed)."),
        ("COM Setting", "PLC, loadcell and NI card connections (sign-in needed)."),
        ("Help / Contact", "This manual and who to call."),
    ]),
]),

("Before You Start", [
    ("steps", [
        "Switch on the machine and the PLC, then start the Friction Tester on the PC.",
        "The app connects every device that has a saved COM port. Anything not connected is "
        "listed at the bottom of the Test Console as \"Not connected: …\".",
        "If something is missing, open COM Setting, fix the connection and press Save.",
        "Open the Test Console. Once the PLC link is up a \"REMOVE THE CABLES\" pop-up appears: "
        "take both cables out of the fixture and press OK - only then do the axes go to origin. "
        "Nothing else can be pressed until OK.",
    ]),
    ("note", "Close the app before editing settings.json by hand - the running app writes it "
             "and would overwrite the edit."),
]),

("COM Setting", [
    ("p", "Every field on this page is saved only when you press Save. Leaving the page with "
          "unsaved changes asks first; No keeps you on the page."),
    ("h", "PLC"),
    ("kv", [
        ("COM port", "The PLC's RS-485 adapter (COM13 on this machine)."),
        ("Baud / station", "115200, station 1."),
        ("CONNECT / TEST / READ", "CONNECT opens the port; TEST reads the listed test bits; READ "
                                  "reads the given registers."),
    ]),
    ("h", "Loadcells"),
    ("kv", [
        ("COM port / baud", "The indicator's RS232 port; 9600 unless the indicator was changed (F-41)."),
        ("ID", "The ID set in the indicator (F-40): 00 = stream mode, 01-99 = command mode. "
               "Blank = found on CONNECT. The status shows the mode in use: 'stream' or 'ID01'."),
        ("TEST / ZERO", "TEST reads one value; ZERO zeroes the indicator (command mode only)."),
    ]),
    ("note", "Set both indicators to command mode (F-40 = 01-99, e.g. L1 = 01, L2 = 02). The mode is "
             "set on the indicator's own front panel, not by the app - the app only follows it. In "
             "command mode the PC asks for a value and gets it at once. In stream mode (F-40 = 000) the "
             "indicator sends values at its own pace: the PC has to drop the half-sent line and wait "
             "for the next whole one, so the first reading of a stroke comes later. On this machine "
             "Loadcell 2 (SHIFT) was found in stream mode, and SHIFT was sometimes INCOMPLETE "
             "('position ... not covered') while SELECT (command mode) was not. The app now waits for "
             "the first reading before each stroke, but command mode keeps that wait short. After "
             "changing F-40, reconnect the loadcell here. Check with whoever looks after the "
             "indicators first: another device may use the stream output."),
    ("h", "NI card"),
    ("kv", [
        ("Device", "The NI USB-6210 (Rescan Ports lists it). Without a device the graph stays empty."),
        ("Wiring", "Differential: channel n uses AIn+ and AI(n+8)-."),
        ("Sensor rows", "Loadcell 1 ai0, Loadcell 2 ai1, LVDT 1 ai2, LVDT 2 ai3. "
                        "Value = volts x scale + offset, in the row's unit (offset in kgf / mm, not volts)."),
        ("LIVE", "Reads all four rows continuously (volts and value) until pressed again."),
        ("ZERO", "Nothing on the sensor: press ZERO. The voltage now becomes zero (sets Offset)."),
        ("CAL", "Put a known load on, type it in Known (kgf / mm), press CAL. Sets Scale; the zero stays."),
        ("Auto zero", "Before each test's first stroke the load now becomes zero for that test (result "
                      "loadcell and NI graph; never the LVDT). Over 1 kgf it is not zeroed and the log says so."),
    ]),
    ("h", "Machine"),
    ("kv", [
        ("Machine ID", "Printed as MC ID on the lot label and as @machineID@ on the part label."),
        ("Vendor Code", "@vendorCode@ on the part and lot labels. Blank = the scanned label's V field."),
    ]),
    ("warn", "Calibrate all four NI rows (ZERO, then CAL with a known weight) and Save before "
             "trusting the graph. Check with a second weight: it should read within a few grams."),
]),

("Model Settings", [
    ("p", "A model holds the part details and one test condition per cable (SELECT CABLE SLOT "
          "and SHIFT CABLE SLOT). Click a model in the list to edit it, NEW for an empty form, "
          "SAVE to store it, DELETE to remove it."),
    ("h", "Model Information"),
    ("kv", [
        ("Model", "The model name - the key of the model; it cannot be changed once saved."),
        ("Type", "AT or MT. Both are tested the same way: both cables together."),
        ("Part Number", "Printed on the label; it can also be part of the label format. "
                         "Once a model is saved with a part number, the part number is locked and "
                         "cannot be changed (a model saved without one can still be given one)."),
        ("Customer / ALC Code", "Part details for the label. A scanned label's ALC code must be "
                                "this one."),
        ("PRN Template", "The label printed for every OK part. The list shows the .prn files in "
                         "the prn_templates folder; leave it blank for no label."),
    ]),
    ("h", "Condition fields"),
    ("tbl", ["Field", "Used for"], [
        ("Speed (mm/s)", "Test speed and high jog speed; low jog speed is half of it."),
        ("Stroke (mm)", "How far each PULL moves. The start is centred: -Stroke/2."),
        ("Position 1 (mm)", "Where PULL1 / PUSH1 are read, on the - side of the stroke."),
        ("Position 2 (mm)", "Where PULL2 / PUSH2 are read, normally 0 (the middle)."),
        ("Position 3 (mm)", "Where PULL3 / PUSH3 are read, on the + side of the stroke."),
        ("Delay Time (s)", "Not used."),
        ("LOAD min / max (kgf)", "The OK range for every measured value."),
    ]),
    ("h", "Rules a model must follow"),
    ("bul", [
        "Position 1 >= -30 and Position 3 <= +30 (checked on SAVE, with a pop-up).",
        "Position 1-3 must lie inside the stroke, between -Stroke/2 and +Stroke/2 - otherwise "
        "that value cannot be read and the result is INCMP.",
        "Left empty, the positions are -(Stroke/2 x 90%), 0 and +(Stroke/2 x 90%) - e.g. Stroke 22 -> -9.9 / 0 / +9.9.",
        "LOAD min must not be above LOAD max.",
        "Type must be AT or MT.",
    ]),
    ("p", "Example: Stroke 22 -> the stroke runs from -11 to +11 mm, Position 1 / 2 / 3 = "
          "-8 / 0 / +8. The axis travel limits are set automatically 2 mm outside the stroke "
          "(-13 / +13)."),
    ("note", "Unsaved edits are protected: leaving the page, pressing NEW or clicking another "
             "model asks first."),
]),

("Running a Test", [
    ("steps", [
        "Test Console: type or scan the part number into PART NO (or pick it in the list) and press "
        "Enter or MODEL CHANGE. The model with that part number is loaded (case, dashes and spaces "
        "are ignored): the cable panels fill with its conditions and the PLC parameters are sent. "
        "While you type, a list of the matching part numbers opens under the box (those starting "
        "with what you typed first): Up / Down pick one, Enter loads it, Escape closes the list.",
        "Type the Lot Qty (how many good parts make one box) and press Enter - it is asked for on "
        "every Model Change.",
        "No RUN is needed: when the axes are home and the parameters confirmed, the SELECT box is "
        "outlined - the console waits for the SELECT label.",
        "Scan the SELECT cable's label, then the SHIFT cable's label (see Scanning Labels). The "
        "box to scan is outlined. Nothing moves after the SELECT label. If an axis is not at "
        "origin it is homed after the SHIFT label and the test starts by itself.",
        "When both labels are accepted, the SELECT and SHIFT cables are tested at the same time "
        "(MT and AT).",
        "If both are OK the labels print (AT: SELECT and SHIFT, MT: one); if either fails, none.",
        "When both cables are done the part is judged OK or NG, saved and counted.",
        "Once the part is saved the results, graphs and labels clear by themselves - the console "
        "is ready for the next part of the same model. INCMP parts stay on screen so the reason "
        "can be read.",
    ]),
    ("kv", [
        ("STOP", "Cancels the running test or a waiting RUN and releases the PC requests."),
        ("ORIGIN", "Homes the axes."),
        ("Manual", "Opens the manual operation view (see Manual Operation)."),
        ("Clear Results", "Clears the result boxes."),
    ]),
    ("warn", "Testing (both cables together, MT and AT) is refused until running both axes at "
             "the same time has been verified on this machine (machine_profile.mt_parallel_verified)."),
]),

("How a Test Works (A to Z)", [
    ("p", "This chapter follows one part from loading the model to the saved result. The example "
          "uses Stroke 22 mm and no Positions entered, so PULL1-3 / PUSH1-3 are read at "
          "-9.9 / 0 / +9.9 mm. SELECT and SHIFT run the same steps at the same time, each with its "
          "own axis, loadcell and LVDT."),
    ("h", "A. Load the model"),
    ("bul", [
        "PART NO + Enter (or MODEL CHANGE) loads the model with that part number.",
        "From each cable's condition the app works out the PLC words and sends them: speed, "
        "measurement start = -Stroke/2 (-11 mm), PULL travel = Stroke (22 mm), travel limits = "
        "Stroke/2 + 2 mm rounded up (-13 / +13 mm). Position 1-3 are not sent - the PC uses them.",
        "The PLC must confirm the words before anything moves (\"Parameters not confirmed\" if not).",
    ]),
    ("h", "B. Scan the labels"),
    ("bul", [
        "Scan the SELECT label, then the SHIFT label. Each must hold the model's part number and "
        "ALC code and a traceability code never tested before (see Scanning Labels).",
        "The SHIFT label starts the part: both cables are tested together.",
    ]),
    ("h", "C. Home and measurement start"),
    ("pre", "  - limit   start          home            PULL end   + limit\n"
            "   -13      -11              0                +12         +13\n"
            "             |<============= PULL ============>|\n"
            "             |<============= PUSH =============|\n"
            "   the graph shows -11 .. +11 (the Stroke); the PLC's extra 1 mm is left off"),
    ("steps", [
        "Home: an axis that is not at origin is homed first.",
        "Measurement start: the axis moves to -Stroke/2 (-11 mm) and stops there.",
    ]),
    ("h", "D. Before each stroke"),
    ("bul", [
        "Auto zero (first stroke of each part): the load now, with nothing pulling, becomes zero for "
        "this part - for the result loadcell and the NI graph load. Over 1 kgf it is not zeroed "
        "(something rests on the loadcell) and the event log says so. The LVDT is never zeroed.",
        "Recording starts, then the app waits until the cable's loadcell and LVDT have given their "
        "first reading (at most 1 s). Only then is the PULL / PUSH requested, so the start of the "
        "stroke is measured with the axis at rest.",
    ]),
    ("h", "E. PULL and PUSH - what is recorded"),
    ("p", "PULL moves from -11 to +12 mm; PUSH moves back to -11. Each stroke ends when the PLC sets "
          "its completion flag; the PLC must also accept the request, start the sequence and finish "
          "in time, or the cable is INCOMPLETE with the reason. Two kinds of data are recorded at the "
          "same time:"),
    ("kv", [
        ("Result readings", "Every 20 ms, or as fast as the loadcell answers: the serial loadcell's load (L1 = SELECT, L2 = SHIFT) "
                            "together with the LVDT stroke of that moment. These give PULL1-3 / "
                            "PUSH1-3 and the verdict."),
        ("Graph samples", "Every analog sample of the NI card (1000 per second as set): the NI "
                          "loadcell channel against the LVDT. These draw the graph only."),
    ]),
    ("h", "F. Back to origin"),
    ("p", "After the PUSH the axis is positioned back to origin (the app writes Measurement start 0 "
          "for the move, then the model's value again). It is not an origin search."),
    ("h", "G. Working out PULL1-3 / PUSH1-3"),
    ("steps", [
        "The stroke axis is set from the LVDT: the first LVDT reading of the PULL (axis at rest) "
        "is -Stroke/2 (-11 mm) and the pull direction is +, whatever the LVDT's own zero and polarity.",
        "Readings without a load value are not used; nothing is filled in.",
        "At each position (-9.9 / 0 / +9.9) the load is taken from the two readings either side of "
        "it, on a straight line between them, for the PULL and for the PUSH. The sign is ignored.",
        "Val = the mean of the six values. OK when Val is inside LOAD min-max (limits included), "
        "NG when outside.",
        "INCOMPLETE when it cannot be judged: a position the readings do not reach ('not covered'), "
        "fewer than 3 readings in a stroke, no LVDT reading or an LVDT that did not move with the "
        "axis, an empty LOAD limit, or a failed step.",
    ]),
    ("h", "H. The part result"),
    ("bul", [
        "Both cables OK = part OK. Either cable INCOMPLETE = part INCOMPLETE. Otherwise either NG = "
        "part NG.",
        "The results stay on screen about 2 s, then the part is saved (TBL_TEST_RESULTS, its graph in "
        "TBL_TEST_GRAPHS) and OK / NG are counted. INCOMPLETE is not counted.",
        "OK: the part label(s) print and the part goes into the open box (Lot). NG: the NG PART "
        "pop-up - the next part waits for NG RESET. INCMP: stays on screen so the reason can be read.",
    ]),
]),

("Results and Judgement", [
    ("kv", [
        ("PULL1-3 / PUSH1-3", "The force (sign ignored) of the last stroke at the model's Position "
                              "1, 2 and 3, from the serial loadcell. The positions are read on the "
                              "graph's stroke axis (-Stroke/2 to +Stroke/2), e.g. -8 / 0 / +8 for "
                              "Stroke 22."),
        ("Mean", "The average of the three PULL / three PUSH values."),
        ("Max", "The largest of all six."),
        ("OK", "Val (the mean of PULL 1-3 and PUSH 1-3) inside LOAD min-max (limits included)."),
        ("NG", "Val outside the limits. A single value outside does not make NG on its own."),
        ("INCMP", "INCOMPLETE - no judgement: too few valid readings, a failed step, or a missing "
                  "limit. The reason is shown under the panel. Not counted."),
    ]),
    ("p", "Every part is written to the database (and kept locally until it is). RUN is refused "
          "while a finished part is not saved yet; saving is retried every 15 s."),
]),

("How the Graph Is Drawn (A to Z)", [
    ("p", "Each cable panel draws Load [kgf] against Stroke [mm] live while the strokes run, like the "
          "LabVIEW screen. The graph is for seeing the cable; it never changes the result."),
    ("h", "Where the points come from"),
    ("bul", [
        "Load: the NI card's loadcell channel (Loadcell 1 = SELECT, Loadcell 2 = SHIFT), after the "
        "part's auto zero. If the NI card gives no load, the serial loadcell's readings are drawn "
        "instead and a red note on the graph says so.",
        "Stroke: the LVDT on the NI card (LVDT 1 = SELECT, LVDT 2 = SHIFT) - the only stroke axis. "
        "Speed x time is never used.",
    ]),
    ("h", "Step by step"),
    ("steps", [
        "A new part clears the graph. PULL (blue) and PUSH (orange) share it.",
        "The stroke axis spans 0.6 x Stroke either side (Stroke 22 -> -13.2 .. +13.2) with a dark "
        "line at the stroke start (-11). The grid is 2 mm by 0.20 kgf; a dark line marks zero load.",
        "Every NI sample is put into a 1/1.5 mm slice of the LVDT reading (1.5 points per mm). Each "
        "slice is drawn as one point: the mean load at the mean stroke of its samples. This gives a "
        "smooth line instead of sensor noise; the newest sample ends the line where the axis is now.",
        "Centring: the first LVDT reading of the PULL becomes -Stroke/2 and pulling runs to the "
        "right, whatever the LVDT's own zero and direction.",
        "Only the Stroke is drawn: the PLC's extra 1 mm past +11 is left off, and where the line "
        "crosses -11 or +11 a point is put exactly on it.",
        "The PUSH is joined to the PULL at +11, and once the PUSH has ended the loop is closed at "
        "-11, so PULL and PUSH make one closed shape.",
        "The view grows by itself (never shrinks) so every point stays visible.",
        "Spike limit (the box beside the cable title): dashed red lines at +/- the limit and a ring "
        "on the peak of each place the line goes past it; Count shows how many. Display and log only.",
    ]),
    ("kv", [
        ("+ / -", "Zoom in / out."),
        ("Fit", "Zoom to the drawn data."),
        ("◄ ► ▲ ▼", "Pan."),
    ]),
    ("h", "Graph and result are separate"),
    ("p", "The values in the result boxes come from the serial loadcell (step E of How a Test Works), "
          "not from the drawn line, so a small difference between the line and a result value is "
          "normal. Both use the same LVDT and the same centring."),
    ("h", "When the graph cannot be drawn"),
    ("bul", [
        "No LVDT reading: nothing is drawn; a red note and an error pop-up (once a part) say why.",
        "The LVDT did not move with the axis (not wired, wrong NI channel, not scaled to mm): the "
        "line is drawn as read, with the same note and pop-up. The cable is INCOMPLETE.",
        "The NI card cannot be read: no points for that stroke; the status line says why.",
    ]),
    ("p", "The Report page stores and shows the same graph (built the same way from the same NI "
          "samples) - click it to enlarge."),
]),

("Manual Operation", [
    ("p", "Manual on the Test Console opens the manual view for both cables; Return goes back."),
    ("kv", [
        ("POSITION SET", "Left / right limit. An edited value is sent with the model's other "
                         "PLC parameters (not saved to the model)."),
        ("JOG CONTROL", "Jog speeds and hold-to-jog buttons: the axis moves while the button is "
                        "held and stops when it is released."),
        ("POSITION MOVE", "PULL / PUSH run only inside a test."),
        ("Status lamps", "Servo, alarm and the other actuator inputs."),
        ("Cylinders", "Driven from the machine's touch panel, not from the PC."),
    ]),
]),

("Scanning Labels", [
    ("p", "A test starts only from a scanned label. The label must belong to the loaded model, and "
          "its traceability code must never have been tested before."),
    ("kv", [
        ("Label contents", "The cable's 2D code: [)> 06, then V supplier code, P part number, "
                           "S ALC code, T traceability code, C measured values."),
        ("Model check", "The loaded model's Part Number and ALC Code (Model Settings) must "
                        "both be on the label (the model number is not checked). Case, dashes and spaces are ignored (43790-BM400 matches "
                        "P43790BM400)."),
        ("Traceability code", "The T field, e.g. 261023I1G1A0000118 (date, 4M, serial)."),
        ("Wrong part", "The part number or ALC code on the label is not the loaded model's - a "
                       "\"Wrong part\" pop-up shows what was expected and what the label holds; the "
                        "test does not start. Load the right model or scan the right cable."),
        ("Label already tested", "The traceability code was scanned for a test before (OK, NG or "
                                 "incomplete) - the test does not start. Every code is tested once."),
        ("AT", "Two labels: the SELECT cable's and the SHIFT cable's, each with its own code."),
        ("Two labels", "MT and AT: the SELECT and SHIFT cables each have a label. The second "
                       "cable's label must not be the first one's. Both scanned = both start."),
        ("STOP", "A label scanned for a cable that never started testing is forgotten, so it can "
                 "be scanned again."),
    ]),
    ("p", "Every accepted scan is stored in TBL_SCANS with the label, model, cable and the result. "
          "Without the database a label cannot be checked, so the test does not start."),
]),

("Lot (Box) Label", [
    ("p", "As in the FeederCable tester: OK parts are counted into the open box (In Box) towards the "
          "Lot Qty. A Model Change starts a new box from 0 and asks for the Lot Qty again."),
    ("kv", [
        ("Box full", "\"Lot quantity reached!\" - press OK to print the lot label on LOTPRINTER "
                     "(Escape closes it without a label)."),
        ("Lot label fields", "Part number, model, ALC code, lot quantity and count, the Machine ID "
                             "(MC ID) and the Vendor Code from COM Setting (blank: the scanned "
                             "label's V field)."),
        ("Print lot label", "The check box on the Lot card turns the lot label off or on (sign-in needed)."),
        ("SCAN ON / OFF", "The check box on the Scan Result card: OFF = RUN starts a part without labels (sign-in needed)."),
        ("Box not full", "Changing the model, leaving the Test Console or closing the program asks "
                         "first. The box's label can be printed later: Report page, type the model in "
                         "the Model filter and the BOX QTY, then PRINT BATCH LABEL."),
    ]),
]),

("Label Printing", [
    ("p", "Labels print only when the whole part is OK - if either cable fails, no label prints. "
          "AT: once SHIFT is done, two labels (SELECT, then SHIFT, each with its own traceability "
          "code). MT: one label for the part. Nothing prints for NG or INCMP. The model's PRN Template is sent to the Windows printer "
          "FTM_PRINTER in the background and never holds up the next test."),
    ("steps", [
        "Install the label printer in Windows and name it exactly FTM_PRINTER (another name can "
        "be set in settings.json, test.printer_name).",
        "Copy the .prn label files into the prn_templates folder.",
        "Model Settings: pick the model's PRN Template and press SAVE.",
        "Test Console: press MODEL CHANGE so the console picks up the template.",
    ]),
    ("h", "Fields filled in on the label"),
    ("p", "The .prn file is sent to the printer as it is (it must already be in the printer's "
          "language - ZPL, TSPL, ...). These placeholders are replaced if the file contains them:"),
    ("tbl", ["Placeholder", "Printed as"], [
        ("{MODEL} {TYPE}", "Model name and AT / MT."),
        ("{PART_NUMBER}", "The model's part number."),
        ("{CUSTOMER} {ALC_CODE}", "From Model Information."),
        ("{LABEL} {LABEL_SELECT} {LABEL_SHIFT}", "The scanned label(s)."),
        ("{TRACE} {TRACE_SELECT} {TRACE_SHIFT}", "The traceability code(s) from the scanned label."),
        ("{CABLE}", "SELECT or SHIFT (AT), BOTH (MT)."),
        ("{VERDICT}", "OK."),
        ("{DATE} {TIME} {DATETIME}", "2026-11-12 / 14:05:09 / both."),
        ("{YYYYMMDD} {HHMMSS}", "20261112 / 140509."),
    ]),
    ("p", "The same @names@ as the lot label work on the part label too:"),
    ("tbl", ["Placeholder", "Printed as"], [
        ("@partNumber@ @modelName@ @alcCode@", "The model's part number, name and ALC code."),
        ("@vendorCode@", "The Vendor Code on COM Setting (Machine card); left blank there, the "
                         "scanned label's V field."),
        ("@lotNo@ @traceabilityCode@", "The label serial: 5 digits, +1 for every part label printed. "
                                       "Each model counts its own: a new model starts at 00001 "
                                       "(e.g. 00042; after 99999 it starts again at 00001)."),
        ("@station1@ @station2@", "Final load of the SELECT / SHIFT cable, 2 decimals (on both "
                                  "AT labels)."),
        ("@stationNo@ @stationLoad@", "This label's own cable - AT: SELECT label 1 and its load, "
                                      "SHIFT label 2 and its load. Blank on an MT label. In the "
                                      "template: Station @stationNo@ / @stationLoad@."),
        ("@stationName@", "This label's station: Station 1 (SELECT label) or Station 2 (SHIFT label). "
                          "Blank on an MT label. In the template: @stationName@ / @stationLoad@."),
        ("@machineID@ @machineID_NoAlphabet@", "The Machine ID on COM Setting; the second without "
                                               "its leading letters (M2 -> 2)."),
        ("@ddMMyy@ @YYMMDD@ @HH:mm:ss@", "121126 / 261112 / 14:05:09."),
    ]),
    ("note", "A model saved without a PRN Template prints nothing; the status line says so."),
]),

("Report", [
    ("p", "Filter the saved results, see the part summary, select a row for its readings, and "
          "export to CSV. The selected cycle shows its values against the LOAD limits, why it was "
          "NG / INCOMPLETE, and a small Load-Stroke graph - click the graph to enlarge it."),
    ("kv", [
        ("Lot No", "The 5-digit number printed on the cable's part label (@lotNo@), counted per "
                   "model (a new model starts at 00001). AT: SELECT and "
                   "SHIFT each have their own; MT: one for the part. \"-\" = no label was printed "
                   "(NG / INCOMPLETE part). Type it in Label / lot to find the result."),
        ("Label", "The scanned cable label; \"-\" on both rows of an NG part."),
    ]),
]),

("Admin", [
    ("p", "Admin, Model Settings and COM Setting need a sign-in with an Employee ID and password. "
          "The Admin page manages those accounts."),
    ("kv", [
        ("Save / Update", "Add a user, or update the selected one. When editing, leave Password "
                          "empty to keep the current password."),
        ("Delete", "Remove the selected user."),
        ("Clear", "Empty the form."),
        ("Login history", "The latest sign-in attempts: time, page, user and whether it "
                          "succeeded."),
    ]),
    ("note", "Passwords are stored only as a salted hash (TBL_ADMIN), never as text. The first "
             "user (or a forgotten password) is set on the PC with: python init_db.py --admin E1001 \"Name\""),
]),

("Messages and What to Do", [
    ("tbl", ["Message", "What to do"], [
        ("Not connected: …", "Connect the listed device on COM Setting."),
        ("M-area reads not verified …", "The PLC's internal bits cannot be read, so nothing will "
                                        "move. Check the PLC link; call support if it stays."),
        ("Parameters not confirmed for …", "Press MODEL CHANGE again; check the database is "
                                           "reachable."),
        ("PLC parameters for … not valid: targets outside the limits",
         "The travel limits are worked out from the Stroke, so this should not appear - call "
         "support."),
        ("Position 1 must not be below -30 / Position 3 must not be above 30",
         "Enter a value inside the range."),
        ("Waiting for … to reach origin", "Normal - the test starts when both axes are home."),
        ("loadcell L2 is not connected", "Connect Loadcell 2 on COM Setting (with its ID)."),
        ("L2 did not answer - port reopened", "In the event log (ZERO line): the loadcell was silent "
                                              "before the strokes, so its port was closed and opened "
                                              "again, as restarting the program does. 'answering "
                                              "again' = the test went on normally; 'still: No "
                                              "response' = check the loadcell, its cable and its "
                                              "COM port."),
        ("position … mm not covered by the stroke data",
         "The loadcell gave no reading at that part of the stroke (INCOMPLETE). If it keeps "
         "happening on one cable, check its loadcell's mode on COM Setting - command mode is "
         "recommended (see COM Setting). The event log line 'no load/LVDT reading within 1 s' "
         "means the loadcell or LVDT did not answer at all: check its cable."),
        ("… graph: NI card … points not drawn", "Select the NI device on COM Setting; check the "
                                                "sensor rows."),
        ("PC request bits are ON in the PLC", "Inspect the machine, then press STOP."),
        ("FAULT latched: …", "Inspect the machine, then press STOP to acknowledge."),
        ("RUN blocked: … not saved yet", "Wait for the database; the part is retried every 15 s."),
        ("label NOT printed on FTM_PRINTER: …", "Check the printer is on, installed with that exact "
                                               "name, and the PRN file is in prn_templates."),
        ("no label printed: the model has no PRN Template", "Set the PRN Template in Model "
                                                             "Settings, then MODEL CHANGE."),
        ("Part not found", "No model in Model Settings has that part number - check the number, "
                           "or set it on the model in Model Settings."),
        ("Part number on several models", "Two or more models share that part number - give each "
                                          "model its own part number in Model Settings."),
        ("Wrong label", "The label is not the loaded model's - check the cable / the model."),
        ("Label already tested", "This traceability code was tested before - use a new cable."),
        ("the traceability check needs the database", "Check MySQL is running, then scan again."),
        ("NG PART (pop-up)", "The part failed. Put it in the NG box and press NG RESET (input P0001A): "
                             "the pop-up closes, the scan boxes empty and the next part can be scanned."),
        ("PC DATE IS NOT TODAY'S DATE", "The Windows date is behind: the scanned label was made on a "
                                        "later day, or a part was already tested on a later day. No test "
                                        "starts. Press DATE & TIME SETTINGS, correct the date (Set time "
                                        "automatically), then scan again."),
    ]),
]),
]


def _chapter_text(name, blocks):
    """Everything in a chapter as one lowercase string, for searching."""
    parts = [name]

    def add(x):
        if isinstance(x, str):
            parts.append(x)
        elif isinstance(x, (list, tuple)):
            for y in x:
                add(y)

    for b in blocks:
        add(list(b[1:]))
    return " ".join(parts).lower()


class HelpPage(tk.Frame):
    """Two-pane manual: contents + search on the left, the chapter on the right."""

    def __init__(self, master):
        super().__init__(master, bg=BG)
        self.current = 0
        self.toc_items = []
        self.wrapped = []        # [(label, indent)] re-wrapped when the pane width changes
        self._build()
        self._build_toc()
        self.select(0)

    # ------------------------------------------------------------------ layout
    def _build(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="Operator Manual", bg=BG, fg=TXT, font=(theme.FONT, 17, "bold")).pack(side="left")
        tk.Label(head, text="Friction Tester", bg=BG, fg=DIM, font=(theme.FONT, 10)).pack(
            side="left", padx=(12, 0), pady=(8, 0))

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)

        toc_outer = tk.Frame(body, bg=LINE, padx=1, pady=1, width=290)
        toc_outer.pack(side="left", fill="y")
        toc_outer.pack_propagate(False)
        toc_head = tk.Frame(toc_outer, bg=HEADER)
        toc_head.pack(fill="x")
        tk.Label(toc_head, text="Contents", bg=HEADER, fg=TXT, font=(theme.FONT, 12, "bold"),
                 padx=12, pady=8).pack(side="left")
        toc_body = tk.Frame(toc_outer, bg=PANEL)
        toc_body.pack(fill="both", expand=True)
        wrap = tk.Frame(toc_body, bg=PANEL, padx=8, pady=8)
        wrap.pack(fill="x")
        self.search = tk.Entry(wrap, bg=T.L_SURFACE, fg=T.L_DISABLED, font=(theme.FONT, 11), bd=0, relief="flat",
                               insertbackground=T.L_TEXT, highlightbackground=LINE, highlightcolor=ACCENT,
                               highlightthickness=1)
        self.search.pack(fill="x", ipady=4)
        self.search.insert(0, PLACEHOLDER)
        self.search.bind("<FocusIn>", self._focus_search)
        self.search.bind("<FocusOut>", self._blur_search)
        self.search.bind("<KeyRelease>", lambda _e: self._build_toc(self.search_term()))
        self.toc_list = tk.Frame(toc_body, bg=PANEL)
        self.toc_list.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        page = tk.Frame(body, bg=LINE, padx=1, pady=1)
        page.pack(side="left", fill="both", expand=True, padx=(6, 0))
        page_head = tk.Frame(page, bg=HEADER)
        page_head.pack(fill="x")
        self.title_lbl = tk.Label(page_head, text="", bg=HEADER, fg=TXT, font=(theme.FONT, 13, "bold"),
                                  padx=12, pady=8)
        self.title_lbl.pack(side="left")
        self.pos_lbl = tk.Label(page_head, text="", bg=HEADER, fg=DIM, font=(theme.FONT, 10))
        self.pos_lbl.pack(side="right", padx=12)

        foot = tk.Frame(page, bg=HEADER)
        foot.pack(side="bottom", fill="x")
        for text, delta, side in (("‹  Previous", -1, "left"), ("Next  ›", 1, "right")):
            tk.Button(foot, text=text, bg=T.L_NEUTRAL_BTN, fg="white", font=(theme.FONT, 11, "bold"), bd=0, padx=14,
                      pady=6, cursor="hand2", activebackground="#4b5560", activeforeground="white",
                      command=lambda d=delta: self.step(d)).pack(side=side, padx=10, pady=6)

        host = tk.Frame(page, bg=PANEL)
        host.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(host, bg=PANEL, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(host, orient="vertical", command=self.canvas.yview, style="L.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=PANEL)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self._rewrap(e.width))
        # Wheel scrolls this page only while the pointer is over it.
        self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))
        self.bind("<Destroy>", lambda e: e.widget is self and self._unbind_wheel())

    def _unbind_wheel(self):
        try:
            self.canvas.unbind_all("<MouseWheel>")
        except tk.TclError:
            pass

    def _wheel(self, e):
        self.canvas.yview_scroll(-1 * int(e.delta / 120), "units")

    def _rewrap(self, width):
        self.canvas.itemconfig(self._win, width=width)
        for lbl, indent in self.wrapped:
            try:
                lbl.config(wraplength=max(200, width - 48 - indent))
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ blocks
    def _text(self, parent, text, fg=BODY, font=None, indent=0, pady=(0, 0)):
        lbl = tk.Label(parent, text=text, bg=parent.cget("bg"), fg=fg, font=font or (theme.FONT, 12),
                       justify="left", anchor="nw")
        lbl.pack(fill="x", padx=(indent, 0), pady=pady)
        self.wrapped.append((lbl, indent))
        return lbl

    def _row_label(self, parent, marker, text, marker_kw, indent):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=marker, **marker_kw).pack(side="left", anchor="n")
        lbl = tk.Label(row, text=text, bg=PANEL, fg=BODY, font=(theme.FONT, 12), justify="left", anchor="nw")
        lbl.pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.wrapped.append((lbl, indent))

    def _callout(self, parent, text, accent, tag):
        wrap = tk.Frame(parent, bg=accent)
        wrap.pack(fill="x", pady=(10, 4))
        body = tk.Frame(wrap, bg=CALLOUT_BG)
        body.pack(fill="x", padx=(3, 0))
        tk.Label(body, text=tag, bg=CALLOUT_BG, fg=accent, font=(theme.FONT, 9, "bold")).pack(
            anchor="w", padx=12, pady=(8, 0))
        lbl = tk.Label(body, text=text, bg=CALLOUT_BG, fg=TXT, font=(theme.FONT, 12), justify="left", anchor="nw")
        lbl.pack(fill="x", padx=12, pady=(2, 10))
        self.wrapped.append((lbl, 30))

    def _table(self, parent, headers, rows):
        outer = tk.Frame(parent, bg=LINE)
        outer.pack(fill="x", pady=(8, 6))
        for c in range(len(headers)):
            outer.columnconfigure(c, weight=1 if c else 0)
        for c, h in enumerate(headers):
            tk.Label(outer, text=h, bg=HEADER, fg=TXT, font=(theme.FONT, 11, "bold"), anchor="w", padx=10,
                     pady=6).grid(row=0, column=c, sticky="nsew", padx=1, pady=1)
        for r, row in enumerate(rows, start=1):
            for c, cell in enumerate(row):
                lbl = tk.Label(outer, text=cell, bg=ROW_BG[r % 2], fg=TXT if c == 0 else DIM,
                               font=(theme.FONT, 11, "bold") if c == 0 else (theme.FONT, 11),
                               anchor="nw", justify="left", padx=10, pady=6,
                               wraplength=300 if c == 0 else 0)
                lbl.grid(row=r, column=c, sticky="nsew", padx=1, pady=1)
                if c:
                    self.wrapped.append((lbl, 340))

    def _render(self, idx):
        for w in self.inner.winfo_children():
            w.destroy()
        self.wrapped.clear()
        name, blocks = CHAPTERS[idx]
        self.title_lbl.config(text=name)
        self.pos_lbl.config(text=f"Chapter {idx + 1} of {len(CHAPTERS)}")
        pad = tk.Frame(self.inner, bg=PANEL, padx=20, pady=16)
        pad.pack(fill="both", expand=True)
        for block in blocks:
            kind = block[0]
            if kind == "h":
                self._text(pad, block[1], fg=ACCENT, font=(theme.FONT, 13, "bold"), pady=(16, 5))
            elif kind == "p":
                self._text(pad, block[1], pady=(0, 6))
            elif kind == "steps":
                for i, s in enumerate(block[1], start=1):
                    self._row_label(pad, str(i), s, dict(bg=CHIP_BG, fg=ACCENT, font=(theme.FONT, 11, "bold"),
                                                         width=3, pady=2), 70)
            elif kind == "bul":
                for s in block[1]:
                    self._row_label(pad, "•", s, dict(bg=PANEL, fg=ACCENT, font=(theme.FONT, 13, "bold")), 60)
            elif kind == "kv":
                for term, desc in block[1]:
                    row = tk.Frame(pad, bg=PANEL)
                    row.pack(fill="x", pady=3)
                    tk.Label(row, text=term, bg=PANEL, fg=BLUE, font=(theme.FONT, 11, "bold"), width=19,
                             anchor="nw", justify="left", wraplength=175).pack(side="left", anchor="n")
                    lbl = tk.Label(row, text=desc, bg=PANEL, fg=BODY, font=(theme.FONT, 12), justify="left",
                                   anchor="nw")
                    lbl.pack(side="left", fill="x", expand=True, padx=(10, 0))
                    self.wrapped.append((lbl, 230))
            elif kind == "tbl":
                self._table(pad, block[1], block[2])
            elif kind == "pre":
                tk.Label(pad, text=block[1], bg=T.L_SUNKEN, fg=TXT, font=("Consolas", 11), justify="left",
                         anchor="w", padx=12, pady=10).pack(fill="x", pady=(6, 8))
            elif kind == "note":
                self._callout(pad, block[1], BLUE, "NOTE")
            elif kind == "warn":
                self._callout(pad, block[1], WARN, "WARNING")
        self.canvas.yview_moveto(0)
        self.canvas.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._rewrap(self.canvas.winfo_width())

    # ---------------------------------------------------------------- contents
    def search_term(self):
        term = self.search.get()
        return "" if term == PLACEHOLDER else term

    def _focus_search(self, _e=None):
        if self.search.get() == PLACEHOLDER:
            self.search.delete(0, "end")
            self.search.config(fg=TXT)

    def _blur_search(self, _e=None):
        if not self.search.get().strip():
            self.search.delete(0, "end")
            self.search.insert(0, PLACEHOLDER)
            self.search.config(fg=T.L_DISABLED)

    def _build_toc(self, match=""):
        for w in self.toc_list.winfo_children():
            w.destroy()
        self.toc_items.clear()
        needle = match.strip().lower()
        for i, (name, blocks) in enumerate(CHAPTERS):
            if needle and needle not in _chapter_text(name, blocks):
                continue
            lbl = tk.Label(self.toc_list, text=f"{i + 1}.  {name}", bg=PANEL, fg=DIM, font=(theme.FONT, 11),
                           anchor="w", padx=10, pady=7, cursor="hand2")
            lbl.pack(fill="x", pady=1)
            lbl.bind("<Button-1>", lambda _e, k=i: self.select(k))
            self.toc_items.append((i, lbl))
        if needle and not self.toc_items:
            tk.Label(self.toc_list, text="Nothing found", bg=PANEL, fg=T.L_TEXT_3, font=(theme.FONT, 11, "italic"),
                     pady=10).pack(fill="x")
        self._highlight()

    def _highlight(self):
        for i, lbl in self.toc_items:
            on = i == self.current
            lbl.config(bg=CHIP_BG if on else PANEL, fg=ACCENT if on else DIM,
                       font=(theme.FONT, 11, "bold") if on else (theme.FONT, 11))

    def select(self, idx):
        self.current = idx
        self._highlight()
        self._render(idx)

    def step(self, delta):
        nxt = self.current + delta
        if 0 <= nxt < len(CHAPTERS):
            self.select(nxt)
