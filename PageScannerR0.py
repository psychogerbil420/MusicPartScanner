import cv2
import numpy as np
from PIL import Image, ImageTk
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox, simpledialog
import tkinter.filedialog as filedialog
import os
import sys
import subprocess
import threading
from pathlib import Path
import json

# Globals
scanned_images = []  # List to hold scanned images (as PIL.Image objects)
latest_frame = None  # Newest full-resolution color frame from the camera (used by Scan)
cap = None           # The open camera (cv2.VideoCapture)
camera_thread = None # Background thread that keeps latest_frame up to date
stop_reading = threading.Event()

# Constants
BG_COLOR = "#2e2e2e"      # Dark gray background
FG_COLOR = "#ffffff"      # White text
# Tk always provides Helvetica: on Windows it is Arial, on Linux the system sans font
FONT = "Helvetica"
# Screen height not available to the preview boxes (title bar, taskbar, file name row, margins).
# The preview boxes get the rest, so the window fits on any screen size or display scaling.
SCREEN_HEIGHT_RESERVED = 180
# Frame around the preview boxes. A color that can't be confused with the paper (white),
# the ink or the backing mat (black), so it's easy to see where the camera's view ends.
PREVIEW_BORDER = 4
PREVIEW_BORDER_COLOR = "#ff8c00"  # orange
BUTTON_WIDTH = 25
BUTTON_HEIGHT = 2
BUTTON_COLOR = "#003366"  
SPACING = 10
CONFIG_PATH = Path.home() / ".musicscanner_config.json"

# Camera capture resolution. The KB-700 delivers 2592x1944 at ~30 fps with the
# default Windows camera driver (its max, 3264x2448, only runs at ~1.7 fps).
CAMERA_WIDTH = 2592
CAMERA_HEIGHT = 1944
# Preview boxes have the shape of the camera picture turned to portrait (width / height)
CANVAS_ASPECT = CAMERA_HEIGHT / CAMERA_WIDTH
# Page height in inches, used to set the PDF's DPI so pages come out letter-sized
PAGE_HEIGHT_INCHES = 11

# Page cleanup settings (see clean_page)
# Must be larger than the thickest ink marks (noteheads, beams), in pixels.
BACKGROUND_INK_SIZE = 25
# How much to smooth the lighting estimate. Larger = only very gradual shadows are removed.
BACKGROUND_BLUR = 25
# Contrast: after lighting is evened out, anything darker than BLACK_POINT becomes
# solid black and anything lighter than WHITE_POINT becomes pure white (0-255).
# Raise WHITE_POINT if faint marks disappear; lower it if the paper looks gray or blotchy.
BLACK_POINT = 90
WHITE_POINT = 225

# Straightening: the largest tilt (degrees, either direction) that will be corrected
MAX_STRAIGHTEN_ANGLE = 10

# Characters Windows does not allow in file names
INVALID_FILENAME_CHARS = '<>:"/\\|?*'
# Names Windows reserves for devices (not allowed as a file name, with any extension)
RESERVED_FILENAMES = {"CON", "PRN", "AUX", "NUL"} | \
    {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

CAMERA_ERROR_TEXT = (
    "No camera found.\n\n"
    "Check that the document camera is plugged in\n"
    "and not being used by another program.\n\n"
    "If this computer has more than one camera, pick a\n"
    "different Camera # in the Start New File window."
)

# List of Instruments 
last_instrument = "<None>"
instrument_options = [
    "<None>", "Other", "Score", "1st Eb Alto", "2nd Eb Alto", "1st Bb Tenor", "2nd Bb Tenor",
    "Eb Bari", "1st Trumpet", "2nd Trumpet", "3rd Trumpet", "4th Trumpet",
    "1st Trombone", "2nd Trombone", "3rd Trombone", "4th Trombone",
    "Bass", "Guitar", "Piano", "Drums"
]

def load_config():
    try:
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}  # missing or damaged config: use defaults

def save_config(**changes):
    config = load_config()
    config.update(changes)
    try:
        with open(CONFIG_PATH, "w") as f:
            json.dump(config, f)
    except OSError as e:
        print(f"Warning: Could not save config: {e}")

def find_desktop():
    """The user's real Desktop folder, even when OneDrive (Windows) or a
    non-English locale (Linux) moves it. Falls back to the home folder."""
    try:
        if sys.platform == "win32":
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                return Path(os.path.expandvars(winreg.QueryValueEx(key, "Desktop")[0]))
        result = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, check=True)
        if result.stdout.strip():
            return Path(result.stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        pass
    return Path.home()

def get_default_scan_directory():
    saved_dir = load_config().get("last_scan_directory")
    if saved_dir and Path(saved_dir).exists():
        return Path(saved_dir)
    return find_desktop() / "MusicScans"

def save_last_scan_directory(path: str):
    save_config(last_scan_directory=path)

def clean_page(gray):
    """Even out the lighting on a grayscale page so the paper is white and the ink stays dark,
    keeping soft grayscale edges."""
    # Estimate the paper's brightness everywhere: a max filter wipes out the dark ink,
    # then a blur smooths what's left into a lighting map of the page.
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (BACKGROUND_INK_SIZE, BACKGROUND_INK_SIZE))
    background = cv2.dilate(gray, kernel)
    background = cv2.GaussianBlur(background, (0, 0), BACKGROUND_BLUR)

    # Dividing by the lighting map makes the paper uniformly bright, removing shadows
    normalized = cv2.divide(gray, background, scale=255)

    # Stretch contrast: BLACK_POINT -> black, WHITE_POINT -> white
    scale = 255.0 / (WHITE_POINT - BLACK_POINT)
    return cv2.convertScaleAbs(normalized, alpha=scale, beta=-BLACK_POINT * scale)

def find_page_angle(page):
    """Find the rotation (degrees) that makes the staff lines level.
    Tries a range of angles on a small copy of the page; when the staff lines are level,
    each line falls in one row, so the ink count changes sharply from row to row."""
    small = cv2.resize(page, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    # Soften slightly first: rotating blurs an image a little, so without this the
    # unrotated (0 degree) image looks artificially sharp and always wins
    small = cv2.GaussianBlur(small, (0, 0), 1.5)
    ink = 255 - small  # ink becomes bright so it counts in the row sums
    h, w = ink.shape
    center = (w / 2, h / 2)
    # Only measure the middle of the image, so the camera frame's edges (desk, page edge)
    # and the corners exposed by rotation don't affect the result
    my, mx = h // 10, w // 10

    def score(angle):
        m = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(ink, m, (w, h), flags=cv2.INTER_LINEAR)
        rows = rotated[my:h - my, mx:w - mx].sum(axis=1, dtype=np.float64)
        return np.sum(np.diff(rows) ** 2)

    # Coarse search, then a fine search around the best coarse angle
    coarse = np.arange(-MAX_STRAIGHTEN_ANGLE, MAX_STRAIGHTEN_ANGLE + 0.01, 0.5)
    best = max(coarse, key=score)
    fine = np.arange(best - 0.5, best + 0.51, 0.05)
    return float(max(fine, key=score))

def straighten_page(page):
    """Rotate the page so the staff lines are level. Corners exposed by rotation are filled white."""
    angle = find_page_angle(page)
    if abs(angle) < 0.05:
        return page  # already level
    h, w = page.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(page, m, (w, h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=255)

def filename_problem(name: str):
    """Return a message describing what's wrong with a file name, or None if it's OK."""
    bad_chars = [c for c in INVALID_FILENAME_CHARS if c in name]
    if any(ord(c) < 32 for c in name):
        bad_chars.append("(control characters)")
    if bad_chars:
        return (
            "The file name can't contain these characters:\n\n"
            f"    {'   '.join(bad_chars)}\n\n"
            "Please remove them and try again."
        )

    base = name[:-4] if name.lower().endswith(".pdf") else name
    if base.split(".")[0].strip().upper() in RESERVED_FILENAMES:
        return (
            f'"{base}" is a name reserved by Windows and can\'t be used as a file name.\n\n'
            "Please choose a different name."
        )

    return None

def show_startup_screen():
    global last_instrument
    def browse_directory():
        selected = filedialog.askdirectory(
            initialdir=scan_dir_var.get(),
            title="Select Folder to Save PDFs"
        )
        if selected:
            scan_dir_var.set(selected)
            save_last_scan_directory(selected)  # 🆕 Save to config
            update_file_name()

    # Create overlay window
    popup = tk.Toplevel(root)
    popup.title("Start New File")
    popup.configure(bg=BG_COLOR)
    popup.grab_set()  # Make it modal
    popup.lift()
    popup.attributes('-topmost', True)
    popup.after(100, lambda: popup.attributes('-topmost', False))
    popup.resizable(False, False)

    # Variables
    song_title_var = tk.StringVar()
    instrument_var = tk.StringVar(value=last_instrument)
    other_instrument_var = tk.StringVar()
    file_name_var = tk.StringVar()
    camera_var = tk.IntVar(value=camera_index)

    def update_file_name(*args):
        title = song_title_var.get().strip()
        instr = instrument_var.get()

        if instr == "Other":
            instr = other_instrument_var.get().strip()

        if title and instr and instr != "<None>":
            file_name = f"{title} - {instr}"
        else:
            file_name = title or ""

        file_name_var.set(file_name)

    # Trigger update when fields change
    song_title_var.trace_add("write", update_file_name)
    instrument_var.trace_add("write", update_file_name)
    other_instrument_var.trace_add("write", update_file_name)

    # Layout
    padding = {'padx': 10, 'pady': 5}

    # Song Title
    tk.Label(popup, text="Song Title:", bg=BG_COLOR, fg=FG_COLOR).grid(row=0, column=0, sticky='e', **padding)
    tk.Entry(popup, textvariable=song_title_var, width=30).grid(row=0, column=1, **padding)

    # Instrument dropdown
    tk.Label(popup, text="Instrument:", bg=BG_COLOR, fg=FG_COLOR).grid(row=1, column=0, sticky='e', **padding)
    instrument_menu = ttk.Combobox(
        popup,
        textvariable=instrument_var,
        values=instrument_options,
        state="readonly",
        width=28,
        height=20  # 👈 show up to 20 items without scrolling
    )
    instrument_menu.grid(row=1, column=1, **padding)

    # Other instrument field (initially hidden)
    other_label = tk.Label(popup, text="Other:", bg=BG_COLOR, fg=FG_COLOR)
    other_entry = tk.Entry(popup, textvariable=other_instrument_var, width=30)

    def toggle_other_field(*args):
        if instrument_var.get() == "Other":
            other_label.grid(row=2, column=0, sticky='e', **padding)
            other_entry.grid(row=2, column=1, **padding)
        else:
            other_label.grid_remove()
            other_entry.grid_remove()
        update_file_name()

    instrument_var.trace_add("write", toggle_other_field)
    toggle_other_field()

    # File Name display
    tk.Label(popup, text="File Name:", bg=BG_COLOR, fg=FG_COLOR).grid(row=3, column=0, sticky='e', **padding)
    tk.Label(popup, textvariable=file_name_var, bg=BG_COLOR, fg=FG_COLOR, anchor='w').grid(row=3, column=1, sticky='w', **padding)

    # Save Directory field
    tk.Label(popup, text="Save Directory:", bg=BG_COLOR, fg=FG_COLOR).grid(row=4, column=0, sticky='ne', **padding)

    dir_entry = tk.Entry(popup, textvariable=scan_dir_var, width=40)
    dir_entry.grid(row=4, column=1, sticky='w', **padding)

    tk.Button(popup, text="Browse", command=browse_directory).grid(row=5, column=1, sticky='w', padx=(10, 0), pady=(0, 10))

    # Camera number: 0 is usually the first camera plugged in or built in
    tk.Label(popup, text="Camera #:", bg=BG_COLOR, fg=FG_COLOR).grid(row=6, column=0, sticky='e', **padding)
    tk.Spinbox(popup, from_=0, to=9, textvariable=camera_var, width=5,
               state="readonly").grid(row=6, column=1, sticky='w', **padding)

    # OK and Cancel buttons
    def on_ok():
        global last_instrument
        name = file_name_var.get().strip()
        problem = filename_problem(name)
        if problem:
            messagebox.showerror("Invalid File Name", problem, parent=popup)
            return  # keep the popup open so the name can be corrected
        if camera_var.get() != camera_index:
            open_camera(camera_var.get())
            save_config(camera_index=camera_var.get())
        typed_dir = scan_dir_var.get().strip()
        if typed_dir:
            save_last_scan_directory(typed_dir)  # remember a typed-in folder, not just a browsed one
        if name:
            file_entry.delete(0, tk.END)
            file_entry.insert(0, name)
            last_instrument = instrument_var.get()
        popup.destroy()

    def on_cancel():
        popup.destroy()

    button_frame = tk.Frame(popup, bg=BG_COLOR)
    button_frame.grid(row=7, column=0, columnspan=2, pady=20)

    tk.Button(button_frame, text="OK", command=on_ok, width=10).pack(side=tk.LEFT, padx=10)
    tk.Button(button_frame, text="Cancel", command=on_cancel, width=10).pack(side=tk.LEFT, padx=10)
    popup.lift()             # Raise above all windows
    popup.attributes('-topmost', True)  # Force it to the front
    popup.after(100, lambda: popup.attributes('-topmost', False))  # Allow other windows to come in front later


def fit_to_canvas(width, height):
    """Size (width, height) scaled to fit inside a preview canvas, keeping its shape."""
    scale = min(canvas_width / width, canvas_height / height)
    return int(width * scale), int(height * scale)

def show_on_canvas(canvas, image):
    """Draw a PIL image on a preview canvas, scaled to fit. The canvas takes the picture's
    exact size, so the border sits right on the picture's edge with no background showing."""
    size = fit_to_canvas(*image.size)
    if image.size != size:
        image = image.resize(size)
    if (int(canvas["width"]), int(canvas["height"])) != size:
        canvas.config(width=size[0], height=size[1])
    imgtk = ImageTk.PhotoImage(image)
    canvas.delete("all")
    canvas.create_image(0, 0, anchor='nw', image=imgtk)
    canvas.imgtk = imgtk  # prevent garbage collection

def scan_now():
    global latest_frame

    if latest_frame is None:
        messagebox.showwarning(
            "No Camera Image",
            "There's no picture from the camera to scan.\n\n"
            "Check that the document camera is plugged in and not being "
            "used by another program, then restart this program."
        )
        return

    # Rotate to portrait orientation
    frame = cv2.rotate(latest_frame, cv2.ROTATE_90_CLOCKWISE)

    # Convert to grayscale
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    # Even out lighting and make the paper white
    cleaned = clean_page(gray)

    # Level the staff lines, if turned on
    if straighten_var.get():
        cleaned = straighten_page(cleaned)

    # Convert to PIL image for storage and display
    page_image = Image.fromarray(cleaned)

    # Save to list
    scanned_images.append(page_image)

    show_on_canvas(image_canvas, page_image)
    # Increment the page counter
    page_var.set(page_var.get() + 1)

def undo_last_page():
    global scanned_images

    if not scanned_images:
        messagebox.showinfo("Undo Page", "There are no pages to undo.")
        return

    # Remove the most recent page
    scanned_images.pop()

    # Decrement the page number, ensuring it doesn't go below 0
    current_page = page_var.get()
    if current_page > 0:
        page_var.set(current_page - 1)

    # Update the preview display
    if scanned_images:
        # Show the new last page in preview
        show_on_canvas(image_canvas, scanned_images[-1])
    else:
        # If no pages left, clear the preview
        image_canvas.delete("all")

def discard_all_pages():
    global scanned_images

    confirm = messagebox.askyesno(
        title="Confirm Reset",
        message="Are you sure? All pages in this file will be deleted."
    )

    if not confirm:
        return

    scanned_images.clear()
    page_var.set(0)
    image_canvas.delete("all")

def discard_and_start_over():
    global scanned_images

    confirm = messagebox.askyesno(
        title="Confirm Reset",
        message="Are you sure? All pages in this file will be deleted."
    )

    if not confirm:
        return

    scanned_images.clear()
    page_var.set(0)
    image_canvas.delete("all")

    show_startup_screen()

def save_file_and_start_new():
    global scanned_images

    # 1. Check for at least one scanned page
    if not scanned_images:
        messagebox.showerror(
            "Nothing to Save",
            "There is nothing to save, silly! Scan at least one page!"
        )
        return

    # 2. Get output directory
    output_dir = scan_dir_var.get().strip()
    if not output_dir:
        messagebox.showerror("Missing Folder", "No output folder selected.")
        return

    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as e:
        messagebox.showerror("Folder Problem", f"Couldn't create the folder:\n{output_dir}\n\n{e}")
        return
    save_last_scan_directory(output_dir)  # remember the folder even if it was typed in

    # 3. Get file name
    file_name = file_entry.get().strip()
    if not file_name:
        file_name = simpledialog.askstring(
            "Enter File Name",
            "Please enter a name for the PDF file:"
        )
        if not file_name:
            return  # User cancelled
        file_name = file_name.strip()

    # Check for characters Windows won't allow in a file name
    problem = filename_problem(file_name)
    if problem:
        messagebox.showerror("Invalid File Name", problem)
        file_entry.focus_set()
        return

    # 4. Ensure .pdf extension
    if not file_name.lower().endswith(".pdf"):
        file_name += ".pdf"

    # 5. Build full output path
    output_path = os.path.join(output_dir, file_name)

    # Don't overwrite an existing file without asking. On "No" the pages are kept
    # and the file name is selected so a new one can be typed before saving again.
    if os.path.exists(output_path):
        replace = messagebox.askyesno(
            "File Already Exists",
            f'A file named "{file_name}" already exists in:\n{output_dir}\n\n'
            "Do you want to replace it?\n\n"
            "Choose No to keep your pages and type a different file name.",
            icon="warning", default="no"
        )
        if not replace:
            file_entry.delete(0, tk.END)
            file_entry.insert(0, file_name[:-4])  # without .pdf, ready to edit
            file_entry.focus_set()
            file_entry.select_range(0, tk.END)
            return

    try:
        # 6. Pages are saved as grayscale (smaller files than color)
        pdf_pages = scanned_images

        # 7. Save PDF. DPI is based on the image height so the page is ~11" tall
        # in the PDF (e.g. 2592 px / 11 in = ~236 DPI).
        dpi = pdf_pages[0].height / PAGE_HEIGHT_INCHES
        pdf_pages[0].save(
            output_path,
            save_all=True,
            append_images=pdf_pages[1:],
            resolution=dpi
        )

        # 8. Verify file exists
        if not os.path.exists(output_path):
            raise IOError("PDF file was not created.")

        messagebox.showinfo(
            "Success",
            f"Saved {len(pdf_pages)} pages to:\n{output_path}"
        )

        # 9. Reset state ONLY after successful save
        scanned_images.clear()
        page_var.set(0)
        image_canvas.delete("all")
        file_entry.delete(0, tk.END)

        show_startup_screen()

    except Exception as e:
        messagebox.showerror(
            "Error Saving PDF",
            f"Something went wrong:\n{str(e)}"
        )

# Create the main window
root = tk.Tk()
root.title("Document Scanner Interface")
root.configure(bg=BG_COLOR)
root.geometry("+0+0")  # top-left corner; the size comes from the contents
root.resizable(False, False)
scan_dir_var = tk.StringVar(value=str(get_default_scan_directory()))

# --- Top Frame for File Name and Page Number ---
top_frame = tk.Frame(root, bg=BG_COLOR)
top_frame.pack(side=tk.TOP, fill=tk.X, padx=SPACING, pady=SPACING)

# File Name Label and Entry
file_label = tk.Label(top_frame, text="File Name:", fg=FG_COLOR, bg=BG_COLOR, font=(FONT, 16))
file_label.pack(side=tk.LEFT)

file_entry = tk.Entry(top_frame, font=(FONT, 14), width=30)
file_entry.pack(side=tk.LEFT, padx=(5, 20))

# Page Number Label and Entry (Integer Field)
page_label = tk.Label(top_frame, text="You Just Scanned Page:", fg=FG_COLOR, bg=BG_COLOR, font=(FONT, 16))
page_label.pack(side=tk.LEFT)

page_var = tk.IntVar()
# Read-only: the count is managed by the program (typing in it could cause errors)
page_entry = tk.Entry(top_frame, textvariable=page_var, font=(FONT, 14), width=5,
                      state="readonly", readonlybackground="white")
page_entry.pack(side=tk.LEFT, padx=5)

# --- Main Content Frame ---
main_frame = tk.Frame(root, bg=BG_COLOR)
main_frame.pack(fill=tk.BOTH, expand=True, padx=SPACING, pady=SPACING)

# --- Left Column for Buttons ---
button_frame = tk.Frame(main_frame, bg=BG_COLOR)
button_frame.pack(side=tk.LEFT, anchor="n", padx=(0, SPACING))

def create_button(text, command, color, height=BUTTON_HEIGHT):
    return tk.Button(button_frame,
                     text=text,
                     command=command,
                     fg='white',
                     bg=color,
                     activebackground=color,
                     font=(FONT, 12),
                     width=BUTTON_WIDTH,
                     height=height)

# Buttons
scan_button = create_button("Scan Now (F5)", scan_now, "green", height=BUTTON_HEIGHT * 2)
scan_button.pack(pady=(0, SPACING))

# ✅ New "Undo Page" button (normal size)
undo_button = create_button("Undo a Page", undo_last_page, BUTTON_COLOR)
undo_button.pack(pady=(0, SPACING))

# Option to turn off automatic straightening if it causes problems
straighten_var = tk.BooleanVar(value=True)
straighten_check = tk.Checkbutton(button_frame, text="Straighten page in software",
                                  variable=straighten_var, font=(FONT, 12),
                                  fg=FG_COLOR, bg=BG_COLOR, selectcolor=BG_COLOR,
                                  activebackground=BG_COLOR, activeforeground=FG_COLOR)
straighten_check.pack(anchor='w', pady=(0, SPACING))

# ✅ Add extra spacing before "destructive" buttons
save_button = create_button("Save File and Start New", save_file_and_start_new, BUTTON_COLOR)
save_button.pack(pady=(60, SPACING)) 

restart_file_button = create_button("Clear Pages in This File", discard_all_pages, BUTTON_COLOR)
restart_file_button.pack(pady=(0, SPACING))

discard_button = create_button("Start Over With New File", discard_and_start_over, BUTTON_COLOR)
discard_button.pack(pady=(0, SPACING))

# ✅ Exit stays pinned to bottom
exit_button = create_button("Exit", lambda: on_closing(), "red")  # same cleanup as closing the window
exit_button.pack(pady=(60, 0), anchor='s', side='bottom')

# --- Camera and Image Preview ---
# Size the two preview boxes so the whole window fits on this screen. Tk reports the
# screen size after Windows display scaling, so 125%/150% scaling is handled too.
root.update_idletasks()  # measure the button column with this system's fonts
canvas_height = root.winfo_screenheight() - SCREEN_HEIGHT_RESERVED - 2 * PREVIEW_BORDER
canvas_width = int(canvas_height * CANVAS_ASPECT)
# Width left for both boxes: screen minus button column, margins and preview borders
available_width = root.winfo_screenwidth() - button_frame.winfo_reqwidth() - 5 * SPACING - 4 * PREVIEW_BORDER
if 2 * canvas_width > available_width:
    canvas_width = available_width // 2
    canvas_height = int(canvas_width / CANVAS_ASPECT)

preview_frame = tk.Frame(main_frame, bg=BG_COLOR)
preview_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

def make_preview(bg):
    """A preview canvas inside a colored frame (the frame is the border)."""
    border = tk.Frame(preview_frame, bg=PREVIEW_BORDER_COLOR, padx=PREVIEW_BORDER, pady=PREVIEW_BORDER)
    border.pack(side=tk.LEFT, anchor="n", padx=(0, SPACING), pady=SPACING)
    canvas = tk.Canvas(border, width=canvas_width, height=canvas_height, bg=bg,
                       highlightthickness=0, borderwidth=0)
    canvas.pack()
    return canvas

# Live camera view
camera_canvas = make_preview("#444444")
camera_canvas.create_text(canvas_width // 2, canvas_height // 2, text="Live Camera View", fill="white", font=(FONT, 20))

# Scanned page preview
image_canvas = make_preview("#666666")
image_canvas.create_text(canvas_width // 2, canvas_height // 2, text="Press the 'Scan Now' button\nor F5 to scan a page!",
                         fill="white", font=(FONT, 16), justify="center")

def read_camera():
    """Background thread: read every frame as it arrives so latest_frame is always the
    newest picture. Frames never pile up, so the preview doesn't lag and Scan gets what
    is under the camera now. (OpenCV lets the window keep running while it decodes.)"""
    global latest_frame
    while not stop_reading.is_set():
        ok, frame = cap.read()
        if ok:
            latest_frame = frame

def close_camera():
    if camera_thread is not None:
        stop_reading.set()
        camera_thread.join(timeout=2)
    if cap is not None:
        cap.release()

def open_camera(index):
    """Open camera number `index`, closing the current one. Shows a message if it fails."""
    global cap, camera_index, latest_frame, camera_thread
    close_camera()
    camera_index = index
    latest_frame = None  # don't scan a leftover picture from the previous camera
    cap = cv2.VideoCapture(index)
    if cap.isOpened():
        # Ask for high resolution BEFORE the first frame is read (changing it mid-stream
        # can crash on Windows). Without this, OpenCV defaults to 640x480.
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_HEIGHT)
        # Compressed MJPG keeps full resolution at ~30 fps (uncompressed gets ~1 fps).
        # It must come after the size, or the DirectShow camera driver ignores it.
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        stop_reading.clear()
        camera_thread = threading.Thread(target=read_camera, daemon=True)
        camera_thread.start()
    else:
        # No camera: explain on screen instead of showing a blank box
        camera_canvas.delete("all")
        camera_canvas.create_text(canvas_width // 2, canvas_height // 2, text=CAMERA_ERROR_TEXT,
                                  fill="#ff8080", font=(FONT, 16), justify="center")

# Live camera view: show the newest frame, shrunk to preview size
shown_frame = None
def update_frame():
    global shown_frame
    frame = latest_frame
    if frame is not None and frame is not shown_frame:
        shown_frame = frame
        # Shrink first, then rotate to portrait: rotating the small picture is far cheaper
        h, w = frame.shape[:2]
        preview_w, preview_h = fit_to_canvas(h, w)  # size after rotating
        small = cv2.resize(frame, (preview_h, preview_w), interpolation=cv2.INTER_AREA)
        small = cv2.rotate(small, cv2.ROTATE_90_CLOCKWISE)
        show_on_canvas(camera_canvas, Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))

    camera_canvas.after(15, update_frame)

def on_closing():
    close_camera()
    root.destroy()

# Delay startup screen to avoid being obscured by main layout and camera feed
root.after(750, show_startup_screen)
root.protocol("WM_DELETE_WINDOW", on_closing)

root.bind("<F5>", lambda event: scan_now())

open_camera(load_config().get("camera_index", 0))
update_frame()  # live feed loop; keeps running so a newly picked camera shows up

# Start the main loop
root.mainloop()
