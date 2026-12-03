"""The program's own folder: where settings.json, data/, prn_templates/ and the vision
files live.

Run from source (python main.py) it is the project folder. Run as FrictionTester.exe
(built by install.sh with PyInstaller) the code is unpacked inside the build, so the
folder is the one the .exe sits in - install.sh puts it in the project folder, so both
ways use the same settings and data.
"""

import os
import sys

if getattr(sys, "frozen", False):
    APP_ROOT = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_path(*parts):
    return os.path.join(APP_ROOT, *parts)
