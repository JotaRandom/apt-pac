"""
Modern apt-get / dpkg-style colored diffs and interactive review for
.pacnew, .pacsave, and .pacorig configuration files.
"""

import difflib
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rich.markup import escape

from . import aur, ui
from .config import get_config
from .i18n import _

PacFileKind = Literal["pacnew", "pacsave", "pacorig"]

_PAC_EXTS: tuple[PacFileKind, ...] = ("pacnew", "pacsave", "pacorig")

_INSTALLED_AS_RE = re.compile(
    r"^(?P<orig>\S+)\s+installed as\s+(?P<pac>\S+\.pacnew)\b", re.IGNORECASE
)
_SAVED_AS_RE = re.compile(
    r"^(?P<orig>\S+)\s+saved as\s+(?P<pac>\S+\.(?P<ext>pacsave|pacorig))\b",
    re.IGNORECASE,
)
_FALLBACK_PAC_RE = re.compile(
    r"(?P<pac>\S+\.(?P<ext>pacnew|pacsave|pacorig))\b", re.IGNORECASE
)


@dataclass(frozen=True)
class PacConfigChange:
    original: Path
    pacfile: Path
    kind: PacFileKind
    raw_message: str = ""


def _kind_from_path(path: Path) -> PacFileKind | None:
    suffix = path.suffix.lstrip(".").lower()
    if suffix == "pacnew":
        return "pacnew"
    if suffix == "pacsave":
        return "pacsave"
    if suffix == "pacorig":
        return "pacorig"
    return None


def parse_pacman_config_warning(message: str) -> PacConfigChange | None:
    """Parse a pacman LC_ALL=C warning line for .pacnew/.pacsave/.pacorig files."""
    text = message.strip()
    if not text:
        return None

    m = _INSTALLED_AS_RE.match(text)
    if m:
        return PacConfigChange(
            original=Path(m.group("orig")),
            pacfile=Path(m.group("pac")),
            kind="pacnew",
            raw_message=text,
        )

    m = _SAVED_AS_RE.match(text)
    if m:
        ext = m.group("ext").lower()
        kind: PacFileKind = "pacorig" if ext == "pacorig" else "pacsave"
        return PacConfigChange(
            original=Path(m.group("orig")),
            pacfile=Path(m.group("pac")),
            kind=kind,
            raw_message=text,
        )

    m = _FALLBACK_PAC_RE.search(text)
    if m:
        pac_path = Path(m.group("pac"))
        ext = m.group("ext").lower()
        kind = "pacnew" if ext == "pacnew" else ("pacorig" if ext == "pacorig" else "pacsave")
        orig_str = str(pac_path)[: -(len(ext) + 1)]
        return PacConfigChange(
            original=Path(orig_str),
            pacfile=pac_path,
            kind=kind,
            raw_message=text,
        )

    return None


def parse_pacman_config_warnings(messages: Sequence[str]) -> list[PacConfigChange]:
    """Parse and deduplicate pacman configuration warnings by pacfile path."""
    changes: list[PacConfigChange] = []
    seen: set[Path] = set()
    for msg in messages:
        change = parse_pacman_config_warning(msg)
        if change is None or change.pacfile in seen:
            continue
        seen.add(change.pacfile)
        changes.append(change)
    return changes


def find_system_pacfiles(
    search_paths: Sequence[Path] | None = None,
) -> list[PacConfigChange]:
    """Scan directories or explicit file paths for .pacnew/.pacsave/.pacorig files."""
    roots = list(search_paths) if search_paths is not None else [Path("/etc")]
    found: dict[Path, PacConfigChange] = {}

    for root in roots:
        if root.is_file():
            kind = _kind_from_path(root)
            if kind is not None:
                orig = Path(str(root)[: -(len(kind) + 1)])
                found[root] = PacConfigChange(original=orig, pacfile=root, kind=kind)
            continue

        if not root.is_dir():
            continue

        for dirpath, _dirnames, filenames in os.walk(
            root, followlinks=False, onerror=lambda _e: None
        ):
            base = Path(dirpath)
            for fname in filenames:
                fpath = base / fname
                kind = _kind_from_path(fpath)
                if kind is not None and fpath not in found:
                    orig = Path(str(fpath)[: -(len(kind) + 1)])
                    found[fpath] = PacConfigChange(
                        original=orig, pacfile=fpath, kind=kind
                    )

    return sorted(found.values(), key=lambda c: str(c.pacfile))


def _is_writable_target(path: Path) -> bool:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return True
    parent_writable = os.access(path.parent, os.W_OK)
    if path.exists():
        return parent_writable and os.access(path, os.W_OK)
    return parent_writable


def _read_text_lines(path: Path) -> tuple[list[str] | None, str | None]:
    raw: bytes
    try:
        raw = path.read_bytes()
    except PermissionError:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return None, "unreadable"
        try:
            cmd = aur.get_privilege_command("root", ["cat", str(path)])
            res = subprocess.run(cmd, capture_output=True, check=False)
            if res.returncode != 0:
                return None, "unreadable"
            raw = res.stdout
        except Exception:
            return None, "unreadable"
    except OSError:
        return None, "unreadable"

    if b"\x00" in raw[:8192]:
        return None, "binary"

    text = raw.decode("utf-8", errors="replace")
    return text.splitlines(keepends=True), None


def _move_file(src: Path, dst: Path) -> bool:
    try:
        if _is_writable_target(src) and _is_writable_target(dst):
            shutil.move(str(src), str(dst))
            return True
        cmd = aur.get_privilege_command("root", ["mv", "-f", str(src), str(dst)])
        res = subprocess.run(cmd, check=False)
        return res.returncode == 0
    except OSError:
        return False


def _remove_file(path: Path) -> bool:
    try:
        if _is_writable_target(path):
            path.unlink(missing_ok=True)
            return True
        cmd = aur.get_privilege_command("root", ["rm", "-f", str(path)])
        res = subprocess.run(cmd, check=False)
        return res.returncode == 0
    except OSError:
        return False


def _open_editor(paths: list[Path]) -> None:
    existing = [p for p in paths if p.exists()]
    if not existing:
        return

    config = get_config()
    editor = (
        config.get("tools", "editor", "")
        or os.environ.get("EDITOR")
        or shutil.which("nano")
        or shutil.which("vi")
        or "vi"
    )
    cmd = [editor] + [str(p) for p in existing]
    if any(not _is_writable_target(p) for p in existing):
        cmd = aur.get_privilege_command("root", cmd)
    subprocess.run(cmd, check=False)


def generate_unified_diff(
    change: PacConfigChange,
) -> tuple[list[str] | None, str | None]:
    """Generate unified diff lines for a PacConfigChange."""
    if not change.pacfile.exists():
        return None, "unreadable"

    if not change.original.exists():
        if change.kind == "pacsave":
            return None, "missing_original"
        return None, "unreadable"

    if change.kind == "pacnew":
        old_path, new_path = change.original, change.pacfile
    else:
        old_path, new_path = change.pacfile, change.original

    old_lines, err = _read_text_lines(old_path)
    if err is not None or old_lines is None:
        return None, err or "unreadable"

    new_lines, err = _read_text_lines(new_path)
    if err is not None or new_lines is None:
        return None, err or "unreadable"

    diff = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=str(old_path),
            tofile=str(new_path),
            n=3,
        )
    )
    return diff, None


def print_colored_diff(
    change: PacConfigChange,
    max_lines: int | None = None,
    target_console=None,
) -> bool:
    """Render a colored unified diff in modern apt-get/dpkg style."""
    con = target_console if target_console is not None else ui.console
    linux_vt = ui.is_linux_console(con)
    rule_char = "-" if linux_vt else "─"
    ellip = "..." if linux_vt else "…"

    diff_lines, status = generate_unified_diff(change)

    if status == "missing_original":
        con.rule(
            title=f"[bold yellow]{escape(str(change.pacfile))}[/bold yellow]",
            characters=rule_char,
        )
        con.print(
            f"[magenta]{_('N:')}[/magenta] "
            f"{_('Original configuration file was removed; showing saved backup:')}",
            highlight=False,
        )
        lines, err = _read_text_lines(change.pacfile)
        if err == "binary":
            con.print(
                f"[bold yellow]{_('W:')}[/bold yellow] "
                f"{_('Binary configuration file cannot be diffed:')} {escape(str(change.pacfile))}",
                highlight=False,
            )
            con.rule(characters=rule_char)
            return False
        if lines is None:
            con.print(
                f"[bold yellow]{_('W:')}[/bold yellow] "
                f"{_('Unable to read configuration file for diff:')} {escape(str(change.pacfile))}",
                highlight=False,
            )
            con.rule(characters=rule_char)
            return False
        shown = lines[:max_lines] if max_lines is not None else lines
        for line in shown:
            safe_line = escape(line.rstrip("\n"))
            con.print(f"[dim]{safe_line}[/dim]", highlight=False)
        if max_lines is not None and len(lines) > max_lines:
            more_txt = _("{count} more lines").format(count=len(lines) - max_lines)
            con.print(f"[dim]{ellip} ({more_txt})[/dim]", highlight=False)
        con.rule(characters=rule_char)
        return True

    if status == "binary":
        con.print(
            f"[bold yellow]{_('W:')}[/bold yellow] "
            f"{_('Binary configuration file cannot be diffed:')} {escape(str(change.pacfile))}",
            highlight=False,
        )
        return False

    if status == "unreadable" or diff_lines is None:
        con.print(
            f"[bold yellow]{_('W:')}[/bold yellow] "
            f"{_('Unable to read configuration file for diff:')} {escape(str(change.pacfile))}",
            highlight=False,
        )
        return False

    if not diff_lines:
        con.print(
            f"[green]{_('Files are identical (no differences).')}[/green]",
            highlight=False,
        )
        return True

    con.rule(
        title=f"[bold]{escape(change.original.name)}[/bold] [{escape(change.kind)}]",
        characters=rule_char,
    )
    shown = diff_lines[:max_lines] if max_lines is not None else diff_lines
    for raw_line in shown:
        line = raw_line.rstrip("\n")
        safe = escape(line)
        if line.startswith("--- "):
            con.print(f"[bold red]{safe}[/bold red]", highlight=False)
        elif line.startswith("+++ "):
            con.print(f"[bold green]{safe}[/bold green]", highlight=False)
        elif line.startswith("@@ "):
            con.print(f"[bold cyan]{safe}[/bold cyan]", highlight=False)
        elif line.startswith("-"):
            con.print(f"[red]{safe}[/red]", highlight=False)
        elif line.startswith("+"):
            con.print(f"[green]{safe}[/green]", highlight=False)
        else:
            con.print(f"[dim]{safe}[/dim]", highlight=False)

    if max_lines is not None and len(diff_lines) > max_lines:
        more_txt = _("{count} more lines").format(count=len(diff_lines) - max_lines)
        con.print(f"[dim]{ellip} ({more_txt})[/dim]", highlight=False)

    con.rule(characters=rule_char)
    return True


def prompt_conffile_action(
    change: PacConfigChange,
    auto_confirm: bool = False,
    target_console=None,
) -> str:
    """
    Display a modern apt-get / dpkg-style conffile conflict prompt.
    Returns one of: 'installed', 'kept', 'removed', 'restored'.
    """
    con = target_console if target_console is not None else ui.console
    orig_exists = change.original.exists()
    is_pacnew = change.kind == "pacnew"
    is_missing_pacsave = change.kind == "pacsave" and not orig_exists

    con.print()
    con.print(
        f"[bold yellow]{_('Configuration file')}[/bold yellow] "
        f"[bold white]'{escape(str(change.original))}'[/bold white]",
        highlight=False,
    )
    if is_pacnew:
        con.print(
            f" [bold cyan]==>[/bold cyan] {_('Modified (by you or by a script) since installation.')}",
            highlight=False,
        )
        con.print(
            f" [bold cyan]==>[/bold cyan] {_('Package distributor has shipped an updated version.')}",
            highlight=False,
        )
    elif is_missing_pacsave:
        con.print(
            f" [bold cyan]==>[/bold cyan] {_('Saved locally modified configuration file before package removal.')}",
            highlight=False,
        )
        con.print(
            f" [bold cyan]==>[/bold cyan] {_('Backup file:')} [bold]{escape(str(change.pacfile))}[/bold]",
            highlight=False,
        )
    else:
        con.print(
            f" [bold cyan]==>[/bold cyan] {_('Locally modified configuration file was saved as:')} "
            f"[bold]{escape(str(change.pacfile))}[/bold]",
            highlight=False,
        )
        con.print(
            f" [bold cyan]==>[/bold cyan] {_('Package distributor installed a new version.')}",
            highlight=False,
        )

    if auto_confirm:
        print_colored_diff(change, max_lines=40, target_console=con)
        con.print(
            f"[dim]{_('Keeping your currently-installed version (non-interactive mode).')}[/dim]",
            highlight=False,
        )
        return "kept"

    con.print(
        f"   {_('What would you like to do about it ?  Your options are:')}",
        highlight=False,
    )
    if is_pacnew:
        opt_y_pacnew = _("install the package maintainer's version")
        con.print(
            f"    [bold green]Y[/bold green] {_('or')} [bold green]I[/bold green]  : "
            f"{opt_y_pacnew}",
            highlight=False,
        )
        con.print(
            f"    [bold cyan]N[/bold cyan] {_('or')} [bold cyan]O[/bold cyan]  : "
            f"{_('keep your currently-installed version')}",
            highlight=False,
        )
        con.print(
            f"      [bold yellow]D[/bold yellow]     : "
            f"{_('show the differences between the versions')}",
            highlight=False,
        )
        con.print(
            f"      [bold yellow]E[/bold yellow]     : "
            f"{_('edit / merge the files')}",
            highlight=False,
        )
        con.print(
            f"      [bold red]R[/bold red]     : "
            f"{_('keep current version and remove .pacnew/.pacsave')}",
            highlight=False,
        )
        con.print(
            f" {_('The default action is to keep your current version.')}",
            highlight=False,
        )
        prompt = (
            f"[bold]*** {escape(change.original.name)}[/bold] "
            f"(Y/I/N/O/D/E/R) \\[[bold]{_('default=N')}[/bold]] ? "
        )
    elif is_missing_pacsave:
        con.print(
            f"    [bold green]Y[/bold green] {_('or')} [bold green]I[/bold green]  : "
            f"{_('restore saved configuration file')}",
            highlight=False,
        )
        con.print(
            f"    [bold cyan]N[/bold cyan] {_('or')} [bold cyan]O[/bold cyan]  : "
            f"{_('keep the .pacsave backup')}",
            highlight=False,
        )
        con.print(
            f"      [bold yellow]D[/bold yellow]     : "
            f"{_('view saved configuration file')}",
            highlight=False,
        )
        con.print(
            f"      [bold red]R[/bold red]     : "
            f"{_('remove the .pacsave backup')}",
            highlight=False,
        )
        con.print(
            f" {_('The default action is to keep the backup file.')}",
            highlight=False,
        )
        prompt = (
            f"[bold]*** {escape(change.original.name)}[/bold] "
            f"(Y/I/N/O/D/R) \\[[bold]{_('default=N')}[/bold]] ? "
        )
    else:
        opt_y_save = _("keep the package maintainer's version and remove backup")
        con.print(
            f"    [bold green]Y[/bold green] {_('or')} [bold green]I[/bold green]  : "
            f"{opt_y_save}",
            highlight=False,
        )
        con.print(
            f"    [bold cyan]N[/bold cyan] {_('or')} [bold cyan]O[/bold cyan]  : "
            f"{_('leave files untouched for later review')}",
            highlight=False,
        )
        con.print(
            f"      [bold yellow]D[/bold yellow]     : "
            f"{_('show the differences between the versions')}",
            highlight=False,
        )
        con.print(
            f"      [bold yellow]E[/bold yellow]     : "
            f"{_('edit / merge the files')}",
            highlight=False,
        )
        con.print(
            f"      [bold red]R[/bold red]     : "
            f"{_('restore your saved backup version')}",
            highlight=False,
        )
        con.print(
            f" {_('The default action is to leave files untouched.')}",
            highlight=False,
        )
        prompt = (
            f"[bold]*** {escape(change.original.name)}[/bold] "
            f"(Y/I/N/O/D/E/R) \\[[bold]{_('default=N')}[/bold]] ? "
        )

    while True:
        try:
            answer = con.input(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            con.print()
            return "kept"

        if answer in ("", "n", "o"):
            con.print(
                f"[dim]{_('Keeping your currently-installed version.')}[/dim]",
                highlight=False,
            )
            return "kept"

        if answer == "d":
            print_colored_diff(change, max_lines=None, target_console=con)
            continue

        if answer == "e" and not is_missing_pacsave:
            _open_editor([change.original, change.pacfile])
            continue

        if answer in ("y", "i"):
            if is_pacnew:
                if _move_file(change.pacfile, change.original):
                    con.print(
                        f"[green]{_('Installing new version of config file')} "
                        f"{escape(str(change.original))} ...[/green]",
                        highlight=False,
                    )
                    return "installed"
                con.print(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to install config file:')} "
                    f"{escape(str(change.original))}",
                    highlight=False,
                )
                return "kept"
            if is_missing_pacsave:
                if _move_file(change.pacfile, change.original):
                    con.print(
                        f"[green]{_('Restoring config file')} "
                        f"{escape(str(change.original))} ...[/green]",
                        highlight=False,
                    )
                    return "restored"
                con.print(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to restore config file:')} "
                    f"{escape(str(change.original))}",
                    highlight=False,
                )
                return "kept"
            if _remove_file(change.pacfile):
                con.print(
                    f"[green]{_('Removing backup config file')} "
                    f"{escape(str(change.pacfile))} ...[/green]",
                    highlight=False,
                )
                return "installed"
            con.print(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to remove config file:')} "
                f"{escape(str(change.pacfile))}",
                highlight=False,
            )
            return "kept"

        if answer == "r":
            if is_pacnew or is_missing_pacsave:
                if _remove_file(change.pacfile):
                    con.print(
                        f"[yellow]{_('Removing')} {escape(str(change.pacfile))} ...[/yellow]",
                        highlight=False,
                    )
                    return "removed"
                con.print(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to remove config file:')} "
                    f"{escape(str(change.pacfile))}",
                    highlight=False,
                )
                return "kept"
            if _move_file(change.pacfile, change.original):
                con.print(
                    f"[green]{_('Restoring config file')} "
                    f"{escape(str(change.original))} ...[/green]",
                    highlight=False,
                )
                return "restored"
            con.print(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to restore config file:')} "
                f"{escape(str(change.original))}",
                highlight=False,
            )
            return "kept"

        con.print(
            f"[yellow]{_('Please enter a valid option.')}[/yellow]",
            highlight=False,
        )


def handle_pacnew_changes(
    changes: Sequence[PacConfigChange],
    interactive: bool = True,
    auto_confirm: bool = False,
    target_console=None,
) -> list[str]:
    """Process a sequence of PacConfigChange entries and return taken actions."""
    actions: list[str] = []
    use_auto = auto_confirm or not interactive
    for change in changes:
        if not change.pacfile.exists():
            continue
        action = prompt_conffile_action(
            change,
            auto_confirm=use_auto,
            target_console=target_console,
        )
        actions.append(action)
    return actions
