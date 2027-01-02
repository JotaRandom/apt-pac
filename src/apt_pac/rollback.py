"""System snapshot and emergency rollback integration for apt-pac."""

import os
import shutil
import subprocess

from .i18n import _


def detect_snapshot_tool(config=None) -> str | None:
    """Return active snapshot tool ('snapper' or 'timeshift'), or None."""
    pref = "auto"
    if config is not None:
        raw = config.get("safeguards", "snapshot_tool", "auto")
        if isinstance(raw, str) and raw.strip():
            pref = raw.strip().lower()

    if pref == "none":
        return None
    if pref in ("snapper", "timeshift"):
        return pref if shutil.which(pref) else None
    for candidate in ("snapper", "timeshift"):
        if shutil.which(candidate):
            return candidate
    return None


def _maybe_elevate(cmd: list[str], config=None) -> list[str]:
    """Prefix cmd with configured privilege escalation tool when not root."""
    if os.getuid() == 0:
        return cmd
    pref = "auto"
    if config is not None:
        raw = config.get("tools", "privilege_tool", "auto")
        if isinstance(raw, str) and raw.strip():
            pref = raw.strip().lower()

    if pref != "auto":
        return [pref] + cmd if shutil.which(pref) else cmd
    for candidate in ("run0", "doas", "sudo"):
        if shutil.which(candidate):
            return [candidate] + cmd
    return cmd


def _run_snapshot_cmd(cmd: list[str], simulate: bool = False) -> tuple[bool, str]:
    """Execute a snapshot command and return (ok, combined_output)."""
    if simulate:
        return True, " ".join(cmd)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as e:
        return False, str(e)
    output = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    return res.returncode == 0, output


def list_snapshots(tool: str, config=None, simulate: bool = False) -> tuple[bool, str]:
    """List available snapshots using snapper or timeshift."""
    if tool == "snapper":
        base = ["snapper", "list"]
    elif tool == "timeshift":
        base = ["timeshift", "--list"]
    else:
        return False, _("Unsupported snapshot tool: {tool}").format(tool=tool)
    return _run_snapshot_cmd(_maybe_elevate(base, config=config), simulate=simulate)


def create_snapshot(
    tool: str,
    description: str = "",
    config=None,
    simulate: bool = False,
) -> tuple[bool, str]:
    """Create a system snapshot with an optional description/comment."""
    desc = description.strip() or "apt-pac manual snapshot"
    if tool == "snapper":
        base = ["snapper", "create", "--description", desc]
    elif tool == "timeshift":
        base = ["timeshift", "--create", "--comments", desc]
    else:
        return False, _("Unsupported snapshot tool: {tool}").format(tool=tool)
    return _run_snapshot_cmd(_maybe_elevate(base, config=config), simulate=simulate)


def restore_snapshot(
    tool: str,
    snapshot_id: str,
    config=None,
    simulate: bool = False,
) -> tuple[bool, str]:
    """Restore/rollback to the given snapshot identifier."""
    snap_id = snapshot_id.strip()
    if not snap_id:
        return False, _("No snapshot ID specified.")
    if tool == "snapper":
        base = ["snapper", "rollback", snap_id]
    elif tool == "timeshift":
        base = ["timeshift", "--restore", "--snapshot", snap_id]
    else:
        return False, _("Unsupported snapshot tool: {tool}").format(tool=tool)
    return _run_snapshot_cmd(_maybe_elevate(base, config=config), simulate=simulate)
