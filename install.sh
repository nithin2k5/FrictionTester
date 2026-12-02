#!/usr/bin/env bash
# Friction Tester - install / update, with a desktop shortcut.
#
#   bash install.sh                 (Windows: in Git Bash, from the FrictionTester folder)
#   bash install.sh --no-database   skip the MySQL step
#   bash install.sh --no-shortcut   skip the desktop shortcut
#
# Safe to run again after every `git pull`: settings.json, data/ and the database are kept,
# missing Python packages are installed and the database tables are migrated (new columns
# are added, existing rows kept).
#
# Steps:
#   1. find Python 3.10+ with tkinter
#   2. create venv/ if missing (or broken), install requirements.txt
#   3. check the app imports
#   4. MySQL: create / migrate the database and tables (init_db.py)
#   5. check the NI-DAQmx driver and the FTM_PRINTER label printer (warnings only)
#   6. desktop shortcut "Friction Tester"
#      Windows: Friction Tester.lnk -> run.bat (its console window shows the PLC log)
#      Linux:   friction-tester.desktop -> venv/bin/python main.py

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT" || exit 1

DO_DB=1
DO_SHORTCUT=1
for arg in "$@"; do
    case "$arg" in
        --no-database) DO_DB=0 ;;
        --no-shortcut) DO_SHORTCUT=0 ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg (see --help)"; exit 2 ;;
    esac
done

case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) WINDOWS=1 ;;
    *) WINDOWS=0 ;;
esac

if [ -t 1 ]; then C=$'\e[36m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else C= G= Y= R= N=; fi
WARNINGS=()
step() { printf '\n%s==> %s%s\n' "$C" "$1" "$N"; }
ok()   { printf '    %sOK%s  %s\n' "$G" "$N" "$1"; }
warn() { printf '    %s!!%s  %s\n' "$Y" "$N" "$1"; WARNINGS+=("$1"); }
fail() { printf '\n%sINSTALL FAILED:%s %s\n' "$R" "$N" "$1"; exit 1; }

# ------------------------------------------------------------------ 1. Python
step "Python"
PYTHON=""
if [ "$WINDOWS" = 1 ]; then
    CANDIDATES=("py -3.12" "py -3.13" "py -3.11" "py -3.10" "py -3" "python")
else
    CANDIDATES=("python3.12" "python3.13" "python3.11" "python3.10" "python3")
fi
CHECK='import sys, tkinter; print("%d.%d" % sys.version_info[:2]) if sys.version_info >= (3, 10) else sys.exit(1)'
for cand in "${CANDIDATES[@]}"; do
    command -v "${cand%% *}" >/dev/null 2>&1 || continue
    ver="$($cand -c "$CHECK" 2>/dev/null | tr -d '\r')" || continue
    [ -n "$ver" ] || continue
    PYTHON="$cand"
    ok "Python $ver ($cand)"
    break
done
if [ -z "$PYTHON" ]; then
    if [ "$WINDOWS" = 1 ]; then
        fail "Python 3.10+ with tkinter not found. Install Python 3.12 from python.org (tick 'tcl/tk' and 'py launcher'), then run this again."
    else
        fail "Python 3.10+ with tkinter not found. Install it, e.g.: sudo apt install python3 python3-venv python3-tk"
    fi
fi

# ------------------------------------------------------------------ 2. venv + packages
step "Virtual environment and packages"
if [ "$WINDOWS" = 1 ]; then VPY="$ROOT/venv/Scripts/python.exe"; else VPY="$ROOT/venv/bin/python"; fi
if [ -x "$VPY" ] && ! "$VPY" -c "import tkinter" >/dev/null 2>&1; then
    warn "venv/ does not work on this PC (copied from elsewhere?) - recreating it"
    rm -rf "$ROOT/venv"
fi
if [ ! -x "$VPY" ]; then
    $PYTHON -m venv "$ROOT/venv" || fail "could not create venv/"
    ok "venv/ created"
else
    ok "venv/ exists"
fi
"$VPY" -m pip install --upgrade pip --disable-pip-version-check -q \
    || warn "pip could not be upgraded (no internet?) - continuing with the installed pip"
"$VPY" -m pip install -r requirements.txt --disable-pip-version-check \
    || fail "pip could not install requirements.txt (check the internet connection / proxy)"
ok "requirements.txt installed"

# ------------------------------------------------------------------ 3. app imports
step "Checking the app"
"$VPY" -c "import friction_tester.ui, friction_tester.db, friction_tester.plc.pc_flow" \
    || fail "the app does not import - see the error above"
ok "the app imports"
if [ -f settings.json ]; then
    ok "settings.json kept (new settings get their defaults when the app starts)"
else
    ok "no settings.json yet - the app starts with the defaults (see docs/settings.example.json)"
fi

# ------------------------------------------------------------------ 4. database
if [ "$DO_DB" = 1 ]; then
    step "Database (MySQL)"
    if "$VPY" init_db.py; then
        ok "database and tables ready (existing data kept, older tables migrated)"
    else
        warn "database not ready - start MySQL, check the connection at the top of friction_tester/db.py, then run: venv python init_db.py"
    fi
else
    step "Database (skipped: --no-database)"
fi

# ------------------------------------------------------------------ 5. driver / printer
step "NI-DAQmx driver and label printer"
if "$VPY" -c "import nidaqmx.system as s; s.System.local().driver_version" >/dev/null 2>&1; then
    ok "NI-DAQmx driver found"
else
    warn "NI-DAQmx driver not found - install it from https://www.ni.com/en/support/downloads/drivers/download.ni-daq-mx.html (USB-6210: LVDT and graph load)"
fi
if [ "$WINDOWS" = 1 ]; then
    if powershell.exe -NoProfile -Command "if (Get-CimInstance Win32_Printer -Filter \"Name='FTM_PRINTER'\") { exit 0 } else { exit 1 }" >/dev/null 2>&1; then
        ok "label printer FTM_PRINTER found"
    else
        warn "no Windows printer named FTM_PRINTER - add the label printer under that name to print labels"
    fi
fi

# ------------------------------------------------------------------ 6. desktop shortcut
if [ "$DO_SHORTCUT" = 1 ]; then
    step "Desktop shortcut"
    if [ "$WINDOWS" = 1 ]; then
        WROOT="$(cygpath -w "$ROOT")"
        [ -f "$ROOT/run.bat" ] || fail "run.bat is missing (the shortcut starts the app with it)"
        if powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "
            \$desk = [Environment]::GetFolderPath('Desktop')
            \$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path \$desk 'Friction Tester.lnk'))
            \$lnk.TargetPath = '$WROOT\\run.bat'
            \$lnk.WorkingDirectory = '$WROOT'
            \$lnk.IconLocation = '$WROOT\\venv\\Scripts\\python.exe,0'
            \$lnk.Description = 'Friction Tester'
            \$lnk.Save()
            Write-Output \$desk"; then
            ok "'Friction Tester' shortcut on the desktop"
        else
            warn "desktop shortcut not created (see the error above)"
        fi
    else
        DESK="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
        mkdir -p "$DESK"
        FILE="$DESK/friction-tester.desktop"
        cat > "$FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Friction Tester
Comment=Friction Tester
Exec="$VPY" "$ROOT/main.py"
Path=$ROOT
Terminal=true
Categories=Utility;
EOF
        chmod +x "$FILE"
        command -v gio >/dev/null 2>&1 && gio set "$FILE" metadata::trusted true 2>/dev/null
        ok "shortcut $FILE"
    fi
else
    step "Desktop shortcut (skipped: --no-shortcut)"
fi

# ------------------------------------------------------------------ done
echo
if [ "${#WARNINGS[@]}" -gt 0 ]; then
    printf '%sInstalled, with %d warning(s):%s\n' "$Y" "${#WARNINGS[@]}" "$N"
    for w in "${WARNINGS[@]}"; do printf '%s  - %s%s\n' "$Y" "$w" "$N"; done
else
    printf '%sInstalled.%s\n' "$G" "$N"
fi
echo "Start the app with the 'Friction Tester' desktop shortcut."
