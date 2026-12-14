# Music Part Scanner

Scans pages of sheet music with a document camera (KB-700) and saves them as a PDF.
Runs on Windows and Linux.

## Run from source

Needs Python 3.10 or newer.

### Windows

```
pip install -r requirements.txt
python PageScannerR0.py
```

### Linux (Debian/Ubuntu)

```
sudo apt install python3-tk python3-venv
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

## Original design notes

Use TKinter for UI

Camera operation and display


Main
initialize (dummy pages to display, reset counters)
load UI first 
Check camera, initialize camera
Run interaction
Look for button pushes
Process image



UI Prompt: 
Write a user interface in python using TKinter.  The background of the screen is dark gray.  All fonts are white unless otherwise specified.  Along the top starting on the left side of the screen in a large clear font it should say "File Name:" and have a text field for future use.  After that is should say "Page: " followed by an integer field.  Below this text, along the left column of the page it should have buttons that say "Scan Now (F5)", "Save File and Start New", "Start This File Over", "Discard and Start Over", "Exit".  All buttons are the same width and vertically aligned. The "Scan Now (F5)" button is twice as tall as the other buttons and green.  The "Exit" button on the bottom is red.  The other buttons are system blue.  In the main part of the screen next to the buttons above is a rectangle that will show a live camera view from a webcam in the future oriented in portrait.  On the right of the screen is a box that will show the image of a letter-sized piece of paper in portrait orientation.  The live camera box should be the same height as the other image box with a little space between and a little margin on the edge of the screen.  