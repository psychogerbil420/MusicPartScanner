# Music Part Scanner

Scans pages of sheet music with a document camera (KB-700) and saves them as a PDF.
Runs on Windows and Linux.

## Run from source

Needs Python 3.10 to 3.13.

### Windows

```
pip install -r requirements.txt
python PageScannerR0.py
```

### Linux (Debian/Ubuntu)

```
sudo apt install python3-tk python3-venv libgl1
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python PageScannerR0.py
```

If the camera isn't found, make sure your user can use cameras:
`sudo usermod -aG video $USER`, then log out and back in.

## Choosing the camera

On a computer with more than one camera (for example a laptop with a built-in webcam),
pick the document camera with **Camera #** in the Start New File window. Camera numbers
start at 0. The choice is remembered.

## Build a standalone app

PyInstaller builds only for the system it runs on, so build on Windows for Windows and on
Linux for Linux:

```
pip install pyinstaller
pyinstaller --windowed PageScannerR0.py
```

The app is in `dist/PageScannerR0/`. Copy that whole folder to the other computer.

## Settings

The last save folder and camera number are kept in `.musicscanner_config.json` in your
home folder. Delete it to go back to the defaults (Desktop/MusicScans, camera 0).
