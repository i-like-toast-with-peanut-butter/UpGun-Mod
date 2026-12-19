"""
UpGun Launcher - friend-friendly mod launcher for UpGun (Steam AppID 1575870).

Features
  * Auto-detects UpGun's Binaries\\Win64 folder from the Steam libraries (or lets
    the user browse once; the choice is saved to config.json next to the exe).
  * Copies the bundled UE4SS base files (dwmapi.dll + ue4ss\\) into the game
    folder whenever they are missing.
  * Auto-syncs mods on startup and via "Sync / Update Mods" from
    https://github.com/i-like-toast-with-peanut-butter/UpGun-Mod (main branch):
    every top-level mod folder of the repo is extracted into ue4ss\\Mods\\.
    Existing mods.txt toggles are preserved; new mods are enabled (: 1).
  * Shows a toggle switch for every mod in ue4ss\\Mods\\ and keeps both
    mods.txt and the per-mod enabled.txt file in sync.
  * Scope badges: every mod declares who needs it in a tiny mod.json
    ({"scope": "server" | "client" | "both"}); a "-- @scope <value>" header
    comment in Scripts\\main.lua is also accepted as a fallback. Missing or
    invalid metadata shows "Unknown". The UI shows the badge next to each mod:
    Server (Host) / Client / Both / Unknown.
  * "Launch Modded" ensures dwmapi.dll is active (enables UE4SS) and launches
    steam://rungameid/1575870.
    "Launch Vanilla" renames dwmapi.dll to dwmapi.dll.disabled and launches
    the game through Steam without mods.
  * Self-update: on every start the launcher asks GitHub Releases for the newest
    release tag; if it is newer than this build it downloads UpGunLauncher.exe
    from the release, swaps it in place of the running exe and restarts itself.
    Clicking the version badge in the top-right corner checks manually.

See README.md for the PyInstaller build command.
"""

from __future__ import annotations

import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import requests
import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox

# ----------------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------------
APP_NAME = "UpGun Launcher"
APP_VERSION = "1.2.0"

STEAM_APP_ID = "1575870"
LAUNCH_URI = f"steam://rungameid/{STEAM_APP_ID}"
GAME_EXE_NAME = "UpGun-Win64-Shipping.exe"

GITHUB_OWNER = "i-like-toast-with-peanut-butter"
GITHUB_REPO = "UpGun-Mod"
GITHUB_BRANCH = "main"
SYNC_ZIP_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/archive/refs/heads/{GITHUB_BRANCH}.zip"

# Launcher self-update source (GitHub Releases of the same repository).
RELEASES_LATEST_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
LAUNCHER_ASSET_NAME = "UpGunLauncher.exe"

# Directories inside ue4ss\Mods that are libraries / support folders, not mods.
NON_MOD_DIRS = {"shared"}

# mods.txt entry: "ModName : 1" / "ModName : 0"
_MOD_ENTRY_RE = re.compile(r"^\s*([^;:][^:]*?)\s*:\s*([01])\s*$")

# ----------------------------------------------------------------------------
# Dark theme palette
# ----------------------------------------------------------------------------
COL_BG = "#0b0f14"
COL_CARD = "#131920"
COL_CARD_BORDER = "#222c38"
COL_ROW = "#1a222c"
COL_TEXT = "#e6edf3"
COL_MUTED = "#8b98a5"
COL_ACCENT = "#3b82f6"
COL_ACCENT_HOVER = "#2563eb"
COL_GREEN = "#238636"
COL_GREEN_HOVER = "#2ea043"
COL_SECONDARY = "#2b3542"
COL_SECONDARY_HOVER = "#394656"
COL_AMBER = "#9a6700"
COL_RED = "#b62324"
FONT = "Segoe UI"
MONO = "Consolas"


# ============================================================================
# Paths / config
# ============================================================================
def app_dir() -> Path:
    """Directory of the running executable (or of this script in dev mode)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """Directory holding bundled resources (PyInstaller _MEIPASS or app dir)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return app_dir()


def base_files_dir() -> Path:
    for candidate in (resource_dir() / "base_files", app_dir() / "base_files"):
        if candidate.is_dir():
            return candidate
    return resource_dir() / "base_files"


def config_path() -> Path:
    return app_dir() / "config.json"


def _fallback_config_path() -> Path | None:
    """Used only when config.json cannot be written next to the exe (e.g. read-only folder)."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if not base:
        return None
    return Path(base) / "UpGunLauncher" / "config.json"


def _read_config_file(path: Path) -> dict | None:
    # utf-8-sig transparently accepts files saved with or without a BOM (e.g. by Notepad).
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def load_config() -> dict:
    for path in (config_path(), _fallback_config_path()):
        if path is None:
            continue
        data = _read_config_file(path)
        if data is not None:
            return data
    return {}


def save_config(data: dict) -> None:
    targets = [config_path()]
    fallback = _fallback_config_path()
    if fallback is not None:
        targets.append(fallback)
    for path in targets:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            return
        except OSError:
            continue


# ============================================================================
# Game folder detection
# ============================================================================
def _candidate_game_dirs() -> list[Path]:
    """Return plausible ...\\UpGun\\Binaries\\Win64 folders from Steam libraries."""
    steam_roots: list[Path] = []

    # 1) Windows registry
    try:
        import winreg

        reg_keys = (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
        )
        for hive, key in reg_keys:
            try:
                with winreg.OpenKey(hive, key) as handle:
                    for value_name in ("SteamPath", "InstallPath"):
                        try:
                            value, _ = winreg.QueryValueEx(handle, value_name)
                            if value:
                                steam_roots.append(Path(value))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass

    # 2) Default locations
    for env_var in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_var)
        if base:
            steam_roots.append(Path(base) / "Steam")
    steam_roots.append(Path(r"C:\Program Files (x86)\Steam"))

    # 3) Steam libraries from libraryfolders.vdf
    libraries: list[Path] = []
    seen_roots: set[str] = set()
    for root in steam_roots:
        key = str(root).lower()
        if key in seen_roots or not root.is_dir():
            continue
        seen_roots.add(key)
        libraries.append(root)
        for vdf in (root / "steamapps" / "libraryfolders.vdf", root / "config" / "libraryfolders.vdf"):
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            found = re.findall(r'"path"\s+"([^"]+)"', text)
            if not found:
                found = re.findall(r'"\d+"\s+"([A-Za-z]:[^"]+)"', text)
            for lib in found:
                lib_path = Path(lib.replace("\\\\", "\\"))
                if lib_path.is_dir() and str(lib_path).lower() not in {str(p).lower() for p in libraries}:
                    libraries.append(lib_path)

    candidates: list[Path] = []
    for lib in libraries:
        candidates.extend(
            (
                lib / "steamapps" / "common" / "UpGun" / "UpGun" / "Binaries" / "Win64",
                lib / "steamapps" / "common" / "UpGun" / "Binaries" / "Win64",
                lib / "common" / "UpGun" / "UpGun" / "Binaries" / "Win64",
            )
        )
    return candidates


def is_valid_game_dir(path) -> bool:
    """Lenient check for an already-known folder (exe or UE4SS install present)."""
    if not path:
        return False
    p = Path(path)
    return p.is_dir() and ((p / GAME_EXE_NAME).is_file() or (p / "ue4ss").is_dir())


def is_game_dir_strict(path) -> bool:
    p = Path(path)
    return p.is_dir() and (p / GAME_EXE_NAME).is_file()


def detect_game_dir() -> Path | None:
    for candidate in _candidate_game_dirs():
        if is_game_dir_strict(candidate):
            return candidate
    for candidate in _candidate_game_dirs():
        if is_valid_game_dir(candidate):
            return candidate
    return None


# ============================================================================
# Base files (dwmapi.dll + ue4ss) and dwmapi.dll state
# ============================================================================
def copy_missing_tree(src: Path, dst: Path) -> list[str]:
    """Copy files from src into dst, creating folders, never overwriting existing files."""
    copied: list[str] = []
    if not src.is_dir():
        return copied
    dst.mkdir(parents=True, exist_ok=True)
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target_root = dst if rel == "." else dst / rel
        target_root.mkdir(parents=True, exist_ok=True)
        for name in files:
            source_file = Path(root) / name
            target_file = target_root / name
            if not target_file.exists():
                shutil.copy2(source_file, target_file)
                copied.append(str(target_file))
    return copied


def ensure_base_files(game_dir) -> list[str]:
    """Install bundled dwmapi.dll and ue4ss\\ into game_dir if missing. Returns copied paths."""
    game = Path(game_dir)
    base = base_files_dir()
    copied: list[str] = []

    ue4ss_src = base / "ue4ss"
    if ue4ss_src.is_dir():
        copied.extend(copy_missing_tree(ue4ss_src, game / "ue4ss"))

    dwm_active = game / "dwmapi.dll"
    dwm_disabled = game / "dwmapi.dll.disabled"
    dwm_src = base / "dwmapi.dll"
    # Treat a renamed dwmapi.dll.disabled as "present" so we don't fight vanilla mode.
    if not dwm_active.exists() and not dwm_disabled.exists() and dwm_src.is_file():
        shutil.copy2(dwm_src, dwm_active)
        copied.append(str(dwm_active))

    return copied


def dwmapi_state(game_dir) -> str:
    game = Path(game_dir)
    if (game / "dwmapi.dll").is_file():
        return "active"
    if (game / "dwmapi.dll.disabled").is_file():
        return "disabled"
    return "missing"


def set_dwmapi_active(game_dir) -> bool:
    """Make sure dwmapi.dll is active (renames .disabled back or restores from base_files)."""
    game = Path(game_dir)
    active = game / "dwmapi.dll"
    disabled = game / "dwmapi.dll.disabled"

    if active.is_file():
        if disabled.exists():
            try:
                disabled.unlink()
            except OSError:
                pass
        return True

    if disabled.is_file():
        os.replace(disabled, active)
        return active.is_file()

    source = base_files_dir() / "dwmapi.dll"
    if source.is_file():
        shutil.copy2(source, active)
        return active.is_file()
    return False


def set_dwmapi_disabled(game_dir) -> bool:
    """Rename dwmapi.dll to dwmapi.dll.disabled (vanilla launch)."""
    game = Path(game_dir)
    active = game / "dwmapi.dll"
    disabled = game / "dwmapi.dll.disabled"

    if active.is_file():
        if disabled.exists():
            try:
                disabled.unlink()
            except OSError:
                pass
        os.replace(active, disabled)
    return not active.exists()


def launch_steam_game() -> None:
    uri = LAUNCH_URI
    if sys.platform == "win32":
        os.startfile(uri)  # type: ignore[attr-defined]
    else:
        webbrowser.open(uri)


# ============================================================================
# mods.txt / enabled.txt handling
# ============================================================================
def mods_dir_of(game_dir) -> Path:
    return Path(game_dir) / "ue4ss" / "Mods"


def mods_txt_path(game_dir) -> Path:
    return mods_dir_of(game_dir) / "mods.txt"


def read_mods_txt(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []


def parse_mod_entries(lines: list[str]) -> dict[str, int]:
    entries: dict[str, int] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        match = _MOD_ENTRY_RE.match(line)
        if match:
            entries[match.group(1).strip()] = int(match.group(2))
    return entries


def _write_mods_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))


def set_mods_txt_toggle(path: Path, name: str, enabled: bool) -> None:
    """Set `name : 1/0` in mods.txt, preserving comments, order and all other entries."""
    value = 1 if enabled else 0
    lines = read_mods_txt(path)
    new_lines: list[str] = []
    found = False
    name_lower = name.lower()

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith(";"):
            match = _MOD_ENTRY_RE.match(line)
            if match and match.group(1).strip().lower() == name_lower:
                new_lines.append(f"{name} : {value}")
                found = True
                continue
        new_lines.append(line)

    if not found:
        # Insert above the built-in keybinds block (new mods load before it),
        # otherwise after the last non-empty line.
        insert_at = None
        for i, line in enumerate(new_lines):
            low = line.strip().lower()
            if low.startswith("; built-in keybinds") or low.startswith("keybinds :") or low.startswith("keybinds:"):
                insert_at = i
                break
        if insert_at is None:
            insert_at = len(new_lines)
            while insert_at > 0 and not new_lines[insert_at - 1].strip():
                insert_at -= 1
        new_lines.insert(insert_at, f"{name} : {value}")

    _write_mods_lines(path, new_lines)


def set_enabled_marker(mod_dir: Path, enabled: bool) -> None:
    """Create or remove the per-mod enabled.txt file used by UE4SS."""
    marker = Path(mod_dir) / "enabled.txt"
    if enabled:
        if not marker.exists():
            marker.write_bytes(b"")
    else:
        try:
            if marker.exists():
                marker.unlink()
        except OSError:
            pass


def set_mod_state(game_dir, name: str, enabled: bool) -> None:
    """Enable/disable a mod in both mods.txt and <mod>\\enabled.txt."""
    set_mods_txt_toggle(mods_txt_path(game_dir), name, enabled)
    set_enabled_marker(mods_dir_of(game_dir) / name, enabled)


# ============================================================================
# Mod metadata: network scope (who needs the mod enabled)
# ============================================================================
SCOPE_SERVER = "server"
SCOPE_CLIENT = "client"
SCOPE_BOTH = "both"
SCOPE_UNKNOWN = "unknown"

SCOPE_LABELS = {
    SCOPE_SERVER: "Server (Host)",
    SCOPE_CLIENT: "Client",
    SCOPE_BOTH: "Both",
    SCOPE_UNKNOWN: "Unknown",
}

# Accepted spellings in mod.json / Lua header (case-insensitive).
_SCOPE_ALIASES = {
    "server": SCOPE_SERVER,
    "host": SCOPE_SERVER,
    "server (host)": SCOPE_SERVER,
    "host/server": SCOPE_SERVER,
    "client": SCOPE_CLIENT,
    "client only": SCOPE_CLIENT,
    "both": SCOPE_BOTH,
    "everyone": SCOPE_BOTH,
    "all": SCOPE_BOTH,
    "unknown": SCOPE_UNKNOWN,
}

# Secondary fallback when a mod has no mod.json: "-- @scope server" in main.lua
_SCOPE_LUA_RE = re.compile(r"^\s*--\s*@scope\s*:?\s*(.+?)\s*$", re.IGNORECASE)


class ModInfo(NamedTuple):
    name: str
    enabled: bool
    scope: str  # SCOPE_SERVER | SCOPE_CLIENT | SCOPE_BOTH | SCOPE_UNKNOWN


def normalize_scope(value) -> str:
    if value is None:
        return SCOPE_UNKNOWN
    text = re.sub(r"\s+", " ", str(value).strip().lower())
    return _SCOPE_ALIASES.get(text, SCOPE_UNKNOWN)


def scope_label(scope: str) -> str:
    return SCOPE_LABELS.get(scope, SCOPE_LABELS[SCOPE_UNKNOWN])


def scope_badge_color(scope: str) -> str:
    return {
        SCOPE_SERVER: COL_AMBER,
        SCOPE_CLIENT: COL_ACCENT,
        SCOPE_BOTH: COL_GREEN,
    }.get(scope, COL_SECONDARY)


def read_mod_scope(mod_dir) -> str:
    """Network scope declared by a mod folder.

    1. <mod>\\mod.json  ->  {"scope": "server" | "client" | "both"}
    2. fallback: a "-- @scope <value>" comment within the first 40 lines of Scripts\\main.lua
    3. otherwise "unknown"
    """
    folder = Path(mod_dir)

    meta_file = folder / "mod.json"
    if meta_file.is_file():
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            scope = normalize_scope(data.get("scope"))
            if scope != SCOPE_UNKNOWN:
                return scope

    lua_file = folder / "Scripts" / "main.lua"
    if lua_file.is_file():
        try:
            with open(lua_file, "r", encoding="utf-8-sig", errors="replace") as fh:
                for index, line in enumerate(fh):
                    if index >= 40:
                        break
                    match = _SCOPE_LUA_RE.match(line)
                    if match:
                        scope = normalize_scope(match.group(1))
                        if scope != SCOPE_UNKNOWN:
                            return scope
        except OSError:
            pass

    return SCOPE_UNKNOWN


def list_mods(game_dir) -> list[ModInfo]:
    """Return a ModInfo(name, enabled, scope) for every mod folder in ue4ss\\Mods."""
    mods_dir = mods_dir_of(game_dir)
    if not mods_dir.is_dir():
        return []

    entries = {k.lower(): v for k, v in parse_mod_entries(read_mods_txt(mods_txt_path(game_dir))).items()}
    result: list[ModInfo] = []
    folders = sorted((p for p in mods_dir.iterdir() if p.is_dir()), key=lambda p: p.name.lower())
    for folder in folders:
        name = folder.name
        if name.lower() in NON_MOD_DIRS or name.startswith("."):
            continue
        has_marker = (folder / "enabled.txt").is_file()
        listed = name.lower() in entries
        # UE4SS starts a mod if mods.txt says ": 1" OR the mod folder has enabled.txt.
        if listed:
            enabled = entries[name.lower()] == 1 or has_marker
        else:
            enabled = has_marker
        result.append(ModInfo(name=name, enabled=enabled, scope=read_mod_scope(folder)))
    return result


def mod_state_hint(enabled: bool) -> str:
    if enabled:
        return "Enabled  ·  mods.txt : 1  +  enabled.txt"
    return "Disabled  ·  mods.txt : 0  ·  no enabled.txt"


# ============================================================================
# GitHub sync
# ============================================================================
def _safe_extract_zip(zf: zipfile.ZipFile, dest: Path) -> None:
    dest = dest.resolve()
    for info in zf.infolist():
        name = info.filename
        if not name or name.startswith(("/", "\\")) or ":" in name:
            continue
        parts = Path(name).parts
        if any(part == ".." for part in parts):
            continue
        target = (dest / name).resolve()
        try:
            if os.path.commonpath([str(dest), str(target)]) != str(dest):
                continue
        except ValueError:
            continue
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _is_mod_folder(path: Path) -> bool:
    if not path.is_dir():
        return False
    if path.name.startswith((".", "__MACOSX")):
        return False
    return (
        (path / "Scripts").is_dir()
        or (path / "enabled.txt").is_file()
        or (path / "dlls").is_dir()
        or (path / "load_order.txt").is_file()
    )


def _apply_repo_zip(game_dir, zip_bytes: bytes, log=print) -> dict:
    """Extract every mod folder from a GitHub repo archive into ue4ss\\Mods."""
    mods_dir = mods_dir_of(game_dir)
    mods_dir.mkdir(parents=True, exist_ok=True)
    mods_txt = mods_txt_path(game_dir)

    tmp = Path(tempfile.mkdtemp(prefix="upgun_sync_"))
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            _safe_extract_zip(zf, tmp)

        top_dirs = [p for p in tmp.iterdir() if p.is_dir() and not p.name.startswith(".")]
        top_files = [p for p in tmp.iterdir() if p.is_file()]
        root = top_dirs[0] if (len(top_dirs) == 1 and not top_files) else tmp

        candidates = sorted((p for p in root.iterdir() if _is_mod_folder(p)), key=lambda p: p.name.lower())
        if not candidates:
            raise RuntimeError("No mods were found in the repository archive.")

        summary = {"synced": [], "new": [], "updated": []}

        for src_dir in candidates:
            name = src_dir.name
            target = mods_dir / name
            entries_before = {
                k.lower(): v for k, v in parse_mod_entries(read_mods_txt(mods_txt)).items()
            }
            listed_before = name.lower() in entries_before
            folder_before = target.exists()
            marker_before = (target / "enabled.txt").is_file() if target.is_dir() else False

            # Replace the mod folder with the freshly downloaded copy.
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            shutil.copytree(src_dir, target)
            scope_tag = scope_label(read_mod_scope(target))

            if listed_before:
                # Existing mod listed in mods.txt -> keep the user's toggle.
                enabled = entries_before[name.lower()] == 1
                set_enabled_marker(target, enabled)
                summary["updated"].append(name)
                log(f"Updated {name} [{scope_tag}] (kept {'enabled' if enabled else 'disabled'})")
            elif folder_before:
                # Existing folder without a mods.txt entry: its effective state was
                # determined by enabled.txt. Keep that state and record it in mods.txt.
                enabled = marker_before
                set_mods_txt_toggle(mods_txt, name, enabled)
                set_enabled_marker(target, enabled)
                summary["updated"].append(name)
                log(f"Updated {name} [{scope_tag}] (kept {'enabled' if enabled else 'disabled'})")
            else:
                # Brand-new mod -> enable by default (mods.txt : 1 + enabled.txt).
                set_mods_txt_toggle(mods_txt, name, True)
                set_enabled_marker(target, True)
                summary["new"].append(name)
                log(f"Installed new mod '{name}' [{scope_tag}] and enabled it (mods.txt : 1 + enabled.txt)")

            summary["synced"].append(name)

        return summary
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sync_mods(game_dir, log=print) -> dict:
    """Download the mods repository from GitHub and install/update every mod."""
    log(f"Downloading {GITHUB_OWNER}/{GITHUB_REPO} ({GITHUB_BRANCH}) from GitHub…")
    headers = {
        "User-Agent": f"UpGunLauncher/{APP_VERSION}",
        "Cache-Control": "no-cache",
    }
    response = requests.get(SYNC_ZIP_URL, headers=headers, timeout=(15, 90))
    response.raise_for_status()
    return _apply_repo_zip(game_dir, response.content, log=log)


# ============================================================================
# Launcher self-update (GitHub Releases)
# ============================================================================
def parse_version(text) -> tuple[int, ...]:
    """'v1.2.0' / '1.2.0' -> (1, 2, 0)."""
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in numbers[:4]) if numbers else (0,)


def current_launcher_version() -> str:
    """Version of this build.

    UPGUN_LAUNCHER_FAKE_VERSION is a test hook (used to simulate an outdated
    installation when verifying the self-update); it is never set for users.
    """
    return os.environ.get("UPGUN_LAUNCHER_FAKE_VERSION") or APP_VERSION


def is_newer_version(candidate, current) -> bool:
    a, b = list(parse_version(candidate)), list(parse_version(current))
    while len(a) < len(b):
        a.append(0)
    while len(b) < len(a):
        b.append(0)
    return tuple(a) > tuple(b)


def fetch_latest_launcher_tag(timeout: float = 12.0) -> str | None:
    """Return the newest published release tag (e.g. 'v1.1.0') from GitHub Releases."""
    headers = {"User-Agent": f"UpGunLauncher/{APP_VERSION}", "Cache-Control": "no-cache"}
    resp = requests.get(RELEASES_LATEST_URL, headers=headers, timeout=timeout, allow_redirects=False)
    location = resp.headers.get("Location", "")
    if resp.status_code not in (301, 302, 303, 307, 308) or not location:
        if resp.status_code == 200:
            location = resp.url
        else:
            raise RuntimeError(f"GitHub Releases returned HTTP {resp.status_code}")
    match = re.search(r"/releases/tag/([^/?#]+)", location)
    return match.group(1) if match else None


def launcher_asset_url(tag: str) -> str:
    return f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/{tag}/{LAUNCHER_ASSET_NAME}"


def download_launcher_asset(tag: str, dest: Path, log=print) -> Path:
    """Download the UpGunLauncher.exe release asset for `tag` to `dest` and sanity-check it."""
    url = launcher_asset_url(tag)
    headers = {"User-Agent": f"UpGunLauncher/{APP_VERSION}"}
    log(f"Downloading launcher update {tag} from GitHub…")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, headers=headers, timeout=(15, 300), stream=True) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if chunk:
                    fh.write(chunk)
    size = dest.stat().st_size
    with open(dest, "rb") as fh:
        magic = fh.read(2)
    if size < 5 * 1024 * 1024 or magic != b"MZ":
        try:
            dest.unlink()
        except OSError:
            pass
        raise RuntimeError(f"Downloaded file does not look like UpGunLauncher.exe ({size} bytes)")
    log(f"Launcher update downloaded ({size / 1048576:.1f} MB).")
    return dest


def install_launcher_update(new_exe: Path, log=print) -> bool:
    """Swap the downloaded exe in place of the running one.

    Windows lets a process rename its own running exe (but not overwrite it), so:
    stage a copy next to the exe -> rename running exe to .old -> move the staged
    copy to the original name. Returns True when the new exe is in place; the
    caller should then start it and exit.
    """
    if not getattr(sys, "frozen", False):
        log("Running from source (not the packaged exe) — self-replace skipped.")
        return False

    current = Path(sys.executable).resolve()
    old = current.with_name(current.name + ".old")
    staged = current.with_name(current.name + ".new")
    try:
        if old.exists():
            old.unlink()
    except OSError:
        pass
    try:
        if staged.exists():
            staged.unlink()
        shutil.copyfile(new_exe, staged)   # same drive/folder as the exe -> atomic replace
        os.replace(current, old)           # rename the running exe
        try:
            os.replace(staged, current)    # put the new exe in its place
        except Exception:
            os.replace(old, current)       # roll back
            raise
    except Exception as exc:
        log(f"Could not replace the launcher exe: {exc}")
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
        return False
    return True


def launch_new_launcher(exe_path: Path) -> None:
    """Start the freshly installed launcher with a clean environment.

    PyInstaller's onefile bootloader passes its _MEI extraction directory to child
    processes through _MEIPASS2 / _PYI_* environment variables. If the new launcher
    inherited them it would run from the OLD temp directory and keep it locked, so
    the old bootloader could not clean up (it would show "Failed to remove temporary
    directory" and keep the .old exe locked). Strip them so the new exe boots fresh.
    Also strips the update-test override.
    """
    env = dict(os.environ)
    env.pop("UPGUN_LAUNCHER_FAKE_VERSION", None)
    for key in list(env):
        upper = key.upper()
        if upper.startswith("_PYI_") or upper.startswith("_MEIPASS"):
            env.pop(key, None)
    subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent), env=env, close_fds=True)


# ============================================================================
# GUI
# ============================================================================
class LauncherApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.game_dir: Path | None = None
        self._game_source = ""
        self._syncing = False
        self._mod_rows: dict[str, dict] = {}
        self._ui_queue: queue.Queue = queue.Queue()
        self._path_wrap = 760
        self._running_version = current_launcher_version()
        self._update_available_tag: str | None = None
        self._updating_launcher = False
        self._old_cleanup_attempts = 0

        self.title(f"{APP_NAME} {self._running_version}")
        self.configure(fg_color=COL_BG)
        self._apply_adaptive_geometry()

        try:
            self.iconbitmap(str(resource_dir() / "icon.ico"))
        except Exception:
            pass

        self._build_ui()
        self.bind("<Configure>", self._on_resize)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.after(120, self._drain_queue)
        self.after(200, self._startup)
        self.after(1500, self._cleanup_old_launcher)

    def _apply_adaptive_geometry(self) -> None:
        """Pick a comfortable default size that always fits the current screen (DPI aware)."""
        width, height = 900, 800
        x = y = None
        try:
            self.update_idletasks()
            # Tk reports the screen in the same units customtkinter uses for geometry()
            # (virtualised logical pixels at the current display scaling), so use directly.
            screen_w = int(self.winfo_screenwidth())
            screen_h = int(self.winfo_screenheight())
            width = max(760, min(width, screen_w - 60))
            height = max(700, min(height, screen_h - 96))
            # Explicit position so the window never cascades partly off-screen.
            x = max(0, (screen_w - width) // 2)
            y = max(0, (screen_h - height) // 3)
        except Exception:
            pass
        if x is None:
            self.geometry(f"{width}x{height}")
        else:
            self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(min(800, width), min(700, height))

    # ------------------------------------------------------------------ UI ---
    def _build_ui(self) -> None:
        root = ctk.CTkFrame(self, fg_color=COL_BG, corner_radius=0)
        root.grid(row=0, column=0, sticky="nsew")
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(3, weight=1)  # mods card expands

        # ---------------- Header ----------------
        header = ctk.CTkFrame(root, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 4))
        header.grid_columnconfigure(0, weight=1)

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_box, text="UpGun Launcher", font=(FONT, 28, "bold"), text_color=COL_TEXT, anchor="w"
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_box,
            text="Mod manager & auto-updater for UpGun  ·  Steam AppID 1575870",
            font=(FONT, 12),
            text_color=COL_MUTED,
            anchor="w",
        ).pack(anchor="w")

        # Version badge doubles as "check for launcher updates" / "update now" button.
        self.version_btn = ctk.CTkButton(
            header,
            text=f"v{self._running_version}",
            command=self._on_version_clicked,
            font=(FONT, 11, "bold"),
            text_color=COL_MUTED,
            fg_color=COL_ROW,
            hover_color=COL_SECONDARY,
            width=64,
            height=26,
            corner_radius=10,
        )
        self.version_btn.grid(row=0, column=1, sticky="ne")

        # ---------------- Game folder card ----------------
        game_card = self._make_card(root)
        game_card.grid(row=1, column=0, sticky="ew", padx=18, pady=(10, 0))
        game_card.grid_columnconfigure(0, weight=1)

        game_head = ctk.CTkFrame(game_card, fg_color="transparent")
        game_head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        game_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            game_head, text="GAME FOLDER", font=(FONT, 11, "bold"), text_color=COL_MUTED
        ).grid(row=0, column=0, sticky="w")
        self.game_pill = ctk.CTkLabel(
            game_head, text="Searching…", font=(FONT, 11, "bold"), text_color="#ffffff",
            fg_color=COL_SECONDARY, corner_radius=10, padx=10, pady=2
        )
        self.game_pill.grid(row=0, column=1, sticky="e")

        self.path_label = ctk.CTkLabel(
            game_card,
            text="Looking for UpGun…",
            font=(MONO, 11),
            text_color=COL_TEXT,
            anchor="w",
            justify="left",
            wraplength=self._path_wrap,
        )
        self.path_label.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 6))

        game_foot = ctk.CTkFrame(game_card, fg_color="transparent")
        game_foot.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 12))
        game_foot.grid_columnconfigure(0, weight=1)
        self.base_label = ctk.CTkLabel(
            game_foot,
            text="Base files (dwmapi.dll + ue4ss): checked automatically",
            font=(FONT, 11),
            text_color=COL_MUTED,
            anchor="w",
            justify="left",
        )
        self.base_label.grid(row=0, column=0, sticky="w")
        self.detect_btn = self._make_button(
            game_foot, "Auto-detect", self._autodetect, width=108, height=32, font_size=12,
            fg_color=COL_SECONDARY, hover_color=COL_SECONDARY_HOVER,
        )
        self.detect_btn.grid(row=0, column=1, padx=(8, 0))
        self.browse_btn = self._make_button(
            game_foot, "Browse…", self._browse, width=100, height=32, font_size=12,
            fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
        )
        self.browse_btn.grid(row=0, column=2, padx=(8, 0))

        # ---------------- Launch card ----------------
        launch_card = self._make_card(root)
        launch_card.grid(row=2, column=0, sticky="ew", padx=18, pady=(10, 0))
        launch_card.grid_columnconfigure(0, weight=1)
        launch_card.grid_columnconfigure(1, weight=1)

        launch_head = ctk.CTkFrame(launch_card, fg_color="transparent")
        launch_head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(12, 8))
        launch_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            launch_head, text="LAUNCH", font=(FONT, 11, "bold"), text_color=COL_MUTED
        ).grid(row=0, column=0, sticky="w")
        self.dwm_pill = ctk.CTkLabel(
            launch_head, text="dwmapi.dll: checking…", font=(FONT, 11, "bold"), text_color="#ffffff",
            fg_color=COL_SECONDARY, corner_radius=10, padx=10, pady=2
        )
        self.dwm_pill.grid(row=0, column=1, sticky="e")

        self.modded_btn = self._make_button(
            launch_card, "▶   Launch Modded", self._launch_modded, height=48, font_size=16,
            fg_color=COL_GREEN, hover_color=COL_GREEN_HOVER,
        )
        self.modded_btn.grid(row=1, column=0, sticky="ew", padx=(16, 6))
        self.vanilla_btn = self._make_button(
            launch_card, "Launch Vanilla", self._launch_vanilla, height=48, font_size=14,
            fg_color=COL_SECONDARY, hover_color=COL_SECONDARY_HOVER,
        )
        self.vanilla_btn.grid(row=1, column=1, sticky="ew", padx=(6, 16))

        self.launch_hint = ctk.CTkLabel(
            launch_card,
            text="Modded keeps dwmapi.dll active so UE4SS and your mods load.  Vanilla renames it to "
                 "dwmapi.dll.disabled and launches the game clean via Steam.",
            font=(FONT, 11),
            text_color=COL_MUTED,
            anchor="w",
            justify="left",
            wraplength=800,
        )
        self.launch_hint.grid(row=2, column=0, columnspan=2, sticky="ew", padx=16, pady=(8, 12))

        # ---------------- Mods card ----------------
        mods_card = self._make_card(root)
        mods_card.grid(row=3, column=0, sticky="nsew", padx=18, pady=(10, 0))
        mods_card.grid_columnconfigure(0, weight=1)
        mods_card.grid_rowconfigure(2, weight=1)

        mods_head = ctk.CTkFrame(mods_card, fg_color="transparent")
        mods_head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        mods_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            mods_head, text="MODS", font=(FONT, 11, "bold"), text_color=COL_MUTED
        ).grid(row=0, column=0, sticky="w")
        self.sync_status = ctk.CTkLabel(
            mods_head, text="Not synced yet", font=(FONT, 11), text_color=COL_MUTED
        )
        self.sync_status.grid(row=0, column=1, padx=(8, 10), sticky="e")
        self.sync_btn = self._make_button(
            mods_head, "Sync / Update Mods", self._on_sync_clicked, width=168, height=34, font_size=12,
            fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
        )
        self.sync_btn.grid(row=0, column=2, sticky="e")

        # Scope legend: explains the badge shown next to every mod name.
        self.scope_hint = ctk.CTkLabel(
            mods_card,
            text="Scope badge = who needs the mod enabled:   Server (Host) = lobby host only   ·   "
                 "Client = every player   ·   Both = everyone",
            font=(FONT, 11),
            text_color=COL_MUTED,
            anchor="w",
            justify="left",
        )
        self.scope_hint.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 8))

        self.mods_scroll = ctk.CTkScrollableFrame(
            mods_card, fg_color=COL_BG, corner_radius=10, border_width=1, border_color=COL_CARD_BORDER
        )
        self.mods_scroll.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.mods_scroll.grid_columnconfigure(0, weight=1)

        # ---------------- Activity log ----------------
        log_card = self._make_card(root)
        log_card.grid(row=4, column=0, sticky="ew", padx=18, pady=(10, 14))
        log_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            log_card, text="ACTIVITY", font=(FONT, 11, "bold"), text_color=COL_MUTED, anchor="w"
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(10, 4))
        self.log_box = ctk.CTkTextbox(
            log_card, height=76, fg_color=COL_BG, text_color=COL_MUTED, font=(MONO, 11),
            corner_radius=8, border_width=1, border_color=COL_CARD_BORDER, wrap="word",
        )
        self.log_box.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
        self.log_box.configure(state="disabled")

    def _make_card(self, parent) -> ctk.CTkFrame:
        return ctk.CTkFrame(parent, fg_color=COL_CARD, corner_radius=14, border_width=1, border_color=COL_CARD_BORDER)

    def _make_button(self, parent, text, command, height=36, font_size=13, width=None,
                     fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER, text_color="#ffffff") -> ctk.CTkButton:
        kwargs = dict(
            text=text,
            command=command,
            height=height,
            corner_radius=9,
            font=(FONT, font_size, "bold"),
            fg_color=fg_color,
            hover_color=hover_color,
            text_color=text_color,
        )
        if width is not None:
            kwargs["width"] = width
        return ctk.CTkButton(parent, **kwargs)

    def _on_resize(self, event) -> None:
        if event.widget is not self:
            return
        wrap = max(360, event.width - 110)
        if abs(wrap - self._path_wrap) > 12:
            self._path_wrap = wrap
            try:
                self.path_label.configure(wraplength=wrap)
                self.launch_hint.configure(wraplength=wrap)
            except Exception:
                pass

    # ---------------------------------------------------------- logging ---
    def log(self, message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}\n"
        try:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            # Keep the log bounded.
            content = self.log_box.get("1.0", "end")
            lines = content.splitlines()
            if len(lines) > 400:
                self.log_box.delete("1.0", f"{len(lines) - 350}.0")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        except Exception:
            pass

    # --------------------------------------------------- thread -> UI bridge
    def _post(self, fn, *args) -> None:
        self._ui_queue.put((fn, args))

    def _drain_queue(self) -> None:
        try:
            while True:
                fn, args = self._ui_queue.get_nowait()
                try:
                    fn(*args)
                except Exception as exc:  # never let a UI callback kill the pump
                    print("UI callback error:", exc)
        except queue.Empty:
            pass
        self.after(80, self._drain_queue)

    # -------------------------------------------------- launcher self-update ---
    def _cleanup_old_launcher(self) -> None:
        """Remove UpGunLauncher.exe.old left behind by a self-update (retry briefly while old process exits)."""
        if not getattr(sys, "frozen", False):
            return
        try:
            old = Path(sys.executable).resolve().with_name(Path(sys.executable).resolve().name + ".old")
            if old.exists():
                old.unlink()
        except OSError:
            self._old_cleanup_attempts += 1
            if self._old_cleanup_attempts <= 4:
                self.after(1500, self._cleanup_old_launcher)

    def _on_version_clicked(self) -> None:
        if self._updating_launcher:
            return
        if self._update_available_tag:
            self._start_launcher_update_download(self._update_available_tag)
        else:
            self.log(f"Checking for launcher updates (current: v{self._running_version})…")
            self._check_launcher_update(manual=True)

    def _check_launcher_update(self, manual: bool = False) -> None:
        def worker() -> None:
            try:
                tag = fetch_latest_launcher_tag()
                newer = bool(tag) and is_newer_version(tag, self._running_version)
                self._post(self._on_update_check_done, tag, newer, manual, None)
            except Exception as exc:
                self._post(self._on_update_check_done, None, False, manual, exc)

        threading.Thread(target=worker, daemon=True, name="launcher-update-check").start()

    def _on_update_check_done(self, tag, newer, manual, error) -> None:
        if error is not None:
            if manual:
                self.log(f"Update check failed: {error}")
            return
        if newer:
            self._update_available_tag = tag
            self.log(f"Launcher update available: v{self._running_version} -> {tag}")
            # Automatic: download the new exe, swap it in and restart.
            self._start_launcher_update_download(tag)
        elif manual:
            self.log(f"Launcher is up to date (v{self._running_version}).")

    def _start_launcher_update_download(self, tag: str) -> None:
        if self._updating_launcher:
            return
        self._updating_launcher = True
        self.version_btn.configure(
            state="disabled", text=f"Updating → {tag}…", width=140,
            fg_color=COL_AMBER, text_color="#ffffff",
        )

        def worker() -> None:
            dest = Path(tempfile.gettempdir()) / f"UpGunLauncher-{tag}.exe"
            try:
                download_launcher_asset(tag, dest, log=lambda m: self._post(self.log, m))
                self._post(self._apply_launcher_update, dest, tag, None)
            except Exception as exc:
                self._post(self._apply_launcher_update, None, tag, exc)

        threading.Thread(target=worker, daemon=True, name="launcher-update-download").start()

    def _reset_update_button(self, tag: str) -> None:
        self.version_btn.configure(
            state="normal", text=f"Update → {tag}", width=120,
            fg_color=COL_AMBER, hover_color="#7d5300", text_color="#ffffff",
        )

    def _apply_launcher_update(self, downloaded, tag, error) -> None:
        if error is not None:
            self._updating_launcher = False
            self.log(f"Launcher update failed: {error}")
            self.log(f"Click the update button to retry, or download it from {RELEASES_PAGE_URL}")
            self._reset_update_button(tag)
            return

        if not install_launcher_update(downloaded, log=self.log):
            self._updating_launcher = False
            self.log(f"Automatic install was not possible — download the new version from {RELEASES_PAGE_URL}")
            self._reset_update_button(tag)
            return

        current = Path(sys.executable).resolve()
        self.log(f"Launcher updated to {tag} — restarting the new version…")
        try:
            downloaded.unlink()
        except OSError:
            pass
        try:
            launch_new_launcher(current)
        except Exception as exc:
            self._updating_launcher = False
            self.log(f"Could not start the updated launcher automatically: {exc}")
            self._reset_update_button(tag)
            return
        self.after(350, self.destroy)

    # ------------------------------------------------------------ startup ---
    def _startup(self) -> None:
        # Check for a newer launcher release in the background (auto-installs + restarts).
        self._check_launcher_update(manual=False)

        cfg = load_config()
        saved = cfg.get("game_dir")
        resolved: Path | None = None

        if saved and is_valid_game_dir(saved):
            resolved = Path(saved)
            self._game_source = "config.json"
            self.log(f"Using saved game folder from config.json: {resolved}")
        else:
            detected = detect_game_dir()
            if detected:
                resolved = detected
                self._game_source = "auto-detected"
                self.log(f"Auto-detected UpGun folder: {resolved}")
                save_config({"game_dir": str(resolved)})
                self.log("Saved the detected path to config.json")
            else:
                self.log("UpGun folder not found automatically. Click Browse… and pick "
                         r"...\steamapps\common\UpGun\UpGun\Binaries\Win64.")

        if resolved is None:
            self._update_game_ui()
            self._refresh_mods_list()
            self._refresh_dwmapi()
            self._refresh_base_label()
            self.sync_status.configure(text="Waiting for game folder", text_color=COL_MUTED)
            return

        self.game_dir = resolved
        self._update_game_ui()
        self._prepare_game_dir()

    def _prepare_game_dir(self) -> None:
        """Install base files if missing, refresh UI, and auto-sync mods."""
        try:
            copied = ensure_base_files(self.game_dir)
            if copied:
                self.log(f"Copied {len(copied)} missing base file(s) (dwmapi.dll / ue4ss) into the UpGun folder.")
            else:
                self.log("Base files OK (dwmapi.dll + ue4ss already present).")
        except Exception as exc:
            self.log(f"Could not install base files: {exc}")

        self._refresh_base_label()
        self._refresh_dwmapi()
        self._refresh_mods_list()
        self._start_sync(reason="startup")

    # ------------------------------------------------------ UI refresh ---
    def _update_game_ui(self) -> None:
        if self.game_dir:
            self.path_label.configure(text=str(self.game_dir), text_color=COL_TEXT)
            if self._game_source == "config.json":
                self.game_pill.configure(text="Saved (config.json)", fg_color=COL_GREEN)
            else:
                self.game_pill.configure(text="Auto-detected", fg_color=COL_GREEN)
        else:
            self.path_label.configure(
                text="UpGun not found — click Browse… and select ...\\UpGun\\UpGun\\Binaries\\Win64",
                text_color=COL_MUTED,
            )
            self.game_pill.configure(text="Not found", fg_color=COL_RED)

    def _refresh_base_label(self) -> None:
        if not self.game_dir:
            self.base_label.configure(
                text="Base files (dwmapi.dll + ue4ss): will be copied once the folder is set",
                text_color=COL_MUTED,
            )
            return
        game = self.game_dir
        has_ue4ss = (game / "ue4ss" / "UE4SS.dll").is_file()
        has_dwm = (game / "dwmapi.dll").is_file() or (game / "dwmapi.dll.disabled").is_file()
        if has_ue4ss and has_dwm:
            self.base_label.configure(text="Base files installed  ·  dwmapi.dll + ue4ss ready", text_color=COL_MUTED)
        else:
            self.base_label.configure(text="Base files incomplete — they are restored automatically on launch",
                                      text_color="#d29922")

    def _refresh_dwmapi(self) -> None:
        if not self.game_dir:
            self.dwm_pill.configure(text="dwmapi.dll: unknown", fg_color=COL_SECONDARY)
            return
        state = dwmapi_state(self.game_dir)
        if state == "active":
            self.dwm_pill.configure(text="UE4SS active  ·  mods will load", fg_color=COL_GREEN)
        elif state == "disabled":
            self.dwm_pill.configure(text="UE4SS disabled  ·  vanilla mode", fg_color=COL_AMBER)
        else:
            self.dwm_pill.configure(text="dwmapi.dll missing", fg_color=COL_RED)

    def _refresh_mods_list(self) -> None:
        for child in self.mods_scroll.winfo_children():
            child.destroy()
        self._mod_rows.clear()

        if not self.game_dir:
            self._mods_placeholder("Select your UpGun folder to manage mods.")
            return

        mods = list_mods(self.game_dir)
        if not mods:
            self._mods_placeholder("No mods found yet — click “Sync / Update Mods”.")
            return

        for index, mod in enumerate(mods):
            name, enabled, scope = mod.name, mod.enabled, mod.scope
            row = ctk.CTkFrame(self.mods_scroll, fg_color=COL_ROW, corner_radius=9)
            row.grid(row=index, column=0, sticky="ew", padx=(2, 6), pady=4)
            row.grid_columnconfigure(0, weight=1)

            # Name + network-scope badge on one line.
            title_line = ctk.CTkFrame(row, fg_color="transparent")
            title_line.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=(8, 0))
            ctk.CTkLabel(
                title_line, text=name, font=(FONT, 14, "bold"), text_color=COL_TEXT, anchor="w"
            ).pack(side="left")
            badge = ctk.CTkLabel(
                title_line,
                text=scope_label(scope),
                font=(FONT, 10, "bold"),
                text_color="#ffffff",
                fg_color=scope_badge_color(scope),
                corner_radius=8,
                padx=7,
                pady=1,
            )
            badge.pack(side="left", padx=(8, 0))

            state_label = ctk.CTkLabel(
                row,
                text=mod_state_hint(enabled),
                font=(FONT, 11),
                text_color=COL_MUTED,
                anchor="w",
            )
            state_label.grid(row=1, column=0, sticky="w", padx=(14, 8), pady=(0, 8))

            var = tk.BooleanVar(value=enabled)
            switch = ctk.CTkSwitch(
                row,
                text="",
                width=52,
                switch_width=46,
                switch_height=24,
                variable=var,
                onvalue=True,
                offvalue=False,
                progress_color=COL_ACCENT,
                button_color="#ffffff",
                button_hover_color="#e6edf3",
                command=lambda n=name, v=var: self._on_toggle(n, v),
            )
            switch.grid(row=0, column=1, rowspan=2, padx=(8, 16), pady=10)
            self._mod_rows[name] = {"var": var, "switch": switch, "state": state_label, "badge": badge, "scope": scope}

        # Always show the list from the top after a rebuild.
        try:
            self.mods_scroll.update_idletasks()
            self.mods_scroll._parent_canvas.yview_moveto(0.0)
        except Exception:
            pass

    def _mods_placeholder(self, text: str) -> None:
        ctk.CTkLabel(
            self.mods_scroll, text=text, font=(FONT, 12), text_color=COL_MUTED, anchor="w"
        ).grid(row=0, column=0, sticky="w", padx=12, pady=16)

    # -------------------------------------------------------- folder pick ---
    def _set_game_dir(self, path: Path, source: str) -> None:
        self.game_dir = Path(path)
        self._game_source = source
        save_config({"game_dir": str(self.game_dir)})
        self._update_game_ui()
        self.log(f"Game folder set ({source}): {self.game_dir}")
        self._prepare_game_dir()

    def _browse(self) -> None:
        initial = str(self.game_dir) if self.game_dir else str(Path.home())
        chosen = filedialog.askdirectory(
            title=r"Select UpGun's Binaries\Win64 folder", initialdir=initial, mustexist=True
        )
        if not chosen:
            return
        path = Path(chosen)
        if not is_game_dir_strict(path):
            # Be forgiving: allow picking a parent folder (UpGun, Binaries, ...).
            relative_options = ("UpGun/Binaries/Win64", "Binaries/Win64", "Win64")
            for rel in relative_options:
                candidate = path / rel
                if is_game_dir_strict(candidate):
                    path = candidate
                    break
            else:
                self.log(f"'{chosen}' does not contain {GAME_EXE_NAME} — not a valid UpGun Win64 folder.")
                messagebox.showwarning(
                    APP_NAME,
                    "That folder doesn't look like UpGun's Binaries\\Win64 folder "
                    f"({GAME_EXE_NAME} was not found).\n\n"
                    "Please select:\n...\\steamapps\\common\\UpGun\\UpGun\\Binaries\\Win64",
                )
                return
        self._set_game_dir(path, "config.json")

    def _autodetect(self) -> None:
        detected = detect_game_dir()
        if not detected:
            self.log("Auto-detect found no UpGun install in the Steam libraries. Use Browse… instead.")
            messagebox.showinfo(
                APP_NAME,
                "Couldn't find UpGun automatically in your Steam libraries.\n"
                "Click Browse… and select ...\\UpGun\\UpGun\\Binaries\\Win64.",
            )
            return
        self._set_game_dir(detected, "auto-detected")

    # ------------------------------------------------------------- toggles ---
    def _on_toggle(self, name: str, var: tk.BooleanVar) -> None:
        if not self.game_dir:
            return
        enabled = bool(var.get())
        try:
            set_mod_state(self.game_dir, name, enabled)
        except Exception as exc:
            self.log(f"Could not update {name}: {exc}")
            var.set(not enabled)
            return

        self.log(
            f"{name}: {'enabled' if enabled else 'disabled'} "
            f"(mods.txt : {1 if enabled else 0}, enabled.txt {'written' if enabled else 'removed'})"
        )
        row = self._mod_rows.get(name)
        if row:
            row["state"].configure(text=mod_state_hint(enabled))

    # ---------------------------------------------------------------- sync ---
    def _on_sync_clicked(self) -> None:
        if not self.game_dir:
            self.log("Set the UpGun folder first (Browse…), then sync.")
            messagebox.showinfo(APP_NAME, "Select your UpGun Binaries\\Win64 folder first.")
            return
        self._start_sync(reason="manual")

    def _start_sync(self, reason: str) -> None:
        if self._syncing or not self.game_dir:
            return
        self._syncing = True
        self.sync_btn.configure(state="disabled", text="Syncing…")
        self.sync_status.configure(text="Syncing from GitHub…", text_color="#d29922")
        self.log("Syncing mods from GitHub" + (" (startup)…" if reason == "startup" else "…"))

        game_dir = self.game_dir

        def worker() -> None:
            try:
                summary = sync_mods(game_dir, log=lambda m: self._post(self.log, m))
                self._post(self._on_sync_done, summary, None)
            except Exception as exc:  # network / zip errors
                self._post(self._on_sync_done, None, exc)

        threading.Thread(target=worker, daemon=True, name="mod-sync").start()

    def _on_sync_done(self, summary, error) -> None:
        self._syncing = False
        self.sync_btn.configure(state="normal", text="Sync / Update Mods")
        if error is not None:
            self.sync_status.configure(text="Sync failed", text_color="#f85149")
            self.log(f"Sync failed: {error}")
            self.log("Already-installed mods are untouched and remain playable.")
        else:
            stamp = time.strftime("%H:%M")
            self.sync_status.configure(text=f"Up to date  ·  {stamp}", text_color=COL_MUTED)
            names = ", ".join(summary["synced"]) or "none"
            self.log(
                f"Sync complete: {len(summary['synced'])} mod(s) ({len(summary['new'])} new, "
                f"{len(summary['updated'])} updated) — {names}"
            )
        self._refresh_mods_list()
        self._refresh_base_label()

    # -------------------------------------------------------------- launch ---
    def _require_game_dir(self) -> bool:
        if self.game_dir:
            return True
        self.log("No UpGun folder set — click Browse… first.")
        messagebox.showinfo(APP_NAME, "Select your UpGun Binaries\\Win64 folder first (Browse…).")
        return False

    def _launch_modded(self) -> None:
        if not self._require_game_dir():
            return
        try:
            try:
                ensure_base_files(self.game_dir)
            except Exception as exc:
                self.log(f"Warning: could not restore base files: {exc}")
            active = set_dwmapi_active(self.game_dir)
            self._refresh_dwmapi()
            self._refresh_base_label()
            if active:
                self.log("dwmapi.dll active (UE4SS enabled) — launching UpGun modded via Steam…")
            else:
                self.log("Warning: dwmapi.dll is missing and could not be restored — launching anyway.")
            launch_steam_game()
        except Exception as exc:
            self.log(f"Launch failed: {exc}")

    def _launch_vanilla(self) -> None:
        if not self._require_game_dir():
            return
        try:
            ok = set_dwmapi_disabled(self.game_dir)
            self._refresh_dwmapi()
            self._refresh_base_label()
            if ok:
                self.log("dwmapi.dll disabled (renamed to dwmapi.dll.disabled) — launching UpGun vanilla via Steam…")
            else:
                self.log("Could not rename dwmapi.dll (is the game already running?) — launching vanilla anyway.")
            launch_steam_game()
        except Exception as exc:
            self.log(f"Launch failed: {exc}")

    # ---------------------------------------------------------------- close ---
    def _on_close(self) -> None:
        self.destroy()


def main() -> None:
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    app = LauncherApp()
    app.mainloop()


if __name__ == "__main__":
    main()
