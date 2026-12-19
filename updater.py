"""
updater.py -- self-updater for Xbox 360 Drive Mounter.

A port of Bman Downloader's updater (bman_core.py), working the same way:

  * Packaged .exe: version.json on GitHub says a newer version exists -> the new exe
    is downloaded next to the running one (.part), checked (size, "MZ" header,
    optional sha256), renamed to .new, then swapped in: the running exe is renamed
    to .old (Windows allows renaming a running exe) and the new one takes its name.
    If the second step fails the first is undone. The app restarts into the new
    version, and the next start deletes the parked .old.

  * Running from the .py files: the release's "Source code (zip)" is downloaded
    instead, checked (it is this app, at the expected version, no unsafe paths),
    any new requirements are pip-installed, and the files are written over the old
    ones. Everything replaced is copied to update_backup/ first, and if anything
    fails part way the old files are put back. A git checkout is never touched
    (update it with git pull).

  * "What's New": the first time a new version opens, the changes since the version
    that last ran are shown once, from changelog.json on GitHub (or the local copy,
    or the notes in version.json).

No third-party packages: downloads use urllib from the standard library.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote


# ============================================================================
# APP VERSION AND UPDATES
# ============================================================================
# Raise APP_VERSION for every release and set the same number in version.json on GitHub.

APP_VERSION = "1.04"

# What changed in each version (the "What's New" popup) lives in changelog.json, not here.
# Edit changelog.json in the repo on GitHub: the app downloads it the first time it opens
# after an update, so notes can be added or fixed without a new release. If GitHub can't
# be reached it uses the changelog.json next to the app, then the "notes" in version.json.
CHANGELOG_URL = "https://raw.githubusercontent.com/BmanGames024/bman-360DriveMounter/refs/heads/main/changelog.json"
CHANGELOG_FILE = "changelog.json"      # local copy, next to the .py files (or bundled in the exe)
CHANGELOG_TIMEOUT = 5                  # seconds to wait for GitHub before using the local copy

# version.json the app checks for updates (version, url, sha256, notes)
UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/BmanGames024/bman-360DriveMounter/refs/heads/main/version.json"

# a downloaded update smaller than this is treated as broken
MIN_UPDATE_BYTES = 5 * 1024 * 1024

# tries to download an update before giving up
UPDATE_DOWNLOAD_ATTEMPTS = 3

# Running from the .py files: the update installs the "Source code (zip)" of the same
# GitHub release instead of the exe. version.json may set "source_url" (and
# "source_sha256") to point somewhere else.
SOURCE_UPDATE_REPO = "BmanGames024/bman-360DriveMounter"

# a downloaded source zip smaller than this is treated as broken
MIN_SOURCE_UPDATE_BYTES = 20 * 1024

USER_AGENT = f"360DriveMounter/{APP_VERSION} (+https://github.com/{SOURCE_UPDATE_REPO})"


# ============================================================================
# Where the real .exe (or the .py files) live
# ============================================================================
# Nuitka doesn't set sys.frozen; it defines __compiled__ instead. In a Nuitka onefile
# build, __file__ and sys.executable point into the temporary unpack folder, while
# sys.argv[0] is the actual exe the user ran.
IS_NUITKA = "__compiled__" in globals()
if IS_NUITKA:
    EXE_PATH = Path(sys.argv[0]).resolve()
elif getattr(sys, "frozen", False):          # PyInstaller
    EXE_PATH = Path(sys.executable).resolve()
else:                                        # plain python: the main script
    EXE_PATH = Path(__file__).resolve().with_name("app.py")
IS_FROZEN = IS_NUITKA or bool(getattr(sys, "frozen", False))

RUN_DIR = EXE_PATH.parent
SETTINGS_FILE = "mounter_settings.json"
LOG_FILE = Path(tempfile.gettempdir()) / "XboxMounter-update.log"


def resource_path(name: str) -> Path:
    """A file bundled inside the exe, or next to the .py files."""
    base = getattr(sys, "_MEIPASS", None)
    return (Path(base) if base else Path(__file__).resolve().parent) / name


def log_event(message: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + message + "\n")
    except OSError:
        pass


def format_size(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# ---------------------------------------------------------------------------
# settings (just what the updater needs: which version last ran)
# ---------------------------------------------------------------------------

_SETTINGS_LOCK = threading.RLock()


def _settings_path() -> Path:
    return RUN_DIR / SETTINGS_FILE


def load_settings() -> dict:
    with _SETTINGS_LOCK:
        try:
            data = json.loads(_settings_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


def save_settings(data: dict) -> None:
    with _SETTINGS_LOCK:
        path = _settings_path()
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log_event(f"Could not save {path.name}: {exc}")


def update_settings(**values) -> None:
    with _SETTINGS_LOCK:
        data = load_settings()
        data.update(values)
        save_settings(data)


# ---------------------------------------------------------------------------
# HTTP (standard library; follows GitHub's redirects to its download servers)
# ---------------------------------------------------------------------------

class _HttpStatus(Exception):
    def __init__(self, code: int):
        super().__init__(f"HTTP {code}")
        self.code = code


def _open(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise _HttpStatus(exc.code) from None


def _get_json(url: str, timeout: float):
    with _open(url, timeout) as resp:
        return json.loads(resp.read().decode("utf-8-sig"))


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def parse_version(text: str) -> tuple:
    parts = []
    for chunk in str(text).strip().lstrip("vV").split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def check_for_update(timeout: int = 10) -> dict | None:
    try:
        data = _get_json(UPDATE_MANIFEST_URL, timeout)
        if not isinstance(data, dict):
            return None
        remote = str(data.get("version", "")).strip()
        if not remote or not data.get("url"):
            return None
        if parse_version(remote) <= parse_version(APP_VERSION):
            log_event(f"Update check: running {APP_VERSION}, latest is {remote} - up to date.")
            return None
        log_event(f"Update check: {remote} available (running {APP_VERSION}).")
        return data
    except _HttpStatus as exc:
        log_event(f"Update check: {exc}")
        return None
    except Exception as exc:
        log_event(f"Update check failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Updating the packaged .exe
# ---------------------------------------------------------------------------

class _UpdateRejected(Exception):
    """The file that arrived is wrong, so downloading it again will not help."""


class _UpdateRetry(Exception):
    """The download failed in a way that is worth another attempt."""


def _update_sibling(tag: str) -> Path:
    return EXE_PATH.with_name(EXE_PATH.name + tag)


def _can_self_update() -> bool:
    return os.name == "nt" and IS_FROZEN


def _retry_os(action, tries: int = 12, delay: float = 0.25):
    # Antivirus and the search indexer hold a freshly written exe open for a
    # moment, which makes the first rename fail with "access denied".
    last = None
    for _ in range(tries):
        try:
            return action()
        except OSError as exc:
            last = exc
            time.sleep(delay)
    raise last


def _stream_to(url: str, part: Path, chunk_size: int, progress_callback, what: str):
    """Download url into part. Returns (received, total, sha256 hex, first 2 bytes)."""
    try:
        resp = _open(url, 60)
    except _HttpStatus as exc:
        message = f"{what} answered HTTP {exc.code}"
        if exc.code == 429 or exc.code >= 500:
            raise _UpdateRetry(message)
        raise _UpdateRejected(message)
    with resp:
        total = 0
        if not resp.headers.get("Content-Encoding"):
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except ValueError:
                total = 0
        digest = hashlib.sha256()
        received = 0
        head = b""
        with open(part, "wb") as handle:
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                if len(head) < 2:
                    head = (head + chunk[:2])[:2]
                handle.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if progress_callback:
                    progress_callback(int(received / total * 100) if total else 0, received, total)
            handle.flush()
            os.fsync(handle.fileno())
    return received, total, digest.hexdigest(), head


def _download_update_once(url: str, part: Path, want_sha: str, progress_callback) -> None:
    received, total, sha, head = _stream_to(url, part, 1024 * 1024, progress_callback, "the server")
    if total and received != total:
        raise _UpdateRetry(f"the download was cut short at {format_size(received)} of {format_size(total)}")
    if received < MIN_UPDATE_BYTES:
        raise _UpdateRejected(f"only {format_size(received)} arrived, which looks like an error "
                              f"page rather than the app")
    if head != b"MZ":
        raise _UpdateRejected("the file that arrived is not a Windows program")
    if want_sha and sha != want_sha:
        raise _UpdateRejected("the file does not match the checksum in the update manifest")


def download_update(manifest: dict, progress_callback=None) -> tuple[Path | None, str]:
    """Download and verify the new exe. Returns (path, "") or (None, reason)."""
    part = _update_sibling(".part")
    ready = _update_sibling(".new")
    url = str(manifest.get("url") or "")
    want_sha = str(manifest.get("sha256") or "").strip().lower()

    try:
        with open(part, "wb"):
            pass
    except OSError as exc:
        log_event(f"Update download: cannot write next to the app: {exc}")
        return None, (f"The app's folder can't be written to ({exc.strerror or exc}): "
                      f"{EXE_PATH.parent}\n"
                      f"Move the app to a folder you own and try again.")

    error = ""
    for attempt in range(1, UPDATE_DOWNLOAD_ATTEMPTS + 1):
        try:
            _download_update_once(url, part, want_sha, progress_callback)
            error = ""
            break
        except _UpdateRejected as exc:
            error = str(exc)
            log_event(f"Update download rejected: {error}")
            break
        except Exception as exc:
            if isinstance(exc, _UpdateRetry):
                error = str(exc)
            else:
                error = f"the connection failed or was cut off (details are in {LOG_FILE})"
            log_event(f"Update download attempt {attempt}/{UPDATE_DOWNLOAD_ATTEMPTS} failed: {exc}")
            if attempt < UPDATE_DOWNLOAD_ATTEMPTS:
                time.sleep(1.5 * attempt)

    if not error:
        try:
            _retry_os(lambda: os.replace(part, ready))
            log_event(f"Update downloaded and verified: {format_size(ready.stat().st_size)}")
            return ready, ""
        except OSError as exc:
            error = f"the downloaded file could not be saved ({exc})"
            log_event(f"Update download: {error}")

    try:
        part.unlink(missing_ok=True)
    except OSError:
        pass
    return None, f"The update could not be downloaded - {error}. Your current version is untouched."


def apply_update(new_exe: Path) -> tuple[bool, str]:
    """Swap the verified exe into place. Returns (ok, reason).

    Windows will not let a running exe be deleted or overwritten, but it does
    let it be renamed. So the running exe is renamed aside and the new one takes
    its name. There is never a moment with no exe at the app's path, and if the
    second step fails the first one is undone.
    """
    if not _can_self_update():
        return False, "Updates only install into the packaged Windows .exe."

    old = _update_sibling(".old")
    try:
        old.unlink(missing_ok=True)
    except OSError:
        old = _update_sibling(f".old{int(time.time())}")

    try:
        _retry_os(lambda: os.replace(EXE_PATH, old))
    except OSError as exc:
        log_event(f"Update swap: could not move the running exe aside: {exc}")
        return False, (f"Windows would not let the running app be moved aside ({exc}). "
                       f"Nothing was changed. The new version is saved next to the app "
                       f"as {new_exe.name}.")

    try:
        _retry_os(lambda: os.replace(new_exe, EXE_PATH))
    except OSError as exc:
        try:
            _retry_os(lambda: os.replace(old, EXE_PATH))
        except OSError as undo_exc:
            log_event(f"Update swap failed ({exc}) and could not be undone ({undo_exc}).")
            return False, (f"The update could not be put in place ({exc}). Your current version "
                           f"is now named {old.name} - rename it back to {EXE_PATH.name}.")
        log_event(f"Update swap failed and was undone: {exc}")
        return False, f"The update could not be put in place ({exc}). Your current version is untouched."

    log_event(f"Update swapped in. The previous version is parked as {old.name} until the next start.")
    return True, ""


def relaunch_app() -> bool:
    # A one-file PyInstaller exe tells its child where the unpacked files are
    # through the environment. Started with those variables, the new exe would
    # try to run out of this process's temp folder, which is deleted on exit.
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("_PYI_", "_MEIPASS", "NUITKA_ONEFILE"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        subprocess.Popen(
            [str(EXE_PATH)], cwd=str(EXE_PATH.parent), env=env, close_fds=True,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        return True
    except OSError as exc:
        # The exe asks for admin. From a non-admin process Windows refuses to start it
        # directly (error 740, "requires elevation"), so ask for the UAC prompt instead.
        if getattr(exc, "winerror", None) == 740:
            try:
                import ctypes
                if ctypes.windll.shell32.ShellExecuteW(None, "runas", str(EXE_PATH), None,
                                                       str(EXE_PATH.parent), 1) > 32:
                    return True
            except Exception as shell_exc:
                log_event(f"Could not restart after the update: {shell_exc}")
                return False
        log_event(f"Could not restart after the update: {exc}")
        return False
    except Exception as exc:
        log_event(f"Could not restart after the update: {exc}")
        return False


def cleanup_update_leftovers(tries: int = 20, delay: float = 1.0) -> None:
    """Run once at startup: remove the parked old exe and any stale download."""
    if not IS_FROZEN:
        return
    stale_names = {EXE_PATH.name + ".part", EXE_PATH.name + ".new"}
    old_prefix = EXE_PATH.name + ".old"

    parked = []
    try:
        for child in EXE_PATH.parent.iterdir():
            if child.name in stale_names:
                try:
                    child.unlink()
                except OSError:
                    pass
            elif child.name.startswith(old_prefix):
                parked.append(child)
    except OSError:
        return

    if not parked:
        return
    log_event(f"Update installed - now running version {APP_VERSION}.")

    # The previous version may still be shutting down, so its exe can stay
    # locked for a few seconds after this one starts.
    for _ in range(tries):
        remaining = []
        for path in parked:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                remaining.append(path)
        parked = remaining
        if not parked:
            return
        time.sleep(delay)
    log_event("Could not remove the previous version yet (" + ", ".join(p.name for p in parked)
              + ") - it will be removed on a later start.")


# ---------------------------------------------------------------------------
# "What's New" popup: shown once, the first time the app opens after an update.
# Works the same for the exe and the .py files, and for updates installed by hand
# (a new exe dropped in, or new .py files copied over), because it only compares
# the version that last ran with the one running now.
# ---------------------------------------------------------------------------

LAST_RUN_VERSION_KEY = "last_run_version"      # mounter_settings.json: version that last opened
UPDATE_NOTES_KEY = "update_notes"              # mounter_settings.json: version.json notes of the installed update


def _is_existing_install() -> bool:
    """True if this copy of the app has been used before (not a brand-new download).

    Versions before the updater kept no settings at all, so there is nothing to tell
    an update from 1.03 or older apart from a fresh download: both count as new."""
    return _settings_path().exists()


def remember_update_notes(manifest: dict | None) -> None:
    """Keep version.json's notes for the update just installed, in case changelog.json has no entry for it."""
    if not manifest:
        return
    version = str(manifest.get("version") or "").strip()
    notes = str(manifest.get("notes") or "").strip()
    if version and notes:
        update_settings(**{UPDATE_NOTES_KEY: {"version": version, "notes": notes}})


def _clean_changelog(data) -> dict:
    """{version: [change, ...]} from changelog.json's contents; {} if it isn't that shape."""
    if not isinstance(data, dict):
        return {}
    cleaned = {}
    for version, changes in data.items():
        items = [changes] if isinstance(changes, str) else changes
        if not isinstance(items, (list, tuple)):
            continue
        items = [str(item).strip() for item in items if str(item).strip()]
        if items:
            cleaned[str(version).strip()] = items
    return cleaned


def load_changelog() -> dict:
    """What changed in each version: changelog.json from GitHub, else the local copy, else {}."""
    try:
        found = _clean_changelog(_get_json(CHANGELOG_URL, CHANGELOG_TIMEOUT))
        if found:
            return found
        log_event("Changelog download: empty or unreadable - using the local copy.")
    except Exception as exc:
        log_event(f"Changelog download failed ({exc}) - using the local copy.")
    for path in (RUN_DIR / CHANGELOG_FILE, resource_path(CHANGELOG_FILE)):
        try:
            found = _clean_changelog(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if found:
            return found
    return {}


def whats_new_check() -> dict | None:
    """Quick, no network: is this the first start after an update?

    None if there is nothing to show (already shown, fresh install, or a downgrade);
    otherwise what whats_new_build() needs. Call it before anything this run saves
    settings, since a fresh install is told apart by having none yet."""
    settings = load_settings()
    previous = str(settings.get(LAST_RUN_VERSION_KEY) or "").strip()
    current = parse_version(APP_VERSION)
    if previous:
        if parse_version(previous) >= current:
            return None
        since = parse_version(previous)
    elif _is_existing_install():
        since = None            # updated from a version that didn't track this: show just this one
    else:
        return None             # brand-new install: nothing "changed"
    return {"since": since, "saved_notes": settings.get(UPDATE_NOTES_KEY)}


def whats_new_build(check: dict) -> list[tuple[str, list[str]]]:
    """[(version, [change, ...]), ...] newest first, for a whats_new_check() result.

    Downloads changelog.json from GitHub, so run it off the UI thread."""
    since = check.get("since")
    current = parse_version(APP_VERSION)
    found = []
    for version, items in load_changelog().items():
        v = parse_version(version)
        if v > current:
            continue            # notes written ahead for a release that isn't out yet
        if (since is None and v != current) or (since is not None and v <= since):
            continue
        found.append((version, items))
    found.sort(key=lambda pair: parse_version(pair[0]), reverse=True)

    if not found or parse_version(found[0][0]) != current:
        # No changelog.json entry for this exact version: use version.json's notes if
        # they were saved when this update was installed.
        saved = check.get("saved_notes")
        if isinstance(saved, dict) and parse_version(saved.get("version", "")) == current:
            notes = [line.strip(" -*•\t") for line in str(saved.get("notes", "")).splitlines()]
            notes = [line for line in notes if line]
            if notes:
                found.insert(0, (APP_VERSION, notes))
        if not found:
            found = [(APP_VERSION, ["Bug fixes and improvements."])]
    return found


def mark_whats_new_seen() -> None:
    """Record that this version has opened (and shown its What's New, if it had one)."""
    with _SETTINGS_LOCK:
        data = load_settings()
        if data.get(LAST_RUN_VERSION_KEY) == APP_VERSION and UPDATE_NOTES_KEY not in data:
            return
        data[LAST_RUN_VERSION_KEY] = APP_VERSION
        data.pop(UPDATE_NOTES_KEY, None)
        save_settings(data)


# ---------------------------------------------------------------------------
# Updating when running from the .py files.
# The exe updater above is not used for this, and nothing here touches it.
# ---------------------------------------------------------------------------

SOURCE_UPDATE_WORK_DIR = ".mounter_update"    # scratch folder next to the .py files
SOURCE_UPDATE_BACKUP_DIR = "update_backup"    # what the last update replaced, to undo it by hand
# Never written by an update, even if a release zip had them: the user's own things.
SOURCE_UPDATE_KEEP = {SETTINGS_FILE, "build", "dist", SOURCE_UPDATE_WORK_DIR,
                      SOURCE_UPDATE_BACKUP_DIR, ".git", "__pycache__"}
SOURCE_MAIN_SCRIPT = "app.py"
SOURCE_REQUIRED_FILES = ("app.py", "fatx.py", "mount_worker.py", "updater.py")
SOURCE_VERSION_FILE = "updater.py"            # where APP_VERSION is set
_SOURCE_APP_VERSION_RE = re.compile(r"""^APP_VERSION\s*=\s*["']([^"']+)["']""", re.M)
PIP_INSTALL_TIMEOUT = 15 * 60


def can_update_from_source() -> tuple[bool, str]:
    """Whether the Install button can update this copy's .py files, and if not, why."""
    if IS_FROZEN:
        return False, "This is the packaged app; it updates itself."
    if (RUN_DIR / ".git").exists():
        return False, "this copy is a git checkout, so update it with 'git pull' in its folder."
    if not os.access(RUN_DIR, os.W_OK):
        return False, f"the app's folder can't be written to ({RUN_DIR})."
    return True, ""


def source_update_url(manifest: dict) -> str:
    """The release's source zip: the same tag the exe in version.json was published under."""
    explicit = str(manifest.get("source_url") or "").strip()
    if explicit:
        return explicit
    match = re.search(r"/releases/download/([^/]+)/", str(manifest.get("url") or ""))
    tag = match.group(1) if match else "v" + str(manifest.get("version") or "").strip().lstrip("vV")
    return f"https://github.com/{SOURCE_UPDATE_REPO}/archive/refs/tags/{quote(tag)}.zip"


def _download_source_once(url: str, part: Path, want_sha: str, progress_callback) -> None:
    received, total, sha, _head = _stream_to(url, part, 256 * 1024, progress_callback,
                                             f"GitHub ({url})")
    if total and received != total:
        raise _UpdateRetry(f"the download was cut short at {format_size(received)} of {format_size(total)}")
    if received < MIN_SOURCE_UPDATE_BYTES:
        raise _UpdateRejected(f"only {format_size(received)} arrived, which looks like an error "
                              f"page rather than the app's source code")
    if want_sha and sha != want_sha:
        raise _UpdateRejected("the file does not match the checksum in the update manifest")
    if not zipfile.is_zipfile(part):
        raise _UpdateRejected("the file that arrived is not a zip")


def _requirement_lines(text: str) -> set[str]:
    lines = set()
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip().replace(" ", "").lower()
        if line:
            lines.add(line)
    return lines


def _source_update_plan(zf: zipfile.ZipFile, want_version: str) -> list[tuple[str, zipfile.ZipInfo]]:
    """(path inside the app folder, zip member) for every file the update writes.
    Raises _UpdateRejected if the zip is not this app at the expected version."""
    names = set(zf.namelist())
    roots = [n[:-len(SOURCE_MAIN_SCRIPT)] for n in names
             if n == SOURCE_MAIN_SCRIPT or n.endswith("/" + SOURCE_MAIN_SCRIPT)]
    # app.py is a common name: the app's folder is the one that also has the other files.
    roots = [r for r in roots if all(r + f in names for f in SOURCE_REQUIRED_FILES)] or roots
    if not roots:
        raise _UpdateRejected(f"the zip does not contain the app (no {SOURCE_MAIN_SCRIPT})")
    prefix = min(roots, key=len)            # GitHub wraps everything in one folder
    missing = [f for f in SOURCE_REQUIRED_FILES if prefix + f not in names]
    if missing:
        raise _UpdateRejected("the zip is missing " + ", ".join(missing))
    version_text = zf.read(prefix + SOURCE_VERSION_FILE).decode("utf-8", "replace")
    found = _SOURCE_APP_VERSION_RE.search(version_text)
    if not found or parse_version(found.group(1)) != parse_version(want_version):
        raise _UpdateRejected(f"the source code is version {found.group(1) if found else 'unknown'}, "
                              f"not {want_version}")

    plan = []
    for info in zf.infolist():
        if info.is_dir() or not info.filename.startswith(prefix):
            continue
        rel = info.filename[len(prefix):]
        parts = rel.split("/")
        if (not rel or rel.startswith("/") or "\\" in rel or ":" in parts[0]
                or any(p in ("", ".", "..") for p in parts)):
            raise _UpdateRejected(f"the zip has an unsafe path in it ({info.filename})")
        if parts[0] in SOURCE_UPDATE_KEEP or "__pycache__" in parts:
            continue
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            continue                        # symlink: never followed or written
        plan.append((rel, info))
    return plan


def _install_new_requirements(zf: zipfile.ZipFile, req_name: str, work: Path, status_callback) -> str:
    """pip-installs the release's requirements if they changed. Returns '' or a reason it failed."""
    new_text = zf.read(req_name).decode("utf-8", "replace")
    try:
        old_text = (RUN_DIR / "requirements.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        old_text = ""
    added = _requirement_lines(new_text) - _requirement_lines(old_text)
    if not added:
        return ""
    if status_callback:
        status_callback("Installing new packages for the update...")
    log_event(f"Source update: new requirements {sorted(added)} - running pip.")
    req_path = work / "requirements.txt"
    req_path.write_text(new_text, encoding="utf-8")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe" and (python.parent / "python.exe").exists():
        python = python.parent / "python.exe"     # pip wants a console interpreter
    try:
        result = subprocess.run([str(python), "-m", "pip", "install", "-r", str(req_path)],
                                capture_output=True, text=True, timeout=PIP_INSTALL_TIMEOUT, **kwargs)
    except Exception as exc:
        return f"pip could not be run ({exc})"
    if result.returncode == 0:
        log_event("Source update: packages installed.")
        return ""
    output = (result.stderr or "") + (result.stdout or "")
    log_event("Source update: pip failed:\n" + output[-4000:])
    if "externally-managed-environment" in output:
        return ("your Python won't let pip install packages into it (it is managed by the system). "
                "Run the app from a virtual environment, or install these yourself: "
                + ", ".join(sorted(added)))
    return ("pip could not install the new packages (" + ", ".join(sorted(added))
            + f"). Details are in {LOG_FILE}")


def install_source_update(manifest: dict, progress_callback=None,
                          status_callback=None) -> tuple[bool, str]:
    """Update the .py files to the release in `manifest`. Returns (ok, reason).

    Downloads the release's source zip, checks it is this app at that version,
    installs any new packages it needs, then writes its files over the old ones.
    Every file it replaces is copied to update_backup/ first, and if anything
    goes wrong part way the old files are put back. Settings are never touched."""
    ok, why = can_update_from_source()
    if not ok:
        return False, why[:1].upper() + why[1:]
    version = str(manifest.get("version") or "").strip()
    url = source_update_url(manifest)
    want_sha = str(manifest.get("source_sha256") or "").strip().lower()
    work = RUN_DIR / SOURCE_UPDATE_WORK_DIR
    try:
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"The app's folder can't be written to ({exc}). Your current version is untouched."
    part = work / "source.zip"
    done: list[tuple[Path, Path | None]] = []
    log_event(f"Source update: downloading {url}")
    try:
        error = ""
        for attempt in range(1, UPDATE_DOWNLOAD_ATTEMPTS + 1):
            try:
                _download_source_once(url, part, want_sha, progress_callback)
                error = ""
                break
            except _UpdateRejected as exc:
                error = str(exc)
                break
            except Exception as exc:
                error = str(exc) if isinstance(exc, _UpdateRetry) else \
                    f"the connection failed or was cut off (details are in {LOG_FILE})"
                log_event(f"Source update attempt {attempt}/{UPDATE_DOWNLOAD_ATTEMPTS} failed: {exc}")
                if attempt < UPDATE_DOWNLOAD_ATTEMPTS:
                    time.sleep(1.5 * attempt)
        if error:
            log_event(f"Source update: download failed: {error}")
            return False, f"The update could not be downloaded - {error}. Your current version is untouched."

        with zipfile.ZipFile(part) as zf:
            try:
                plan = _source_update_plan(zf, version)
            except _UpdateRejected as exc:
                log_event(f"Source update rejected: {exc}")
                return False, f"The update was not installed - {exc}. Your current version is untouched."

            req = next((info for rel, info in plan if rel == "requirements.txt"), None)
            if req is not None:
                failed = _install_new_requirements(zf, req.filename, work, status_callback)
                if failed:
                    return False, (f"The update was not installed - {failed}. "
                                   f"Your current version is untouched.")

            if status_callback:
                status_callback("Installing update...")
            backup = RUN_DIR / SOURCE_UPDATE_BACKUP_DIR
            shutil.rmtree(backup, ignore_errors=True)       # only the latest update's backup is kept
            backup = backup / f"version {APP_VERSION}"
            try:
                for rel, info in plan:
                    dest = RUN_DIR / rel
                    data = zf.read(info)
                    saved = None
                    if dest.exists():
                        if dest.is_file() and dest.read_bytes() == data:
                            continue                         # unchanged
                        saved = backup / rel
                        saved.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(dest, saved)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dest.with_name(dest.name + ".mounter-new")
                    tmp.write_bytes(data)
                    mode = (info.external_attr >> 16) & 0o777
                    if mode and os.name != "nt":
                        os.chmod(tmp, mode | 0o600)
                    _retry_os(lambda t=tmp, d=dest: os.replace(t, d))
                    done.append((dest, saved))
            except Exception as exc:
                log_event(f"Source update: writing files failed ({exc}) - putting the old ones back.")
                undo_failed = []
                for dest, saved in reversed(done):
                    try:
                        if saved is not None:
                            shutil.copy2(saved, dest)
                        else:
                            dest.unlink(missing_ok=True)
                    except OSError:
                        undo_failed.append(str(dest))
                if undo_failed:
                    return False, (f"The update failed part way ({exc}) and some files could not be put "
                                   f"back. Copies of your old files are in {backup}.")
                return False, f"The update could not be installed ({exc}). Your current version is untouched."
    finally:
        shutil.rmtree(work, ignore_errors=True)

    log_event(f"Source update: installed version {version} ({len(done)} file(s) changed). "
              f"Replaced files are saved in {SOURCE_UPDATE_BACKUP_DIR}/.")
    return True, ""


def relaunch_from_source() -> bool:
    """Start the updated .py app with the same Python this one runs on."""
    script = RUN_DIR / SOURCE_MAIN_SCRIPT
    kwargs = {"cwd": str(RUN_DIR), "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, str(script)], **kwargs)
        return True
    except Exception as exc:
        log_event(f"Could not restart after the update: {exc}")
        return False
