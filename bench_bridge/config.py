# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Where the bridge keeps things on the bench computer, and what it keeps.

Two folders, both inside the signed-in user's profile:

  * the settings folder (`home()`): settings.json and the token.
      Windows:  %APPDATA%\\bench-bridge
      else:     ~/.config/bench-bridge
      override: BENCH_BRIDGE_HOME
  * the data folder (`data_dir()`): takes (with their sound), the outbox of
    readings not yet accepted, and the log.
      Windows:  %LOCALAPPDATA%\\bench-bridge
      else:     ~/.local/share/bench-bridge
      override: BENCH_BRIDGE_DATA

The token is never written into settings.json, never printed and never logged.
On Windows it is stored encrypted with the user's own Windows protection
(dpapi.py), so a copy of the file is useless to another user or computer.
Elsewhere (development, tests) it is a file only the user can read.
"""

import json
import os
import re
import sys
import urllib.parse
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import dpapi

APP = "bench-bridge"
POSITIONS = ("DU", "DD", "CU", "CD", "CL", "CR")
MIN_SECONDS, MAX_SECONDS = 20, 120
MIN_LIFT, MAX_LIFT = 10, 90    # Timegrapher's range for a lift angle, in degrees
DEFAULT_SECONDS = 80          # 20 to settle and 60 read: the least that gives the rate a +/- is 50
_TOKEN_RE = re.compile(r"\Abbk_[A-Za-z0-9_-]{43}\Z")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# Power Reserve Tests (0.5.0): a station is one stand and its microphone.
STATION_KEY_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,23}\Z")
MAX_STATIONS = 6
DEFAULT_STATION = {"key": "stand-1", "name": "Stand 1"}
KEEP_RUN_DAYS = 14            # a run's sound stays this long after its result is posted


class ConfigError(Exception):
    """Something about the settings is missing or wrong. The message says what to do."""


def home() -> Path:
    override = os.environ.get("BENCH_BRIDGE_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP


def data_dir() -> Path:
    override = os.environ.get("BENCH_BRIDGE_DATA")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP


@dataclass
class Settings:
    server: str = ""            # https://... : the address the back office shows for the bridge
    instance: str = ""          # the copy's own name, from its health answer at setup
    bench_name: str = ""        # as the shop named this bench
    shop: str = ""              # the shop's name, as hello gave it
    timegrapher: str = ""       # full path to timegrapher(.exe)
    device: str = ""            # the microphone's id from `timegrapher devices`; "" = default input
    position: str = "DU"
    seconds: int = DEFAULT_SECONDS
    keep_days: int = 30         # how long a take (with its sound) stays on this computer
    # Power Reserve Tests (0.5.0). Each station: {key, name, device, position}; none
    # set means one station, "Stand 1", on the microphone and position above.
    stations: list = field(default_factory=list)
    runs_dir: str = ""          # where runs (and their sound) are kept; "" = <data>/runs
    keep_run_days: int = KEEP_RUN_DAYS

    def check(self) -> "Settings":
        if not self.server:
            raise ConfigError("The bridge is not set up yet. Run: bench-bridge setup")
        if self.position not in POSITIONS:
            raise ConfigError(f"position must be one of {', '.join(POSITIONS)}")
        if not MIN_SECONDS <= int(self.seconds) <= MAX_SECONDS:
            raise ConfigError(f"seconds must be {MIN_SECONDS} to {MAX_SECONDS}")
        check_stations(self.stations)
        return self


def check_stations(stations) -> list:
    """The stations as set up, checked: a list of at most MAX_STATIONS, each with a
    key (lower-case letters, digits and dashes), a short plain name, a position from
    the list and a microphone id (or "" for the default input); each key once."""
    if not isinstance(stations, list) or len(stations) > MAX_STATIONS:
        raise ConfigError(f"stations must be a list of at most {MAX_STATIONS}")
    keys = set()
    for station in stations:
        if not isinstance(station, dict):
            raise ConfigError("each station is a key, a name, a position and a microphone")
        key, name = station.get("key"), station.get("name")
        if not isinstance(key, str) or not STATION_KEY_RE.fullmatch(key) or key in keys:
            raise ConfigError(f"a station's key is lower-case letters, digits and dashes, "
                              f"each used once (not {key!r})")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or not name.isprintable():
            raise ConfigError(f"station {key}: give it a short name")
        if station.get("position") not in POSITIONS:
            raise ConfigError(f"station {key}: position must be one of {', '.join(POSITIONS)}")
        if not isinstance(station.get("device", ""), str):
            raise ConfigError(f"station {key}: the microphone is its id from `timegrapher devices`")
        keys.add(key)
    # Two stations on one microphone would hear one watch twice (0.6.0). "" is the
    # default input, so two stations left on it share it too.
    devices = [str(station.get("device", "")) for station in stations]
    for index, device in enumerate(devices):
        if device in devices[:index]:
            raise ConfigError(f"station {stations[index].get('key')}: that microphone is already "
                              f"station {stations[devices.index(device)].get('key')}'s")
    return stations


def stations_of(settings: Settings) -> list:
    """This bench's stations: the ones set up, else one on the bench's microphone.
    The first is where Read from Bench listens: setup puts it on the bench's own
    microphone, and `bench-bridge stations` never moves or removes it."""
    if settings.stations:
        return [dict(s) for s in settings.stations]
    return [{**DEFAULT_STATION, "device": settings.device, "position": settings.position}]


_INSTALL_RE = re.compile(r"\A[0-9a-f]{32}\Z")


def install_id() -> str:
    """This install's own id (0.8.7), made once and kept in the data folder: sent with every
    call of `run`, so the server names as this computer's only the tests this install took,
    and one bench token set up on two computers never has one fail the other's tests. ""
    when it cannot be kept: the server then lists none, and nothing is ever failed."""
    path = data_dir() / "install_id"
    try:
        found = path.read_text(encoding="ascii").strip()
        if _INSTALL_RE.fullmatch(found):
            return found
    except (OSError, ValueError):
        pass
    import uuid
    made = uuid.uuid4().hex
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(made + "\n", encoding="ascii")
    except OSError:
        return ""
    return made


def _runs_made_path() -> Path:
    return home() / "runs_folders.json"


def mark_runs_folder(path: Path) -> None:
    """Remember that this install keeps runs in `path` (0.8.7): a runs folder it has made
    and cannot see now (a drive unplugged, a share offline) is then "cannot tell", never
    "no tests here". Never raises."""
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    try:
        known = json.loads(_runs_made_path().read_text(encoding="utf-8"))
        known = [k for k in known if isinstance(k, str)] if isinstance(known, list) else []
    except (OSError, ValueError):
        known = []
    if key in known:
        return
    try:
        target = _runs_made_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(known + [key], indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def runs_folder_made(path: Path) -> bool:
    """Whether this install has kept runs in `path`; True when that cannot be read, so a
    question that depends on it waits."""
    try:
        known = json.loads(_runs_made_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    return isinstance(known, list) and (key in known or str(path) in known)


def runs_dir(settings: Settings) -> Path:
    """Where Power Reserve runs are kept: the drive chosen at setup, else <data>/runs."""
    return Path(settings.runs_dir) if settings.runs_dir else data_dir() / "runs"


def settings_path() -> Path:
    return home() / "settings.json"


def token_path() -> Path:
    return home() / "token.bin"


def load_settings() -> Settings:
    path = settings_path()
    if not path.is_file():
        return Settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path} cannot be read ({exc}). Run setup again.") from None
    known = {f.name for f in fields(Settings)}
    return Settings(**{k: v for k, v in raw.items() if k in known})


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if sys.platform == "win32":
        tmp.write_bytes(data)       # the user's own profile folder; the token is encrypted (dpapi.py)
    else:
        _write_private(tmp, data)
    os.replace(tmp, path)


def _write_private(path: Path, data: bytes) -> None:
    """Write `path` as a new file only this user can read, from the moment it exists
    (0.9.3). Before, off Windows, it was written with the default permissions and
    narrowed to the user's own after, so for a moment the token was as readable as any
    new file. A file left there by a write that was cut short is removed first, never
    written through: it could hold wider permissions, or be a link to another file."""
    path.unlink(missing_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(data)
    os.chmod(path, 0o600)           # exactly the user's own, whatever the umask


def save_settings(settings: Settings) -> Path:
    path = settings_path()
    _write_atomic(path, (json.dumps(asdict(settings), indent=2) + "\n").encode("utf-8"))
    return path


def looks_like_token(text: str) -> bool:
    return bool(_TOKEN_RE.fullmatch(text or ""))


def save_token(token: str) -> None:
    if not looks_like_token(token):
        raise ConfigError("That is not a bench token. Copy it again from the back office; "
                          "it starts with bbk_ and is shown once.")
    data = token.encode("ascii")
    _write_atomic(token_path(), dpapi.protect(data) if dpapi.available() else data)


def load_token() -> str:
    path = token_path()
    if not path.is_file():
        raise ConfigError("No bench token is saved on this computer. Run: bench-bridge setup")
    data = path.read_bytes()
    try:
        token = (dpapi.unprotect(data) if dpapi.available() else data).decode("ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"The saved bench token cannot be read ({exc}). Run setup again.") from None
    if not looks_like_token(token):
        raise ConfigError("The saved bench token is damaged. Run setup again.")
    return token


def forget_token() -> None:
    try:
        token_path().unlink()
    except FileNotFoundError:
        pass


def normalize_server(url: str) -> str:
    """The server's address as the bridge uses it: scheme and host (and port), no
    path. https only; plain http is allowed for this computer itself (tests)."""
    text = (url or "").strip()
    if text and "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password:
        raise ConfigError("That is not a server address. Copy the address for the bridge "
                          "from the back office.")
    if parts.scheme != "https" and not (parts.scheme == "http" and host in _LOCAL_HOSTS):
        raise ConfigError("The server address must start with https://")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ConfigError("Give the server's address only, with nothing after the host name.")
    port = f":{parts.port}" if parts.port else ""
    bracketed = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{bracketed}{port}"
