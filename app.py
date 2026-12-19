import sys

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--worker":
    import mount_worker
    sys.exit(mount_worker.run_worker(sys.argv[2:]))

import ctypes
import importlib.util
import os
import queue
import string
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import ttk

from fatx import PartitionInfo, human_size, scan_physical_drives, scan_usb_drives
import updater
from updater import APP_VERSION

# Packaged exe? PyInstaller sets sys.frozen; Nuitka doesn't, it defines __compiled__.
IS_NUITKA = "__compiled__" in globals()
FROZEN = IS_NUITKA or bool(getattr(sys, "frozen", False))
if IS_NUITKA:
    # Nuitka onefile: the bundled files (logo, winfsp.msi) are unpacked next to this
    # module in a temp folder; sys.argv[0] is the real 360DriveMounter.exe.
    HERE = Path(__file__).resolve().parent
else:
    HERE = Path(sys.executable if FROZEN else __file__).resolve().parent
BUNDLE = Path(getattr(sys, "_MEIPASS", HERE))
WORKER = HERE / "mount_worker.py"
IS_WINDOWS = sys.platform == "win32"


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    args = sys.argv[1:] if FROZEN else [str(Path(__file__).resolve())] + sys.argv[1:]
    target = str(Path(sys.argv[0]).resolve()) if IS_NUITKA else sys.executable
    ctypes.windll.shell32.ShellExecuteW(None, "runas", target,
                                        subprocess.list2cmdline(args), None, 1)
    sys.exit(0)


def winfsp_installed() -> bool:
    if not IS_WINDOWS:
        return True
    import winreg
    for key in (r"SOFTWARE\WOW6432Node\WinFsp", r"SOFTWARE\WinFsp"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
                path, _ = winreg.QueryValueEx(k, "InstallDir")
                if os.path.isdir(path):
                    return True
        except OSError:
            continue
    return False


def bundled_winfsp_msi() -> Path | None:
    for folder in (BUNDLE, HERE):
        msi = folder / "winfsp.msi"
        if msi.is_file():
            return msi
    return None


def install_winfsp(msi: Path) -> tuple[bool, str]:
    """Silently install WinFsp from the bundled MSI. Needs admin. Returns (ok, message)."""
    log = Path(tempfile.gettempdir()) / "XboxMounter-winfsp-install.log"
    try:
        r = subprocess.run(["msiexec", "/i", str(msi), "/qn", "/norestart", "/l*v", str(log)],
                           timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if r.returncode in (0, 3010, 1641) and winfsp_installed():
        return True, "restart recommended" if r.returncode != 0 else ""
    return False, f"Installer exit code {r.returncode}. Log: {log}"


def fuse_lib_available() -> bool:
    if FROZEN:
        return True
    return any(importlib.util.find_spec(m) for m in ("mfusepy", "fuse"))


def free_drive_letters() -> list[str]:
    if not IS_WINDOWS:
        return []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [L for i, L in enumerate(string.ascii_uppercase)
            if L not in "AB" and not (mask >> i) & 1]


def asset(name: str) -> Path | None:
    """Find a bundled file (inside the exe, or next to app.py when run from source)."""
    for folder in (BUNDLE, HERE):
        p = folder / name
        if p.is_file():
            return p
    return None


def worker_command() -> list[str]:
    if IS_NUITKA:
        # Nuitka onefile: sys.executable names a python.exe that doesn't really exist,
        # so the worker is the real exe again (sys.argv[0]), started with --worker.
        return [str(Path(sys.argv[0]).resolve()), "--worker"]
    if FROZEN:
        return [sys.executable, "--worker"]
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    return [str(exe), "-u", str(WORKER)]


BG = "#141414"
SURFACE = "#1c1c1c"
SURFACE2 = "#262626"
FIELD = "#202020"
BORDER = "#333333"
HOVER = "#303030"
PRESSED = "#3a3a3a"
FG = "#ececec"
MUTED = "#9a9a9a"
DISABLED = "#5c5c5c"
ACCENT = "#1F6AA5"
ACCENT_HOVER = "#2A7DBF"
LINK = "#6cb4ee"
WARN = "#e3b341"
ERROR = "#f85149"
BANNER_BG, BANNER_BORDER, BANNER_FG = "#2a2310", "#5c4a14", "#f0d58a"
DIALOG_BG = "#222222"
FONT = ("Segoe UI", 10)


def apply_dark_theme(root: tk.Tk) -> None:
    from tkinter import font as tkfont
    root.configure(bg=BG)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=FG, fieldbackground=FIELD,
                    bordercolor=BORDER, lightcolor=BG, darkcolor=BG, troughcolor=SURFACE,
                    focuscolor=ACCENT, selectbackground=ACCENT, selectforeground="#ffffff",
                    insertcolor=FG, font=FONT)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Title.TLabel", font=("Segoe UI", 12, "bold"))
    style.configure("Status.TLabel", background=SURFACE, foreground=MUTED, padding=(10, 5))

    style.configure("TButton", background=SURFACE2, foreground=FG, bordercolor=BORDER,
                    lightcolor=SURFACE2, darkcolor=SURFACE2, padding=(12, 5), relief="flat",
                    width=-6)
    style.map("TButton",
              background=[("disabled", SURFACE), ("pressed", PRESSED), ("active", HOVER)],
              foreground=[("disabled", DISABLED)],
              lightcolor=[("pressed", PRESSED), ("active", HOVER)],
              darkcolor=[("pressed", PRESSED), ("active", HOVER)])
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    lightcolor=ACCENT, darkcolor=ACCENT, bordercolor=ACCENT)
    style.map("Accent.TButton",
              background=[("disabled", SURFACE), ("pressed", ACCENT), ("active", ACCENT_HOVER)],
              foreground=[("disabled", DISABLED)],
              bordercolor=[("disabled", BORDER)],
              lightcolor=[("disabled", SURFACE), ("active", ACCENT_HOVER)],
              darkcolor=[("disabled", SURFACE), ("active", ACCENT_HOVER)])

    style.configure("TCheckbutton", background=BG, foreground=FG,
                    indicatorbackground=FIELD, indicatorforeground="#ffffff",
                    upperbordercolor=BORDER, lowerbordercolor=BORDER)
    style.map("TCheckbutton", background=[("active", BG)],
              indicatorbackground=[("selected", ACCENT), ("active", HOVER)])

    style.configure("TCombobox", fieldbackground=FIELD, background=SURFACE2, foreground=FG,
                    arrowcolor=FG, bordercolor=BORDER, lightcolor=FIELD, darkcolor=FIELD, padding=4)
    style.map("TCombobox",
              fieldbackground=[("disabled", SURFACE), ("readonly", FIELD)],
              foreground=[("disabled", DISABLED), ("readonly", FG)],
              arrowcolor=[("disabled", DISABLED)],
              selectbackground=[("readonly", FIELD)], selectforeground=[("readonly", FG)],
              background=[("active", HOVER)])
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    root.option_add("*TCombobox*Listbox.font", FONT)

    row_h = tkfont.Font(root=root, font=FONT).metrics("linespace") + 12
    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=FG,
                    bordercolor=BORDER, lightcolor=SURFACE, darkcolor=SURFACE, rowheight=row_h)
    style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])
    style.configure("Treeview.Heading", background=SURFACE2, foreground=MUTED, relief="flat",
                    bordercolor=BORDER, lightcolor=SURFACE2, darkcolor=SURFACE2, padding=(8, 5))
    style.map("Treeview.Heading", background=[("active", HOVER)])

    style.configure("Vertical.TScrollbar", background=SURFACE2, troughcolor=SURFACE,
                    bordercolor=SURFACE, lightcolor=SURFACE2, darkcolor=SURFACE2, arrowcolor=MUTED)
    style.map("Vertical.TScrollbar", background=[("active", HOVER)])


def set_dark_titlebar(win) -> None:
    """Ask Windows 10/11 to draw this window's title bar dark."""
    if not IS_WINDOWS:
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.c_void_p(int(win.wm_frame(), 16))
        on = ctypes.c_int(1)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on),
                                                          ctypes.sizeof(on)) == 0:
                break
        SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020
        ctypes.windll.user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        pass


def show_modal(win, parent) -> None:
    """Centre a dialog over the app, bring it to the front, and wait until it closes."""
    if parent.state() == "iconic":
        parent.deiconify()
    win.update_idletasks()
    px, py = parent.winfo_rootx(), parent.winfo_rooty()
    x = px + max((parent.winfo_width() - win.winfo_reqwidth()) // 2, 0)
    y = py + max((parent.winfo_height() - win.winfo_reqheight()) // 3, 0)
    win.geometry(f"+{x}+{y}")
    win.deiconify()
    set_dark_titlebar(win)
    win.lift()
    win.attributes("-topmost", True)
    win.after(400, lambda: win.winfo_exists() and win.attributes("-topmost", False))
    win.focus_force()
    win.grab_set()
    win.wait_window()


class DarkDialog(tk.Toplevel):
    """Dark replacement for tkinter.messagebox (which always follows the light system style)."""
    GLYPHS = {"warning": ("⚠", WARN), "error": ("✕", ERROR), "question": ("?", ACCENT), "info": ("i", ACCENT)}

    def __init__(self, parent, title, message, kind, buttons, default, cancel):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.configure(bg=DIALOG_BG)
        self.resizable(False, False)
        self.transient(parent)
        self.result = cancel

        body = tk.Frame(self, bg=DIALOG_BG)
        body.pack(fill="both", expand=True, padx=22, pady=(20, 16))
        glyph, color = self.GLYPHS.get(kind, self.GLYPHS["info"])
        tk.Label(body, text=glyph, fg=color, bg=DIALOG_BG, font=("Segoe UI", 22, "bold")).pack(
            side="left", anchor="n", padx=(0, 16))
        tk.Label(body, text=message, fg=FG, bg=DIALOG_BG, font=FONT, justify="left",
                 wraplength=440).pack(side="left", fill="both", expand=True)

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x")
        for label, value in reversed(buttons):
            b = ttk.Button(row, text=label, command=lambda v=value: self._done(v),
                           style="Accent.TButton" if value == default else "TButton")
            b.pack(side="right", padx=(0, 12), pady=12)
            if value == default:
                b.focus_set()
        self.bind("<Return>", lambda e: self._done(default))
        self.bind("<Escape>", lambda e: self._done(cancel))
        self.protocol("WM_DELETE_WINDOW", lambda: self._done(cancel))
        show_modal(self, parent)

    def _done(self, value):
        self.result = value
        self.destroy()


def ask(parent, title, message, kind="question", yes="Yes", no="No", default_yes=False) -> bool:
    d = DarkDialog(parent, title, message, kind, [(yes, True), (no, False)],
                   default=default_yes, cancel=False)
    return bool(d.result)


def notify(parent, title, message, kind="error") -> None:
    DarkDialog(parent, title, message, kind, [("OK", True)], default=True, cancel=True)


ISO_TIP = ("Xbox 360 game ISOs have to be converted before they go on the drive - for example "
           "to Games on Demand format with a tool like Iso2God, which splits the game into "
           "parts the Xbox can store.")


class TooLargeDialog(tk.Toplevel):
    """Laid out like Explorer's "Replace or Skip Files" box, for files over the 4 GB FATX limit.
    result is "skip" or "skip_all"."""

    def __init__(self, parent, dest: str, name: str, size: int):
        super().__init__(parent)
        self.withdraw()
        self.title("File too large")
        self.configure(bg=DIALOG_BG)
        self.resizable(False, False)
        self.transient(parent)
        self.result = "skip"

        body = tk.Frame(self, bg=DIALOG_BG)
        body.pack(fill="both", expand=True, padx=24, pady=(18, 18))
        tk.Label(body, text=f"Copying to {dest}", fg=MUTED, bg=DIALOG_BG, font=FONT,
                 anchor="w").pack(fill="x")
        tk.Label(body, text=f"\u201c{name}\u201d is too large for the Xbox drive", fg=LINK,
                 bg=DIALOG_BG, font=("Segoe UI", 14), anchor="w", justify="left",
                 wraplength=500).pack(fill="x", pady=(6, 10))
        size_note = f"This file is {human_size(size)}, so it " if size else "It "
        tk.Label(body, text="Xbox 360 drives (FATX) can't store files bigger than 4 GB. "
                            f"{size_note}wasn't copied.",
                 fg=FG, bg=DIALOG_BG, font=FONT, anchor="w", justify="left",
                 wraplength=500).pack(fill="x")
        if name.lower().endswith(".iso"):
            tip = tk.Frame(body, bg=BANNER_BG, highlightbackground=BANNER_BORDER, highlightthickness=1)
            tip.pack(fill="x", pady=(12, 0))
            tk.Label(tip, text="\u26a0  " + ISO_TIP, fg=BANNER_FG, bg=BANNER_BG, font=FONT,
                     anchor="w", justify="left", wraplength=470).pack(fill="x", padx=10, pady=7)

        options = tk.Frame(body, bg=DIALOG_BG)
        options.pack(fill="x", pady=(14, 0))
        self._option(options, "\u21b7", "Skip this file",
                     "If Windows also shows an error for it, choose Skip there to copy the rest.",
                     "skip")
        self._option(options, "\u00bb", "Skip all files that are too large",
                     "Don't show this again until the drive is unmounted.", "skip_all")

        self.bind("<Return>", lambda e: self._done("skip"))
        self.bind("<Escape>", lambda e: self._done("skip"))
        self.protocol("WM_DELETE_WINDOW", lambda: self._done("skip"))
        show_modal(self, parent)

    def _option(self, parent, glyph, title, detail, value):
        """One big clickable row, like the choices in Explorer's file-conflict dialog."""
        row = tk.Frame(parent, bg=DIALOG_BG, cursor="hand2", highlightthickness=1,
                       highlightbackground=DIALOG_BG)
        row.pack(fill="x", pady=2)
        icon = tk.Label(row, text=glyph, fg=LINK, bg=DIALOG_BG, font=("Segoe UI", 16), width=2)
        icon.pack(side="left", padx=(8, 10), pady=6)
        text = tk.Frame(row, bg=DIALOG_BG)
        text.pack(side="left", fill="x", expand=True, pady=6)
        head = tk.Label(text, text=title, fg=FG, bg=DIALOG_BG, font=("Segoe UI", 11), anchor="w")
        head.pack(fill="x")
        sub = tk.Label(text, text=detail, fg=MUTED, bg=DIALOG_BG, font=("Segoe UI", 9),
                       anchor="w", justify="left", wraplength=420)
        sub.pack(fill="x")
        parts = (row, icon, text, head, sub)

        def paint(bg, border):
            for w in parts:
                w.configure(bg=bg)
            row.configure(highlightbackground=border)

        for w in parts:
            w.bind("<Enter>", lambda e: paint(HOVER, BORDER))
            w.bind("<Leave>", lambda e: paint(DIALOG_BG, DIALOG_BG))
            w.bind("<Button-1>", lambda e: self._done(value))

    def _done(self, value):
        self.result = value
        self.destroy()


class WhatsNewDialog(tk.Toplevel):
    """Shown once after an update: what changed in each version since the last one that ran."""

    def __init__(self, parent, releases: list):
        super().__init__(parent)
        self.withdraw()
        self.title("What's New")
        self.configure(bg=DIALOG_BG)
        self.resizable(False, False)
        self.transient(parent)

        body = tk.Frame(self, bg=DIALOG_BG)
        body.pack(fill="both", expand=True, padx=22, pady=(18, 10))
        tk.Label(body, text=f"What's new in version {APP_VERSION}", fg=FG, bg=DIALOG_BG,
                 font=("Segoe UI", 13, "bold"), anchor="w").pack(fill="x", pady=(0, 8))
        lines = sum(1 + len(items) for _, items in releases)
        text = tk.Text(body, bg=DIALOG_BG, fg=FG, font=FONT, relief="flat", wrap="word",
                       width=60, height=min(max(lines + len(releases), 4), 16),
                       highlightthickness=0, borderwidth=0, cursor="arrow")
        text.tag_configure("version", font=("Segoe UI", 10, "bold"), foreground=LINK,
                           spacing1=6, spacing3=2)
        text.tag_configure("item", lmargin1=8, lmargin2=22, spacing3=2)
        for version, items in releases:
            text.insert("end", f"Version {version}\n", "version")
            for item in items:
                text.insert("end", f"\u2022  {item}\n", "item")
        text.configure(state="disabled")
        text.pack(side="left", fill="both", expand=True)
        if lines > 16:
            sb = ttk.Scrollbar(body, orient="vertical", command=text.yview)
            text.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x")
        b = ttk.Button(row, text="OK", command=self.destroy, style="Accent.TButton")
        b.pack(side="right", padx=12, pady=12)
        b.focus_set()
        self.bind("<Return>", lambda e: self.destroy())
        self.bind("<Escape>", lambda e: self.destroy())
        show_modal(self, parent)


class Mount:
    def __init__(self, part: PartitionInfo, letter: str, proc: subprocess.Popen, readonly: bool):
        self.part = part
        self.letter = letter
        self.proc = proc
        self.readonly = readonly
        self.mounted = False
        self.unmounting = False
        self.log: list[str] = []
        self.skip_too_big = False
        self.too_big_seen: dict[str, float] = {}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.title(f"Xbox 360 Drive Mounter {APP_VERSION}")
        self.geometry("840x480")
        self.minsize(720, 400)
        apply_dark_theme(self)
        self._set_icon()

        self.admin = is_admin()
        self.disks: dict[str, list[PartitionInfo]] = {}
        self.chosen: dict[str, int] = {}
        self.mounts: dict[str, Mount] = {}
        self.events: queue.Queue = queue.Queue()
        self.warned_rw = False
        self.setting_up = False
        self._pending_update = None
        self._update_checking = False
        self._update_installing = False
        self._update_ready = False          # new version is in place, waiting to restart
        self._whats_new = []

        self._build()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(0, self._reveal)
        self.after(150, self.pump_events)
        self.after(50, self.ensure_winfsp)
        self.after(100, self.refresh)
        try:
            # Read before anything this run saves settings (a fresh install has none yet).
            whats_new_pending = updater.whats_new_check()
            if whats_new_pending is None:
                updater.mark_whats_new_seen()
            else:
                # The notes come from GitHub: fetch them in the background so a slow
                # connection never holds up the window opening.
                threading.Thread(target=self._load_whats_new, args=(whats_new_pending,),
                                 daemon=True).start()
        except Exception as exc:
            updater.log_event(f"What's New check failed: {exc}")
        self.after(1500, lambda: self._start_update_check(manual=False))
        threading.Thread(target=updater.cleanup_update_leftovers, daemon=True,
                         name="update-cleanup").start()

    def _reveal(self):
        self.deiconify()
        set_dark_titlebar(self)

    def _build(self):
        top = ttk.Frame(self, padding=(12, 12, 12, 0))
        top.pack(fill="x")

        if not winfsp_installed() and not (bundled_winfsp_msi() and self.admin):
            self._banner(top, "WinFsp is not installed - it's needed to create drive letters.",
                         "Get WinFsp", lambda: webbrowser.open("https://winfsp.dev/rel/"))
        if not fuse_lib_available():
            self._banner(top, "Python package missing. Run:  pip install mfusepy", None, None)
        if IS_WINDOWS and not self.admin:
            self._banner(top, "Administrator rights are needed to read physical disks.",
                         "Restart as admin", relaunch_as_admin)

        self.title_lbl = ttk.Label(top, text="Xbox 360 drives", style="Title.TLabel")
        self.title_lbl.pack(anchor="w")

        # Update banner: hidden until an update is found.
        self.update_banner = tk.Frame(top, bg=BANNER_BG, highlightbackground=BANNER_BORDER,
                                      highlightthickness=1)
        self.update_text = tk.StringVar()
        tk.Label(self.update_banner, textvariable=self.update_text, bg=BANNER_BG, fg=BANNER_FG,
                 font=FONT, anchor="w", justify="left", wraplength=600).pack(
            side="left", fill="x", expand=True, padx=10, pady=7)
        self.install_update_btn = ttk.Button(self.update_banner, text="Download & Install",
                                             command=self.install_update_action)

        mid = ttk.Frame(self, padding=12)
        mid.pack(fill="both", expand=True)
        cols = ("disk", "partition", "size", "drive")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="browse", height=5)
        for col, text, width in (("disk", "Disk", 330), ("partition", "Partition", 150),
                                 ("size", "Size", 90), ("drive", "Mounted as", 110)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=width, anchor="w")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.update_buttons())
        self.tree.bind("<Double-1>", lambda e: self.open_selected())

        actions = ttk.Frame(self, padding=(12, 0, 12, 12))
        actions.pack(fill="x", side="bottom", before=mid)
        opts = ttk.Frame(self, padding=(12, 0, 12, 10))
        opts.pack(fill="x", side="bottom", before=mid)

        ttk.Label(opts, text="Partition:").pack(side="left")
        self.part_var = tk.StringVar()
        self.part_box = ttk.Combobox(opts, textvariable=self.part_var, width=30, state="disabled")
        self.part_box.pack(side="left", padx=(6, 18))
        self.part_box.bind("<<ComboboxSelected>>", self.on_partition_chosen)
        ttk.Label(opts, text="Drive letter:").pack(side="left")
        self.letter_var = tk.StringVar()
        self.letter_box = ttk.Combobox(opts, textvariable=self.letter_var, width=5, state="readonly")
        self.letter_box.pack(side="left", padx=(6, 18))
        self.letter_box.bind("<<ComboboxSelected>>", lambda e: self.letter_box.selection_clear())
        self.ro_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Read-only", variable=self.ro_var).pack(side="left")

        ttk.Button(actions, text="Refresh", command=self.refresh).pack(side="left")
        self.check_update_btn = ttk.Button(actions, text="Check for updates",
                                           command=self.check_update_action)
        self.check_update_btn.pack(side="left", padx=6)
        self.btn_unmount = ttk.Button(actions, text="Unmount", command=self.unmount_selected)
        self.btn_unmount.pack(side="right")
        self.btn_open = ttk.Button(actions, text="Open", command=self.open_selected)
        self.btn_open.pack(side="right", padx=6)
        self.btn_mount = ttk.Button(actions, text="Mount", command=self.mount_selected,
                                    style="Accent.TButton")
        self.btn_mount.pack(side="right")

        self.status = tk.StringVar(value="Ready.")
        ttk.Label(self, textvariable=self.status, style="Status.TLabel",
                  anchor="w").pack(fill="x", side="bottom", before=actions)
        self.update_letters()
        self.update_buttons()

    def _banner(self, parent, text, btn_text, cmd):
        f = tk.Frame(parent, bg=BANNER_BG, highlightbackground=BANNER_BORDER, highlightthickness=1)
        f.pack(fill="x", pady=(0, 10))
        tk.Label(f, text="⚠  " + text, bg=BANNER_BG, fg=BANNER_FG, font=FONT,
                 anchor="w").pack(side="left", padx=10, pady=7)
        if btn_text:
            ttk.Button(f, text=btn_text, command=cmd).pack(side="right", padx=6, pady=5)
        return f

    def ensure_winfsp(self):
        if winfsp_installed():
            return
        msi = bundled_winfsp_msi()
        if not msi or not self.admin:
            return
        self.setting_up = True
        self.status.set("One-time setup: installing drive support (WinFsp)…")
        self.update_buttons()

        def work():
            ok, msg = install_winfsp(msi)
            self.events.put(("winfsp", ok, msg))

        threading.Thread(target=work, daemon=True).start()

    def selected_disk(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel and sel[0] in self.disks else None

    def chosen_part(self, disk: str) -> PartitionInfo | None:
        m = self.mounts.get(disk)
        if m:
            return m.part
        parts = self.disks.get(disk) or []
        off = self.chosen.get(disk)
        return next((p for p in parts if p.offset == off), parts[0] if parts else None)

    def selected(self) -> PartitionInfo | None:
        disk = self.selected_disk()
        return self.chosen_part(disk) if disk else None

    @staticmethod
    def part_label(p: PartitionInfo, largest: bool) -> str:
        return f"{p.name}  -  {human_size(p.size)}" + ("  (largest)" if largest else "")

    def update_partition_box(self):
        disk = self.selected_disk()
        parts = self.disks.get(disk) or [] if disk else []
        if not parts:
            self.part_box["values"] = []
            self.part_var.set("")
            self.part_box.configure(state="disabled")
            return
        labels = [self.part_label(p, i == 0) for i, p in enumerate(parts)]
        self.part_box["values"] = labels
        cur = self.chosen_part(disk)
        idx = next((i for i, p in enumerate(parts) if p.offset == cur.offset), 0)
        self.part_var.set(labels[idx])
        self.part_box.configure(state="disabled" if disk in self.mounts else "readonly")

    def on_partition_chosen(self, _event=None):
        disk = self.selected_disk()
        idx = self.part_box.current()
        self.part_box.selection_clear()
        if disk and idx >= 0 and disk not in self.mounts:
            self.chosen[disk] = self.disks[disk][idx].offset
            self.render()

    def update_letters(self):
        used = {m.letter for m in self.mounts.values()}
        letters = [L for L in free_drive_letters() if L not in used]
        self.letter_box["values"] = [f"{L}:" for L in letters]
        if self.letter_var.get().rstrip(":") not in letters:
            self.letter_var.set(f"{letters[-1]}:" if letters else "")

    def update_buttons(self):
        part = self.selected()
        m = self.mounts.get(part.source) if part else None
        self.update_partition_box()
        self.btn_mount.state(["!disabled"] if part and not m and not self.setting_up else ["disabled"])
        self.btn_unmount.state(["!disabled"] if m and not m.unmounting else ["disabled"])
        self.btn_open.state(["!disabled"] if m and m.mounted and not m.unmounting else ["disabled"])

    def render(self):
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for disk in self.disks:
            p = self.chosen_part(disk)
            m = self.mounts.get(disk)
            if not m:
                drive = ""
            elif m.unmounting:
                drive = "unmounting…"
            elif m.mounted:
                drive = f"{m.letter}:  ({'read-only' if m.readonly else 'read-write'})"
            else:
                drive = "mounting…"
            self.tree.insert("", "end", iid=disk, values=(p.disk, p.name, human_size(p.size), drive))
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])
        elif self.disks and not sel:
            self.tree.selection_set(next(iter(self.disks)))
        self.update_letters()
        self.update_buttons()

    def _set_icon(self):
        ico, png = asset("logo.ico"), asset("logo.png")
        try:
            if png:
                self._icon_img = tk.PhotoImage(file=str(png))
                self.iconphoto(True, self._icon_img)
            if ico and IS_WINDOWS:
                self.iconbitmap(default=str(ico))
        except tk.TclError:
            pass
        if ico and IS_WINDOWS:
            self.after(50, lambda: self._set_taskbar_icon(ico))

    def _set_taskbar_icon(self, ico: Path):
        try:
            from ctypes import c_int, c_uint, c_void_p, c_wchar_p
            user32 = ctypes.windll.user32
            user32.LoadImageW.restype = c_void_p
            user32.LoadImageW.argtypes = [c_void_p, c_wchar_p, c_uint, c_int, c_int, c_uint]
            user32.SendMessageW.restype = c_void_p
            user32.SendMessageW.argtypes = [c_void_p, c_uint, c_void_p, c_void_p]
            IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x0080
            ICON_SMALL, ICON_BIG = 0, 1
            SM_CXSMICON, SM_CXICON = 49, 11
            self.update_idletasks()
            hwnd = int(self.wm_frame(), 16)
            self._hicons = []
            for kind, metric, minimum in ((ICON_SMALL, SM_CXSMICON, 16), (ICON_BIG, SM_CXICON, 32)):
                size = max(user32.GetSystemMetrics(metric), minimum)
                h = user32.LoadImageW(None, str(ico), IMAGE_ICON, size, size, LR_LOADFROMFILE)
                if h:
                    user32.SendMessageW(hwnd, WM_SETICON, kind, h)
                    self._hicons.append(h)
        except Exception:
            pass

    def refresh(self):
        self.status.set("Scanning disks…")
        self.config(cursor="watch")

        def work():
            parts, denied = scan_physical_drives()
            parts += scan_usb_drives()
            self.events.put(("scanned", parts, denied))

        threading.Thread(target=work, daemon=True).start()


    def mount_selected(self):
        part = self.selected()
        letter = self.letter_var.get().rstrip(":")
        if not part or not letter:
            return
        if self._update_ready:
            notify(self, "Update waiting",
                   "An update has been installed. Unmount your drives (or close the app) so it "
                   "can restart into the new version, then mount again.", "info")
            return
        if not winfsp_installed():
            notify(self, "WinFsp required", "Install WinFsp from https://winfsp.dev first.")
            return
        readonly = self.ro_var.get()
        if not readonly and not self.warned_rw:
            ok = ask(
                self, "Mount read-write",
                "You're mounting with write access, so changes go straight to the Xbox drive.\n\n"
                "• Back up anything important first.\n"
                "• Always click Unmount (or close this app) before unplugging the drive.\n"
                "• Names are limited to 42 characters, letters/numbers and !#$%&'()-.@[]^_`{}~\n"
                "• Files can't be bigger than 4 GB.\n\nContinue?",
                "warning", yes="Continue", no="Cancel", default_yes=True)
            if not ok:
                return
            self.warned_rw = True
        mountpoint = f"\\\\.\\{letter}:" if self.admin else f"{letter}:"
        cmd = worker_command() + [
               "--source", part.source,
               "--offset", str(part.offset), "--size", str(part.size),
               "--mount", mountpoint, "--label", f"Xbox 360 {part.name}", "--stdin-control"]
        if readonly:
            cmd.append("--readonly")
        flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace", creationflags=flags, cwd=str(HERE), env=env)
        except OSError as exc:
            notify(self, "Mount failed", str(exc))
            return
        m = Mount(part, letter, proc, readonly)
        self.mounts[part.source] = m
        threading.Thread(target=self._watch, args=(part.source, m), daemon=True).start()
        self.status.set(f"Mounting {part.name} as {letter}:…")
        self.render()

    def _watch(self, key: str, m: Mount):
        for line in m.proc.stdout:
            if line.startswith("TOOBIG\t"):
                _, size, path = line.rstrip("\r\n").split("\t", 2)
                self.events.put(("toobig", key, path, int(size or 0)))
                continue
            line = line.rstrip()
            m.log.append(line)
            if line == "MOUNTED":
                self.events.put(("mounted", key))
        m.proc.wait()
        self.events.put(("exited", key))

    @staticmethod
    def _stop(m: Mount, timeout: float = 60):
        """Ask the worker to flush and exit; force-kill only as a last resort."""
        if m.proc.poll() is not None:
            return
        try:
            m.proc.stdin.write("UNMOUNT\n")
            m.proc.stdin.flush()
            m.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            m.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            m.proc.kill()

    def unmount(self, key: str):
        m = self.mounts.get(key)
        if not m or m.unmounting:
            return
        m.unmounting = True
        self.status.set(f"Unmounting {m.letter}: - finishing writes…")
        self.render()
        threading.Thread(target=self._stop, args=(m,), daemon=True).start()

    def unmount_selected(self):
        part = self.selected()
        if part:
            self.unmount(part.source)

    def open_selected(self):
        part = self.selected()
        m = self.mounts.get(part.source) if part else None
        if m and m.mounted:
            os.startfile(f"{m.letter}:\\")

    def pump_events(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "ui":
                    ev[1]()
                elif kind == "scanned":
                    _, parts, denied = ev
                    disks: dict[str, list[PartitionInfo]] = {}
                    for p in parts:
                        disks.setdefault(p.source, []).append(p)
                    for disk, m in self.mounts.items():
                        disks.setdefault(disk, [m.part])
                    for lst in disks.values():
                        lst.sort(key=lambda p: p.size, reverse=True)
                    self.disks = disks
                    self.chosen = {d: off for d, off in self.chosen.items()
                                   if d in disks and any(p.offset == off for p in disks[d])}
                    self.config(cursor="")
                    msg = f"Found {len(disks)} Xbox 360 drive(s)."
                    if denied:
                        msg += "  (Some disks couldn't be read - run as administrator.)"
                    if self.setting_up:
                        msg += "  Setting up drive support…"
                    self.status.set(msg)
                    self.render()
                elif kind == "winfsp":
                    _, ok, info = ev
                    self.setting_up = False
                    if ok:
                        self.status.set("Drive support installed - ready." +
                                        (f" ({info})" if info else ""))
                    else:
                        self.status.set("Drive support setup failed.")
                        notify(
                            self, "Setup failed",
                            "Couldn't install the drive driver (WinFsp), so drives can't be "
                            f"mounted yet.\n\n{info}\n\nYou can install it manually from "
                            "https://winfsp.dev/rel/ and restart this app.")
                    self.update_buttons()
                elif kind == "mounted":
                    m = self.mounts.get(ev[1])
                    if m:
                        m.mounted = True
                        mode = "read-only" if m.readonly else "read-write"
                        self.status.set(f"{m.part.name} mounted as {m.letter}: ({mode}).")
                        self.render()
                elif kind == "toobig":
                    _, key, path, size = ev
                    m = self.mounts.get(key)
                    seen = m.too_big_seen.get(path) if m else None
                    # Windows retries a failed file a few times; only ask once per file.
                    if not m or m.skip_too_big or (seen and time.monotonic() - seen < 30):
                        continue
                    name = path.replace("\\", "/").rsplit("/", 1)[-1]
                    self.status.set(f"{name} wasn't copied - Xbox files can't be larger than 4 GB.")
                    d = TooLargeDialog(self, f"Xbox 360 {m.part.name} ({m.letter}:)", name, size)
                    m.too_big_seen[path] = time.monotonic()
                    if d.result == "skip_all":
                        m.skip_too_big = True
                elif kind == "exited":
                    m = self.mounts.pop(ev[1], None)
                    if m:
                        if m.mounted:
                            self.status.set(f"{m.letter}: unmounted.")
                        else:
                            detail = "\n".join(m.log[-12:]) or "No output from mount process."
                            self.status.set("Mount failed.")
                            notify(self, "Mount failed", detail)
                        self.render()
        except queue.Empty:
            pass
        self.after(150, self.pump_events)

    # ----- updates (same flow as Bman Downloader) ------------------------------

    def post_ui(self, fn):
        """Run fn on the UI thread (from a worker thread)."""
        self.events.put(("ui", fn))

    def _load_whats_new(self, pending: dict) -> None:
        try:
            releases = updater.whats_new_build(pending)
        except Exception as exc:
            updater.log_event(f"What's New check failed: {exc}")
            return

        def ready():
            self._whats_new = releases
            self.after(1000, self._show_whats_new)
        self.post_ui(ready)

    def _show_whats_new(self):
        """The once-per-update What's New popup."""
        if not self._whats_new or self._update_installing:
            return                  # an update is restarting the app: show it on the next start
        releases, self._whats_new = self._whats_new, []
        try:
            WhatsNewDialog(self, releases)
            updater.log_event(f"Showed What's New for {APP_VERSION}.")
        except Exception as exc:
            updater.log_event(f"Could not show What's New: {exc}")
        try:
            updater.mark_whats_new_seen()
        except Exception as exc:
            updater.log_event(f"Could not save that What's New was shown: {exc}")

    def _set_update_banner(self, text: str | None, button: str | None = None, command=None):
        """Show the banner with text (None hides it), and optionally its button."""
        if text is None:
            self.update_banner.pack_forget()
            return
        self.update_text.set("\u2b06  " + text)
        if button:
            self.install_update_btn.configure(text=button, command=command or self.install_update_action)
            self.install_update_btn.pack(side="right", padx=6, pady=5)
        else:
            self.install_update_btn.pack_forget()
        if not self.update_banner.winfo_ismapped():
            self.update_banner.pack(fill="x", pady=(0, 10), before=self.title_lbl)

    def _start_update_check(self, manual: bool = False):
        if self._update_checking or self._update_installing or self._update_ready:
            return
        self._update_checking = True
        self.check_update_btn.state(["disabled"])
        if manual:
            self.status.set("Checking for updates…")

        def work():
            manifest = updater.check_for_update()
            self.post_ui(lambda m=manifest: self._on_update_checked(m, manual))

        threading.Thread(target=work, daemon=True).start()

    def _on_update_checked(self, manifest: dict | None, manual: bool):
        self._update_checking = False
        self._pending_update = manifest
        self.check_update_btn.state(["!disabled"])

        if not manifest:
            self._set_update_banner(None)
            if manual:
                self.status.set(f"You are on the latest version ({APP_VERSION}).")
            return

        notes = str(manifest.get("notes", "")).strip()
        text = f"Version {manifest.get('version')} is available (you have {APP_VERSION})."
        if notes:
            text += f"\n{notes}"
        source_ok, source_why = (True, "") if updater.IS_FROZEN else updater.can_update_from_source()
        if not updater.IS_FROZEN:
            text += ("\nRunning from the .py files - press Download & Install to update them."
                     if source_ok else f"\nRunning from the .py files - {source_why}")
        if manual:
            self.status.set(f"Version {manifest.get('version')} is available.")
        if updater.IS_FROZEN:
            self._set_update_banner(text, "Download & Install")
            if not manual:
                # Found at startup: install it straight away, no click needed.
                self._install_update(auto=True)
        elif source_ok:
            # From source the update only installs when the button is pressed.
            self._set_update_banner(text, "Download & Install")
        else:
            self._set_update_banner(text)

    def check_update_action(self):
        self._start_update_check(manual=True)

    def install_update_action(self):
        self._install_update(auto=False)

    def _app_busy(self) -> bool:
        return bool(self.mounts or self.setting_up)

    def _install_update(self, auto: bool):
        """Downloads and installs the pending update. auto=True is the startup path:
        downloading and swapping the exe is safe while drives are mounted, only the
        restart waits until every drive is unmounted."""
        if not self._pending_update or self._update_installing:
            return
        if not auto and self._app_busy():
            self._set_update_banner(
                "A drive is mounted (or setup is running) - unmount it before updating.",
                "Download & Install")
            return

        self._update_installing = True
        manifest = self._pending_update
        version = manifest.get("version", "")
        self.install_update_btn.state(["disabled"])
        self.check_update_btn.state(["disabled"])
        self._set_update_banner(f"Updating to {version}… downloading")
        updater.log_event(f"Installing update {version} ({'automatic' if auto else 'requested'}).")

        last = [0.0]

        def show(text, force=False):
            now = time.monotonic()
            if force or now - last[0] > 0.2:          # don't flood the UI queue
                last[0] = now
                self.post_ui(lambda t=text: self._set_update_banner(t))

        def work():
            def prog(pct, received, total):
                if total:
                    show(f"Downloading update {version}… {pct}% "
                         f"({updater.format_size(received)} of {updater.format_size(total)})")
                else:
                    show(f"Downloading update {version}… {updater.format_size(received)}")

            ok = False
            error = ""
            try:
                if not updater.IS_FROZEN:
                    ok, error = updater.install_source_update(
                        manifest, progress_callback=prog, status_callback=lambda t: show(t, True))
                else:
                    new_exe, error = updater.download_update(manifest, progress_callback=prog)
                    if new_exe is not None:
                        show("Installing update…", True)
                        ok, error = updater.apply_update(new_exe)
            except Exception as exc:
                updater.log_event(f"Update failed unexpectedly: {exc}")
                error = f"The update failed unexpectedly ({exc})."
            self.post_ui(lambda o=ok, e=error: self._on_update_installed(o, e))

        threading.Thread(target=work, daemon=True, name="app-update").start()

    def _on_update_installed(self, ok: bool, error: str):
        if not ok:
            self._update_installing = False
            self.install_update_btn.state(["!disabled"])
            self.check_update_btn.state(["!disabled"])
            self._set_update_banner(error, "Try again")
            return

        self._update_ready = True
        try:
            updater.remember_update_notes(self._pending_update)
        except Exception as exc:
            updater.log_event(f"Could not save the update notes: {exc}")
        if self._app_busy():
            # The new version is already in place; restart once the drives are unmounted
            # so nothing in progress is cut off.
            self._set_update_banner(
                "Update installed. The app will restart into the new version when every "
                "drive is unmounted.", "Restart now", self._restart_into_update)
            self.after(3000, self._restart_when_idle)
            return
        self._restart_into_update()

    def _restart_when_idle(self):
        if self._app_busy():
            self.after(3000, self._restart_when_idle)
            return
        self._restart_into_update()

    def _restart_into_update(self):
        if self._app_busy():
            self._set_update_banner(
                "Update installed. A drive is still mounted - the app will restart when it is "
                "unmounted, or unmount it to restart now.", "Restart now", self._restart_into_update)
            return
        relaunched = updater.relaunch_app() if updater.IS_FROZEN else updater.relaunch_from_source()
        if relaunched:
            self._set_update_banner("Update installed - restarting…")
            self.after(400, self.destroy)
        else:
            self._set_update_banner(
                "Update installed. Close the app and open it again to run the new version.")

    def on_close(self):
        if self.mounts:
            n = len(self.mounts)
            question = (f"{n} drive{'s are' if n > 1 else ' is'} still mounted.\n\n"
                        "Closing will safely unmount "
                        f"{'them' if n > 1 else 'it'}. Make sure any copying has finished first.\n\n"
                        "Are you sure you want to close?")
        else:
            question = "Are you sure you want to close Xbox 360 Drive Mounter?"
        if not ask(self, "Close app?", question, "warning", yes="Close", no="Cancel"):
            return
        if self.mounts:
            self.status.set("Unmounting and saving changes…")
            self.config(cursor="watch")
            self.update()
            threads = [threading.Thread(target=self._stop, args=(m,)) for m in self.mounts.values()]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.destroy()


if __name__ == "__main__":
    if IS_WINDOWS:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("XboxMounter.App")
        except Exception:
            pass
    App().mainloop()