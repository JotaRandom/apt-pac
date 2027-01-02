from dataclasses import dataclass
import getpass
import os
import re
import time
from pathlib import Path

from .config import get_config

_ALPM_EVENT_RE = re.compile(
    r"^\[(?P<ts>[^\]]+)\]\s+\[ALPM\]\s+"
    r"(?P<action>installed|upgraded|removed|downgraded|reinstalled)\s+"
    r"(?P<pkg>\S+)\s+\((?P<ver>[^)]+)\)\s*$"
)


@dataclass(frozen=True)
class PacmanLogEvent:
    timestamp: str
    action: str
    package: str
    version: str


def _user_history_log_path() -> Path:
    xdg_state = os.environ.get("XDG_STATE_HOME")
    base_dir = Path(xdg_state) if xdg_state else Path.home() / ".local" / "state"
    return base_dir / "apt-pac" / "history.log"


def _candidate_log_paths(config=None) -> list[Path]:
    cfg = config if config is not None else get_config()
    candidates: list[Path] = []
    custom_log = cfg.get("logging", "log_file", "")
    if isinstance(custom_log, str) and custom_log.strip():
        candidates.append(Path(custom_log.strip()))
    candidates.extend(
        [
            Path("/var/log/apt-pac/history.log"),
            Path("/var/log/apt-pac.log"),
            Path("/run/log/apt-pac.log"),
            _user_history_log_path(),
        ]
    )
    return candidates


def setup_logger(config=None):
    """
    Determines the appropriate log file path based on config, permissions, and existence.
    Priorities:
    0. Disabled via [logging] enabled = false -> returns None
    1. Custom path from [logging] log_file
    2. /var/log/apt-pac/history.log (if writable or running as root)
    3. /var/log/apt-pac.log (legacy fallback if writable or running as root)
    4. /run/log/apt-pac.log (if writable)
    5. User local state: $XDG_STATE_HOME/apt-pac/history.log
    """
    cfg = config if config is not None else get_config()
    if not cfg.get("logging", "enabled", True):
        return None

    custom_log = cfg.get("logging", "log_file", "")
    if isinstance(custom_log, str) and custom_log.strip():
        log_path = Path(custom_log.strip())
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            return log_path
        except Exception:
            return None

    uid = os.getuid() if hasattr(os, "getuid") else 1000

    # Dedicated system log directory first (preferred)
    preferred_log = Path("/var/log/apt-pac/history.log")
    try:
        if preferred_log.parent.parent.exists():
            if uid == 0:
                preferred_log.parent.mkdir(parents=True, exist_ok=True)
                return preferred_log
            if preferred_log.exists() and os.access(preferred_log, os.W_OK):
                return preferred_log
            if preferred_log.parent.exists() and os.access(preferred_log.parent, os.W_OK):
                return preferred_log
    except Exception:
        pass

    # Legacy system paths
    system_paths = [Path("/var/log/apt-pac.log"), Path("/run/log/apt-pac.log")]

    log_file = None

    # Try system paths if root or if we have write access
    for path in system_paths:
        try:
            if not path.parent.exists():
                continue

            if uid == 0:
                log_file = path
                break
            elif path.exists() and os.access(path, os.W_OK):
                log_file = path
                break
            elif not path.exists() and os.access(path.parent, os.W_OK):
                log_file = path
                break
        except Exception:
            continue

    # Fallback to user local state
    if not log_file:
        user_log = _user_history_log_path()
        try:
            user_log.parent.mkdir(parents=True, exist_ok=True)
            log_file = user_log
        except Exception:
            # Last resort: just don't log if we can't create user dir
            return None

    return log_file


def log_action(apt_cmd, extra_args, config=None):
    """
    Logs the executed command and arguments to the determined log file.
    Format: YYYY-MM-DD HH:MM:SS [USER] apt-pac <command> <args>
    """
    log_path = setup_logger(config=config)
    if not log_path:
        return

    try:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")

        # Get real user if running via sudo/doas
        sudo_user = os.environ.get("SUDO_USER") or os.environ.get("DOAS_USER")
        current_user = getpass.getuser()

        if sudo_user and sudo_user != current_user:
            user_str = f"{sudo_user}(as {current_user})"
        else:
            user_str = current_user

        # Reconstruct command string
        args_str = " ".join(extra_args)
        log_entry = f"{timestamp} [{user_str}] apt-pac {apt_cmd} {args_str}\n"

        with open(log_path, "a", encoding="utf-8") as f:
            f.write(log_entry)

    except Exception:
        # Silently fail logging (should not crash the app)
        pass


def _normalize_alpm_timestamp(raw_ts: str) -> str:
    """Convert ISO-like ALPM timestamp 'YYYY-MM-DDTHH:MM:SS+0000' to 'YYYY-MM-DD HH:MM:SS'."""
    if "T" in raw_ts and len(raw_ts) >= 19:
        return raw_ts[:19].replace("T", " ")
    return raw_ts


def parse_pacman_log(log_path: Path | None = None, config=None) -> list[PacmanLogEvent]:
    """Parse ALPM package change events from pacman.log safely."""
    if log_path is None:
        cfg = config if config is not None else get_config()
        configured = cfg.get("logging", "pacman_log", "/var/log/pacman.log")
        path_str = configured.strip() if isinstance(configured, str) else ""
        log_path = Path(path_str or "/var/log/pacman.log")

    if not log_path.is_file():
        return []

    events: list[PacmanLogEvent] = []
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                match = _ALPM_EVENT_RE.match(line)
                if match:
                    events.append(
                        PacmanLogEvent(
                            timestamp=_normalize_alpm_timestamp(match.group("ts")),
                            action=match.group("action"),
                            package=match.group("pkg"),
                            version=match.group("ver"),
                        )
                    )
    except OSError:
        return []

    return events


def read_command_history(config=None) -> tuple[Path | None, list[str]]:
    """Read existing apt-pac command history log without creating files or directories."""
    for path in _candidate_log_paths(config=config):
        try:
            if path.is_file() and os.access(path, os.R_OK):
                with open(path, encoding="utf-8", errors="replace") as f:
                    lines = [line.rstrip("\n") for line in f if line.strip()]
                return path, lines
        except OSError:
            continue
    return None, []