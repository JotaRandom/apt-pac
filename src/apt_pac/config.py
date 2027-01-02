"""
Configuration management for apt-pac.

Hierarchy:
1. Global: /etc/apt-pac/config.toml (system-wide defaults)
2. User: ~/.config/apt-pac/config.toml (user overrides)

Directory fallback logic:
- Config: $XDG_CONFIG_HOME/apt-pac → ~/.config/apt-pac → ~/.apt-pac → /etc/apt-pac (readonly)
- Cache: $XDG_CACHE_HOME/apt-pac → ~/.cache/apt-pac → /tmp/apt-pac-cache → None (error)

If user config doesn't exist, it's auto-created from global.
If user config has errors, falls back to global gracefully.
"""

import os
import shutil
from pathlib import Path
from typing import Any

# Default configuration values (used as ultimate fallback)
DEFAULT_CONFIG = {
    "safeguards": {
        "mass_removal_threshold": 20,
        "warn_partial_upgrades": True,
        "review_pkgbuild": "ask",  # ask | auto | never
        "snapshot_tool": "auto",  # auto | snapper | timeshift | none
    },
    "tools": {
        "privilege_tool": "auto",  # auto, sudo, doas, run0
        "build_user": "auto",  # auto = SUDO_USER, or specific username
        "editor": "",  # Empty = use $EDITOR
    },
    "ui": {
        "show_output": "apt-pac",  # apt-pac, apt, pacman
        "force_colors": False,
        "verbosity": 1,
        "show_pacman_command": False,
    },
    "defaults": {
        "always_sync_files": True,
        "check_vcs_updates": True,
    },
    "directories": {
        "cache_dir": "",  # Empty = auto-detect with XDG fallback
        "locale_dir": "", # Custom locale directory (parsed manually in i18n.py)
    },
    "performance": {
        "rpc_cache_ttl": 30,  # minutes
        "compiler_cache_hints": True,
    },
    "logging": {
        "enabled": True,
        "log_file": "",
        "pacman_log": "/var/log/pacman.log",
    },
    "aur": {
        "ssh_key": "",
        "ssh_host": "aur.archlinux.org",
        "ssh_user": "aur",
    },
}

DEFAULT_CONFIG_TOML = """# apt-pac Configuration File
# This file controls apt-pac wrapper behavior.
# System configuration (repos, mirrors, etc.) is still in /etc/pacman.conf

[safeguards]
# Warn when removing more than this many packages
mass_removal_threshold = 20

# Warn about partial upgrades (installing packages when updates available)
warn_partial_upgrades = true

# Review PKGBUILD before building AUR packages
# "ask"   = always show the PKGBUILD and ask (default, recommended)
# "auto"  = only prompt when suspicious patterns are found
# "never" = skip review (NOT recommended)
review_pkgbuild = "ask"

# Snapshot tool used by 'apt-pac rollback': "auto", "snapper", "timeshift", or "none"
snapshot_tool = "auto"

[tools]
# Privilege escalation tool: "auto", "sudo", "doas", "run0"
# "auto" tries run0 > doas > sudo in order
privilege_tool = "auto"

# User to build AUR packages as (when running via sudo)
# Options: "auto" (use SUDO_USER), or specific username
# Default: "auto"
build_user = "auto"

# Editor for edit-sources command and PKGBUILD review (empty = use $EDITOR)
editor = ""

[ui]
# Output format: "apt-pac", "apt", or "pacman"
# - "apt-pac" or "apt": Formatted, colorized APT-style output (default)
# - "pacman": Show raw pacman output without formatting
show_output = "apt-pac"

# Force colors even in non-TTY environments
force_colors = false

# Verbosity level: 0 (quiet), 1 (normal), 2 (verbose), 3 (debug)
verbosity = 1

# Show the actual pacman command before executing
show_pacman_command = false

[defaults]
# Always sync file database (-Fy) during upgrade
always_sync_files = true

# Check upstream revisions for AUR VCS packages (-git, -svn, -hg, -bzr, -darcs)
check_vcs_updates = true

[directories]
# Custom cache directory (empty = auto-detect)
# If set, overrides XDG fallback logic
cache_dir = ""

# Custom locale directory (optional)
locale_dir = ""

[performance]
# Time to live for AUR RPC cache in minutes (0 = disable cache)
rpc_cache_ttl = 30

# Suggest ccache/sccache when building C/C++ or Rust AUR packages without a compiler cache
compiler_cache_hints = true

[logging]
# Enable or disable saving apt-pac command history logs
enabled = true

# Custom log file path (empty = auto-detect:
# /var/log/apt-pac/history.log -> /var/log/apt-pac.log ->
# /run/log/apt-pac.log -> $XDG_STATE_HOME/apt-pac/history.log)
log_file = ""

# Path to pacman's log file (used by 'apt-pac history' / analytics)
pacman_log = "/var/log/pacman.log"

[aur]
# SSH private key used for AUR actions (vote, unvote, flag, unflag)
# Empty = use default ~/.ssh/config or ssh-agent (e.g. "~/.ssh/aur")
ssh_key = ""

# AUR SSH host and user (defaults match official Arch Linux AUR)
ssh_host = "aur.archlinux.org"
ssh_user = "aur"
"""

def _get_config_dir() -> Path | None:
    """
    Get config directory with fallback logic.

    Priority:
    1. $XDG_CONFIG_HOME/apt-pac
    2. ~/.config/apt-pac
    3. ~/.apt-pac
    4. /etc/apt-pac (read-only, last resort)
    """
    # Try XDG_CONFIG_HOME
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    if xdg_config:
        config_dir = Path(xdg_config) / "apt-pac"
        if _try_create_dir(config_dir):
            return config_dir

    # Try ~/.config/apt-pac
    home = os.environ.get("HOME")
    if home:
        config_dir = Path(home) / ".config" / "apt-pac"
        if _try_create_dir(config_dir):
            return config_dir

        # Try ~/.apt-pac
        config_dir = Path(home) / ".apt-pac"
        if _try_create_dir(config_dir):
            return config_dir

    # Last resort: /etc/apt-pac (read-only)
    return Path("/etc/apt-pac")

def _get_cache_dir(custom_path: str | None = None) -> Path | None:
    """
    Get cache directory with fallback logic.

    Priority:
    0. Custom path from config (if provided)
    1. $XDG_CACHE_HOME/apt-pac
    2. ~/.cache/apt-pac
    3. $XDG_RUNTIME_DIR/apt-pac (systemd user runtime dir)
    4. /run/user/$UID/apt-pac (systemd runtime fallback)
    5. /tmp/apt-pac-cache
    6. None (system is read-only, critical error)
    """
    # 0. Try custom path from config
    if custom_path:
        cache_dir = Path(custom_path)
        if _try_create_dir(cache_dir):
            return cache_dir

    # 1. Try XDG_CACHE_HOME
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        cache_dir = Path(xdg_cache) / "apt-pac"
        if _try_create_dir(cache_dir):
            return cache_dir

    # 2. Try ~/.cache/apt-pac
    home = os.environ.get("HOME")
    if home:
        cache_dir = Path(home) / ".cache" / "apt-pac"
        if _try_create_dir(cache_dir):
            return cache_dir

    # 3. Try XDG_RUNTIME_DIR (systemd user runtime)
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        cache_dir = Path(xdg_runtime) / "apt-pac"
        if _try_create_dir(cache_dir):
            return cache_dir

    # 4. Try systemd runtime directory fallback
    uid = os.getuid() if hasattr(os, 'getuid') else None
    if uid is not None:
        cache_dir = Path(f"/run/user/{uid}/apt-pac")
        if _try_create_dir(cache_dir):
            return cache_dir

    # 5. Try /tmp/apt-pac-cache
    cache_dir = Path("/tmp") / "apt-pac-cache"
    if _try_create_dir(cache_dir):
        return cache_dir

    # 6. All failed - critical error
    return None

def _try_create_dir(path: Path) -> bool:
    """Try to create directory. Returns True if successful or already exists."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        # Test write access
        test_file = path / ".write_test"
        test_file.touch()
        test_file.unlink()
        return True
    except OSError:
        return False

class Config:
    def __init__(self):
        # Determine config directory with fallback logic
        self.global_config_path = Path("/etc/apt-pac/config.toml")
        self.config_dir = _get_config_dir()

        # Determine user config file path
        if self.config_dir and self.config_dir != Path("/etc/apt-pac"):
            self.user_config_path = self.config_dir / "config.toml"
        else:
            self.user_config_path = None

        # Load configuration hierarchy: defaults -> global -> user
        self.data = self._deep_copy(DEFAULT_CONFIG)
        self._load()

        # Get custom cache dir from config (if set)
        custom_cache = self.data.get("directories", {}).get("cache_dir", "")
        self.cache_dir = _get_cache_dir(custom_cache if custom_cache else None)

        # Warn if cache is unavailable
        if self.cache_dir is None:
            import sys

            from .i18n import _
            print(f"{_('W:')} {_('Cannot create cache directory - system appears to be read-only')}", file=sys.stderr)
            print(f"{_('W:')} ABS/AUR {_('features will not be available')}", file=sys.stderr)

    def _deep_copy(self, d: dict) -> dict:
        """Deep copy a dictionary."""
        import copy
        return copy.deepcopy(d)

    def _load(self):
        """Load configuration with hierarchical fallback (defaults -> global -> user)."""
        # 1. Load global defaults first if present
        self._try_load_config(self.global_config_path)

        # 2. Ensure user config exists and merge user overrides on top
        if self.user_config_path:
            self._ensure_user_config()
            self._try_load_config(self.user_config_path)

    def _ensure_user_config(self):
        """Ensure user config exists, creating from global or defaults."""
        if not self.user_config_path:
            return

        if self.user_config_path.exists():
            return

        # Try to copy from global
        if self.global_config_path.exists():
            try:
                shutil.copy2(self.global_config_path, self.user_config_path)
                return
            except OSError:
                pass  # Fall through to create from defaults

        # Create from defaults
        try:
            with open(self.user_config_path, "w", encoding="utf-8") as f:
                f.write(DEFAULT_CONFIG_TOML)
        except OSError:
            pass  # Can't create config, will use defaults

    def _try_load_config(self, config_path: Path) -> bool:
        """Try to load a config file. Returns True if successful."""
        if not config_path or not config_path.exists():
            return False

        try:
            import tomllib

            with open(config_path, "rb") as f:
                loaded_config = tomllib.load(f)

                # Validate and merge with defaults
                if self._validate_config(loaded_config):
                    self._deep_merge(self.data, loaded_config)
                    return True
                else:
                    # Invalid config, don't use it
                    return False

        except Exception:
            # Parse error or other issue
            return False

    def _validate_config(self, config: Any) -> bool:
        """Validate config structure and values."""
        # Basic structure check
        if not isinstance(config, dict):
            return False

        # Validate specific options
        if "ui" in config and isinstance(config["ui"], dict):
            show_output = config["ui"].get("show_output")
            if show_output and show_output not in ["apt-pac", "apt", "pacman"]:
                config["ui"]["show_output"] = "apt-pac"
            if "verbosity" in config["ui"]:
                v = config["ui"]["verbosity"]
                if isinstance(v, bool) or not isinstance(v, int):
                    config["ui"]["verbosity"] = DEFAULT_CONFIG["ui"]["verbosity"]
            for bkey in ("force_colors", "show_pacman_command"):
                if bkey in config["ui"] and not isinstance(config["ui"][bkey], bool):
                    config["ui"][bkey] = DEFAULT_CONFIG["ui"][bkey]

        if "tools" in config and isinstance(config["tools"], dict):
            privilege_tool = config["tools"].get("privilege_tool")
            if privilege_tool and privilege_tool not in ["auto", "sudo", "doas", "run0"]:
                config["tools"]["privilege_tool"] = "auto"

        if "safeguards" in config and isinstance(config["safeguards"], dict):
            review = config["safeguards"].get("review_pkgbuild")
            if review is not None and str(review).lower() not in (
                "ask", "auto", "never", "true", "false", "1", "0", "yes", "no"
            ):
                config["safeguards"]["review_pkgbuild"] = "ask"
            if "mass_removal_threshold" in config["safeguards"]:
                t = config["safeguards"]["mass_removal_threshold"]
                if isinstance(t, bool) or not isinstance(t, int):
                    config["safeguards"]["mass_removal_threshold"] = DEFAULT_CONFIG[
                        "safeguards"
                    ]["mass_removal_threshold"]
            if "warn_partial_upgrades" in config["safeguards"] and not isinstance(
                config["safeguards"]["warn_partial_upgrades"], bool
            ):
                config["safeguards"]["warn_partial_upgrades"] = DEFAULT_CONFIG[
                    "safeguards"
                ]["warn_partial_upgrades"]
            snap_tool = config["safeguards"].get("snapshot_tool")
            if snap_tool is not None and (
                not isinstance(snap_tool, str)
                or snap_tool.lower() not in ("auto", "snapper", "timeshift", "none")
            ):
                config["safeguards"]["snapshot_tool"] = DEFAULT_CONFIG["safeguards"][
                    "snapshot_tool"
                ]

        if "defaults" in config and isinstance(config["defaults"], dict):
            for bkey in ("always_sync_files", "check_vcs_updates"):
                if bkey in config["defaults"] and not isinstance(
                    config["defaults"][bkey], bool
                ):
                    config["defaults"][bkey] = DEFAULT_CONFIG["defaults"][bkey]

        if "performance" in config and isinstance(config["performance"], dict):
            if "rpc_cache_ttl" in config["performance"]:
                ttl = config["performance"]["rpc_cache_ttl"]
                if isinstance(ttl, bool) or not isinstance(ttl, int):
                    config["performance"]["rpc_cache_ttl"] = DEFAULT_CONFIG[
                        "performance"
                    ]["rpc_cache_ttl"]
            if "compiler_cache_hints" in config["performance"] and not isinstance(
                config["performance"]["compiler_cache_hints"], bool
            ):
                config["performance"]["compiler_cache_hints"] = DEFAULT_CONFIG[
                    "performance"
                ]["compiler_cache_hints"]

        if "logging" in config and isinstance(config["logging"], dict):
            if "enabled" in config["logging"] and not isinstance(
                config["logging"]["enabled"], bool
            ):
                config["logging"]["enabled"] = DEFAULT_CONFIG["logging"]["enabled"]
            for skey in ("log_file", "pacman_log"):
                if skey in config["logging"] and not isinstance(
                    config["logging"][skey], str
                ):
                    config["logging"][skey] = DEFAULT_CONFIG["logging"][skey]

        if "aur" in config and isinstance(config["aur"], dict):
            if "ssh_key" in config["aur"] and not isinstance(
                config["aur"]["ssh_key"], str
            ):
                config["aur"]["ssh_key"] = DEFAULT_CONFIG["aur"]["ssh_key"]
            for skey in ("ssh_host", "ssh_user"):
                if skey in config["aur"] and (
                    not isinstance(config["aur"][skey], str)
                    or not config["aur"][skey].strip()
                ):
                    config["aur"][skey] = DEFAULT_CONFIG["aur"][skey]

        return True

    def _deep_merge(self, base: dict, update: dict):
        """Deep merge update dict into base dict."""
        for key, value in update.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                self._deep_merge(base[key], value)
            else:
                base[key] = value

    def get(self, section: str, key: str, default: Any = None) -> Any:
        """Get configuration value."""
        return self.data.get(section, {}).get(key, default)

    def get_cache_dir(self) -> Path | None:
        """Get cache directory path. Returns None if unavailable."""
        return self.cache_dir

# Global config instance
_config = None

def get_config() -> Config:
    """Get the global config instance."""
    global _config
    if _config is None:
        _config = Config()
    return _config
