#!/usr/bin/python3
"""Keep this installer's non-Steam shortcuts unique and apply local artwork."""

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path


TARGETS = {
    "waydroid": {
        "name": "Waydroid",
        "executables": ("Android_Waydroid_Cage.sh",),
    },
    "waydroid-test": {
        "name": "Waydroid Test",
        "executables": ("Android_Waydroid_Test_Cage.sh",),
    },
    "nested-desktop": {
        "name": "steamos-nested-desktop",
        "executables": ("/usr/bin/steamos-nested-desktop", "steamos-nested-desktop"),
    },
}

ARTWORK_SUFFIXES = {
    "grid": "",
    "poster": "p",
    "hero": "_hero",
    "logo": "_logo",
    "icon": "_icon",
}
ARTWORK_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def read_cstring(fp):
    chars = []
    while (char := fp.read(1)) and char != b"\x00":
        chars.append(char)
    return b"".join(chars).decode("utf-8", errors="replace")


def parse_binary_vdf(fp):
    stack = [{}]
    while True:
        value_type = fp.read(1)
        if not value_type:
            break
        if value_type == b"\x08":
            if len(stack) > 1:
                stack.pop()
                continue
            break

        key = read_cstring(fp)
        current = stack[-1]
        if value_type == b"\x00":
            child = {}
            current[key] = child
            stack.append(child)
        elif value_type == b"\x01":
            current[key] = read_cstring(fp)
        elif value_type == b"\x02":
            current[key] = struct.unpack("<i", fp.read(4))[0]
        elif value_type == b"\x03":
            current[key] = struct.unpack("<f", fp.read(4))[0]
        elif value_type == b"\x07":
            current[key] = struct.unpack("<Q", fp.read(8))[0]
        elif value_type == b"\x0A":
            current[key] = struct.unpack("<q", fp.read(8))[0]
        else:
            raise ValueError(f"unknown VDF type {value_type!r} for key {key!r}")
    return stack[0]


def write_cstring(fp, value):
    fp.write(value.encode("utf-8") + b"\x00")


def write_binary_vdf(fp, values):
    for key, value in values.items():
        if isinstance(value, dict):
            fp.write(b"\x00")
            write_cstring(fp, key)
            write_binary_vdf(fp, value)
            fp.write(b"\x08")
        elif isinstance(value, str):
            fp.write(b"\x01")
            write_cstring(fp, key)
            write_cstring(fp, value)
        elif isinstance(value, int):
            fp.write(b"\x02")
            write_cstring(fp, key)
            fp.write(struct.pack("<i", value))
        elif isinstance(value, float):
            fp.write(b"\x03")
            write_cstring(fp, key)
            fp.write(struct.pack("<f", value))
        else:
            raise ValueError(f"unsupported value type {type(value)} for {key!r}")


def most_recent_steam_id(home):
    login_paths = (
        home / ".steam/root/config/loginusers.vdf",
        home / ".local/share/Steam/config/loginusers.vdf",
    )
    for login_path in login_paths:
        if not login_path.is_file():
            continue
        content = login_path.read_text(encoding="utf-8", errors="ignore")
        matches = re.findall(r'"(\d{17})"\s*\{([^}]+)}', content)
        candidates = []
        for steam_id64, block in matches:
            timestamp_match = re.search(r'"Timestamp"\s+"(\d+)"', block)
            timestamp = int(timestamp_match.group(1)) if timestamp_match else 0
            most_recent = bool(re.search(r'"MostRecent"\s+"1"', block))
            candidates.append((most_recent, timestamp, int(steam_id64)))
        if candidates:
            steam_id64 = max(candidates)[2]
            return steam_id64 - 76561197960265728
    return None


def steam_roots(home):
    roots = []
    for root in (home / ".steam/root", home / ".local/share/Steam"):
        if root.is_dir() and root.resolve() not in roots:
            roots.append(root.resolve())
    return roots


def steam_accounts(home):
    accounts = {}
    for root in steam_roots(home):
        login = root / "config/loginusers.vdf"
        if login.is_file():
            content = login.read_text(encoding="utf-8", errors="replace")
            for steam_id, block in re.findall(r'"(\d{17})"\s*\{([^}]+)}', content):
                account_id = str(int(steam_id) - 76561197960265728)
                if not 0 < int(account_id) < 2**32:
                    continue
                name = re.search(r'"PersonaName"\s+"((?:\\.|[^"\\])*)"', block)
                if name is None:
                    name = re.search(r'"AccountName"\s+"((?:\\.|[^"\\])*)"', block)
                label = " ".join(name.group(1).split()) if name else account_id
                accounts.setdefault(account_id, label)
        for directory in (root / "userdata").glob("*"):
            if directory.is_dir() and directory.name.isdecimal() and 0 < int(directory.name) < 2**32:
                accounts.setdefault(directory.name, directory.name)
    return accounts


def account_shortcuts_path(home, account_id):
    if not re.fullmatch(r"[0-9]+", account_id) or not 0 < int(account_id) < 2**32:
        raise ValueError("invalid Steam account ID")
    roots = steam_roots(home)
    candidates = [root / "userdata" / account_id / "config/shortcuts.vdf" for root in roots]
    for path in candidates:
        if path.is_file():
            return path
    for path in candidates:
        if path.parent.parent.is_dir():
            return path
    if not candidates:
        raise ValueError("Steam installation directory not found")
    return candidates[0]


def select_steam_account(home):
    accounts = steam_accounts(home)
    if not accounts:
        raise ValueError("No Steam accounts found; sign into Steam before creating shortcuts")
    if len(accounts) == 1:
        return next(iter(accounts))
    recent = str(most_recent_steam_id(home))
    rows = []
    for account_id, name in accounts.items():
        rows.extend(("TRUE" if account_id == recent else "FALSE", account_id, name))
    result = subprocess.run([
        "zenity", "--list", "--radiolist", "--title", "Steam shortcut account",
        "--text", "Choose the Steam account for Waydroid shortcuts. The last-used account is preselected.",
        "--column", "Select", "--column", "Account ID", "--column", "Steam name",
        "--print-column", "2", "--width", "650", "--height", "350", *rows,
    ], capture_output=True, text=True, check=False)
    account_id = result.stdout.strip()
    if result.returncode != 0 or account_id not in accounts:
        raise ValueError("Steam account selection cancelled")
    return account_id


def shortcuts_path(home):
    steam_id3 = most_recent_steam_id(home)
    if steam_id3 is not None:
        return account_shortcuts_path(home, str(steam_id3))

    # Fallback for a Deck with a usable shortcuts file but stale login metadata.
    candidates = [path for root in steam_roots(home)
                  for path in (root / "userdata").glob("*/config/shortcuts.vdf")]
    if candidates:
        return max(candidates, key=lambda path: path.stat().st_mtime)
    return None


def field(shortcut, name, default=""):
    wanted = name.casefold()
    for key, value in shortcut.items():
        if key.casefold() == wanted:
            return value
    return default


def is_target(shortcut, target):
    return match_kind(shortcut, target) is not None


def match_kind(shortcut, target):
    definition = TARGETS[target]
    app_name = str(field(shortcut, "AppName")).casefold()
    executable = str(field(shortcut, "Exe")).replace("\\", "/").casefold()
    if any(candidate.casefold() in executable
           for candidate in definition["executables"]):
        return "executable-path match"
    if app_name == definition["name"].casefold():
        return "name-only match"
    return None


def load_shortcuts(path):
    with path.open("rb") as fp:
        data = parse_binary_vdf(fp)
    shortcuts = data.get("shortcuts", data)
    if not isinstance(shortcuts, dict):
        raise ValueError("shortcuts.vdf has no shortcuts dictionary")
    return data, shortcuts


def matching_shortcuts(path, target):
    if path is None or not path.is_file():
        return []
    _, shortcuts = load_shortcuts(path)
    return [shortcut for shortcut in shortcuts.values()
            if isinstance(shortcut, dict) and is_target(shortcut, target)]


def describe_shortcuts(path, target):
    matches = matching_shortcuts(path, target)
    for index, shortcut in enumerate(matches, start=1):
        kind = match_kind(shortcut, target)
        app_name = str(field(shortcut, "AppName", "(unnamed)"))
        executable = str(field(shortcut, "Exe", "(missing executable)"))
        # Keep one record on one terminal line even if a malformed local VDF
        # contains control characters.
        app_name = " ".join(app_name.split())
        executable = " ".join(executable.split())
        print(f"{index}. [{kind}] {app_name}: {executable}")
    return 0 if matches else 1


def write_shortcuts(path, data, shortcuts, require_steam_stopped=False):
    compacted = {str(index): shortcut for index, shortcut in enumerate(shortcuts)}
    if "shortcuts" in data:
        data["shortcuts"] = compacted
    else:
        data = compacted

    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_suffix(path.suffix + ".waydroid-backup")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    mode = path.stat().st_mode if path.exists() else 0o600
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
            temporary = Path(fp.name)
            write_binary_vdf(fp, data)
            fp.write(b"\x08")
            fp.flush()
            os.fsync(fp.fileno())
        temporary.chmod(mode)
        if require_steam_stopped:
            ensure_steam_stopped()
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def shortcut_app_id(shortcut):
    stored = field(shortcut, "appid", None)
    if isinstance(stored, int):
        return stored & 0xFFFFFFFF
    executable = str(field(shortcut, "Exe"))
    app_name = str(field(shortcut, "AppName"))
    return (zlib.crc32((executable + app_name).encode("utf-8")) | 0x80000000) & 0xFFFFFFFF


def find_artwork_assets(artwork_dir=None, artwork=None, icon=None):
    assets = {}
    if artwork_dir is not None:
        if not artwork_dir.is_dir():
            raise ValueError(f"artwork directory does not exist: {artwork_dir}")
        for artwork_type in ARTWORK_SUFFIXES:
            matches = [artwork_dir / f"{artwork_type}{extension}"
                       for extension in ARTWORK_EXTENSIONS
                       if (artwork_dir / f"{artwork_type}{extension}").is_file()]
            if len(matches) > 1:
                raise ValueError(
                    f"multiple {artwork_type} artwork files found in {artwork_dir}")
            if matches:
                assets[artwork_type] = matches[0]

    # Retain compatibility with the previous single-image command line.
    if artwork is not None and artwork.is_file():
        for artwork_type in ("grid", "poster", "hero"):
            assets.setdefault(artwork_type, artwork)
    if icon is not None and icon.is_file():
        assets.setdefault("icon", icon)
        assets.setdefault("logo", icon)
    return assets


def install_artwork(path, shortcut, assets):
    app_id = shortcut_app_id(shortcut)
    grid = path.parent / "grid"
    grid.mkdir(parents=True, exist_ok=True)

    # Remove every supported old extension first, so a JPG-to-PNG change does
    # not leave Steam free to select a stale file.
    removed = remove_artwork(path, shortcut)
    installed = {}
    for artwork_type, source in assets.items():
        suffix = ARTWORK_SUFFIXES[artwork_type]
        destination = grid / f"{app_id}{suffix}{source.suffix.lower()}"
        shutil.copy2(source, destination)
        installed[artwork_type] = destination
    print(f"Installed {len(installed)} local Steam artwork file(s) for app "
          f"{app_id} in {grid}; replaced {removed} old file(s).")
    return installed


def remove_artwork(path, shortcut):
    app_id = shortcut_app_id(shortcut)
    grid = path.parent / "grid"
    removed = 0
    for suffix in ARTWORK_SUFFIXES.values():
        for extension in ARTWORK_EXTENSIONS:
            artwork = grid / f"{app_id}{suffix}{extension}"
            if artwork.is_file():
                artwork.unlink()
                removed += 1
    return removed


def reconcile(home, path, target, artwork_dir=None, artwork=None, icon=None,
              keep_duplicates=False):
    if path is None or not path.is_file():
        print("No shortcuts.vdf found; add the shortcut first.", file=sys.stderr)
        return 1

    data, shortcuts_dict = load_shortcuts(path)
    shortcuts = [value for value in shortcuts_dict.values() if isinstance(value, dict)]
    matches = [shortcut for shortcut in shortcuts if is_target(shortcut, target)]
    if not matches:
        print(f"No {target} Steam shortcut found.", file=sys.stderr)
        return 1

    # steamos-add-to-steam appends a newly created shortcut. When the user
    # deliberately requested another shortcut, decorate that newest match and
    # leave all earlier matches untouched.
    primary = matches[-1] if keep_duplicates else matches[0]
    definition = TARGETS[target]
    primary["AppName"] = definition["name"]

    try:
        assets = find_artwork_assets(artwork_dir, artwork, icon)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if artwork_dir is not None and not assets:
        print(f"No supported artwork files found in {artwork_dir}.", file=sys.stderr)
        return 1

    duplicates = [] if keep_duplicates else matches[1:]
    duplicate_ids = {id(shortcut) for shortcut in duplicates}
    retained = [shortcut for shortcut in shortcuts if id(shortcut) not in duplicate_ids]
    for duplicate in duplicates:
        remove_artwork(path, duplicate)

    if assets:
        installed = install_artwork(path, primary, assets)
        if "icon" in installed:
            primary["icon"] = str(installed["icon"])
    write_shortcuts(path, data, retained)

    removed = len(matches) - 1
    if keep_duplicates:
        print(f"Decorated the newly added {target} shortcut; kept all "
              f"{len(matches)} matching shortcut(s).")
    else:
        print(f"Kept one {target} Steam shortcut; removed {removed} duplicate(s).")
    return 0


def steam_running():
    result = subprocess.run(
        ["pgrep", "-u", str(os.getuid()), "-x", "steam|steamwebhelper"],
        stdout=subprocess.DEVNULL, check=False)
    if result.returncode not in (0, 1):
        raise ValueError("Could not check whether Steam is running")
    return result.returncode == 0


def ensure_steam_stopped():
    if steam_running():
        raise ValueError("Steam is running; shortcut and icon setup stopped. Exit Steam and run the installer again.")


def install_offline_shortcuts(home, path, artwork_dir):
    ensure_steam_stopped()
    if path.is_file():
        data, entries = load_shortcuts(path)
    else:
        data, entries = {"shortcuts": {}}, {}
    shortcuts = list(entries.values())
    backup = path.with_suffix(path.suffix + ".waydroid-backup")
    if path.is_file() and not backup.exists():
        ensure_steam_stopped()
        shutil.copy2(path, backup)
    targets = [("nested-desktop", Path("/usr/bin/steamos-nested-desktop"))]
    for target, directory, launcher in (
        ("waydroid", home / "Android_Waydroid", "Android_Waydroid_Cage.sh"),
        ("waydroid-test", home / "Android_Waydroid/test", "Android_Waydroid_Test_Cage.sh"),
    ):
        if (directory / "waydroid.img").is_file():
            targets.append((target, home / "Android_Waydroid" / launcher))
    for target, executable in targets:
        ensure_steam_stopped()
        assets = find_artwork_assets(artwork_dir / target)
        if not assets:
            raise ValueError(f"No artwork found for {target}")
        matches = [entry for entry in shortcuts if isinstance(entry, dict) and is_target(entry, target)]
        if not matches:
            if not executable.is_file():
                raise ValueError(f"Launcher not found: {executable}")
            entry = {
                "AppName": TARGETS[target]["name"], "Exe": f'"{executable}"',
                "StartDir": f'"{executable.parent}"', "icon": "", "ShortcutPath": "",
                "LaunchOptions": "", "IsHidden": 0, "AllowDesktopConfig": 1,
                "AllowOverlay": 1, "OpenVR": 0, "Devkit": 0, "DevkitGameID": "",
                "DevkitOverrideAppID": 0, "LastPlayTime": 0, "tags": {},
            }
            app_id = shortcut_app_id(entry)
            entry["appid"] = app_id - 2**32 if app_id >= 2**31 else app_id
            matches = [entry]
            shortcuts.append(entry)
        for entry in matches:
            ensure_steam_stopped()
            installed = install_artwork(path, entry, assets)
            if "icon" in installed:
                icon_key = next((key for key in entry if key.casefold() == "icon"), "icon")
                entry[icon_key] = str(installed["icon"])
        print(f"Prepared {len(matches)} {target} shortcut(s); existing entries retained.")
    write_shortcuts(path, data, shortcuts, require_steam_stopped=True)


def setup_offline_shortcuts(home, artwork_dir):
    account_id = select_steam_account(home)
    path = account_shortcuts_path(home, account_id)
    print(f"Steam account: {account_id}; shortcuts file: {path}")
    prompt = subprocess.run([
        "zenity", "--question", "--title", "Exit Steam to set up shortcuts",
        "--text", "Fully exit Steam using Steam → Exit, then click Continue. "
        "If Steam is still running, shortcuts and icons will be skipped. "
        "You can use the touchscreen for the remaining prompts; no keyboard input is needed.",
        "--ok-label", "Continue", "--cancel-label", "Skip shortcuts", "--width", "650",
    ], check=False)
    if prompt.returncode != 0:
        print("Shortcut and icon setup skipped at the user's request.")
        return 0
    try:
        if steam_running():
            raise ValueError("Steam is still running. No shortcuts or icons were installed.")
        install_offline_shortcuts(home, path, artwork_dir)
    except (OSError, ValueError, EOFError, struct.error) as error:
        print(f"Shortcut setup stopped: {error}", file=sys.stderr)
        subprocess.run([
            "zenity", "--warning", "--title", "Shortcut and icon setup incomplete",
            "--no-markup", "--text", f"{error}\n\n"
            "Fully exit Steam and run the installer again to retry. Installation or repair will continue.",
            "--width", "650",
        ], check=False)
        return 1
    subprocess.run([
        "zenity", "--info", "--title", "Steam shortcuts ready",
        "--text", "Shortcuts and icons are ready for the selected account. "
        "They will appear when Steam starts again.", "--width", "550",
    ], check=False)
    return 0


def remove_target(path, target):
    if path is None or not path.is_file():
        print("No shortcuts.vdf found; nothing to remove.")
        return 0

    data, shortcuts_dict = load_shortcuts(path)
    shortcuts = [value for value in shortcuts_dict.values() if isinstance(value, dict)]
    matches = [shortcut for shortcut in shortcuts if is_target(shortcut, target)]
    if not matches:
        print(f"No {target} Steam shortcut found; nothing to remove.")
        return 0

    retained = [shortcut for shortcut in shortcuts if not is_target(shortcut, target)]
    artwork_removed = sum(remove_artwork(path, shortcut) for shortcut in matches)
    write_shortcuts(path, data, retained)
    print(f"Removed {len(matches)} {target} shortcut(s) and {artwork_removed} artwork file(s).")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("has", "count", "describe", "reconcile", "remove", "select-account", "setup-offline"), nargs="?",
                        default="reconcile")
    parser.add_argument("target", choices=tuple(TARGETS), nargs="?", default="waydroid")
    parser.add_argument("--artwork-dir", type=Path)
    parser.add_argument("--artwork", type=Path)
    parser.add_argument("--icon", type=Path)
    parser.add_argument("--keep-duplicates", action="store_true")
    parser.add_argument("--home", type=Path, default=Path.home(), help=argparse.SUPPRESS)
    parser.add_argument("--account-id", help="Steam account ID for shortcut operations")
    args = parser.parse_args()

    try:
        if args.action == "setup-offline":
            if args.artwork_dir is None:
                raise ValueError("setup-offline requires --artwork-dir")
            return setup_offline_shortcuts(args.home, args.artwork_dir)
        if args.action == "select-account":
            account_id = select_steam_account(args.home)
            print(f"Steam shortcuts file: {account_shortcuts_path(args.home, account_id)}",
                  file=sys.stderr)
            print(account_id)
            return 0
        path = (account_shortcuts_path(args.home, args.account_id)
                if args.account_id else shortcuts_path(args.home))
        if args.action == "has":
            return 0 if matching_shortcuts(path, args.target) else 1
        if args.action == "count":
            print(len(matching_shortcuts(path, args.target)))
            return 0
        if args.action == "describe":
            return describe_shortcuts(path, args.target)
        if args.action == "remove":
            return remove_target(path, args.target)
        return reconcile(args.home, path, args.target, args.artwork_dir,
                         args.artwork, args.icon, args.keep_duplicates)
    except (OSError, ValueError, EOFError, struct.error) as error:
        print(f"Unable to read or update Steam shortcuts: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
