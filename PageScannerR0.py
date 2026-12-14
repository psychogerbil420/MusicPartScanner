import cv2
import numpy as np
from PIL import Image, ImageTk
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox, simpledialog
import tkinter.filedialog as filedialog
import os
from pathlib import Path
import json

# Globals
scanned_images = []  # List to hold scanned images (as PIL.Image objects)
latest_frame = None  # Store the latest color frame for access during scan

# Constants
BG_COLOR = "#2e2e2e"      # Dark gray background
FG_COLOR = "#ffffff"      # White text
CANVAS_WIDTH = 700
CANVAS_HEIGHT = 900
BUTTON_WIDTH = 25
BUTTON_HEIGHT = 2
BUTTON_COLOR = "#003366"  
SPACING = 10
CONFIG_PATH = Path.home() / ".musicscanner_config.json"

# Camera capture resolution. The KB-700 delivers 2592x1944 at ~30 fps with the
# default Windows camera driver (its max, 3264x2448, only runs at ~1.7 fps).
CAMERA_WIDTH = 2592
CAMERA_HEIGHT = 1944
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
    "and not being used by another program,\n"
    "then restart this program."
)

# List of Instruments 
last_instrument = "<None>"
instrument_options = [
    "<None>", "Other", "Score", "1st Eb Alto", "2nd Eb Alto", "1st Bb Tenor", "2nd Bb Tenor",
    "Eb Bari", "1st Trumpet", "2nd Trumpet", "3rd Trumpet", "4th Trumpet",
    "1st Trombone", "2nd Trombone", "3rd Trombone", "4th Trombone",
    "Bass", "Guitar", "Piano", "Drums"
]

def get_default_scan_directory():
    # Try loading from config first
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r") as f:
                config = json.load(f)
                saved_dir = config.get("last_scan_directory")
                if saved_dir and Path(saved_dir).exists():
                    return Path(saved_dir)
        except Exception:
            pass  # fall back to Desktop if something's wrong

    # Fall back to Desktop/MusicScans
    return Path.home() / "Desktop" / "MusicScans"

def save_last_scan_directory(path: str):
    try:
        with open(CONFIG_PATH, "w") as f:
            json.dump({"last_scan_directory": path}, f)
    except Exception as e:
        print(f"Warning: Could not save config: {e}")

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
    popup.geometry("550x350")
    popup.resizable(False, False)

    # Variables
    song_title_var = tk.StringVar()
    instrument_var = tk.StringVar(value=last_instrument)
    other_instrument_var = tk.StringVar()
    file_name_var = tk.StringVar()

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

    # OK and Cancel buttons
    def on_ok():
        global last_instrument
        name = file_name_var.get().strip()
        problem = filename_problem(name)
        if problem:
            messagebox.showerror("Invalid File Name", problem, parent=popup)
            return  # keep the popup open so the name can be corrected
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
    button_frame.grid(row=6, column=0, columnspan=2, pady=20)

    tk.Button(button_frame, text="OK", command=on_ok, width=10).pack(side=tk.LEFT, padx=10)
    tk.Button(button_frame, text="Cancel", command=on_cancel, width=10).pack(side=tk.LEFT, padx=10)
    popup.lift()             # Raise above all windows
    popup.attributes('-topmost', True)  # Force it to the front
    popup.after(100, lambda: popup.attributes('-topmost', False))  # Allow other windows to come in front later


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

    # Resize for display (maintaining aspect ratio)
    canvas_width = 700
    canvas_height = 900
    img_w, img_h = page_image.size
    img_aspect = img_w / img_h
    canvas_aspect = canvas_width / canvas_height

    if img_aspect > canvas_aspect:
        new_width = canvas_width
        new_height = int(canvas_width / img_aspect)
    else:
        new_height = canvas_height
        new_width = int(canvas_height * img_aspect)

    resized = page_image.resize((new_width, new_height))
    imgtk = ImageTk.PhotoImage(resized)

    # Clear and display on image canvas
    image_canvas.delete("all")
    x_offset = (canvas_width - new_width) // 2
    y_offset = (canvas_height - new_height) // 2
    image_canvas.create_image(x_offset, y_offset, anchor='nw', image=imgtk)
    image_canvas.imgtk = imgtk  # prevent garbage collection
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
        latest_image = scanned_images[-1]

        # Resize to fit canvas while maintaining aspect ratio
        canvas_width = 700
        canvas_height = 900
        img_w, img_h = latest_image.size
        img_aspect = img_w / img_h
        canvas_aspect = canvas_width / canvas_height

        if img_aspect > canvas_aspect:
            new_width = canvas_width
            new_height = int(canvas_width / img_aspect)
        else:
            new_height = canvas_height
            new_width = int(canvas_height * img_aspect)

        resized = latest_image.resize((new_width, new_height))
        imgtk = ImageTk.PhotoImage(resized)

        image_canvas.delete("all")
        x_offset = (canvas_width - new_width) // 2
        y_offset = (canvas_height - new_height) // 2
        image_canvas.create_image(x_offset, y_offset, anchor='nw', image=imgtk)
        image_canvas.imgtk = imgtk  # Prevent garbage collection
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
root.geometry("1900x1000")
root.resizable(False, False)
scan_dir_var = tk.StringVar(value=str(get_default_scan_directory()))

# --- Top Frame for File Name and Page Number ---
top_frame = tk.Frame(root, bg=BG_COLOR)
top_frame.pack(side=tk.TOP, fill=tk.X, padx=SPACING, pady=SPACING)

# File Name Label and Entry
file_label = tk.Label(top_frame, text="File Name:", fg=FG_COLOR, bg=BG_COLOR, font=("Arial", 16))
file_label.pack(side=tk.LEFT)

file_entry = tk.Entry(top_frame, font=("Arial", 14), width=30)
file_entry.pack(side=tk.LEFT, padx=(5, 20))

# Page Number Label and Entry (Integer Field)
page_label = tk.Label(top_frame, text="You Just Scanned Page:", fg=FG_COLOR, bg=BG_COLOR, font=("Arial", 16))
page_label.pack(side=tk.LEFT)

page_var = tk.IntVar()
# Read-only: the count is managed by the program (typing in it could cause errors)
page_entry = tk.Entry(top_frame, textvariable=page_var, font=("Arial", 14), width=5,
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
                     font=("Arial", 12),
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
                                  variable=straighten_var, font=("Arial", 12),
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
preview_frame = tk.Frame(main_frame, bg=BG_COLOR)
preview_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

# Webcam Placeholder (Taller + Wider)
camera_canvas = tk.Canvas(preview_frame, width=CANVAS_WIDTH, height=CANVAS_HEIGHT, bg="#444444", highlightthickness=1, highlightbackground="white")
camera_canvas.pack(side=tk.LEFT, padx=(0, SPACING), pady=SPACING)
camera_canvas.create_text(250, 450, text="Live Camera View", fill="white", font=("Arial", 20))

# Letter Image Placeholder (Taller + Wider)
image_canvas = tk.Canvas(preview_frame, width=CANVAS_WIDTH, height=CANVAS_HEIGHT, bg="#666666", highlightthickness=1, highlightbackground="white")
image_canvas.pack(side=tk.LEFT, padx=(0, SPACING), pady=SPACING)
image_canvas.create_text(250, 450, text="Press the 'Scan Now' button or F5 to scan a page!", fill="white", font=("Arial", 16))

# OpenCV VideoCapture initialization
cap = cv2.VideoCapture(0)  # Use 0 for default webcam
if cap.isOpened():
    # Ask for high resolution BEFORE the first frame is read (changing it mid-stream
    # can crash on Windows). Without this, OpenCV defaults to 640x480.
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_HEIGHT)

# Function to update live camera view
def update_frame():

    global latest_frame
    ret, frame = cap.read()
    if ret:
        latest_frame = frame.copy()
        # Rotate frame for portrait orientation
        frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)

        # Get canvas size
        canvas_width = CANVAS_WIDTH
        canvas_height = CANVAS_HEIGHT

        # Get original frame size
        h, w = frame.shape[:2]
        frame_aspect = w / h
        canvas_aspect = canvas_width / canvas_height

        # Determine new size to preserve aspect ratio
        if frame_aspect > canvas_aspect:
            # Image is wider than canvas — fit to width
            new_width = canvas_width
            new_height = int(canvas_width / frame_aspect)
        else:
            # Image is taller than canvas — fit to height
            new_height = canvas_height
            new_width = int(canvas_height * frame_aspect)

        # Resize frame
        frame_resized = cv2.resize(frame, (new_width, new_height))

        # Convert BGR to RGB
        frame_rgb = cv2.cvtColor(frame_resized, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(frame_rgb)
        imgtk = ImageTk.PhotoImage(image=img)

        # Clear canvas and center the image
        camera_canvas.delete("all")
        x_offset = (canvas_width - new_width) // 2
        y_offset = (canvas_height - new_height) // 2
        camera_canvas.create_image(x_offset, y_offset, anchor='nw', image=imgtk)
        camera_canvas.imgtk = imgtk  # Prevent garbage collection

    camera_canvas.after(15, update_frame)

def on_closing():
    cap.release()
    root.destroy()

# Delay startup screen to avoid being obscured by main layout and camera feed
root.after(750, show_startup_screen)
root.protocol("WM_DELETE_WINDOW", on_closing)

root.bind("<F5>", lambda event: scan_now())

if cap.isOpened():
    # Start live feed loop
    update_frame()
else:
    # No camera: explain on screen instead of showing a blank box
    camera_canvas.delete("all")
    camera_canvas.create_text(CANVAS_WIDTH // 2, CANVAS_HEIGHT // 2, text=CAMERA_ERROR_TEXT,
                              fill="#ff8080", font=("Arial", 16), justify="center")

# Start the main loop
root.mainloop()
