import codecs
import errno
import fnmatch
import html
import os
import re
import select
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal

from rich import box
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.markup import escape
from rich.measure import Measurement
from rich.padding import Padding
from rich.panel import Panel
from rich.progress import (
    Progress,
    ProgressColumn,
    Task,
    TextColumn,
)
from rich.table import Column, Table
from rich.text import Text

from . import alpm_helper, aur, local_repo, pacnew, rollback, ui
from .config import get_config
from .i18n import _
from .ui import (
    console,
    format_aur_search_results,
    format_search_results,
    format_show,
    print_apt_download_line,
    print_columnar_list,
    print_command,
    print_error,
    print_info,
    print_reading_status,
    print_success,
    print_transaction_summary,
)

_ORIGINAL_POPEN = subprocess.Popen


def run_pacman(cmd, **kwargs):
    """
    Wrapper for subprocess.run that forces LC_ALL=C for consistent English output.
    Use this instead of subprocess.run when calling pacman to avoid locale issues.
    """
    env = kwargs.get("env", os.environ.copy())
    env["LC_ALL"] = "C"
    kwargs["env"] = env
    return subprocess.run(cmd, **kwargs)


def _confirm_yes(prompt) -> bool:
    """Confirm a [Y/n] prompt accepting Enter (empty string) as Yes."""
    try:
        resp = console.input(prompt)
    except (EOFError, KeyboardInterrupt):
        console.print()
        return False
    if isinstance(resp, str):
        ans = resp.strip().lower()
        return ans == "" or ans.startswith("y")
    return bool(resp)


COMMAND_MAP = {
    "update": ["-Sy"],
    "upgrade": ["-Syu"],
    "dist-upgrade": ["-Syu"],
    "full-upgrade": ["-Syu"],
    "install": ["-S"],
    "remove": ["-R"],
    "purge": ["-Rns"],
    "autoremove": ["-Rns", "$(pacman -Qdtq)"],
    "search": ["-Ss"],
    "show": ["-Si"],
    "list": ["-Q"],
    "clean": ["-Scc"],
    "autoclean": ["-Sc"],
    "file-search": ["-F"],
    "edit-sources": ["edit-sources"],
    "depends": ["-Qi"],  # Fallback
    "rdepends": ["-Qi"],  # Fallback
    "scripts": ["-Qii"],  # Fallback
    "reinstall": ["-S"],
    "policy": ["-Si"],
    "apt-mark": ["-D"],
    "mark": ["-D"],  # Alias for apt-mark
    "download": ["-Sw"],
    "changelog": ["-Qc"],
    # Advanced commands
    "pkgnames": ["-Slq"],
    "check": ["-Dk"],
    "stats": ["stats"],  # Custom implementation
    "source": ["pkgctl", "repo", "clone"],
    "build-dep": ["build-dep"],  # Educational message
    "dotty": ["pactree", "-g"],  # GraphViz dependency graph
    "madison": ["madison"],  # Custom implementation
    "config": ["config"],  # Show pacman.conf
    "config-diff": ["config-diff"],  # Diff/review .pacnew/.pacsave/.pacorig
    "pacdiff": ["config-diff"],  # Alias for config-diff
    "apt-key": ["pacman-key"],  # GPG key management
    "key": ["pacman-key"],  # Alias for apt-key
    "add-repository": ["add-repository"],  # Educational message
    "showsrc": ["showsrc"],  # Placeholder for ABS+AUR
    "help": ["help"],  # Show package manpage
    "news": ["news"],  # Show Arch Linux news
    "history": ["history"],  # Show pacman/apt-pac history & analytics
    "log": ["history"],  # Alias for history
    "aur": ["aur"],  # AUR SSH actions & --aur mirrors
    "repo": ["repo"],  # Local custom pacman repository management
    "rollback": ["rollback"],  # System snapshot & emergency rollback
    # Easter Eggs
    "moo": [],
    "pacman": [],
}

NEED_SUDO = {
    "update",
    "upgrade",
    "dist-upgrade",
    "full-upgrade",
    "install",
    "reinstall",
    "remove",
    "purge",
    "autoremove",
    "clean",
    "autoclean",
    "edit-sources",
    "apt-mark",
    "mark",
    "download",
}


def parse_pacman_size(size_str):
    """Parse '22.27 MiB' style strings to bytes."""
    if not size_str or size_str.strip() in ["N/A", ""]:
        return 0

    parts = size_str.strip().split()
    if len(parts) != 2:
        return 0

    try:
        value = float(parts[0])
        unit = parts[1]

        if unit == "B":
            return int(value)
        elif unit == "KiB":
            return int(value * 1024)
        elif unit == "MiB":
            return int(value * 1024 * 1024)
        elif unit == "GiB":
            return int(value * 1024 * 1024 * 1024)
        elif unit == "TiB":
            return int(value * 1024 * 1024 * 1024 * 1024)
        else:
            return 0
    except (ValueError, IndexError):
        return 0


def fmt_adaptive_size(bytes_val):
    # 1 MB = 1,000,000 Bytes (Decimal)
    mb_val = bytes_val / 1000000.0

    if mb_val < 0.1:  # Less than 100 kB -> Show Bytes
        return f"{int(bytes_val)} B"
    elif mb_val > 10000:  # Greater than 10,000 MB (10 GB) -> Show GB
        gb_val = mb_val / 1000.0
        return f"{gb_val:.1f} GB"
    else:
        return f"{mb_val:.1f} MB"


def show_summary(
    apt_cmd,
    extra_args,
    auto_confirm=False,
    aur_new=None,
    aur_upgrades=None,
    skip_official=False,
):
    """
    Show APT-style installation summary with accurate package sizes using pacman dry-run.
    Returns True if there are packages to process and the user confirmed, False if nothing to do.
    """
    clean_names = []
    pkg_versions = {}  # name -> new_version
    installed_map = {}  # name -> old_version (if known)

    # Initialize outcome variables
    new_pkgs = []
    upgraded_pkgs = []
    total_dl_size = 0
    total_inst_size_change = 0

    non_flag_args = [arg for arg in extra_args if not arg.startswith("-")]

    if skip_official:
        pass
    elif apt_cmd in ["upgrade", "dist-upgrade", "full-upgrade"] and not non_flag_args:
        # Check for upgrades using pyalpm
        updates = alpm_helper.get_available_updates()
        for name, old_ver, new_ver in updates:
            clean_names.append(name)
            pkg_versions[name] = new_ver
            installed_map[name] = old_ver

    else:
        base_sim = ["pacman", "-Sp"]
        cmd = base_sim + extra_args
        result = run_pacman(cmd, capture_output=True, text=True)

        if result.returncode != 0:
            return None

        urls = [line.strip() for line in result.stdout.splitlines() if "://" in line]

        for url in urls:
            filename = urllib.parse.urlparse(url).path.split("/")[-1]
            base = filename
            for ext in [
                ".pkg.tar.zst",
                ".pkg.tar.xz",
                ".pkg.tar.gz",
                ".pkg.tar.bz2",
                ".pkg.tar.lzo",
                ".pkg.tar.lz4",
                ".pkg.tar",
            ]:
                if base.endswith(ext):
                    base = base[: -len(ext)]
                    break

            parts = base.split("-")
            if len(parts) >= 4:
                name = "-".join(parts[:-3])
                ver_rel = f"{parts[-3]}-{parts[-2]}"
                clean_names.append(name)
                pkg_versions[name] = ver_rel
            else:
                clean_names.append(base)
                pkg_versions[base] = "?"

    # Batch query -Si for all
    # To properly separate NEW vs UPGRADE, we need to check -Qi.
    installed_size_map = {}  # To store current installed sizes for diff calculation
    visible_suggestions = set()

    if clean_names:
        # Check installed status and get current versions/sizes
        # Optimized: Use pyalpm instead of pacman -Q
        installed_set = set()
        for name in clean_names:
            pkg = alpm_helper.get_local_package(name)
            if pkg:
                installed_set.add(name)
                installed_map[name] = pkg.version

        # Get installed sizes for packages that are currently installed
        # Get installed sizes for packages that are currently installed
        if installed_set:
            # Optimized: Use pyalpm instead of pacman -Qi
            for name in list(installed_set):
                pkg = alpm_helper.get_local_package(name)
                if pkg:
                    installed_size_map[name] = pkg.isize

        # Calculate sizes and suggestions using pyalpm
        # Note: -Si might fail for local packages not in repo?
        # But 'pacman -Sp' returned them, so they must be downloadables (repo packages).
        pkg_sizes = {}
        new_optdeps_map = {}  # pkg -> set(optdeps_names)

        # Batch lookup for remote packages?
        # pyalpm doesn't have batch lookup, but get_package is fast because it searches in-memory DB references.
        for name in clean_names:
            pkg = alpm_helper.get_package(name)
            if pkg:
                pkg_sizes[name] = (pkg.download_size, pkg.isize)
                if pkg.optdepends:
                    new_optdeps_map[name] = set()
                    for dep_str in pkg.optdepends:
                        # Format is "pkgname: description" or just "pkgname"
                        if ":" in dep_str:
                            dname = dep_str.split(":")[0].strip()
                            new_optdeps_map[name].add(dname)
                        else:
                            new_optdeps_map[name].add(dep_str.strip())

        # Now iterate clean_names to build lists and calculating diffs for suggestions
        # We need old optdeps for upgraded packages
        old_optdeps_map = {}

        # Optimized: Use pyalpm to get old optdeps
        if installed_set:
            for name in installed_set:
                pkg = alpm_helper.get_local_package(name)
                if pkg and pkg.optdepends:
                    old_optdeps_map[name] = set()
                    for dep_str in pkg.optdepends:
                        # Format is "pkgname: description" or just "pkgname"
                        if ":" in dep_str:
                            dname = dep_str.split(":")[0].strip()
                            old_optdeps_map[name].add(dname)
                        else:
                            old_optdeps_map[name].add(dep_str.strip())

        for name in clean_names:
            dl, inst = pkg_sizes.get(name, (0, 0))
            total_dl_size += dl

            # Logic for Suggestions
            new_opts = new_optdeps_map.get(name, set())

            if name in installed_set:
                ver = pkg_versions.get(name, "")
                old_ver = installed_map.get(name, "")
                upgraded_pkgs.append(
                    (name, old_ver, ver)
                )  # (name, old_version, new_version)

                old_size = installed_size_map.get(name, 0)
                total_inst_size_change += inst - old_size

                # Smart Suggestion Trigger: Upgrading
                # Only show NEW suggestions
                old_opts = old_optdeps_map.get(name, set())
                diff_opts = new_opts - old_opts
                visible_suggestions.update(diff_opts)

            else:
                ver = pkg_versions.get(name, "")
                new_pkgs.append((name, ver))  # (name, new_version)
                total_inst_size_change += inst

                # New Install: Show all suggestions
                visible_suggestions.update(new_opts)

    # Merge AUR packages if provided
    if aur_new:
        new_pkgs.extend(aur_new)
    if aur_upgrades:
        # Convert AUR upgrades to 3-tuple format if they aren't already
        # Assumes input might be (name, version) or (name, old, new)
        for item in aur_upgrades:
            if len(item) == 2:
                upgraded_pkgs.append((item[0], _("unknown"), item[1]))
            else:
                upgraded_pkgs.append(item)

    if not new_pkgs and not upgraded_pkgs:
        console.print(
            _("0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.")
        )
        return False

    print_reading_status()

    # Identify explicit names from extra_args (excluding flags)
    explicit_names = {arg for arg in extra_args if not arg.startswith("-")}

    # Use shared UI helper
    print_transaction_summary(
        new_pkgs=new_pkgs, upgraded_pkgs=upgraded_pkgs, explicit_names=explicit_names
    )

    # Process Suggestions to show status
    if visible_suggestions:
        # Filter out things we are about to install (transaction_pkgs)
        # transaction_pkgs = set([p[0] for p in new_pkgs]) | set([p[0] for p in upgraded_pkgs])
        # User request: "only listen the new IF isn't installed and print [installed] if is already installed AND new."
        # Wait, if I am installing 'foo' and it suggests 'bar', and 'bar' is NOT installed -> show 'bar'
        # If 'bar' IS installed -> show 'bar [installed]'
        # If 'bar' is being installed right now? -> Probably show 'bar [installed]' or hide?
        # APT hides it if it's part of the transaction. User said "print [installed] if is already installed".
        # Let's check installed status of all visible_suggestions.

        sorted_sug = sorted(list(visible_suggestions))

        # Check which ones are installed
        already_installed = set()
        for sug in sorted_sug:
            if alpm_helper.is_package_installed(sug):
                already_installed.add(sug)

        final_suggestions = []
        for sug in sorted_sug:
            safe_sug = escape(sug)
            if sug in already_installed:
                final_suggestions.append(
                    f"{safe_sug} [dim]\\[{_('installed')}][/dim]"
                )
            else:
                # Check if it is being installed in this transaction?
                # If it is in new_pkgs names, it will be installed.
                # Usually suggestions are for things NOT being installed.
                # But if user requested it specifically?
                # Let's just print it as is (clean).
                final_suggestions.append(safe_sug)

        if final_suggestions:
            console.print(f"{_('Suggested packages:')}")
            print_columnar_list(final_suggestions, "default")

    # Show Orphans / No longer required
    orphan_pkgs = alpm_helper.get_orphan_packages()
    if orphan_pkgs:
        orphans = [pkg.name for pkg in orphan_pkgs]
        console.print(
            f"\n[bold]{_('The following packages are no longer required:')}[/bold]"
        )
        print_columnar_list(orphans, "dim")
        console.print(
            f"{_('Use')} [bold]apt-pac autoremove[/bold] {_('to remove them.')}"
        )

    # APT 3.1 Summary Style
    # Upgrading: 0, Installing: 129, Removals: 0, Not Upgrading: 0
    # Download Size: 87.3 MB
    # Installed size: 319.6 MB

    removals_count = 0  # In install mode usually 0 unless conflict resolution?
    # We didn't parse removals from -Sp, only adds. -Sp doesn't show removals easily (unless -Ru?).

    # Format counts with bold if > 0
    upgraded_str = f"[bold]{len(upgraded_pkgs)}[/bold]" if upgraded_pkgs else "0"
    installing_str = f"[bold]{len(new_pkgs)}[/bold]" if new_pkgs else "0"
    removals_str = f"[bold]{removals_count}[/bold]" if removals_count > 0 else "0"

    summary_line = f"[bold]{_('Summary:')}[/bold]\n   {_('Upgrading:')} {upgraded_str}, {_('Installing:')} {installing_str}, {_('Removals:')} {removals_str}, {_('Not Upgrading:')} 0"
    console.print(summary_line, highlight=False)

    # Format sizes (Decimal MB)
    # Format sizes (Adaptive: <0.1MB -> B, >10GB -> GB)
    dl_suffix = ""
    inst_suffix = ""

    has_aur = bool(aur_new or aur_upgrades)

    if has_aur:
        dl_suffix = " (+ AUR)"
        inst_suffix = " (+ AUR)"

        # If total sizes are 0 but we have AUR, show "Unknown" instead of 0 B
        if total_dl_size == 0:
            dl_str = f"{_('Unknown')} (AUR)"
            dl_suffix = ""  # Reset suffix as we incorporated it
        else:
            dl_str = fmt_adaptive_size(total_dl_size)

        if total_inst_size_change == 0:
            inst_str = f"{_('Unknown')} (AUR)"
            inst_suffix = ""
            show_freed = False
        else:
            inst_str = fmt_adaptive_size(abs(total_inst_size_change))
            show_freed = total_inst_size_change < 0
    else:
        dl_str = fmt_adaptive_size(total_dl_size)
        inst_str = fmt_adaptive_size(abs(total_inst_size_change))
        show_freed = total_inst_size_change < 0

    console.print(f"   {_('Download Size:')} {dl_str}{dl_suffix}", highlight=False)
    if show_freed:
        console.print(
            f"   {_('Freed Space:')} {inst_str}{inst_suffix}", highlight=False
        )
    else:
        console.print(
            f"   {_('Installed Size:')} {inst_str}{inst_suffix}", highlight=False
        )

    # Check Disk Space
    warnings = []

    # 1. Check Root (Install Size)
    # Only if we are growing
    if total_inst_size_change > 0:
        try:
            slash_usage = shutil.disk_usage("/")
            if total_inst_size_change > slash_usage.free:
                warnings.append(
                    {
                        "path": "/",
                        "needed": total_inst_size_change,
                        "avail": slash_usage.free,
                    }
                )
        except Exception:
            pass

    # 2. Check Cache (Download Size)
    cache_path = "/var/cache/pacman/pkg"
    try:
        cache_dirs = alpm_helper.get_cache_dirs()
        if isinstance(cache_dirs, (list, tuple)) and cache_dirs:
            cache_path = str(cache_dirs[0])
    except Exception:
        pass
    if not os.path.exists(cache_path):
        cache_path = "/var"

    if total_dl_size > 0:
        try:
            cache_usage = shutil.disk_usage(cache_path)
            if total_dl_size > cache_usage.free:
                warnings.append(
                    {
                        "path": cache_path,
                        "needed": total_dl_size,
                        "avail": cache_usage.free,
                    }
                )
        except Exception:
            pass

    prompt_msg = f"\n{_('Continue?')} [Y/n] "

    if warnings:
        for w in warnings:
            needed_str = fmt_adaptive_size(w["needed"])
            avail_str = fmt_adaptive_size(w["avail"])
            console.print(
                f"{_('Space needed:')} {needed_str} / {avail_str} {_('available')}",
                highlight=False,
            )
            console.print(
                f"[bold red]W: {_('More space needed in')} {w['path']} {_('than available')}: {needed_str} > {avail_str}[/bold red]",
                highlight=False,
            )

        prompt_msg = (
            f"\n[bold red]{_('Installation may fail, Continue?')} [Y/n] [/bold red]"
        )

    if auto_confirm:
        console.print(prompt_msg + "[bold green]Yes[/bold green]")
    else:
        if not _confirm_yes(prompt_msg):
            print_info(_("Aborted."))
            sys.exit(0)

    return True


def get_protected_packages():
    """Dynamically detects installed kernels, bootloaders, and HoldPkg to protect them."""
    core_packages = {"pacman", "glibc", "systemd", "base", "sudo", "doas", "run0"}
    kernels = []

    try:
        hold_pkgs = alpm_helper.get_pacman_conf("HoldPkg")
        if isinstance(hold_pkgs, list):
            for line in hold_pkgs:
                core_packages.update(line.split())
    except Exception:
        pass

    # Detect kernels
    try:
        installed = alpm_helper.get_installed_packages()
        kernels = [pkg.name for pkg in installed]
        detected_kernels = {pkg for pkg in kernels if pkg.startswith("linux")}
        core_packages.update(detected_kernels)
    except Exception:
        pass

    # Detect bootloaders
    bootloader_hints = ["grub", "limine", "syslinux", "efibootmgr"]
    try:
        detected_bootloaders = {
            pkg for pkg in kernels if any(hint in pkg for hint in bootloader_hints)
        }
        core_packages.update(detected_bootloaders)
    except Exception:
        pass

    return core_packages


def check_safeguards(apt_cmd, extra_args, is_simulation=False, auto_confirm=False):
    # 2. Protected Packages
    if apt_cmd in ["remove", "purge"]:
        protected = get_protected_packages()
        for pkg in extra_args:
            if pkg in protected:
                console.print(
                    f"\n[bold red]E:[/bold red] {_('You are trying to remove a core system package:')} [bold]{escape(pkg)}[/bold]",
                    highlight=False,
                )
                console.print(
                    _("Removing this package may render your system unbootable.")
                )
                required_phrase = _("Yes, I know what I am doing")
                try:
                    phrase_input = console.input(
                        f"{_('To proceed, type')} '{escape(required_phrase)}': "
                    )
                except (EOFError, KeyboardInterrupt):
                    console.print()
                    print_info(_("Aborted."))
                    sys.exit(1)
                if phrase_input != required_phrase:
                    print_info(_("Aborted."))
                    sys.exit(1)

    # 3. Large Removal Warning & Autoremove Summary
    if apt_cmd in ["remove", "purge", "autoremove"] and not is_simulation:
        pacman_args = list(COMMAND_MAP[apt_cmd])

        # Remove --nosave/-n from args for print simulation because it conflicts with --print
        pacman_args = [a for a in pacman_args if a not in ["-n", "--nosave"]]
        for i, arg in enumerate(pacman_args):
            if arg.startswith("-") and "n" in arg and "R" in arg:
                pacman_args[i] = arg.replace("n", "")

        if apt_cmd == "autoremove":
            orphan_pkgs = alpm_helper.get_orphan_packages()
            if orphan_pkgs:
                orphans = [pkg.name for pkg in orphan_pkgs]
                print_cmd = ["pacman", "-Rs"] + orphans + ["--print"]
            else:
                return  # No orphans, no removal
        else:
            targets = [a for a in extra_args if not a.startswith("-")]
            if not targets:
                print_error(f"[bold red]{_('E')}[/bold red]: {_('No package specified')}")
                sys.exit(1)
            print_cmd = ["pacman"] + pacman_args + extra_args + ["--print"]

        print_reading_status()

        try:
            env = os.environ.copy()
            env["LC_ALL"] = "C"
            result = subprocess.run(
                print_cmd, capture_output=True, text=True, check=True, env=env
            )
            lines = [x.strip() for x in result.stdout.strip().splitlines() if x.strip()]

            if lines:
                remove_pkgs_info = []
                for line in lines:
                    parts = line.split()
                    m = re.match(r"^(.*)-([^-]+-[^-]+)$", line)

                    if len(parts) >= 2:
                        remove_pkgs_info.append((parts[0], parts[1]))
                    elif m:
                        remove_pkgs_info.append((m.group(1), m.group(2)))
                    else:
                        remove_pkgs_info.append((line, ""))

                print_transaction_summary(remove_pkgs=remove_pkgs_info)

                # Check for mass removal
                config = get_config()
                threshold = config.get("safeguards", "mass_removal_threshold", 20)
                count = len(remove_pkgs_info)

                if count >= threshold:
                    console.print(
                        f"\n[bold yellow]{_('W:')}[/bold yellow] {_('You are about to remove')} [bold]{count}[/bold] {_('packages')} ({_('Threshold')}: {threshold}).",
                        highlight=False,
                    )
                    if not auto_confirm and not _confirm_yes(
                        f"{_('Are you sure you want to proceed?')} [Y/n] "
                    ):
                        print_info(_("Aborted."))
                        sys.exit(0)

                # Standard confirmation
                if not auto_confirm and not _confirm_yes(
                    f"\n{_('Do you want to continue?')} [Y/n] "
                ):
                    print_info(_("Aborted."))
                    sys.exit(0)

        except subprocess.CalledProcessError as e:
            print_error(
                f"[red]{_('E:')}[/red] {_('Failed to calculate removal summary: ')}{escape(e.stderr if e.stderr else str(e))}"
            )
            sys.exit(1)


def get_editor():
    """Detects available editor in order: config, $EDITOR, $VISUAL, nano, vim, vi."""
    config = get_config()
    editor = (
        config.get("tools", "editor", "")
        or os.environ.get("EDITOR")
        or os.environ.get("VISUAL")
    )
    if editor:
        return editor
    for cmd in ["nano", "vim", "vi", "micro"]:
        if shutil.which(cmd):
            return cmd
    return "vi"  # Ultimate fallback as it's likely in base


def get_short_url(url):
    import urllib.parse

    parsed = urllib.parse.urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}/"


def sync_databases(cmd=None, quiet=0, include_aur=True):
    """
    Runs pacman -Sy (or similar) with APT-like progress output (Hit/Get).
    """
    if cmd is None:
        cmd = ["pacman", "-Sy"]

    # 1. Map repo names to URLs using pacman-conf
    repo_url_map = {}  # repo -> short_url

    try:
        repo_list_result = subprocess.run(
            ["pacman-conf", "-l"], capture_output=True, text=True
        )
        if repo_list_result.returncode == 0:
            repos = repo_list_result.stdout.strip().splitlines()
            for repo in repos:
                repo_conf_result = subprocess.run(
                    ["pacman-conf", "-r", repo], capture_output=True, text=True
                )
                if repo_conf_result.returncode == 0:
                    for line in repo_conf_result.stdout.splitlines():
                        if line.strip().startswith("Server ="):
                            url = line.split("=", 1)[1].strip()
                            if url:
                                repo_url_map[repo] = get_short_url(url)
                                break
    except Exception:
        pass  # Fallback to basic output if pacman-conf fails

    env = os.environ.copy()
    env["LC_ALL"] = "C"

    ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
    db_dl_re = re.compile(
        r"^\s*([A-Za-z0-9._+-]+?)(?:\.(?:db|files))?\s+[\d.,]+\s+[KMG]?i?B.*%\s*$",
        re.I,
    )

    show_connecting = quiet == 0 and getattr(console, "is_terminal", False)
    cleared_connecting = False

    def _clear_connecting():
        nonlocal cleared_connecting
        if show_connecting and not cleared_connecting:
            cleared_connecting = True
            try:
                clear_len = min(ui.get_terminal_width(console), 40)
                console.file.write("\r" + (" " * clear_len) + "\r")
                console.file.flush()
            except Exception:
                pass

    try:
        if show_connecting:
            console.print(f"0% \\[{_('Connecting...')}]", end="\r", highlight=False)

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )

        index = 1
        seen_repos = set()

        stdout_lines = (
            iter(process.stdout.readline, "") if process.stdout is not None else ()
        )
        for line in stdout_lines:
            if not line:
                break

            line_clean = ansi_escape.sub("", line).strip()
            if not line_clean:
                continue

            lower_line = line_clean.lower()

            if "synchronizing package databases" in lower_line:
                continue

            if lower_line.startswith(("error:", ":: error")) or (
                "failed to" in lower_line and "synchroniz" in lower_line
            ):
                _clear_connecting()
                msg = re.sub(r"^(?::: )?error:\s*", "", line_clean, count=1, flags=re.I)
                console.print(
                    f"[bold red]{_('E:')}[/bold red] {escape(msg)}",
                    highlight=False,
                )
                continue

            if lower_line.startswith(("warning:", ":: warning")):
                _clear_connecting()
                msg = re.sub(
                    r"^(?::: )?warning:\s*", "", line_clean, count=1, flags=re.I
                )
                console.print(
                    f"[bold yellow]{_('W:')}[/bold yellow] {escape(msg)}",
                    highlight=False,
                )
                continue

            if "is up to date" in lower_line:
                repo = line_clean.split(" is up to date")[0].strip()
                if "::" in repo:
                    repo = repo.split("::")[-1].strip()
                if repo in seen_repos:
                    continue
                seen_repos.add(repo)

                url = repo_url_map.get(repo, repo).rstrip("/")
                _clear_connecting()
                if quiet < 2:
                    console.print(
                        f"[bold cyan]Hit:[/bold cyan]{index} [blue]{escape(url)}[/blue] [bold blue]{escape(repo)}[/bold blue]",
                        highlight=False,
                    )
                index += 1
                continue

            repo = ""
            is_dl = "downloading" in lower_line
            dl_match = db_dl_re.match(line_clean)
            if dl_match and dl_match.group(1).lower() != "total":
                candidate = dl_match.group(1)
                if not repo_url_map or candidate in repo_url_map or (
                    ".db" in lower_line or ".files" in lower_line
                ):
                    repo = candidate
                    is_dl = True

            if is_dl:
                if not repo:
                    parts = line_clean.split()
                    try:
                        idx = next(
                            (i for i, p in enumerate(parts) if "downloading" in p.lower()),
                            -1,
                        )
                        if idx != -1:
                            if idx + 1 < len(parts) and "..." not in parts[idx + 1]:
                                repo = (
                                    parts[idx + 1]
                                    .replace("...", "")
                                    .replace(".db", "")
                                    .replace(".files", "")
                                )
                            if not repo and idx - 1 >= 0 and parts[idx - 1] != "::":
                                repo = (
                                    parts[idx - 1]
                                    .replace("...", "")
                                    .replace(".db", "")
                                    .replace(".files", "")
                                )
                    except Exception:
                        pass

                if not repo and repo_url_map:
                    for r in repo_url_map:
                        if r in line_clean:
                            repo = r
                            break

                if repo:
                    if repo in seen_repos:
                        continue
                    seen_repos.add(repo)

                    url = repo_url_map.get(repo, repo).rstrip("/")
                    action = "Hit" if url.startswith("file://") else "Get"
                    _clear_connecting()
                    if quiet < 2:
                        console.print(
                            f"[bold cyan]{action}:[/bold cyan]{index} [blue]{escape(url)}[/blue] [bold blue]{escape(repo)}[/bold blue]",
                            highlight=False,
                        )
                    index += 1
                else:
                    _clear_connecting()
                    if quiet < 2:
                        console.print(f"[dim]{escape(line_clean)}[/dim]", highlight=False)
                continue

            if "downloading " in lower_line or dl_match:
                continue

            _clear_connecting()
            if quiet < 2:
                console.print(f"[dim]{escape(line_clean)}[/dim]", highlight=False)

        process.wait()
        _clear_connecting()

        if process.returncode != 0:
            print_error(_("Failed to synchronize databases"))
            sys.exit(1)

        if include_aur and quiet < 2:
            try:
                console.print(
                    f"[bold cyan]Get:[/bold cyan]{index} [blue]https://aur.archlinux.org[/blue] [bold blue]AUR[/bold blue]",
                    highlight=False,
                )
            except Exception:
                pass

        alpm_helper.reset_handle()

    except subprocess.CalledProcessError:
        _clear_connecting()
        print_error(_("Failed to run pacman"))
        sys.exit(1)


def simulate_apt_download_output(pacman_cmd, config):
    """
    Simulates APT's "Get:1 ..." output by running pacman -Sp first.
    Parses URLs to shorten them and matches packages to get Epoch/Version info.
    """
    import urllib.parse

    del config

    # Construct simulation command: pacman_cmd + -p
    # Note: pacman_cmd usually has -S or -Syu. Adding -p makes it a dry run printing URLs.
    cmd = list(pacman_cmd)

    # Ensure -p is added.
    # If -w (download only) is present, -p still works to print URLs.
    if "-p" not in cmd and "--print" not in cmd:
        cmd.append("-p")

    try:
        # Run pacman -Sp ...
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            return 0  # Fail silently on simulation

        lines = result.stdout.strip().splitlines()
        urls = [line.strip() for line in lines if "://" in line]

        if not urls:
            return 0

        # 1. Parse Names from Filenames
        # Filename format: name-version-release-arch.pkg.tar.zst
        # We need 'name' to query repo/version/download size via pyalpm
        names_to_query = set()

        url_info = []

        for url in urls:
            parsed = urllib.parse.urlparse(url)
            filename = parsed.path.split("/")[-1]

            # Shorten URL to scheme://netloc/
            short_url = f"{parsed.scheme}://{parsed.netloc}/"
            if parsed.scheme == "file":
                short_url = f"[{_('in cache')}]"

            # Parse filename
            # Heuristic: strip known extensions, then reverse split
            base = filename
            for ext in [
                ".pkg.tar.zst",
                ".pkg.tar.xz",
                ".pkg.tar.gz",
                ".pkg.tar.bz2",
                ".pkg.tar.lzo",
                ".pkg.tar.lz4",
                ".pkg.tar",
                ".pkg.tar.zst.sig",
            ]:
                if base.endswith(ext):
                    base = base[: -len(ext)]
                    break

            # base is now "name-ver-rel-arch"
            parts = base.split("-")
            pkg_name = base  # fallback
            ver_fallback = ""

            if len(parts) >= 4:
                pkg_name = "-".join(parts[:-3])
                ver_fallback = f"{parts[-3]}-{parts[-2]}"
                names_to_query.add(pkg_name)

            url_info.append(
                {
                    "full_url": url,
                    "short_url": short_url,
                    "filename": filename,
                    "pkg_name": pkg_name,
                    "ver_fallback": ver_fallback,
                }
            )

        # 2. Batch Query Version, Repo, and Download Size using pyalpm
        pkg_meta = {}  # name -> (version_str, repo_name, download_size_bytes)

        if names_to_query:
            for name in names_to_query:
                pkg = alpm_helper.get_package(name)
                if pkg:
                    ver_val = getattr(pkg, "version", None)
                    ver_str = ver_val if isinstance(ver_val, str) else ""

                    db_obj = getattr(pkg, "db", None)
                    repo_val = getattr(db_obj, "name", None) if db_obj else None
                    repo_name = repo_val if isinstance(repo_val, str) else ""

                    raw_dl = getattr(pkg, "download_size", 0)
                    if not isinstance(raw_dl, (int, float)) or isinstance(raw_dl, bool):
                        raw_dl = 0
                    if raw_dl <= 0:
                        raw_sz = getattr(pkg, "size", 0)
                        if (
                            isinstance(raw_sz, (int, float))
                            and not isinstance(raw_sz, bool)
                            and raw_sz > 0
                        ):
                            raw_dl = raw_sz

                    pkg_meta[name] = (ver_str, repo_name, raw_dl)

        # 3. Print Output in APT style: Get:1 https://mirror/ repo/pkg ver [size]
        total = len(urls)
        for i, info in enumerate(url_info, 1):
            name = info["pkg_name"]
            meta = pkg_meta.get(name)
            repo_name = ""
            size_bytes = 0
            version_str = info["ver_fallback"]

            if meta:
                meta_ver, meta_repo, meta_size = meta
                if meta_ver:
                    version_str = meta_ver
                repo_name = meta_repo
                size_bytes = meta_size

            display_pkg = f"{repo_name}/{name}" if repo_name else name
            if version_str:
                final_str = f"{display_pkg} {version_str}"
            else:
                final_str = f"{display_pkg} [?]"

            size_str = fmt_adaptive_size(size_bytes) if size_bytes > 0 else ""

            # Determine action (Get vs Hit)
            action = "Hit" if info["full_url"].startswith("file://") else "Get"

            print_apt_download_line(
                i,
                total,
                info["short_url"],
                final_str,
                size_str=size_str,
                action=action,
            )

        return total

    except Exception:
        pass
    return 0


class TotalCountColumn(ProgressColumn):
    """Renders completed/total, handling None totals gracefully."""

    def __init__(self):
        from rich.table import Column

        super().__init__(table_column=Column(no_wrap=True, min_width=5))

    def render(self, task: "Task") -> Text:
        total = task.total
        if total is None:
            return Text(f"[{task.completed}/?]", style="progress.remaining")
        return Text(f"[{task.completed}/{total}]", style="progress.remaining")


class CandyBar:
    """Renderable for the Candy Progress Bar."""

    def __init__(self, completed, total, time_t, width=None):
        self.completed = completed
        self.total = total
        self.time_t = time_t
        self.width = width

    def __rich_measure__(self, console, options):
        if self.width is not None:
            target = max(1, min(self.width, options.max_width))
            return Measurement(target, target)
        # Allow full expansion (ratio=1 handles distribution)
        # We rely on neighbors being hardened (min_width) to prevent crushing.
        return Measurement(1, options.max_width)

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        width = (
            min(self.width, options.max_width)
            if self.width is not None
            else options.max_width
        )
        if width < 3:
            yield Text("")
            return

        total = self.total or 100
        completed = min(max(self.completed, 0), total)
        percent = completed / total if total > 0 else 0

        if ui.is_linux_console(console):
            empty_char = "."
        else:
            empty_char = "⚬"
            try:
                empty_char.encode(console.encoding or "utf-8")
            except Exception:
                empty_char = "."

        # Pacman Animation
        pacman_icon = "c" if int(self.time_t * 5) % 2 == 0 else "C"
        if percent >= 1.0:
            pacman_icon = "C"

        inner_width = width - 2
        if percent <= 0:
            dash_len = 0
            remaining_len = inner_width - 1
        elif percent >= 1.0:
            dash_len = inner_width - 1
            remaining_len = 0
        else:
            filled_len = max(1, min(inner_width, int(inner_width * percent)))
            dash_len = filled_len - 1
            remaining_len = inner_width - filled_len

        bar_text = Text("[", style="bold white")
        if dash_len > 0:
            bar_text.append("-" * dash_len, style="bold magenta")
        bar_text.append(pacman_icon, style="bold yellow")
        if remaining_len > 0:
            bar_text.append(empty_char * remaining_len, style="white")
        bar_text.append("]", style="bold white")
        yield bar_text


class CandyBarColumn(ProgressColumn):
    """Rich column for CandyBar."""

    def __init__(self, bar_width=None):
        from rich.table import Column

        super().__init__(
            table_column=Column(no_wrap=True, ratio=1 if bar_width is None else 0)
        )
        self.bar_width = bar_width

    def render(self, task) -> RenderableType:
        return CandyBar(task.completed, task.total, task.get_time(), width=self.bar_width)


_PROMPT_RE = re.compile(
    r"(?:\[[yYnN]/[yYnN]\]|\([yYnN]/[yYnN]\)|Enter a (?:selection|number)[^:\n]*|password[^:\n]*:\s*|\?\s*$)\s*$"
)

_AUTO_PROMPT_LINE_RE = re.compile(
    r"^(?::: )?(?:Proceed with installation\?|Do you want to remove)\s*\[[yYnN]/[yYnN]\]\s*$",
    re.I,
)

_BOILERPLATE_RE = re.compile(
    r"^(?:"
    r"resolving dependencies\.{0,3}|"
    r"looking for conflicting packages\.{0,3}|"
    r"loading packages\.{0,3}|"
    r"loading package files\.{0,3}|"
    r"checking dependencies\.{0,3}|"
    r"checking package integrity\.{0,3}|"
    r"checking keys in keyring\.{0,3}|"
    r"checking for file conflicts\.{0,3}|"
    r"checking available disk space\.{0,3}|"
    r"there is nothing to do|"
    r"Packages\s*\(\d+\).*|"
    r"Total (?:Download|Installed|Removed) Size:.*|"
    r"Net Upgrade Size:.*|"
    r"(?::: )?Synchronizing package databases\.{0,3}|"
    r"(?::: )?Starting full system upgrade\.{0,3}|"
    r"(?::: )?Retrieving packages\.{0,3}|"
    r"(?::: )?Processing package changes\.{0,3}|"
    r"\S+\s+is up to date"
    r")$",
    re.I,
)

_PACMAN_ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def _iter_process_events(process, stream_fd=None):
    """
    Yield ('line', text) or ('prompt', text) events from a child process without
    blocking indefinitely on interactive prompts that do not end in a newline.
    """
    fd = stream_fd
    if fd is None and process.stdout is not None:
        fileno_fn = getattr(process.stdout, "fileno", None)
        if callable(fileno_fn):
            try:
                candidate_fd = fileno_fn()
                if (
                    isinstance(candidate_fd, int)
                    and not isinstance(candidate_fd, bool)
                    and candidate_fd >= 0
                ):
                    fd = candidate_fd
            except Exception:
                fd = None

    if fd is None:
        if process.stdout is not None:
            for line in iter(process.stdout.readline, ""):
                if not line:
                    break
                yield ("line", line)
        return

    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    idle_timeouts = 0
    eof = False

    while not eof:
        try:
            ready = select.select([fd], [], [], 0.12)[0]
        except (ValueError, OSError):
            break

        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    eof = True
                    chunk = b""
                elif exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                    continue
                else:
                    break

            if not chunk:
                eof = True
            else:
                idle_timeouts = 0
                buf += decoder.decode(chunk, final=False)
        else:
            idle_timeouts += 1
            if buf:
                if buf.endswith("\r"):
                    seg = buf[:-1]
                    buf = ""
                    if seg:
                        yield ("line", seg + "\n")
                    continue

                clean_buf = _PACMAN_ANSI_RE.sub("", buf)
                if process.poll() is None and (
                    _PROMPT_RE.search(clean_buf)
                    or (idle_timeouts >= 10 and not clean_buf.rstrip().endswith("..."))
                ):
                    prompt_text = buf
                    buf = ""
                    idle_timeouts = 0
                    yield ("prompt", prompt_text)
                    continue

        buf = buf.replace("\r\n", "\n")
        while True:
            nl_idx = buf.find("\n")
            cr_idx = buf.find("\r")
            if cr_idx == len(buf) - 1:
                cr_idx = -1

            if nl_idx == -1 and cr_idx == -1:
                break

            if nl_idx != -1 and (cr_idx == -1 or nl_idx < cr_idx):
                seg = buf[: nl_idx + 1]
                buf = buf[nl_idx + 1 :]
                yield ("line", seg)
            else:
                seg = buf[:cr_idx]
                buf = buf[cr_idx + 1 :]
                if seg:
                    yield ("line", seg + "\n")

    buf += decoder.decode(b"", final=True)
    buf = buf.replace("\r\n", "\n")
    if buf:
        for seg in buf.replace("\r", "\n").splitlines(keepends=True):
            yield ("line", seg)


def run_pacman_with_apt_output(
    cmd, show_hooks=True, total_pkgs=None, quiet=0, auto_confirm=False
):
    """
    Runs pacman command and parses output to show:
    - Package installation progress in APT style
    - Interactive prompts (even without trailing newline) without deadlocking
    - Hooks/triggers, optional dependencies, scriptlets, warnings, and errors
    Returns True if successful, False otherwise

    Preserves stdin for interactive prompts (e.g., remove confirmations)
    """
    master_fd = None
    slave_fd = None
    try:
        env = os.environ.copy()
        env["LC_ALL"] = "C"

        use_pty = False
        if subprocess.Popen is _ORIGINAL_POPEN:
            try:
                import pty

                master_fd, slave_fd = pty.openpty()
                use_pty = True
            except (ImportError, OSError):
                master_fd = None
                slave_fd = None
                use_pty = False

        if use_pty:
            try:
                process = subprocess.Popen(
                    cmd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    stdin=None,  # stdin not captured - passes through to user
                    close_fds=True,
                    env=env,
                )
            finally:
                if slave_fd is not None:
                    try:
                        os.close(slave_fd)
                    except OSError:
                        pass
                    slave_fd = None
        else:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=None,  # stdin not captured - passes through to user
                text=True,
                bufsize=1,
                env=env,
            )

        current_action = _("Processing")

        # Regex for progress: ( 1/15) or 25%
        progress_re = re.compile(r"\(\s*(\d+)/(\d+)\s*\)")
        percent_re = re.compile(r"(\d+)%")
        pkg_action_re = re.compile(
            r"\)\s+(installing|upgrading|reinstalling|downgrading|removing)\s+(\S+)(?:\s+\(([^)]+)\))?",
            re.I,
        )
        ansi_escape = _PACMAN_ANSI_RE
        error_start_re = re.compile(
            r"^(?::: )?(?:error\s*:|(?:failed to (?:commit|prepare|retrieve|synchronize)|could not satisfy|errors occurred)\b)",
            re.I,
        )
        warning_start_re = re.compile(r"^(?::: )?warning:\s*", re.I)

        if total_pkgs:
            total_pkgs_int = int(total_pkgs)
        else:
            total_pkgs_int = None

        printed_reading_db = False
        in_hooks = False
        in_optdeps = False
        in_error_block = False
        in_pkg_list = False
        pacnew_files = []
        progress_paused = False

        term_width = ui.get_terminal_width(console)
        desc_min = min(18, max(8, term_width // 4))
        desc_max = max(12, min(32, term_width // 3))
        progress_columns = (
            TextColumn(
                "[bold blue]{task.description}",
                table_column=Column(
                    no_wrap=True,
                    min_width=desc_min,
                    max_width=desc_max,
                    overflow="ellipsis",
                ),
            ),
            TotalCountColumn(),
            CandyBarColumn(bar_width=None),
            TextColumn(
                "[white]{task.percentage:>3.0f}%",
                table_column=Column(no_wrap=True, min_width=4),
            ),
        )

        try:
            with (
                Progress(
                    *progress_columns,
                    console=console,
                    transient=True,
                    expand=True,
                    disable=True,
                )
                if quiet >= 1
                else Progress(
                    *progress_columns,
                    console=console,
                    transient=True,
                    expand=True,
                )
            ) as progress:
                # APT style: Description [0/10] [#####] 0%
                task_id = progress.add_task(
                    description=current_action, total=total_pkgs_int
                )

                for event_kind, line in _iter_process_events(
                    process, stream_fd=master_fd
                ):
                    if event_kind == "prompt":
                        if not progress_paused:
                            try:
                                progress.stop()
                            except Exception:
                                pass
                            progress_paused = True

                        clean_prompt = ansi_escape.sub("", line).rstrip("\r\n")
                        if clean_prompt.strip():
                            in_hooks = False
                            in_optdeps = False
                            in_pkg_list = False
                            console.print(escape(clean_prompt), end="", highlight=False)
                            try:
                                console.file.flush()
                            except Exception:
                                pass
                        continue

                    if progress_paused:
                        try:
                            progress.start()
                        except Exception:
                            pass
                        progress_paused = False

                    # Strip ANSI codes for parsing
                    line_clean = ansi_escape.sub("", line)
                    line_strip = line_clean.strip()
                    line_lower = line_clean.lower()

                    if not line_strip:
                        in_optdeps = False
                        in_error_block = False
                        in_pkg_list = False
                        continue

                    # Check for progress info in the line
                    p_match = progress_re.search(line_clean)
                    pct_match = percent_re.search(line_clean)
                    a_match = pkg_action_re.search(line_clean)

                    progress_suffix = ""
                    if pct_match:
                        progress_suffix = f" {pct_match.group(1)}%"

                    is_error_line = bool(error_start_re.match(line_strip))
                    is_warning_line = bool(warning_start_re.match(line_strip))

                    # Determine action and update description
                    is_dl_bar = bool(
                        pct_match
                        and (
                            "/s " in line_lower
                            or "b/s" in line_lower
                            or line_lower.lstrip().startswith("total (")
                        )
                    )
                    if (
                        "downloading" in line_lower
                        or "synchronizing" in line_lower
                        or ((".files" in line_lower or ".db" in line_lower) and pct_match)
                        or is_dl_bar
                    ) and not (is_error_line or is_warning_line):
                        in_hooks = False
                        in_optdeps = False
                        in_pkg_list = False
                        in_error_block = False
                        current_action = _("Downloading")
                        parts = line_clean.split()
                        pkg_name = ""
                        keywords = ["downloading", "synchronizing"]
                        try:
                            idx_list = [
                                i
                                for i, part in enumerate(parts)
                                if any(kw in part.lower() for kw in keywords)
                            ]
                            if idx_list:
                                idx = idx_list[0]
                                if idx + 1 < len(parts):
                                    candidate = parts[idx + 1]
                                    pkg_name = candidate.replace("...", "")
                                elif (
                                    idx - 1 >= 0
                                    and "..." not in parts[idx - 1]
                                    and parts[idx - 1] != "::"
                                ):
                                    pkg_name = parts[idx - 1]
                            elif parts:
                                if (
                                    ".files" in parts[0].lower()
                                    or ".db" in parts[0].lower()
                                ):
                                    pkg_name = parts[0]
                                elif parts[0].lower() != "total":
                                    pkg_name = parts[0]
                        except (IndexError, ValueError):
                            pass

                        desc = (
                            f"{current_action} {pkg_name}{progress_suffix}"
                            if pkg_name
                            else f"{current_action}{progress_suffix}"
                        )
                        progress.update(task_id, description=desc)
                        if p_match:
                            progress.update(
                                task_id,
                                completed=int(p_match.group(1)),
                                total=int(p_match.group(2)),
                            )
                        continue

                    if a_match:
                        in_hooks = False
                        in_optdeps = False
                        in_pkg_list = False
                        in_error_block = False
                        verb = a_match.group(1).lower()
                        pkg_name = a_match.group(2).rstrip(".")
                        if verb in ("installing", "reinstalling"):
                            current_action = _("Installing")
                        elif verb in ("upgrading", "downgrading"):
                            current_action = _("Upgrading")
                        else:
                            current_action = _("Removing")
                        progress.update(
                            task_id, description=f"{current_action} {pkg_name}"
                        )
                    elif not in_hooks and (
                        "checking keys" in line_lower
                        or "keyring" in line_lower
                        or (
                            line_strip.startswith("(")
                            and any(
                                kw in line_lower
                                for kw in (
                                    "checking package integrity",
                                    "loading package files",
                                    "checking for file conflicts",
                                    "checking available disk space",
                                )
                            )
                        )
                    ):
                        if "checking keys" in line_lower or "keyring" in line_lower:
                            current_action = _("Checking keys")
                        elif "integrity" in line_lower:
                            current_action = _("Checking integrity")
                        elif "file conflicts" in line_lower:
                            current_action = _("Checking conflicts")
                        elif "disk space" in line_lower:
                            current_action = _("Checking disk space")
                        else:
                            current_action = _("Loading packages")
                        progress.update(task_id, description=current_action)
                        if p_match:
                            progress.update(
                                task_id,
                                completed=int(p_match.group(1)),
                                total=int(p_match.group(2)),
                            )
                        if not (is_error_line or is_warning_line):
                            continue

                    # Update Progress Match (N/M)
                    if p_match:
                        curr = int(p_match.group(1))
                        total = int(p_match.group(2))
                        progress.update(task_id, completed=curr, total=total)

                    # APT Style Output Parsing
                    if a_match and formatting_is_ok(line_clean):
                        verb = a_match.group(1).lower()
                        pkg = a_match.group(2).rstrip(".")
                        ver = (a_match.group(3) or "").strip()
                        if verb == "installing":
                            console.print(
                                f"{_('Selecting previously unselected package')} {escape(pkg)}.",
                                highlight=False,
                            )
                            if not printed_reading_db:
                                console.print(
                                    f"({_('Reading database')} ... 100% {_('files and directories currently installed')}.)",
                                    highlight=False,
                                )
                                printed_reading_db = True
                            ver_part = f" ({escape(ver)})" if ver else ""
                            console.print(
                                f"{_('Unpacking')} {escape(pkg)}{ver_part} ...",
                                highlight=False,
                            )
                            continue
                        elif verb in ("upgrading", "downgrading"):
                            if not printed_reading_db:
                                console.print(
                                    f"({_('Reading database')} ... 100% {_('files and directories currently installed')}.)",
                                    highlight=False,
                                )
                                printed_reading_db = True
                            new_ver = (
                                ver.split("->")[-1].strip() if "->" in ver else ver
                            )
                            old_ver = ver.split("->")[0].strip() if "->" in ver else ""
                            console.print(
                                f"{_('Preparing to unpack')} .../{escape(pkg)}_{escape(new_ver)}.pkg ...",
                                highlight=False,
                            )
                            if verb == "downgrading" and old_ver and "->" in ver:
                                console.print(
                                    f"[yellow]{_('dpkg: warning: downgrading')}[/yellow] {escape(pkg)} {_('from')} {escape(old_ver)} {_('to')} {escape(new_ver)}",
                                    highlight=False,
                                )
                            if old_ver and "->" in ver:
                                console.print(
                                    f"{_('Unpacking')} {escape(pkg)} ({escape(new_ver)}) over ({escape(old_ver)}) ...",
                                    highlight=False,
                                )
                            else:
                                console.print(
                                    f"{_('Unpacking')} {escape(pkg)} ({escape(ver)}) ...",
                                    highlight=False,
                                )
                            continue
                        elif verb == "reinstalling":
                            if not printed_reading_db:
                                console.print(
                                    f"({_('Reading database')} ... 100% {_('files and directories currently installed')}.)",
                                    highlight=False,
                                )
                                printed_reading_db = True
                            console.print(
                                f"{_('Preparing to unpack')} .../{escape(pkg)}_{escape(ver)}.pkg ...",
                                highlight=False,
                            )
                            console.print(
                                f"{_('Unpacking')} {escape(pkg)} ({escape(ver)}) over ({escape(ver)}) ...",
                                highlight=False,
                            )
                            continue
                        elif verb == "removing":
                            if not printed_reading_db:
                                console.print(
                                    f"({_('Reading database')} ... 100% {_('files and directories currently installed')}.)",
                                    highlight=False,
                                )
                                printed_reading_db = True
                            console.print(
                                f"{_('Removing')} {escape(pkg)} ...",
                                highlight=False,
                            )
                            continue

                    # Hooks / Triggers
                    # ":: Running post-transaction hooks..."
                    if (
                        "hooks" in line_lower
                        and (
                            line_strip.startswith("::")
                            or "running" in line_lower
                            or "transaction hooks" in line_lower
                        )
                        and not (is_error_line or is_warning_line)
                    ):
                        in_hooks = True
                        in_optdeps = False
                        in_pkg_list = False
                        in_error_block = False
                        if show_hooks:
                            cleaned = line_clean.replace(":: ", "").strip()
                            if cleaned.endswith("..."):
                                cleaned = cleaned[:-3].strip()
                            console.print(
                                f"[bold]{_('Processing triggers for')}[/bold] {escape(cleaned)} ...",
                                highlight=False,
                            )
                        continue

                    if in_hooks:
                        if line_strip.startswith("("):
                            if show_hooks:
                                parts = line_clean.split(")", 1)
                                if len(parts) > 1:
                                    desc = parts[1].strip()
                                    if desc.endswith("..."):
                                        desc = desc[:-3].strip()
                                    console.print(
                                        f"{_('Setting up system')} ({escape(desc)}) ...",
                                        highlight=False,
                                    )
                            continue
                        elif line_strip.startswith("::"):
                            in_hooks = False

                    # Optional dependencies block
                    if line_strip.lower().startswith("optional dependencies for "):
                        in_optdeps = True
                        in_hooks = False
                        in_pkg_list = False
                        in_error_block = False
                        console.print(f"[bold]{escape(line_strip)}[/bold]", highlight=False)
                        continue

                    if in_optdeps:
                        if line_clean[0].isspace():
                            dep_text = line_strip
                            badge = ""
                            if dep_text.endswith("[installed]"):
                                dep_text = dep_text[: -len("[installed]")].rstrip()
                                badge = f" [green]\\[{_('installed')}][/green]"
                            elif dep_text.endswith("[pending]"):
                                dep_text = dep_text[: -len("[pending]")].rstrip()
                                badge = f" [yellow]\\[{_('pending')}][/yellow]"
                            console.print(
                                f"   {escape(dep_text)}{badge}",
                                highlight=False,
                            )
                            continue
                        in_optdeps = False

                    # Warnings & .pacnew/.pacsave/.pacorig tracking
                    if is_warning_line:
                        in_error_block = False
                        msg = warning_start_re.sub("", line_strip, count=1).strip()
                        if any(
                            ext in line_lower
                            for ext in (".pacnew", ".pacsave", ".pacorig")
                        ):
                            pacnew_files.append(msg)
                        console.print(
                            f"[bold yellow]{_('W:')}[/bold yellow] {escape(msg)}",
                            highlight=False,
                        )
                        continue

                    # Error blocks (dependency conflicts, file conflicts, target not found)
                    if is_error_line:
                        in_error_block = True
                        in_hooks = False
                        in_optdeps = False
                        in_pkg_list = False
                        msg = re.sub(r"^error:\s*", "", line_strip, count=1, flags=re.I)
                        console.print(
                            f"[bold red]{_('E:')}[/bold red] {escape(msg)}",
                            highlight=False,
                        )
                        continue

                    if in_error_block:
                        console.print(
                            f"[red]{escape(line_strip)}[/red]",
                            highlight=False,
                        )
                        continue

                    # Suppress pacman transaction boilerplate / multi-line Packages (N) list
                    if in_pkg_list:
                        if (
                            "total " in line_lower
                            or "net upgrade size" in line_lower
                        ):
                            in_pkg_list = False
                            continue
                        if not line_strip.startswith("::"):
                            continue
                        in_pkg_list = False

                    if re.match(r"^Packages\s*\(\d+\)", line_strip, re.I):
                        in_pkg_list = True
                        continue

                    if _BOILERPLATE_RE.match(line_strip) or _AUTO_PROMPT_LINE_RE.match(
                        line_strip
                    ):
                        continue

                    # Scriptlets and any other meaningful messages (providers, conflicts, notes)
                    if line_strip.startswith("==>"):
                        rest = line_strip[3:].strip()
                        console.print(
                            f"[bold cyan]==>[/bold cyan] {escape(rest)}",
                            highlight=False,
                        )
                    elif line_strip.startswith("->"):
                        rest = line_strip[2:].strip()
                        console.print(
                            f"  [blue]->[/blue] {escape(rest)}",
                            highlight=False,
                        )
                    else:
                        console.print(escape(line_clean.rstrip()), highlight=False)
        finally:
            if master_fd is not None:
                try:
                    os.close(master_fd)
                except OSError:
                    pass

        process.wait()

        if pacnew_files:
            console.print(
                f"\n[bold yellow]{_('W:')}[/bold yellow] {_('Configuration file updates detected (.pacnew/.pacsave/.pacorig):')}",
                highlight=False,
            )
            for item in pacnew_files:
                console.print(f"   {escape(item)}", highlight=False)

            changes = [
                c
                for c in pacnew.parse_pacman_config_warnings(pacnew_files)
                if c.pacfile.is_file()
            ]
            if changes and process.returncode == 0 and quiet == 0:
                is_interactive = bool(
                    getattr(console, "is_terminal", False)
                    and sys.stdin.isatty()
                    and not auto_confirm
                )
                pacnew.handle_pacnew_changes(
                    changes,
                    interactive=is_interactive,
                    auto_confirm=auto_confirm,
                    target_console=console,
                )
            else:
                console.print(
                    f"   {_('Review these files (e.g. with apt-pac config-diff or pacdiff) to merge changes.')}",
                    highlight=False,
                )

        # Sync filesystem on success
        if process.returncode == 0:
            try:
                subprocess.run(["sync"], check=False)
            except FileNotFoundError:
                pass  # sync not found (e.g. non-standard env)

        return process.returncode == 0

    except Exception as e:
        if os.environ.get("APT_PAC_DEBUG") == "1":
            import traceback

            traceback.print_exc()
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Error running pacman: ')}{escape(str(e))}"
        )
        return False


def formatting_is_ok(line):
    # Heuristic to check if line is structured as expected for parsing
    return bool(line)  # Simplified for now


def _pkg_repo_name(pkg, default: str = "unknown") -> str:
    """Safely extract repository name from a package object."""
    db = getattr(pkg, "db", None)
    name = getattr(db, "name", None) if db is not None else None
    return name if isinstance(name, str) and name else default


def _cmd_list(extra_args, config, quiet_level) -> list[str] | None:
    """Handle `apt list` subcommands; return pacman command only for pacman repo mode."""
    if "--help" in extra_args or "-h" in extra_args:
        console.print(f"[bold]{_('Usage:')}[/bold] apt list [{_('options')}]")
        console.print(f"\n[bold]{_('Options:')}[/bold]")
        opts_table = Table.grid(padding=(0, 2))
        opts_table.add_column(style="bold green", no_wrap=True)
        opts_table.add_column(overflow="fold")
        opts_table.add_row("--installed", _("List installed packages with details"))
        opts_table.add_row("--upgradable", _("List upgradable packages"))
        opts_table.add_row("--manual-installed", _("List manually installed packages"))
        opts_table.add_row("--all-versions", _("List all available package versions"))
        opts_table.add_row("--repo <name>", _("List packages in a specific repository"))
        console.print(Padding(opts_table, (0, 0, 0, 2)))
        return None

    import fnmatch

    pkg_patterns = []
    repo_target = None
    has_repo_flag = False
    skip_next = False
    for idx_arg, arg in enumerate(extra_args):
        if skip_next:
            skip_next = False
            continue
        if arg.startswith("--repo="):
            has_repo_flag = True
            repo_target = arg.split("=", 1)[1]
        elif arg == "--repo":
            has_repo_flag = True
            if idx_arg + 1 < len(extra_args):
                repo_target = extra_args[idx_arg + 1]
                skip_next = True
        elif not arg.startswith("-"):
            pkg_patterns.append(arg)

    def _matches_patterns(pkg_name: str) -> bool:
        if not pkg_patterns:
            return True
        return any(fnmatch.fnmatch(pkg_name, pat) for pat in pkg_patterns)

    def _fmt_arch(arch_val, repo_val=""):
        if arch_val == "any":
            return "all"
        if repo_val == "multilib":
            return "multilib"
        return arch_val or "unknown"

    show_output = config.get("ui", "show_output", "apt-pac")
    is_pacman_repo_mode = has_repo_flag and repo_target and show_output == "pacman"
    if quiet_level == 0 and not is_pacman_repo_mode:
        console.print(
            f"{_('Listing')}... [green]{_('Done')}[/green]",
            highlight=False,
        )

    if "--upgradable" in extra_args:
        updates = alpm_helper.get_available_updates()
        if updates:
            filtered_updates = [
                u for u in sorted(updates, key=lambda x: x[0]) if _matches_patterns(u[0])
            ]
            if filtered_updates and quiet_level < 2:
                console.print(
                    f"[yellow]{_('W:')}[/yellow] {_('Partial upgrades are not supported on Arch Linux.')}"
                )
                console.print(
                    f"[dim]{_('It is recommended to run a full system upgrade instead.')}[/dim]\n"
                )

            import pyalpm

            for pkg_name, old_ver, new_ver in filtered_updates:
                if quiet_level >= 2:
                    console.print(escape(pkg_name), highlight=False)
                    continue
                sync_pkg = alpm_helper.get_package(pkg_name)
                repo = _pkg_repo_name(sync_pkg, "unknown")
                raw_arch = getattr(sync_pkg, "arch", "") if sync_pkg else ""
                arch = _fmt_arch(raw_arch, repo) if raw_arch else ""
                is_downgrade = pyalpm.vercmp(new_ver, old_ver) < 0
                ver_style = "bold red" if is_downgrade else "bold"
                arch_part = f" {escape(arch)}" if arch else ""
                console.print(
                    f"[bold green]{escape(pkg_name)}[/bold green]/[bold blue]{escape(repo)}[/bold blue] "
                    f"[{ver_style}]{escape(new_ver)}[/{ver_style}]{arch_part} "
                    f"[cyan]\\[{_('upgradable from:')} {escape(old_ver)}][/cyan]",
                    highlight=False,
                )
        elif quiet_level < 2:
            console.print(_("All packages are up to date."))
        return None

    if "--installed" in extra_args:
        import pyalpm

        installed_pkgs = [
            p
            for p in sorted(alpm_helper.get_installed_packages(), key=lambda p: p.name)
            if _matches_patterns(p.name)
        ]
        if quiet_level >= 2:
            for pkg in installed_pkgs:
                console.print(escape(pkg.name), highlight=False)
            return None

        orphans = {pkg.name for pkg in alpm_helper.get_orphan_packages()}
        aur_outdated = set()
        if hasattr(aur, "check_updates"):
            try:
                aur_updates = aur.check_updates(verbose=False)
                aur_outdated = {u["name"] for u in aur_updates}
            except Exception:
                pass

        for pkg in installed_pkgs:
            sync_pkg = alpm_helper.get_package(pkg.name)
            repo = _pkg_repo_name(sync_pkg, "local")
            arch = _fmt_arch(pkg.arch, repo)
            name_repo = (
                f"[bold green]{escape(pkg.name)}[/bold green]/[bold blue]{escape(repo)}[/bold blue]"
            )

            if pkg.name in orphans:
                orphan_label = _("orphan")
                install_type = (
                    f"[dim]\\[{_('installed')}, {escape(orphan_label)}][/dim]"
                )
            elif pkg.reason == pyalpm.PKG_REASON_DEPEND:
                requiredby = pkg.compute_requiredby()
                if requiredby:
                    install_type = (
                        f"[dim]\\[{_('installed by')} {escape(requiredby[0])}][/dim]"
                    )
                else:
                    install_type = f"[green]\\[{_('installed')}][/green]"
            elif pkg.name in aur_outdated:
                install_type = (
                    f"[yellow]\\[{_('installed')}, {escape(_('outdated'))}][/yellow]"
                )
            else:
                install_type = f"[green]\\[{_('installed')}][/green]"

            console.print(
                f"{name_repo} [bold]{escape(pkg.version)}[/bold] {escape(arch)} {install_type}",
                highlight=False,
            )
        return None

    if "--manual-installed" in extra_args:
        explicit_pkgs = [
            p
            for p in sorted(
                alpm_helper.get_installed_packages(explicit_only=True),
                key=lambda p: p.name,
            )
            if _matches_patterns(p.name)
        ]
        for pkg in explicit_pkgs:
            if quiet_level >= 2:
                console.print(escape(pkg.name), highlight=False)
                continue
            sync_pkg = alpm_helper.get_package(pkg.name)
            repo = _pkg_repo_name(sync_pkg, "local")
            arch = _fmt_arch(getattr(pkg, "arch", ""), repo)
            console.print(
                f"[bold green]{escape(pkg.name)}[/bold green]/[bold blue]{escape(repo)}[/bold blue] "
                f"[bold]{escape(pkg.version)}[/bold] {escape(arch)} [green]\\[{_('installed')}][/green]",
                highlight=False,
            )
        return None

    if "--all-versions" in extra_args:
        all_packages = [
            p
            for p in sorted(alpm_helper.get_all_repo_packages(), key=lambda p: p.name)
            if _matches_patterns(p.name)
        ]
        local_versions = (
            {p.name: p.version for p in alpm_helper.get_installed_packages()}
            if quiet_level < 2
            else {}
        )
        for pkg in all_packages:
            if quiet_level >= 2:
                console.print(escape(pkg.name), highlight=False)
                continue
            repo = _pkg_repo_name(pkg, "unknown")
            arch = _fmt_arch(pkg.arch, repo)
            inst_suffix = (
                f" [green]\\[{_('installed')}][/green]"
                if local_versions.get(pkg.name) == pkg.version
                else ""
            )
            console.print(
                f"[bold green]{escape(pkg.name)}[/bold green]/[bold blue]{escape(repo)}[/bold blue] "
                f"[bold]{escape(pkg.version)}[/bold] {escape(arch)}{inst_suffix}",
                highlight=False,
            )
        return None

    if has_repo_flag:
        if not repo_target:
            print_error(f"[bold red]{_('E:')}[/bold red] {_('No repository specified')}")
            sys.exit(1)

        if show_output == "pacman":
            if shutil.which("paclist"):
                return ["paclist", repo_target]
            return ["pacman", "-Sl", repo_target]

        handle = alpm_helper.get_handle()
        target_db = next(
            (db for db in handle.get_syncdbs() if db.name == repo_target), None
        )
        if target_db is None:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Repository')} '{escape(repo_target)}' {_('not found')}"
            )
            sys.exit(1)

        installed_names = (
            {p.name for p in alpm_helper.get_installed_packages()}
            if quiet_level < 2
            else set()
        )
        repo_pkgs = [
            p
            for p in sorted(target_db.pkgcache, key=lambda p: p.name)
            if _matches_patterns(p.name)
        ]
        for pkg in repo_pkgs:
            if quiet_level >= 2:
                console.print(escape(pkg.name), highlight=False)
                continue
            arch = _fmt_arch(pkg.arch, repo_target)
            inst_suffix = (
                f" [green]\\[{_('installed')}][/green]"
                if pkg.name in installed_names
                else ""
            )
            console.print(
                f"[bold green]{escape(pkg.name)}[/bold green]/[bold blue]{escape(repo_target)}[/bold blue] "
                f"[bold]{escape(pkg.version)}[/bold] {escape(arch)}{inst_suffix}",
                highlight=False,
            )
        return None

    installed_pkgs = [
        p
        for p in sorted(alpm_helper.get_installed_packages(), key=lambda p: p.name)
        if _matches_patterns(p.name)
    ]
    for pkg in installed_pkgs:
        if quiet_level >= 2:
            console.print(escape(pkg.name), highlight=False)
            continue
        sync_pkg = alpm_helper.get_package(pkg.name)
        repo = _pkg_repo_name(sync_pkg, "local")
        arch = _fmt_arch(pkg.arch, repo)
        console.print(
            f"[bold green]{escape(pkg.name)}[/bold green]/[bold blue]{escape(repo)}[/bold blue] "
            f"[bold]{escape(pkg.version)}[/bold] {escape(arch)} [green]\\[{_('installed')}][/green]",
            highlight=False,
        )
    return None


def _cmd_install(
    apt_cmd,
    extra_args,
    force_colors,
    download_only,
    auto_confirm,
    verbose,
    is_simulation,
) -> tuple[list[str], bool] | None:
    """Resolve install targets (local, official, AUR) or execute AUR install."""
    if any(aur.is_valid_package(a) for a in extra_args):
        return ["pacman", "-U"] + extra_args, True

    official_pkgs = []
    pacman_flags = []
    aur_pkgs = []
    cached_pkgs: list[str] = []

    for pkg in extra_args:
        if pkg.startswith("-"):
            pacman_flags.append(pkg)
            continue
        if "=" in pkg:
            target_name, target_ver = pkg.split("=", 1)
            target_name = target_name.strip()
            target_ver = target_ver.strip()
            if not target_name or not target_ver:
                console.print(
                    f"[bold red]{_('E:')}[/bold red] "
                    f"{_('Invalid package version specification:')} {escape(pkg)}",
                    highlight=False,
                )
                sys.exit(100)

            cached = alpm_helper.find_cached_package(target_name, target_ver)
            if cached is not None:
                found_ver, cached_path = cached
                try:
                    local_pkg = alpm_helper.get_local_package(target_name)
                except Exception:
                    local_pkg = None
                if (
                    local_pkg is not None
                    and aur.version_compare(found_ver, local_pkg.version) < 0
                ):
                    console.print(
                        f"[bold yellow]{_('W:')}[/bold yellow] "
                        + _(
                            "Downgrading {pkg} ({old} -> {new}) from local cache."
                        ).format(
                            pkg=escape(target_name),
                            old=escape(local_pkg.version),
                            new=escape(found_ver),
                        ),
                        highlight=False,
                    )
                    console.print(
                        f"[magenta]{_('N:')}[/magenta] "
                        + _(
                            "Arch Linux is a rolling release and downgrades/partial upgrades are unsupported; consider adding {pkg} to IgnorePkg temporarily if needed."
                        ).format(pkg=escape(target_name)),
                        highlight=False,
                    )
                else:
                    console.print(
                        f"[magenta]{_('N:')}[/magenta] "
                        + _(
                            "Using cached package '{filename}' for {pkg}={ver}."
                        ).format(
                            filename=escape(cached_path.name),
                            pkg=escape(target_name),
                            ver=escape(found_ver),
                        ),
                        highlight=False,
                    )
                cached_pkgs.append(str(cached_path))
                continue

            try:
                sync_pkg = alpm_helper.get_package(target_name)
            except Exception:
                sync_pkg = None
            if sync_pkg is not None and (
                sync_pkg.version == target_ver
                or (
                    "-" not in target_ver
                    and sync_pkg.version.rsplit("-", 1)[0] == target_ver
                )
            ):
                console.print(
                    f"[magenta]{_('N:')}[/magenta] "
                    + _(
                        "Version '{ver}' of '{pkg}' is the current repository version; installing from official repositories."
                    ).format(ver=escape(target_ver), pkg=escape(target_name)),
                    highlight=False,
                )
                official_pkgs.append(target_name)
                continue

            console.print(
                f"[bold red]{_('E:')}[/bold red] "
                + _(
                    "Version '{ver}' for '{pkg}' was not found in the local package cache."
                ).format(ver=escape(target_ver), pkg=escape(target_name)),
                highlight=False,
            )
            console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _(
                    "Arch Linux is a rolling release and repositories only keep the latest version; pkg=version installs versions available in pacman's local cache (/var/cache/pacman/pkg/)."
                ),
                highlight=False,
            )
            try:
                available = alpm_helper.list_cached_packages(target_name)
            except Exception:
                available = []
            if available:
                unique_vers = list(dict.fromkeys(v for v, _p in available))
                shown = unique_vers[:10]
                if len(unique_vers) > 10:
                    shown.append("...")
                console.print(
                    f"[magenta]{_('N:')}[/magenta] "
                    + _("Available cached versions for '{pkg}':").format(
                        pkg=escape(target_name)
                    )
                    + f" {escape(', '.join(shown))}",
                    highlight=False,
                )
            else:
                no_cached_msg = _("No cached versions found for '{pkg}'.").format(
                    pkg=escape(target_name)
                )
                console.print(f"[dim]{no_cached_msg}[/dim]", highlight=False)
            sys.exit(100)

        if aur.is_in_official_repos(pkg):
            official_pkgs.append(pkg)
        elif aur.get_aur_info([pkg]):
            aur_pkgs.append(pkg)
        else:
            rep = alpm_helper.find_official_replacement(pkg)
            if rep is not None:
                console.print(
                    f"[magenta]{_('N:')}[/magenta] "
                    + _(
                        "Package '{pkg}' is replaced by official package '{replacement}'."
                    ).format(pkg=escape(pkg), replacement=escape(rep.name)),
                    highlight=False,
                )
                official_pkgs.append(rep.name)
                continue

            providers = aur.find_aur_providers(pkg)
            if providers:
                chosen = aur.select_aur_provider(
                    pkg, providers, kind="provides", auto_confirm=auto_confirm
                )
                if chosen is None:
                    print_info(_("Aborted."))
                    sys.exit(0)
                aur_pkgs.append(chosen["Name"])
                continue

            replacements = aur.find_aur_replacements(pkg)
            if replacements:
                chosen = aur.select_aur_provider(
                    pkg, replacements, kind="replaces", auto_confirm=auto_confirm
                )
                if chosen is None:
                    print_info(_("Aborted."))
                    sys.exit(0)
                aur_pkgs.append(chosen["Name"])
                continue

            console.print(
                f"[bold red]{_('E:')}[/bold red] {_('Unable to locate package')} {escape(pkg)}"
            )
            sys.exit(100)

    if cached_pkgs and not official_pkgs and not aur_pkgs:
        return ["pacman", "-U"] + pacman_flags + cached_pkgs, True

    if cached_pkgs:
        cache_cmd = ["pacman", "-U"] + pacman_flags + cached_pkgs
        if is_simulation:
            print_info(f"{_('Simulation:')} {' '.join(cache_cmd)}")
        else:
            if force_colors and "--color=always" not in cache_cmd:
                cache_cmd.append("--color=always")
            if auto_confirm and "--noconfirm" not in cache_cmd:
                cache_cmd.append("--noconfirm")
            if get_config().get("ui", "show_output", "apt-pac") == "pacman":
                try:
                    res = subprocess.run(cache_cmd)
                except OSError as e:
                    print_error(
                        f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
                    )
                    sys.exit(1)
                if isinstance(res.returncode, int) and res.returncode != 0:
                    sys.exit(res.returncode)
            else:
                ok = run_pacman_with_apt_output(
                    cache_cmd, show_hooks=True, auto_confirm=auto_confirm
                )
                if not ok:
                    sys.exit(1)

    if aur_pkgs:
        if is_simulation:
            if official_pkgs:
                show_summary(
                    apt_cmd,
                    pacman_flags + official_pkgs,
                    auto_confirm=True,
                    aur_new=[(p, "AUR") for p in aur_pkgs],
                )
            else:
                show_summary(
                    apt_cmd,
                    [],
                    auto_confirm=True,
                    aur_new=[(p, "AUR") for p in aur_pkgs],
                    skip_official=True,
                )
            return None

        if official_pkgs:
            console.print(
                f"[bold]{_('Installing official packages:')}[/bold] {escape(' '.join(official_pkgs))}"
            )
            cmd = ["pacman", "-S"] + pacman_flags + official_pkgs
            if force_colors and "--color=always" not in cmd:
                cmd.append("--color=always")
            if download_only:
                cmd.append("-w")
            if auto_confirm:
                cmd.append("--noconfirm")
            try:
                res = subprocess.run(cmd)
            except OSError as e:
                print_error(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
                )
                sys.exit(1)
            if isinstance(res.returncode, int) and res.returncode != 0:
                sys.exit(res.returncode)

        installer = aur.AurInstaller()
        try:
            installer.install(aur_pkgs, verbose=verbose, auto_confirm=auto_confirm)
        except KeyboardInterrupt:
            print_error(_("\nInterrupted."))
            sys.exit(130)
        except Exception as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('AUR Installation failed: ')}{escape(str(e))}"
            )
            sys.exit(1)
        return None

    return ["pacman", "-S"] + pacman_flags + official_pkgs, False


def _cmd_depends(extra_args) -> None:
    targets = [a for a in extra_args if not a.startswith("-")]
    if not targets:
        print_error(f"[bold red]{_('E')}[/bold red]: {_('No package specified')}")
        sys.exit(1)

    use_tree = "--tree" in extra_args or "-t" in extra_args
    if use_tree:
        if shutil.which("pactree"):
            for pkgname in targets:
                tree_cmd = ["pactree"]
                if ui.is_linux_console(console):
                    tree_cmd.append("-a")
                tree_cmd.append(pkgname)
                subprocess.run(tree_cmd, check=False)
            return
        console.print(
            f"[yellow]{_('W:')}[/yellow] {_('pactree (pacman-contrib) not found; showing flat dependency list.')}",
            highlight=False,
        )

    for pkgname in targets:
        pkg = alpm_helper.get_local_package(pkgname)
        if not pkg:
            pkg = alpm_helper.get_package(pkgname)

        if pkg:
            console.print(f"[bold]{escape(pkgname)}[/bold]", highlight=False)
            deps_list = list(getattr(pkg, "depends", None) or [])
            optdeps_raw = getattr(pkg, "optdepends", None)
            optdeps_list = (
                list(optdeps_raw)
                if isinstance(optdeps_raw, (list, tuple, set))
                else []
            )
            for dep in deps_list:
                console.print(
                    f"  [cyan]{_('Depends:')}[/cyan] {escape(dep)}",
                    highlight=False,
                )
            for optdep in optdeps_list:
                console.print(
                    f"  [dim]{_('Suggests:')}[/dim] {escape(optdep)}",
                    highlight=False,
                )
            if not deps_list and not optdeps_list:
                console.print(f"  {_('(no dependencies)')}", highlight=False)
        else:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Unable to locate package')} {escape(pkgname)}"
            )
            sys.exit(1)


def _cmd_rdepends(extra_args) -> None:
    targets = [a for a in extra_args if not a.startswith("-")]
    if not targets:
        print_error(f"[bold red]{_('E')}[/bold red]: {_('No package specified')}")
        sys.exit(1)

    use_tree = "--tree" in extra_args or "-t" in extra_args
    if use_tree:
        if shutil.which("pactree"):
            for pkgname in targets:
                tree_cmd = ["pactree", "-r"]
                if ui.is_linux_console(console):
                    tree_cmd.append("-a")
                tree_cmd.append(pkgname)
                subprocess.run(tree_cmd, check=False)
            return
        console.print(
            f"[yellow]{_('W:')}[/yellow] {_('pactree (pacman-contrib) not found; showing flat reverse dependency list.')}",
            highlight=False,
        )

    for pkgname in targets:
        pkg = alpm_helper.get_local_package(pkgname)
        if pkg:
            console.print(f"[bold]{escape(pkgname)}[/bold]", highlight=False)
            rdeps = (
                list(pkg.compute_requiredby() or [])
                if hasattr(pkg, "compute_requiredby")
                else []
            )
            optfor_raw = (
                pkg.compute_optionalfor()
                if hasattr(pkg, "compute_optionalfor")
                else []
            )
            optfor = (
                list(optfor_raw)
                if isinstance(optfor_raw, (list, tuple, set))
                else []
            )
            if rdeps:
                console.print(f"  {_('Reverse Depends:')}", highlight=False)
                for r in rdeps:
                    console.print(f"    {escape(r)}", highlight=False)
            if optfor:
                console.print(f"  [dim]{_('Optional For:')}[/dim]", highlight=False)
                for opt in optfor:
                    console.print(f"    {escape(opt)}", highlight=False)
            if not rdeps and not optfor:
                console.print(
                    f"  {_('(no reverse dependencies)')}", highlight=False
                )
        else:
            print_error(f"{_('Package not installed:')} {escape(pkgname)}")
            sys.exit(1)


def _cmd_clean(config) -> None:
    pacman_cache = Path("/var/cache/pacman/pkg/")
    if pacman_cache.exists():
        try:
            for d in pacman_cache.glob("download-*"):
                if d.is_dir():
                    shutil.rmtree(d)
        except PermissionError:
            pass

    try:
        subprocess.run(["pacman", "-Scc"], check=False)
    except OSError as e:
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
        )
        sys.exit(1)

    cache_dir = config.cache_dir
    if cache_dir and cache_dir.exists():
        print_info(
            f"\n[bold]{_('Cleaning apt-pac cache')} ({escape(str(cache_dir))})...[/bold]"
        )
        sources_dir = cache_dir / "sources"
        if sources_dir.exists():
            try:
                shutil.rmtree(sources_dir)
                print_info(
                    f"[green]{_('Removed')} {escape(str(sources_dir))}[/green]"
                )
            except OSError as e:
                print_error(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to remove cache directory: ')}{escape(str(e))}"
                )


def _cmd_autoclean(is_simulation, quiet_level) -> None:
    if is_simulation:
        print_info(
            _(
                "Simulation: cleaning up package cache (keeping latest 3 versions)..."
            )
        )
    else:
        print_info(_("Cleaning up package cache (keeping latest 3 versions)..."))
    try:
        freed = alpm_helper.clean_cache(
            keep=3, dry_run=is_simulation, verbose=(quiet_level == 0)
        )
        size_str = fmt_adaptive_size(freed)
        if is_simulation:
            print_info(f"{_('Simulation: would free')} {size_str}")
        else:
            print_success(f"{_('Cleaned up cache.')} {_('Freed space:')} {size_str}")
    except Exception as e:
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Failed to clean cache:')} {escape(str(e))}"
        )


def _cmd_policy(extra_args) -> None:
    targets = [a for a in extra_args if not a.startswith("-")]
    handle = alpm_helper.get_handle()
    dbs = handle.get_syncdbs()

    db_priorities = {}
    curr_prio = 500
    for db in dbs:
        db_priorities[db.name] = curr_prio
        curr_prio -= 5

    if not targets:
        print_info(_("Package files:"))
        for dbname, prio in db_priorities.items():
            console.print(f"  {prio} {escape(dbname)}", highlight=False)
        console.print("  100 /var/lib/pacman/local", highlight=False)
        return

    for pkg in targets:
        console.print(f"{escape(pkg)}:", highlight=False)
        local_pkg = alpm_helper.get_local_package(pkg)
        if local_pkg:
            console.print(
                f"  {_('Installed:')} {escape(local_pkg.version)}",
                highlight=False,
            )
        else:
            console.print(f"  {_('Installed:')} ({_('none')})", highlight=False)

        matches = []
        for db in dbs:
            db_pkg = db.get_pkg(pkg)
            if db_pkg:
                matches.append((db.name, db_pkg))

        if matches:
            console.print(
                f"  {_('Candidate:')} {escape(matches[0][1].version)}",
                highlight=False,
            )
            console.print(f"  {_('Version table:')}", highlight=False)
            local_ver = local_pkg.version if local_pkg else None
            merged_local = False

            if local_ver and not any(
                db_pkg.version == local_ver for _repo, db_pkg in matches
            ):
                console.print(f" *** {escape(local_ver)} 100", highlight=False)
                console.print("        100 /var/lib/pacman/local", highlight=False)
                merged_local = True

            for repo_name, db_pkg in matches:
                prio = db_priorities.get(repo_name, 500)
                if local_ver and not merged_local and db_pkg.version == local_ver:
                    console.print(
                        f" *** {escape(db_pkg.version)} {prio}",
                        highlight=False,
                    )
                    console.print(
                        f"        {prio} {escape(repo_name)}",
                        highlight=False,
                    )
                    console.print(
                        "        100 /var/lib/pacman/local",
                        highlight=False,
                    )
                    merged_local = True
                else:
                    console.print(
                        f"     {escape(db_pkg.version)} {prio}",
                        highlight=False,
                    )
                    console.print(
                        f"        {prio} {escape(repo_name)}",
                        highlight=False,
                    )
        else:
            console.print(f"  {_('Candidate:')} ({_('none')})", highlight=False)
            if local_pkg:
                console.print(f"  {_('Version table:')}", highlight=False)
                console.print(
                    f" *** {escape(local_pkg.version)} 100",
                    highlight=False,
                )
                console.print("        100 /var/lib/pacman/local", highlight=False)


def _cmd_apt_mark(extra_args, quiet_level: int = 0) -> list[str] | None:
    if not extra_args or "-h" in extra_args or "--help" in extra_args:
        console.print(
            f"[bold]{_('Usage:')}[/bold] apt-pac mark|apt-mark <{_('subcommand')}> \\[{_('package')}...]"
        )
        console.print(f"\n[bold]{_('Subcommands:')}[/bold]")
        opts_table = Table.grid(padding=(0, 2))
        opts_table.add_column(style="bold green", no_wrap=True)
        opts_table.add_column(overflow="fold")
        opts_table.add_row(
            "auto <pkg>...",
            _("Mark packages as automatically installed (pacman -D --asdeps)"),
        )
        opts_table.add_row(
            "manual <pkg>...",
            _("Mark packages as manually installed (pacman -D --asexplicit)"),
        )
        opts_table.add_row(
            r"showhold \[pattern]...",
            _("List packages held via IgnorePkg in /etc/pacman.conf"),
        )
        opts_table.add_row(
            r"hold \[pkg]...",
            _("Show how to hold packages using IgnorePkg in /etc/pacman.conf"),
        )
        opts_table.add_row(
            r"unhold \[pkg]...",
            _("Show how to remove packages from IgnorePkg in /etc/pacman.conf"),
        )
        console.print(Padding(opts_table, (0, 0, 0, 2)))
        console.print(
            f"\n[magenta]{_('N:')}[/magenta] "
            + _("Alias: 'apt-pac mark' is equivalent to 'apt-pac apt-mark'."),
            highlight=False,
        )
        return None
    sub = extra_args[0]
    pkgs = extra_args[1:]
    if sub == "auto":
        return ["pacman", "-D", "--asdeps"] + pkgs
    if sub == "manual":
        return ["pacman", "-D", "--asexplicit"] + pkgs
    if sub == "showhold":
        raw_ignored = alpm_helper.get_pacman_conf("IgnorePkg")
        ignored = list(
            dict.fromkeys(tok for line in raw_ignored for tok in line.split())
        )
        if pkgs:
            ignored = [
                p for p in ignored if any(fnmatch.fnmatchcase(p, pat) for pat in pkgs)
            ]
        for pkg in ignored:
            console.print(escape(pkg), highlight=False)
        if not ignored and quiet_level == 0:
            console.print(
                f"[dim]{_('No packages currently listed in IgnorePkg.')}[/dim]",
                highlight=False,
            )
        if quiet_level == 0:
            console.print(
                f"\n[magenta]{_('N:')}[/magenta] "
                + _(
                    "Arch Linux uses IgnorePkg in /etc/pacman.conf instead of a hold flag; partial upgrades are unsupported."
                ),
                highlight=False,
            )
        return None
    if sub == "hold":
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + _(
                "Arch Linux handles 'hold' via IgnorePkg in /etc/pacman.conf (pacman has no native hold flag)."
            ),
            highlight=False,
        )
        if pkgs:
            joined = escape(" ".join(pkgs))
            msg_add = escape(
                _("under [options] in /etc/pacman.conf (or pass --ignore for a single upgrade).")
            )
            console.print(
                f"   {_('Add')} [bold]IgnorePkg = {joined}[/bold] {msg_add}",
                highlight=False,
            )
        else:
            msg_edit = escape(
                _("Edit /etc/pacman.conf and add packages to IgnorePkg under [options].")
            )
            console.print(f"   {msg_edit}", highlight=False)
        console.print(
            f"[bold yellow]{_('W:')}[/bold yellow] "
            + _(
                "Partial upgrades are unsupported on Arch Linux; avoid ignoring core libraries."
            ),
            highlight=False,
        )
        return None
    if sub == "unhold":
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + _(
                "Arch Linux handles 'unhold' by removing packages from IgnorePkg in /etc/pacman.conf."
            ),
            highlight=False,
        )
        if pkgs:
            joined = escape(" ".join(pkgs))
            msg_rm = escape(_("from IgnorePkg under [options] in /etc/pacman.conf."))
            console.print(
                f"   {_('Remove')} [bold]{joined}[/bold] {msg_rm}",
                highlight=False,
            )
        hint = _(
            "Use 'apt-pac apt-mark showhold' to list currently ignored packages."
        )
        console.print(f"[dim]{escape(hint)}[/dim]", highlight=False)
        return None
    print_info(f"{_('Subcommand ')}{escape(sub)}{_(' not yet implemented.')}")
    return None


def _cmd_check(extra_args) -> None:
    print_reading_status()

    try:
        result_db = subprocess.run(["pacman", "-Dk"], capture_output=True, text=True)
    except OSError as e:
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
        )
        sys.exit(1)

    if result_db.returncode == 0:
        console.print(f"{_('Database integrity:')} [green]{_('OK')}[/green]")
    else:
        console.print(
            f"[bold red]{_('E:')}[/bold red] {_('Database errors')}:\n{escape(result_db.stdout)}"
        )

    try:
        result_deps = subprocess.run(["pacman", "-Qk"], capture_output=True, text=True)
    except OSError as e:
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
        )
        sys.exit(1)
    dep_issues = [
        line for line in result_deps.stdout.splitlines() if "warning" in line.lower()
    ]
    if dep_issues:
        console.print(
            f"\n[bold yellow]{_('W:')}[/bold yellow] {len(dep_issues)} {_('package warnings found')}"
        )
    else:
        console.print(f"{_('All packages:')} [green]{_('OK')}[/green]")

    if "--no-lddd" in extra_args:
        console.print(f"[dim]{_('Library links check skipped.')}[/dim]")
        return

    if shutil.which("lddd"):
        console.print(
            f"\n[yellow]{_('W:')}[/yellow] {_('Checking library links (lddd) can take several minutes.')}"
        )
        console.print(f"[dim]{_('Use --no-lddd to skip this check.')}[/dim]")
        with ui.status(f"[blue]{_('Checking library links (lddd)...')}[/blue]"):
            try:
                result_lddd = subprocess.run(
                    ["lddd"], capture_output=True, text=True, check=False
                )
                if result_lddd.returncode == 0:
                    if result_lddd.stdout.strip():
                        console.print(
                            f"\n[bold yellow]{_('W:')}[/bold yellow] {_('Broken libraries detected')}"
                        )
                    else:
                        console.print(
                            f"{_('Library links:')} [green]{_('OK')}[/green]"
                        )
            except (FileNotFoundError, OSError):
                pass


def _cmd_pkgnames(extra_args, quiet_level) -> None:
    all_pkgs = sorted(alpm_helper.get_all_repo_packages(), key=lambda p: p.name)
    targets = [a for a in extra_args if not a.startswith("-")]

    if targets:
        prefix = targets[0]
        if quiet_level >= 2:
            for pkg in all_pkgs:
                if pkg.name.startswith(prefix):
                    console.print(escape(pkg.name), highlight=False)
            return

        matching = [
            f"[bold]{escape(prefix)}[/bold]{escape(pkg.name[len(prefix) :])} [dim]{escape(pkg.version)}[/dim]"
            for pkg in all_pkgs
            if pkg.name.startswith(prefix)
        ]

        if matching:
            console.print(f"\n{_('Packages matching search:')}")
            print_columnar_list(matching, "default")
        else:
            console.print(
                f"{_('No packages found matching')} [bold]{escape(prefix)}[/bold]"
            )
    else:
        if quiet_level >= 2:
            for pkg in all_pkgs:
                console.print(escape(pkg.name), highlight=False)
            return

        if not all_pkgs:
            console.print(f"  {_('No packages found.')}")
            return

        console.print(f"\n{_('All available packages:')}")
        all_formatted = [
            f"{escape(pkg.name)} [dim]{escape(pkg.version)}[/dim]"
            for pkg in all_pkgs
        ]
        print_columnar_list(all_formatted, "default")


def _cmd_history(extra_args, config, quiet_level: int = 0) -> None:
    """Show pacman.log package history, change analytics, or apt-pac command log."""
    if "-h" in extra_args or "--help" in extra_args:
        console.print(
            f"[bold]{_('Usage:')}[/bold] apt-pac history|log \\[{_('options')}] \\[{_('pattern')}...]"
        )
        console.print(f"\n[bold]{_('Options:')}[/bold]")
        opts_table = Table.grid(padding=(0, 2))
        opts_table.add_column(style="bold green", no_wrap=True)
        opts_table.add_column(overflow="fold")
        opts_table.add_row(
            "-n, --limit=<N>",
            _("Maximum number of entries to display (default: 20)"),
        )
        opts_table.add_row(
            "--stats, --analytics",
            _("Show summary counts and most frequently changed packages"),
        )
        opts_table.add_row(
            "--commands",
            _("Show apt-pac command history log instead of pacman.log"),
        )
        console.print(Padding(opts_table, (0, 0, 0, 2)))
        return

    from collections import Counter
    import fnmatch

    from . import logger

    limit = 20
    show_stats = False
    show_commands = False
    patterns: list[str] = []

    i = 0
    while i < len(extra_args):
        arg = extra_args[i]
        if arg in ("--stats", "--analytics"):
            show_stats = True
        elif arg == "--commands":
            show_commands = True
        elif arg.startswith("--limit="):
            try:
                limit = max(1, int(arg.split("=", 1)[1]))
            except ValueError:
                limit = 20
        elif arg in ("-n", "--limit") and i + 1 < len(extra_args):
            i += 1
            try:
                limit = max(1, int(extra_args[i]))
            except ValueError:
                limit = 20
        elif not arg.startswith("-"):
            patterns.append(arg)
        i += 1

    if show_commands:
        if not config.get("logging", "enabled", True) and quiet_level == 0:
            console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _(
                    "Command logging is currently disabled ([logging] enabled = false)."
                ),
                highlight=False,
            )
        log_path, lines = logger.read_command_history(config=config)
        if patterns:
            lines = [
                ln
                for ln in lines
                if any(fnmatch.fnmatchcase(ln, f"*{pat}*") for pat in patterns)
            ]
        if not lines:
            console.print(
                f"[dim]{_('No command history entries found.')}[/dim]",
                highlight=False,
            )
            return
        if quiet_level == 0 and log_path is not None:
            console.print(
                f"[bold]{_('Command history:')}[/bold] [dim]{escape(str(log_path))}[/dim]",
                highlight=False,
            )
        for line in lines[-limit:]:
            console.print(escape(line), highlight=False)
        return

    events = logger.parse_pacman_log(config=config)
    if patterns:
        events = [
            ev
            for ev in events
            if any(fnmatch.fnmatchcase(ev.package, pat) for pat in patterns)
        ]

    if not events:
        console.print(
            f"[dim]{_('No package history found.')}[/dim]",
            highlight=False,
        )
        return

    if show_stats:
        action_counts = Counter(ev.action for ev in events)
        pkg_counts = Counter(ev.package for ev in events)
        day_counts = Counter(ev.timestamp[:10] for ev in events if len(ev.timestamp) >= 10)

        console.print(f"\n[bold]{_('Change Analytics:')}[/bold] ({len(events)} {_('events')})\n")
        summary_fields = [
            (_("Installed"), str(action_counts.get("installed", 0))),
            (_("Upgraded"), str(action_counts.get("upgraded", 0))),
            (_("Removed"), str(action_counts.get("removed", 0))),
            (_("Downgraded"), str(action_counts.get("downgraded", 0))),
            (_("Reinstalled"), str(action_counts.get("reinstalled", 0))),
        ]
        ui.print_kv_fields(summary_fields, indent=2)

        top_pkgs = pkg_counts.most_common(5)
        if top_pkgs:
            console.print(f"\n[bold]{_('Most changed packages:')}[/bold]")
            for pkg_name, cnt in top_pkgs:
                console.print(
                    f"  [green]{escape(pkg_name)}[/green]: {cnt}",
                    highlight=False,
                )

        recent_days = sorted(day_counts.items(), reverse=True)[:5]
        if recent_days:
            console.print(f"\n[bold]{_('Recent active dates:')}[/bold]")
            for day, cnt in recent_days:
                console.print(
                    f"  [cyan]{escape(day)}[/cyan]: {cnt}",
                    highlight=False,
                )
        return

    recent = events[-limit:]
    action_styles = {
        "installed": "green",
        "upgraded": "cyan",
        "removed": "red",
        "downgraded": "yellow",
        "reinstalled": "blue",
    }
    table = Table(show_header=True, box=None, padding=(0, 2), pad_edge=False)
    table.add_column(_("Date"), style="dim", no_wrap=True)
    table.add_column(_("Action"), no_wrap=True)
    table.add_column(_("Package"), style="bold", no_wrap=True)
    table.add_column(_("Version"), overflow="fold")

    for ev in recent:
        style = action_styles.get(ev.action, "")
        table.add_row(
            escape(ev.timestamp),
            f"[{style}]{escape(ev.action)}[/{style}]" if style else escape(ev.action),
            escape(ev.package),
            escape(ev.version),
        )

    console.print(Padding(table, (0, 0, 0, 0)), highlight=False)


def _print_aur_ssh_setup_hint(detail: str) -> None:
    """Print concise setup guidance when an AUR SSH action fails."""
    lower = detail.lower()
    if detail == "ssh_missing":
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("OpenSSH client ('ssh') is required for AUR voting and flagging.")
        )
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + _("Install it with: sudo pacman -S openssh"),
            highlight=False,
        )
        return
    if detail.startswith("key_missing:"):
        missing_path = detail.split(":", 1)[1]
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("Configured AUR SSH key not found: {path}").format(
                path=escape(missing_path)
            )
        )
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + escape(
                _("Update [aur] ssh_key in config.toml or leave it empty to use ~/.ssh/config.")
            ),
            highlight=False,
        )
        return
    print_error(f"[bold red]{_('E:')}[/bold red] {escape(detail)}")
    if "permission denied" in lower or "publickey" in lower:
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + _(
                "Add your SSH public key to https://aur.archlinux.org (My Account -> SSH Public Keys)."
            ),
            highlight=False,
        )
        console.print(
            "   "
            + escape(
                _(
                    "Then set [aur] ssh_key in ~/.config/apt-pac/config.toml (or configure ~/.ssh/config)."
                )
            ),
            highlight=False,
        )


def _resolve_aur_target_or_fail(pkg: str) -> str | None:
    """Resolve an AUR package to its PackageBase, or report why it cannot be targeted."""
    pkgbase = aur.resolve_aur_pkgbase(pkg)
    if pkgbase:
        return pkgbase
    if aur.is_in_official_repos(pkg):
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _(
                "Package '{pkg}' is in the official repositories; AUR vote/flag actions only apply to AUR packages."
            ).format(pkg=escape(pkg))
        )
        return None
    print_error(
        f"[bold red]{_('E:')}[/bold red] "
        + _("Package '{pkg}' was not found in the AUR.").format(pkg=escape(pkg))
    )
    return None


def _cmd_aur(extra_args, config, is_simulation: bool = False, quiet_level: int = 0) -> None:
    """Handle `apt-pac aur` SSH actions (vote/unvote/flag/unflag) and quick help."""
    if not extra_args or "-h" in extra_args or "--help" in extra_args:
        console.print(
            f"[bold]{_('Usage:')}[/bold] apt-pac aur <{_('subcommand')}> \\[{_('args')}...]"
        )
        console.print(f"\n[bold]{_('Subcommands:')}[/bold]")
        opts_table = Table.grid(padding=(0, 2))
        opts_table.add_column(style="bold green", no_wrap=True)
        opts_table.add_column(overflow="fold")
        opts_table.add_row(
            "vote <pkg>...",
            _("Vote for AUR package(s) via SSH"),
        )
        opts_table.add_row(
            "unvote <pkg>...",
            _("Remove your vote from AUR package(s) via SSH"),
        )
        opts_table.add_row(
            "flag <pkg> <comment>",
            _("Flag an AUR package out-of-date via SSH (-m/--comment)"),
        )
        opts_table.add_row(
            "unflag <pkg>...",
            _("Remove the out-of-date flag from AUR package(s) via SSH"),
        )
        opts_table.add_row(
            "search <pattern>...",
            _("Search only in the AUR (mirror of 'search --aur')"),
        )
        opts_table.add_row(
            "show <pkg>...",
            _("Show AUR package details only (mirror of 'show --aur')"),
        )
        opts_table.add_row(
            "update",
            _("AUR update note (mirror of 'update --aur')"),
        )
        opts_table.add_row(
            "upgrade",
            _("Upgrade only AUR packages (mirror of 'upgrade --aur')"),
        )
        console.print(Padding(opts_table, (0, 0, 0, 2)))
        console.print(
            f"\n[magenta]{_('N:')}[/magenta] "
            + escape(
                _(
                    "AUR voting and flagging use SSH (aur@aur.archlinux.org). Configure [aur] ssh_key in config.toml or use ~/.ssh/config."
                )
            ),
            highlight=False,
        )
        return

    sub = extra_args[0]
    rest = extra_args[1:]

    if sub in ("vote", "unvote", "unflag"):
        targets = [a for a in rest if not a.startswith("-")]
        if not targets:
            print_error(
                f"[bold red]{_('E:')}[/bold red] "
                + _("No package specified for 'aur {action}'.").format(action=escape(sub))
            )
            sys.exit(1)

        had_error = False
        for pkg in targets:
            pkgbase = _resolve_aur_target_or_fail(pkg)
            if not pkgbase:
                had_error = True
                continue
            ok, msg = aur.run_aur_ssh_action(
                sub, pkgbase, config=config, simulate=is_simulation
            )
            if not ok:
                _print_aur_ssh_setup_hint(msg)
                had_error = True
                continue
            if is_simulation:
                print_info(f"{_('Simulation:')} {escape(msg)}")
            elif msg:
                print_success(msg)
            elif quiet_level == 0:
                done_map = {
                    "vote": _("Voted for '{pkg}'."),
                    "unvote": _("Removed vote from '{pkg}'."),
                    "unflag": _("Unflagged '{pkg}'."),
                }
                print_success(done_map[sub].format(pkg=pkgbase))

        if had_error:
            sys.exit(1)
        return

    if sub == "flag":
        comment_parts: list[str] = []
        flag_comment: str | None = None
        positionals: list[str] = []
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg.startswith("--comment="):
                flag_comment = arg.split("=", 1)[1]
            elif arg in ("-m", "--comment") and i + 1 < len(rest):
                i += 1
                flag_comment = rest[i]
            elif not arg.startswith("-"):
                positionals.append(arg)
            i += 1

        if not positionals:
            print_error(
                f"[bold red]{_('E:')}[/bold red] "
                + _("No package specified for 'aur flag'.")
            )
            console.print(
                f"[dim]{_('Usage: apt-pac aur flag <package> <comment>')}[/dim]",
                highlight=False,
            )
            sys.exit(1)

        pkg = positionals[0]
        if flag_comment is not None:
            comment = flag_comment.strip()
        else:
            comment_parts = positionals[1:]
            comment = " ".join(comment_parts).strip()

        if not comment:
            print_error(
                f"[bold red]{_('E:')}[/bold red] "
                + _("A reason comment is required to flag an AUR package out-of-date.")
            )
            console.print(
                f"[dim]{_('Usage: apt-pac aur flag <package> <comment>')}[/dim]",
                highlight=False,
            )
            sys.exit(1)

        pkgbase = _resolve_aur_target_or_fail(pkg)
        if not pkgbase:
            sys.exit(1)

        ok, msg = aur.run_aur_ssh_action(
            "flag", pkgbase, comment=comment, config=config, simulate=is_simulation
        )
        if not ok:
            _print_aur_ssh_setup_hint(msg)
            sys.exit(1)
        if is_simulation:
            print_info(f"{_('Simulation:')} {escape(msg)}")
        elif msg:
            print_success(msg)
        elif quiet_level == 0:
            print_success(_("Flagged '{pkg}' out-of-date.").format(pkg=pkgbase))
        return

    print_error(
        f"[bold red]{_('E:')}[/bold red] "
        + _("Unknown aur subcommand: {sub}").format(sub=escape(sub))
    )
    sys.exit(1)


def _cmd_repo(extra_args, is_simulation: bool = False) -> None:
    """Handle `apt-pac repo` local custom pacman repository commands."""
    if not extra_args or "-h" in extra_args or "--help" in extra_args:
        console.print(
            f"[bold]{_('Usage:')}[/bold] apt-pac repo <{_('subcommand')}> \\[{_('args')}...]"
        )
        console.print(f"\n[bold]{_('Subcommands:')}[/bold]")
        opts_table = Table.grid(padding=(0, 2))
        opts_table.add_column(style="bold green", no_wrap=True)
        opts_table.add_column(overflow="fold")
        opts_table.add_row(
            "init <dir> <name>",
            _("Create a local repository directory and empty database"),
        )
        opts_table.add_row(
            "add <dir> <name> <pkg.tar.zst>...",
            _("Copy package archive(s) and add them with repo-add"),
        )
        opts_table.add_row(
            "remove <dir> <name> <pkg>...",
            _("Remove package(s) from the repository with repo-remove"),
        )
        opts_table.add_row(
            "list <dir> <name>",
            _("List packages registered inside a local repository"),
        )
        console.print(Padding(opts_table, (0, 0, 0, 2)))
        console.print(
            f"\n[magenta]{_('N:')}[/magenta] "
            + escape(
                _(
                    "Local repositories use repo-add/repo-remove and a file:// server entry in /etc/pacman.conf."
                )
            ),
            highlight=False,
        )
        return

    sub = extra_args[0]
    rest = extra_args[1:]

    if sub not in ("init", "add", "remove", "list"):
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("Unknown repo subcommand: {sub}").format(sub=escape(sub))
        )
        sys.exit(1)

    if len(rest) < 2:
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("Usage: apt-pac repo {sub} <dir> <name>").format(sub=escape(sub))
        )
        sys.exit(1)

    repo_dir = Path(rest[0]).expanduser()
    repo_name = rest[1]
    items = rest[2:]

    if sub == "init":
        ok, msg = local_repo.init_local_repo(
            repo_dir, repo_name, simulate=is_simulation
        )
        if not ok:
            print_error(f"[bold red]{_('E:')}[/bold red] {escape(msg)}")
            sys.exit(1)
        if is_simulation:
            print_info(f"{_('Simulation:')} {escape(msg)}")
        else:
            print_success(
                _("Initialized local repository '{name}' at {path}.").format(
                    name=repo_name, path=msg
                )
            )
        console.print(
            f"\n[bold]{_('Add the following snippet to /etc/pacman.conf:')}[/bold]"
        )
        snippet = local_repo.format_pacman_conf_snippet(repo_name, repo_dir)
        console.print(Padding(Text(snippet.rstrip()), (0, 0, 0, 2)), highlight=False)
        return

    if sub == "add":
        if not items:
            print_error(
                f"[bold red]{_('E:')}[/bold red] "
                + _("No package archives specified for 'repo add'.")
            )
            sys.exit(1)
        pkg_paths = [Path(p).expanduser() for p in items]
        ok, msg = local_repo.add_packages_to_repo(
            repo_dir, repo_name, pkg_paths, simulate=is_simulation
        )
        if not ok:
            print_error(f"[bold red]{_('E:')}[/bold red] {escape(msg)}")
            sys.exit(1)
        if is_simulation:
            print_info(f"{_('Simulation:')} {escape(msg)}")
        else:
            print_success(
                _("Added {count} package(s) to repository '{name}'.").format(
                    count=len(pkg_paths), name=repo_name
                )
            )
        return

    if sub == "remove":
        if not items:
            print_error(
                f"[bold red]{_('E:')}[/bold red] "
                + _("No package names specified for 'repo remove'.")
            )
            sys.exit(1)
        ok, msg = local_repo.remove_packages_from_repo(
            repo_dir, repo_name, items, simulate=is_simulation
        )
        if not ok:
            print_error(f"[bold red]{_('E:')}[/bold red] {escape(msg)}")
            sys.exit(1)
        if is_simulation:
            print_info(f"{_('Simulation:')} {escape(msg)}")
        else:
            print_success(
                _("Removed {count} package(s) from repository '{name}'.").format(
                    count=len(items), name=repo_name
                )
            )
        return

    ok, pkgs, err = local_repo.list_repo_packages(repo_dir, repo_name)
    if not ok:
        print_error(f"[bold red]{_('E:')}[/bold red] {escape(err)}")
        sys.exit(1)
    if not pkgs:
        print_info(
            _("Repository '{name}' contains no packages.").format(
                name=escape(repo_name)
            )
        )
        return
    table = Table(show_header=True, box=box.SIMPLE, pad_edge=False)
    table.add_column(_("Package"), style="bold green")
    table.add_column(_("Version"), style="bold")
    table.add_column(_("Architecture"), style="cyan")
    table.add_column(_("Description"), overflow="fold")
    for pkg in pkgs:
        table.add_row(
            pkg.get("name", ""),
            pkg.get("version", ""),
            pkg.get("arch", ""),
            pkg.get("desc", ""),
        )
    console.print(table)


def _cmd_rollback(
    extra_args, config, is_simulation: bool = False, auto_confirm: bool = False
) -> None:
    """Handle `apt-pac rollback` system snapshot commands."""
    if not extra_args or "-h" in extra_args or "--help" in extra_args:
        console.print(
            f"[bold]{_('Usage:')}[/bold] apt-pac rollback <{_('subcommand')}> \\[{_('args')}...]"
        )
        console.print(f"\n[bold]{_('Subcommands:')}[/bold]")
        opts_table = Table.grid(padding=(0, 2))
        opts_table.add_column(style="bold green", no_wrap=True)
        opts_table.add_column(overflow="fold")
        opts_table.add_row(
            "status",
            _("Show the detected snapshot tool (snapper or timeshift)"),
        )
        opts_table.add_row(
            "list",
            _("List available system snapshots"),
        )
        opts_table.add_row(
            "create \\[description]",
            _("Create a new system snapshot before risky changes"),
        )
        opts_table.add_row(
            "restore <id>",
            _("Roll back the system to the specified snapshot ID"),
        )
        console.print(Padding(opts_table, (0, 0, 0, 2)))
        console.print(
            f"\n[magenta]{_('N:')}[/magenta] "
            + escape(
                _(
                    "Configure [safeguards] snapshot_tool in config.toml ('auto', 'snapper', 'timeshift', or 'none')."
                )
            ),
            highlight=False,
        )
        return

    sub = extra_args[0]
    rest = extra_args[1:]

    if sub not in ("status", "list", "create", "restore"):
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("Unknown rollback subcommand: {sub}").format(sub=escape(sub))
        )
        sys.exit(1)

    tool = rollback.detect_snapshot_tool(config=config)
    if sub == "status":
        if tool:
            print_success(
                _("Active snapshot tool: {tool}").format(tool=tool)
            )
        else:
            console.print(
                f"[yellow]{_('W:')}[/yellow] "
                + _("No snapshot tool detected (snapper or timeshift).")
            )
            console.print(
                f"[dim]{_('Install with:')} sudo pacman -S snapper  # {_('or')} timeshift[/dim]",
                highlight=False,
            )
        return

    if not tool:
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("No snapshot tool available (snapper or timeshift).")
        )
        print_info(
            f"{_('Install with:')} sudo pacman -S snapper  # {_('or')} timeshift"
        )
        sys.exit(1)

    if sub == "list":
        ok, output = rollback.list_snapshots(
            tool, config=config, simulate=is_simulation
        )
        if not ok:
            print_error(f"[bold red]{_('E:')}[/bold red] {escape(output)}")
            sys.exit(1)
        if is_simulation:
            print_info(f"{_('Simulation:')} {escape(output)}")
        elif output:
            console.print(Text(output), highlight=False)
        return

    if sub == "create":
        desc = " ".join(rest).strip()
        ok, output = rollback.create_snapshot(
            tool, description=desc, config=config, simulate=is_simulation
        )
        if not ok:
            print_error(f"[bold red]{_('E:')}[/bold red] {escape(output)}")
            sys.exit(1)
        if is_simulation:
            print_info(f"{_('Simulation:')} {escape(output)}")
        else:
            print_success(_("Snapshot created using {tool}.").format(tool=tool))
            if output:
                console.print(Text(output), highlight=False)
        return

    if not rest:
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            + _("No snapshot ID specified for 'rollback restore'.")
        )
        sys.exit(1)
    snap_id = rest[0]

    if not is_simulation and not auto_confirm:
        prompt = Text(
            _("Restore snapshot '{id}' using {tool}? [Y/n] ").format(
                id=snap_id, tool=tool
            ),
            style="bold yellow",
        )
        if not _confirm_yes(prompt):
            print_info(_("Aborted."))
            return

    ok, output = rollback.restore_snapshot(
        tool, snap_id, config=config, simulate=is_simulation
    )
    if not ok:
        print_error(f"[bold red]{_('E:')}[/bold red] {escape(output)}")
        sys.exit(1)
    if is_simulation:
        print_info(f"{_('Simulation:')} {escape(output)}")
    else:
        print_success(
            _("Restored snapshot '{id}' using {tool}.").format(
                id=snap_id, tool=tool
            )
        )
        if output:
            console.print(Text(output), highlight=False)
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + _("Reboot the system to activate the restored snapshot."),
            highlight=False,
        )


def _cmd_stats() -> None:
    console.print(f"\n[bold]{_('Package Statistics:')}[/bold]\n")

    all_repo_pkgs = alpm_helper.get_all_repo_packages()
    installed_pkgs = alpm_helper.get_installed_packages()
    explicit_pkgs = alpm_helper.get_installed_packages(explicit_only=True)
    deps_pkgs = alpm_helper.get_installed_packages(deps_only=True)
    orphan_pkgs = alpm_helper.get_orphan_packages()
    updates = alpm_helper.get_available_updates()

    stats_fields = [
        (_("Total packages"), str(len(all_repo_pkgs))),
        (_("Installed packages"), str(len(installed_pkgs))),
        (_("Explicitly installed"), str(len(explicit_pkgs))),
        (_("Installed as deps"), str(len(deps_pkgs))),
        (_("Orphaned packages"), str(len(orphan_pkgs))),
        (_("Upgradable packages"), str(len(updates))),
    ]

    try:
        cache_dirs = [str(p) for p in alpm_helper.get_cache_dirs()]
    except Exception:
        cache_dirs = []
    if not cache_dirs:
        cache_dirs = ["/var/cache/pacman/pkg"]

    num_cached = 0
    any_cache_exists = False
    for cache_path in cache_dirs:
        if os.path.exists(cache_path):
            any_cache_exists = True
            cache_files = os.listdir(cache_path)
            num_cached += len(
                [
                    f
                    for f in cache_files
                    if f.endswith(
                        (".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz", ".pkg.tar.bz2")
                    )
                ]
            )
    if any_cache_exists:
        stats_fields.append((_("Cached package files"), str(num_cached)))

    ui.print_kv_fields(stats_fields, indent=2)


def _cmd_news() -> None:
    url = "https://archlinux.org/feeds/news/"
    with ui.status(
        f"[bold blue]{_('Fetching Arch Linux news...')}[/bold blue]", spinner="dots"
    ):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                xml_content = response.read()
        except Exception as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to fetch news:')} {escape(str(e))}"
            )
            sys.exit(1)

    try:
        root = ET.fromstring(xml_content)
        channel = root.find("channel")
        items = channel.findall("item") if channel is not None else []
    except Exception as e:
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Failed to parse news feed:')} {escape(str(e))}"
        )
        sys.exit(1)

    if not items:
        print_info(_("No news found."))
        return

    term_width = ui.get_terminal_width(console)
    sep = "-" * min(max(20, term_width - 2), 72)

    output_lines = [f"[bold yellow]{_('Latest Arch Linux News')}[/bold yellow]\n"]

    parsed_items = []
    for item in items:
        pub_date_str = item.findtext("pubDate", "")
        try:
            pub_date_dt = parsedate_to_datetime(pub_date_str)
            if pub_date_dt.tzinfo is None:
                pub_date_dt = pub_date_dt.replace(tzinfo=UTC)
            parsed_items.append((pub_date_dt, item))
        except (TypeError, ValueError):
            continue

    parsed_items.sort(key=lambda x: x[0], reverse=True)

    cutoff = datetime.now(UTC) - timedelta(days=6 * 30)
    filtered_items = [item for date, item in parsed_items if date > cutoff]

    if not filtered_items and parsed_items:
        filtered_items = [parsed_items[0][1]]

    if not filtered_items:
        print_info(_("No news found."))
        return

    for item in filtered_items:
        title = escape(item.findtext("title", _("No Title")))
        link = escape(item.findtext("link", ""))
        pub_date = escape(item.findtext("pubDate", ""))
        desc = item.findtext("description", "")

        desc_clean = re.sub(r"<[^>]+>", "", desc)
        desc_clean = escape(html.unescape(desc_clean).strip())

        output_lines.append(f"[bold yellow]{title}[/bold yellow]")
        output_lines.append(f"[cyan]{pub_date}[/cyan]")
        output_lines.append(f"[blue underline]{link}[/blue underline]")
        output_lines.append(f"{desc_clean}")
        output_lines.append(f"[dim]{sep}[/dim]")

    full_text = "\n".join(output_lines)

    use_pager = True
    pager_cmd = ["less", "-R"]
    pager_env = os.environ.get("PAGER")

    if shutil.which("less"):
        pass
    elif pager_env:
        pager_cmd = pager_env.split()
    else:
        use_pager = False

    if use_pager:
        try:
            from io import StringIO

            from rich.console import Console as RichConsole

            buf = StringIO()
            color_systems: dict[
                str, Literal["auto", "standard", "256", "truecolor", "windows"]
            ] = {
                "auto": "auto",
                "standard": "standard",
                "256": "256",
                "truecolor": "truecolor",
                "windows": "windows",
            }
            cs = (
                color_systems.get(console.color_system)
                if isinstance(console.color_system, str)
                else None
            )
            str_console = RichConsole(
                file=buf,
                force_terminal=True,
                width=term_width,
                color_system=cs,
            )
            str_console.print(full_text, highlight=False)
            rendered = buf.getvalue()

            proc = subprocess.Popen(pager_cmd, stdin=subprocess.PIPE)
            proc.communicate(input=rendered.encode("utf-8"))
        except Exception:
            console.print(full_text, highlight=False)
    else:
        console.print(
            f"[dim]{_('Note: No pager defined, printing to stdout')}[/dim]"
        )
        console.print(full_text, highlight=False)


def _cmd_source(extra_args, verbose) -> None:
    from .sources import handle_apt_source

    if not extra_args:
        print_error(
            f"[red]{_('E:')}[/red] {_('No packages specified for source download')}"
        )
        print_info(_("Usage: apt source <package>"))
        sys.exit(1)
    package_name = extra_args[0]
    success = handle_apt_source(package_name, extra_args[1:], verbose=verbose)
    sys.exit(0 if success else 1)


def _cmd_build_dep(extra_args, verbose) -> None:
    from .sources import handle_build_dep

    if not extra_args:
        print_error(f"[red]{_('E:')}[/red] {_('No package specified')}")
        print_info(_("Usage: apt build-dep <package>"))
        sys.exit(1)
    package_name = extra_args[0]
    success = handle_build_dep(package_name, verbose=verbose)
    sys.exit(0 if success else 1)


def _cmd_add_repository() -> None:
    text = Text()
    text.append(
        _("Adding repositories in Arch Linux differs from Debian/Ubuntu.") + "\n",
        style="bold",
    )
    text.append(
        _("You need to edit /etc/pacman.conf and add a [section].") + "\n\n"
    )
    text.append(f"{_('Example')} (Chaotic AUR):\n", style="bold green")
    text.append("[chaotic-aur]\n")
    text.append("Include = /etc/pacman.d/chaotic-mirrorlist\n\n")
    text.append(f"{_('Example (Generic)')}:\n", style="bold green")
    text.append("[repo-name]\n")
    text.append("Server = https://example.com/$arch\n")
    text.append("SigLevel = Required DatabaseOptional\n\n")
    text.append(
        f"{_('N:')} {_('You may need to import GPG keys first using apt-key (pacman-key).')}\n",
        style="magenta",
    )

    panel_box = box.ASCII if ui.is_linux_console(console) else box.ROUNDED
    console.print(
        Panel(
            text,
            title=_("How to add a repository"),
            border_style="blue",
            box=panel_box,
        )
    )

    if _confirm_yes(f"\n{_('Do you want to edit /etc/pacman.conf now?')} [Y/n] "):
        editor = get_editor()
        if os.getuid() == 0:
            cmd = [editor, "/etc/pacman.conf"]
        else:
            cmd = aur.get_privilege_command("root", [editor, "/etc/pacman.conf"])

        print_command(f"{_('Running:')} {' '.join(cmd)}")
        try:
            subprocess.run(cmd, check=True)
        except (subprocess.CalledProcessError, OSError) as e:
            if isinstance(e, OSError):
                print_error(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to launch editor: ')}{escape(str(e))}"
                )
            sys.exit(1)


def _cmd_madison(extra_args) -> None:
    targets = [a for a in extra_args if not a.startswith("-")]
    if not targets:
        print_error(f"[red]{_('E:')}[/red] {_('No package specified')}")
        return

    rows = []
    for pkg in targets:
        local_pkg = alpm_helper.get_local_package(pkg)
        if local_pkg:
            rows.append((pkg, local_pkg.version, "installed"))

        remote_pkg = alpm_helper.get_package(pkg)
        if remote_pkg:
            repo = _pkg_repo_name(remote_pkg, "unknown")
            rows.append((pkg, remote_pkg.version, repo))

    if not rows:
        for pkg in targets:
            console.print(f"[bold]{escape(pkg)}:[/bold]", highlight=False)
        return

    term_width = ui.get_terminal_width(console)
    if term_width < 60:
        for pkg_name, ver_val, src_val in rows:
            console.print(
                f"[bold green]{escape(pkg_name)}[/bold green] | [bold]{escape(ver_val)}[/bold] | [blue]{escape(src_val)}[/blue]",
                highlight=False,
                overflow="fold",
            )
    else:
        madison_table = Table.grid(padding=(0, 1), pad_edge=False)
        madison_table.add_column(style="bold green", no_wrap=True)
        madison_table.add_column(style="dim", no_wrap=True)
        madison_table.add_column(style="bold", no_wrap=True)
        madison_table.add_column(style="dim", no_wrap=True)
        madison_table.add_column(style="blue", overflow="fold")
        for pkg_name, ver_val, src_val in rows:
            madison_table.add_row(pkg_name, "|", ver_val, "|", src_val)
        console.print(madison_table, highlight=False)


def _cmd_config_diff(extra_args, auto_confirm: bool = False) -> None:
    list_only = any(a in ("-l", "--list") for a in extra_args)
    diff_only = any(a in ("-d", "--diff") for a in extra_args)
    positional = [a for a in extra_args if not a.startswith("-")]
    paths = [Path(p) for p in positional] if positional else None

    changes = pacnew.find_system_pacfiles(paths)
    if not changes:
        console.print(
            f"[green]{_('No .pacnew/.pacsave/.pacorig files found.')}[/green]",
            highlight=False,
        )
        return

    if list_only:
        kind_styles = {
            "pacnew": "bold yellow",
            "pacsave": "bold cyan",
            "pacorig": "bold magenta",
        }
        for change in changes:
            style = kind_styles.get(change.kind, "bold")
            console.print(
                f"[{style}]\\[{escape(change.kind)}][/{style}] {escape(str(change.pacfile))}",
                highlight=False,
            )
        return

    if diff_only:
        for change in changes:
            pacnew.print_colored_diff(change, max_lines=None, target_console=console)
        return

    is_interactive = bool(
        getattr(console, "is_terminal", False)
        and sys.stdin.isatty()
        and not auto_confirm
    )
    pacnew.handle_pacnew_changes(
        changes,
        interactive=is_interactive,
        auto_confirm=auto_confirm,
        target_console=console,
    )


def _cmd_config(extra_args, config) -> None:
    program = extra_args[0] if extra_args else "pacman"
    found_configs = []

    if program == "pacman":
        if os.path.exists("/etc/pacman.conf"):
            found_configs.append("/etc/pacman.conf")
    elif program in ["apt-pac", "aptpac"]:
        if os.path.exists("/etc/apt-pac/config.toml"):
            found_configs.append("/etc/apt-pac/config.toml")
        user_config = (
            str(config.user_config_path)
            if getattr(config, "user_config_path", None)
            else os.path.expanduser("~/.config/apt-pac/config.toml")
        )
        if os.path.exists(user_config):
            found_configs.append(user_config)
    else:
        search_paths = [
            f"/etc/{program}.conf",
            f"/etc/{program}/config",
            f"/etc/{program}/{program}.conf",
            os.path.expanduser(f"~/.config/{program}/config.toml"),
            os.path.expanduser(f"~/.config/{program}/config"),
            os.path.expanduser(f"~/.config/{program}/{program}.conf"),
            os.path.expanduser(f"~/.{program}rc"),
            os.path.expanduser(f"~/.{program}.conf"),
        ]

        if "-" in program:
            parts = program.split("-", 1)
            base, suffix = parts[0], parts[1]
            search_paths.extend(
                [
                    f"/etc/{base}.d/{suffix}",
                    f"/etc/{base}.d/{suffix}.conf",
                ]
            )

        for path in search_paths:
            if os.path.exists(path):
                found_configs.append(path)

    if found_configs:
        console.print(
            f"{_('Configuration files for')} [bold]{escape(str(program))}[/bold]"
        )
        console.print()
        for config_path in found_configs:
            console.print(f"    {escape(str(config_path))}")
        console.print()
        console.print(f"{_('Use your favorite editor to edit them.')}")
    elif not shutil.which(program):
        console.print(
            f"{_('Program')} [bold]{escape(str(program))}[/bold] {_('is not installed')}"
        )
    else:
        console.print(
            f"{_('No configuration file found for')} [bold]{escape(str(program))}[/bold]"
        )


def _cmd_apt_key(extra_args) -> None:
    if not extra_args:
        console.print(
            f"\n[bold]{_('Usage:')}[/bold] apt-key [add|list|del|adv] ...\n"
        )
        console.print(f"[bold]{_('Examples:')}[/bold]")
        console.print(f"  apt-key add <keyfile>     - {_('Import GPG key')}")
        console.print(f"  apt-key list              - {_('List all keys')}")
        console.print(f"  apt-key del <keyid>       - {_('Remove key')}\n")
        console.print(
            f"[magenta]{_('N:')}[/magenta] {_('This is a wrapper for pacman-key')}"
        )
        return

    sub = extra_args[0]
    if sub == "add":
        if len(extra_args) < 2:
            print_error(f"[red]{_('E:')}[/red] {_('No keyfile specified')}")
            return
        pacman_cmd = ["pacman-key", "--add"] + extra_args[1:]
    elif sub == "list":
        pacman_cmd = ["pacman-key", "--list-keys"]
    elif sub in ["del", "delete", "remove"]:
        if len(extra_args) < 2:
            print_error(f"[red]{_('E:')}[/red] {_('No key ID specified')}")
            return
        pacman_cmd = ["pacman-key", "--delete"] + extra_args[1:]
    elif sub == "adv":
        pacman_cmd = ["pacman-key"] + extra_args[1:]
    else:
        print_error(
            f"[red]{_('E:')}[/red] {_('Unknown apt-key command: ')}{escape(str(sub))}"
        )
        return

    if sub in ["add", "del", "delete", "remove"]:
        try:
            subprocess.run(pacman_cmd, check=True, capture_output=True)
            print("OK")
        except subprocess.CalledProcessError as e:
            if isinstance(e.stderr, bytes):
                err_msg = e.stderr.decode("utf-8", errors="replace")
            elif e.stderr:
                err_msg = str(e.stderr)
            else:
                err_msg = f"{_('Error running')} {' '.join(pacman_cmd)}\n"
            sys.stderr.write(err_msg)
            if not err_msg.endswith("\n"):
                sys.stderr.write("\n")
            sys.exit(e.returncode)
        except OSError as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman-key: ')}{escape(str(e))}"
            )
            sys.exit(1)
    else:
        try:
            subprocess.run(pacman_cmd)
        except OSError as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman-key: ')}{escape(str(e))}"
            )
            sys.exit(1)


def _cmd_showsrc(extra_args, verbose) -> None:
    from .sources import handle_showsrc

    if not extra_args:
        print_error(f"{_('E:')} {_('No package specified')}")
        print_info(_("Usage: apt-cache showsrc <package>"))
        sys.exit(1)
    package_name = extra_args[0]
    success = handle_showsrc(package_name, verbose=verbose)
    sys.exit(0 if success else 1)


def _cmd_help(extra_args) -> None:
    if not extra_args:
        print_error(f"{_('E:')} {_('No package specified')}")
        print_info(_("Usage: apt help <package>"))
        sys.exit(1)

    package_name = extra_args[0]
    if not shutil.which("man"):
        print_error(_("E: man is not installed"))
        print_info(_("Install man-db or man-pages to use this feature"))
        sys.exit(1)

    try:
        result = subprocess.run(["man", package_name], capture_output=False)
    except OSError as e:
        print_error(
            f"[bold red]{_('E:')}[/bold red] {_('Failed to launch man: ')}{escape(str(e))}"
        )
        sys.exit(1)
    if result.returncode != 0:
        console.print(
            f"[yellow]{_('W:')}[/yellow] {_('No manual entry for')} {escape(str(package_name))}"
        )
        console.print(f"{_('Try:')} apt-pac show {escape(str(package_name))}")
        sys.exit(1)


def _cmd_edit_sources() -> None:
    editor = get_editor()
    cmd = [editor, "/etc/pacman.conf"]
    print_command(f"{_('Running:')} {' '.join(cmd)}")
    try:
        subprocess.run(cmd, check=True)
    except (subprocess.CalledProcessError, OSError) as e:
        if isinstance(e, OSError):
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to launch editor: ')}{escape(str(e))}"
            )
        sys.exit(1)


def _cmd_search_show(apt_cmd, extra_args, only_official, only_aur, aur_by=None) -> None:
    config = get_config()
    show_output = config.get("ui", "show_output", "apt-pac")

    scope = "both"
    if only_aur:
        scope = "aur"
    elif only_official:
        scope = "official"

    if apt_cmd == "search":
        queries = [arg for arg in extra_args if not arg.startswith("-")]
        if not queries:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('You must give at least one search pattern')}"
            )
            return

        installed_pkgs_cache: set[str] | None = None

        def _get_installed_names() -> set[str]:
            nonlocal installed_pkgs_cache
            if installed_pkgs_cache is None:
                try:
                    installed_pkgs_cache = {
                        pkg.name for pkg in alpm_helper.get_installed_packages()
                    }
                except Exception:
                    installed_pkgs_cache = set()
            return installed_pkgs_cache

        if scope in ["both", "official"]:
            query = queries[0] if len(queries) == 1 else " ".join(queries)
            try:
                results = alpm_helper.search_packages(query)
                if results:
                    installed_pkgs = _get_installed_names()
                    if show_output in ["apt-pac", "apt"]:
                        pacman_style_output = []
                        for pkg in results:
                            repo = _pkg_repo_name(pkg, "unknown")
                            status = " [installed]" if pkg.name in installed_pkgs else ""
                            pacman_style_output.append(
                                f"{repo}/{pkg.name} {pkg.version}{status}"
                            )
                            pacman_style_output.append(f"    {pkg.desc}")
                        format_search_results("\n".join(pacman_style_output))
                    else:
                        for pkg in results:
                            repo = _pkg_repo_name(pkg, "unknown")
                            status = " [installed]" if pkg.name in installed_pkgs else ""
                            print(f"{repo}/{pkg.name} {pkg.version}{status}")
                            print(f"    {pkg.desc}")
            except Exception as e:
                print_error(
                    f"[bold red]{_('E:')}[/bold red] {_('Search error:')} {escape(str(e))}"
                )

        if scope in ["both", "aur"]:
            query = queries[0] if len(queries) == 1 else " ".join(queries)
            with ui.status(
                f"[magenta]{_('Searching AUR...')}[/magenta]", spinner="dots"
            ):
                matches = (
                    aur.search_aur(query, by=aur_by)
                    if aur_by
                    else aur.search_aur(query)
                )
            if matches:
                format_aur_search_results(
                    matches, installed_pkgs=_get_installed_names()
                )
            elif aur._last_rpc_error:
                print_error(
                    f"[bold red]{_('E:')}[/bold red] "
                    f"{escape(_(aur._last_rpc_error))}"
                )
            else:
                suggestions = aur.suggest_aur(query)
                if suggestions:
                    console.print(
                        f"[info]{_('Did you mean:')}[/info] "
                        f"[bold white]{escape(', '.join(suggestions[:5]))}[/bold white]"
                    )

    if apt_cmd == "show":
        queries = [arg for arg in extra_args if not arg.startswith("-")]
        if not queries:
            print_error(_("No package specified"))
            return

        missing_official = []
        if scope in ["both", "official"]:
            for pkgname in queries:
                formatted, _source = alpm_helper.get_package_info_formatted(pkgname)
                if formatted:
                    if show_output in ["apt-pac", "apt"]:
                        format_show(formatted)
                    else:
                        print(formatted)
                else:
                    missing_official.append(pkgname)
        else:
            missing_official = list(queries)

        if missing_official and scope in ["both", "aur"]:
            with ui.status(
                f"[magenta]{_('Checking AUR...')}[/magenta]", spinner="dots"
            ):
                aur_info = aur.get_aur_info(missing_official)

            found_aur_names = set()
            if aur_info:
                from .ui import format_aur_info

                format_aur_info(aur_info)
                found_aur_names = {pkg.get("Name") for pkg in aur_info}

            still_missing = [p for p in missing_official if p not in found_aur_names]
            if still_missing:
                if scope == "aur":
                    print_error(
                        f"[bold red]{_('E:')}[/bold red] {_('Package')} '{escape(' '.join(still_missing))}' {_('not found in')} AUR."
                    )
                else:
                    print_error(
                        f"[bold red]{_('E:')}[/bold red] {_('Package')} '{escape(' '.join(still_missing))}' {_('not found in repositories, local database, or')} AUR."
                    )
        elif missing_official and scope == "official":
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Package')} '{escape(' '.join(missing_official))}' {_('not found in official repositories.')}"
            )


def _cmd_update(
    pacman_cmd,
    current_cmd,
    config,
    show_output_mode,
    force_colors,
    quiet_level,
    only_aur,
    only_official,
) -> None:
    if show_output_mode == "pacman":
        try:
            res = subprocess.run(current_cmd, check=False)
        except OSError as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
            )
            sys.exit(1)
        if isinstance(res.returncode, int) and res.returncode != 0:
            sys.exit(res.returncode)
        alpm_helper.reset_handle()
        if config.get("defaults", "always_sync_files", True):
            sync_cmd = ["pacman", "-Fy"]
            if force_colors:
                sync_cmd.append("--color=always")
            if quiet_level >= 1:
                sync_cmd.append("-q")
            try:
                subprocess.run(sync_cmd, check=False)
            except OSError:
                pass
        return

    sync_databases(pacman_cmd, quiet=quiet_level, include_aur=not only_official)
    alpm_helper.reset_handle()

    if config.get("defaults", "always_sync_files", True):
        sync_cmd = ["pacman", "-Fy"]
        if force_colors:
            sync_cmd.append("--color=always")
        if quiet_level >= 1:
            sync_cmd.append("-q")
        run_pacman_with_apt_output(sync_cmd, show_hooks=False, quiet=quiet_level)

    console.print(
        f"\n{_('Reading package lists')}... [green]{_('Done')}[/green]",
        highlight=False,
    )
    if only_aur:
        msg = (
            f"[magenta]{_('N:')}[/magenta] "
            + _("'update --aur' simply checks official DBs as")
            + " AUR "
            + _("has no central DB to sync.")
        )
        print_info(msg)


def _cmd_upgrade(
    apt_cmd,
    extra_args,
    current_cmd,
    config,
    show_output_mode,
    is_simulation,
    auto_confirm,
    verbose,
    quiet_level,
    force_colors,
    only_official,
    only_aur,
    check_vcs: bool | None = None,
) -> None:
    run_official = True
    run_aur = True

    if apt_cmd in ["dist-upgrade", "full-upgrade"]:
        if only_official or only_aur:
            print_info(
                f"{_('Ignoring selective flags for')} {apt_cmd}: {_('performing full system upgrade.')}"
            )
    else:
        if only_official:
            run_aur = False
        if only_aur:
            run_official = False

    if show_output_mode == "pacman" and not is_simulation:
        if run_official:
            try:
                res = subprocess.run(current_cmd, check=False)
            except OSError as e:
                print_error(
                    f"[bold red]{_('E:')}[/bold red] {_('Failed to execute pacman: ')}{escape(str(e))}"
                )
                sys.exit(1)
            if isinstance(res.returncode, int) and res.returncode != 0:
                sys.exit(res.returncode)
            alpm_helper.reset_handle()
            if config.get("defaults", "always_sync_files", True):
                sync_cmd = ["pacman", "-Fy"]
                if force_colors:
                    sync_cmd.append("--color=always")
                if quiet_level >= 1:
                    sync_cmd.append("-q")
                try:
                    subprocess.run(sync_cmd, check=False)
                except OSError:
                    pass
        if run_aur:
            try:
                aur_updates = (
                    aur.check_updates(verbose=verbose)
                    if check_vcs is None
                    else aur.check_updates(verbose=verbose, check_vcs=check_vcs)
                )
                if aur_updates:
                    aur_candidates = [u["name"] for u in aur_updates]
                    aur.AurInstaller().install(
                        aur_candidates, verbose=verbose, auto_confirm=auto_confirm
                    )
            except Exception as e:
                print_error(
                    f"[bold red]{_('E:')}[/bold red] "
                    + _("AUR Upgrade failed: {error}").format(error=escape(str(e)))
                )
                sys.exit(1)
        return

    aur_new = []
    aur_upgrades = []
    aur_candidates = []
    aur_build_queue = []
    official_deps_for_aur: set[str] = set()

    if run_official and not is_simulation:
        sync_databases(quiet=quiet_level, include_aur=run_aur)
        alpm_helper.reset_handle()

    if run_aur:
        try:
            aur_updates = (
                aur.check_updates(verbose=verbose)
                if check_vcs is None
                else aur.check_updates(verbose=verbose, check_vcs=check_vcs)
            )
            if aur_updates:
                aur_candidates = [u["name"] for u in aur_updates]
                resolver = aur.AurResolver()
                with ui.status(
                    f"[blue]{_('Resolving')} AUR {_('dependencies...')}[/blue]",
                    spinner="dots",
                ):
                    aur_build_queue = resolver.resolve(aur_candidates)

                fatal_conflicts = [
                    c
                    for c in aur.detect_aur_conflicts(
                        aur_build_queue, official_deps=resolver.official_deps
                    )
                    if c.scope in ("queue", "official")
                ]
                if fatal_conflicts:
                    if not auto_confirm and sys.stdin.isatty():
                        aur_build_queue, can_proceed = aur.resolve_aur_conflicts_interactive(
                            aur_build_queue,
                            official_deps=resolver.official_deps,
                            auto_confirm=auto_confirm,
                        )
                        if not can_proceed:
                            print_info(_("Aborted."))
                            sys.exit(0)
                        remaining_names = {p.get("Name") for p in aur_build_queue}
                        aur_candidates = [
                            name for name in aur_candidates if name in remaining_names
                        ]
                    else:
                        try:
                            aur.check_aur_conflicts(
                                aur_build_queue,
                                official_deps=resolver.official_deps,
                                auto_confirm=auto_confirm,
                            )
                        except aur.PackageConflictError:
                            sys.exit(1)

                official_deps_for_aur = resolver.official_deps
                full_aur_info = aur.get_resolved_package_info(
                    aur_build_queue, resolver.official_deps
                )

                update_map = {u["name"]: u for u in aur_updates}
                for name, ver in full_aur_info:
                    if name in update_map:
                        upd = update_map[name]
                        old_ver = upd.get("current", _("unknown"))
                        new_ver = (
                            upd["new"]
                            if upd.get("vcs") and upd.get("new")
                            else ver
                        )
                        aur_upgrades.append((name, old_ver, new_ver))
                    else:
                        aur_new.append((name, ver))
            else:
                console.print(f"{_('All')} AUR {_('packages are up to date.')}")
        except Exception as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to check')} AUR {_('updates:')} {escape(str(e))}"
            )
            aur_candidates = []

    proceed = show_summary(
        apt_cmd,
        extra_args,
        auto_confirm=True if is_simulation else auto_confirm,
        aur_new=aur_new,
        aur_upgrades=aur_upgrades,
        skip_official=not run_official,
    )
    if is_simulation or not proceed:
        return

    if "--noconfirm" not in current_cmd:
        current_cmd.append("--noconfirm")

    sim_cmd = ["pacman", "-Su"]
    total_pkgs = 0
    if run_official:
        count = simulate_apt_download_output(sim_cmd, config)
        if count:
            total_pkgs = count

    if run_official:
        exec_cmd = ["pacman", "-Su"]
        for arg in extra_args:
            if arg not in ["-Syu", "-Sy", "-u"]:
                exec_cmd.append(arg)
        if "--noconfirm" not in exec_cmd:
            exec_cmd.append("--noconfirm")
        if force_colors and "--color=always" not in exec_cmd:
            exec_cmd.append("--color=always")
        if verbose:
            exec_cmd.append("--verbose")
        if quiet_level > 0:
            exec_cmd.append("-q")

        success = run_pacman_with_apt_output(
            exec_cmd,
            show_hooks=True,
            total_pkgs=total_pkgs,
            quiet=quiet_level,
            auto_confirm=auto_confirm,
        )
        if not success:
            print_error(_("Upgrade failed"))
            sys.exit(1)
    elif not run_aur:
        console.print(
            f"[dim]{_('Skipping official packages upgrade (--aur provided)')}[/dim]"
        )

    if run_aur and aur_candidates:
        try:
            installer = aur.AurInstaller()
            installer.install(
                aur_candidates,
                verbose=verbose,
                auto_confirm=auto_confirm,
                build_queue=aur_build_queue,
                official_deps=official_deps_for_aur,
                skip_summary=True,
                confirm_pacman=True,
            )
        except Exception as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] "
                + _("AUR Upgrade failed: {error}").format(error=escape(str(e)))
            )

    if not run_aur:
        console.print(
            f"\n[dim]{_('Skipping')} AUR {_('updates (--official provided)')}[/dim]"
        )

    if run_official and config.get("defaults", "always_sync_files", True):
        console.print(
            f"\n{_('Updating package file list (pacman -Fy)...')}",
            highlight=False,
        )
        sync_cmd = ["pacman", "-Fy"]
        if force_colors:
            sync_cmd.append("--color=always")
        if quiet_level >= 1:
            sync_cmd.append("-q")
        run_pacman_with_apt_output(sync_cmd, show_hooks=False, quiet=quiet_level)


def _cmd_exec_transaction(
    apt_cmd,
    current_cmd,
    config,
    show_output_mode,
    is_simulation,
    is_local_install,
    quiet_level,
    auto_confirm=False,
) -> None:
    if (
        apt_cmd in ["install", "reinstall", "remove", "purge", "autoremove"]
        and show_output_mode != "pacman"
    ):
        total_pkgs = None
        if (
            apt_cmd in ["install", "reinstall"]
            and not is_simulation
            and not is_local_install
        ):
            count = simulate_apt_download_output(current_cmd, config)
            if isinstance(count, int) and count > 0:
                total_pkgs = count
        success = run_pacman_with_apt_output(
            current_cmd,
            show_hooks=True,
            total_pkgs=total_pkgs,
            quiet=quiet_level,
            auto_confirm=auto_confirm,
        )
        if not success:
            sys.exit(1)
    else:
        try:
            res = subprocess.run(current_cmd, check=False)
        except OSError as e:
            print_error(
                f"[bold red]{_('E:')}[/bold red] {_('Failed to execute command: ')}{escape(str(e))}"
            )
            sys.exit(1)
        if isinstance(res.returncode, int) and res.returncode != 0:
            sys.exit(res.returncode)


def execute_command(apt_cmd, extra_args):
    # Handle --no-log before recording command history
    no_log = "--no-log" in extra_args
    if no_log:
        extra_args = [a for a in extra_args if a != "--no-log"]

    # Get configuration for flag defaults
    config = get_config()

    # Log the action unless disabled via --no-log or [logging] enabled = false
    if not no_log:
        from . import logger

        logger.log_action(apt_cmd, extra_args, config=config)

    if apt_cmd not in COMMAND_MAP:
        import difflib

        matches = difflib.get_close_matches(
            apt_cmd, COMMAND_MAP.keys(), n=1, cutoff=0.6
        )
        if matches:
            print_error(
                f"[red]{_('E:')}[/red] {_('Invalid operation ')}{escape(str(apt_cmd))}"
            )
            console.print(
                f"[info]{_('Did you mean:')}[/info] [bold white]{escape(matches[0])}[/bold white]?"
            )
        else:
            print_error(
                f"[red]{_('E:')}[/red] {_('Invalid operation ')}{escape(str(apt_cmd))}"
            )
        sys.exit(1)

    # Rewrite AUR-only mirror aliases: `apt-pac aur <search|show|update|upgrade>`
    # -> `<cmd> --aur ...` so every flag, privilege check, and handler stays identical.
    if apt_cmd == "aur" and "-h" not in extra_args and "--help" not in extra_args:
        for i, tok in enumerate(extra_args):
            if not tok.startswith("-"):
                if tok in ("search", "show", "update", "upgrade"):
                    extra_args = list(extra_args[:i]) + list(extra_args[i + 1 :])
                    apt_cmd = tok
                    if "--aur" not in extra_args and "--aur-only" not in extra_args:
                        extra_args.insert(0, "--aur")
                break

    # Parse global flags early (before processing commands)
    auto_confirm = False
    quiet_level = 0
    verbose = False
    download_only = False

    # -y, --yes, --assume-yes: Auto-confirm installations
    if any(flag in extra_args for flag in ["-y", "--yes", "--assume-yes"]):
        auto_confirm = True
        extra_args = [a for a in extra_args if a not in ["-y", "--yes", "--assume-yes"]]

    # -q, --quiet: Reduce verbosity (can be repeated: -q, -qq)
    quiet_level = extra_args.count("-q") + 2 * extra_args.count("-qq")
    if "--quiet" in extra_args:
        quiet_level = max(quiet_level, 1)
    extra_args = [a for a in extra_args if a not in ("-q", "-qq", "--quiet")]

    # --verbose: Increase verbosity
    if "--verbose" in extra_args:
        verbose = True
        extra_args.remove("--verbose")

    # --download-only: Only download packages
    if "--download-only" in extra_args:
        download_only = True
        extra_args.remove("--download-only")

    # Selective upgrade flags
    only_official = False
    only_aur = False
    if "--official" in extra_args:
        only_official = True
        extra_args.remove("--official")
    if "--aur" in extra_args:
        only_aur = True
        extra_args.remove("--aur")
    if "--aur-only" in extra_args:
        only_aur = True
        extra_args.remove("--aur-only")

    check_vcs: bool | None = None
    if "--devel" in extra_args or "--vcs" in extra_args:
        check_vcs = True
        extra_args = [a for a in extra_args if a not in ("--devel", "--vcs")]
    if "--no-devel" in extra_args or "--no-vcs" in extra_args:
        check_vcs = False
        extra_args = [a for a in extra_args if a not in ("--no-devel", "--no-vcs")]

    aur_by = None
    for arg in list(extra_args):
        if arg.startswith("--aur-by="):
            aur_by = arg.split("=", 1)[1]
            extra_args.remove(arg)

    # Parse APT pinning flags (-t / --target-release / --default-release)
    pin_target: str | None = None
    has_pin_flag = False
    cleaned_args: list[str] = []
    idx = 0
    while idx < len(extra_args):
        arg = extra_args[idx]
        if arg in ("-t", "--target-release", "--default-release"):
            has_pin_flag = True
            if idx + 1 < len(extra_args) and not extra_args[idx + 1].startswith("-"):
                pin_target = extra_args[idx + 1]
                idx += 2
                continue
            idx += 1
            continue
        if arg.startswith(("-t=", "--target-release=", "--default-release=")):
            has_pin_flag = True
            pin_target = arg.split("=", 1)[1]
            idx += 1
            continue
        cleaned_args.append(arg)
        idx += 1
    extra_args = cleaned_args

    # Apply config verbosity if not overridden
    config_verbosity = config.get("ui", "verbosity", 1)
    if quiet_level == 0 and not verbose:
        if config_verbosity == 0:
            quiet_level = 2
        elif config_verbosity >= 2:
            verbose = True

    if has_pin_flag and quiet_level < 2:
        example_repo = pin_target.strip() if pin_target and pin_target.strip() else "extra"
        console.print(
            f"[magenta]{_('N:')}[/magenta] "
            + _(
                "Arch Linux does not use APT-style pinning (-t / --target-release)."
            ),
            highlight=False,
        )
        console.print(
            "   "
            + escape(
                _(
                    "Repository priority is controlled by the order of [repo] sections in /etc/pacman.conf."
                )
            ),
            highlight=False,
        )
        console.print(
            "   "
            + escape(
                _(
                    "To install from a specific repository, use 'repo/package' syntax (e.g. apt-pac install {repo}/<pkg>)."
                ).format(repo=example_repo)
            ),
            highlight=False,
        )

    # Apply force_colors config (do not pollute extra_args; apply to pacman commands later)
    force_colors = config.get("ui", "force_colors", False)
    if force_colors:
        ui.set_force_colors(True)

    # Show verbose information if enabled
    if verbose:
        console.print(f"[dim]{_('Config dir:')} {config.config_dir}[/dim]")
        console.print(f"[dim]{_('Cache dir:')} {config.cache_dir}[/dim]")
        verbose_line = _(
            "Verbosity: {verbosity}, Quiet: {quiet}, Auto-confirm: {auto_confirm}"
        ).format(
            verbosity=config_verbosity,
            quiet=quiet_level,
            auto_confirm=auto_confirm,
        )
        console.print(f"[dim]{verbose_line}[/dim]")

    # Check for simulation flag
    is_simulation = (
        "-s" in extra_args or "--simulate" in extra_args or "--dry-run" in extra_args
    )
    if is_simulation:
        # Remove the flag from extra_args so it doesn't confuse pacman if it doesn't support it
        extra_args = [
            a for a in extra_args if a not in ["-s", "--simulate", "--dry-run"]
        ]
        print_info(_("Simulation mode enabled."))

    # Check for Partial Upgrades (Arch Best Practice)
    # If installing/removing software while system is out of date, warn user.
    if (
        apt_cmd in ["install", "reinstall", "remove", "purge", "autoremove"]
        and not is_simulation
        and config.get("safeguards", "warn_partial_upgrades", True)
    ):
        # Check updates without syncing
        updates = alpm_helper.get_available_updates()
        if updates:
            num_updates = len(updates)

            prog_name = os.path.basename(sys.argv[0])
            if prog_name.endswith(".py"):  # Fallback if running via python -m
                prog_name = "apt-pac"

            console.print(
                f"\n[yellow]{_('W:')}[/yellow] {_('You have {count} pending system upgrades.').format(count=num_updates)}",
                highlight=False,
            )
            console.print(
                _(
                    "Performing partial upgrades is [bold]unsupported[/bold] on Arch Linux and may break your system."
                )
            )
            console.print(
                f"[dim]{_('It is recommended to run')} [bold white]'{prog_name} upgrade'[/bold white] {_('first.')}[/dim]\n"
            )

            if not auto_confirm:
                prompt = Text(
                    f"{_('Proceed with partial operation?')} [Y/n] ",
                    style="bold yellow",
                )
                if not _confirm_yes(prompt):
                    print_info(_("Aborted."))
                    sys.exit(0)

    # Handle --fix-broken flag
    if "--fix-broken" in extra_args or "-f" in extra_args:
        extra_args = [a for a in extra_args if a not in ["--fix-broken", "-f"]]
        print_reading_status()
        console.print(f"[info]{_('Correcting dependencies...')}[/info]\n")

        subprocess.run(["pacman", "-Dk"], check=False)
        console.print(
            f"[info]{_('Attempting to resolve broken dependencies via system upgrade...')}[/info]"
        )
        if os.getuid() == 0:
            subprocess.run(["pacman", "-Syu", "--noconfirm"], check=False)
            console.print(f"\n[green]{_('Done')}[/green]")
        else:
            console.print(
                f"[yellow]{_('W:')}[/yellow] {_('Run as root to attempt automatic fixes')}"
            )
        return

    # Handle --no-install-recommends flag
    if "--no-install-recommends" in extra_args:
        extra_args = [a for a in extra_args if a != "--no-install-recommends"]
        if apt_cmd == "install":
            msg = f"[magenta]{_('N:')}[/magenta] " + _(
                "Pacman doesn't install optional dependencies by default"
            )
            console.print(f"[info]{msg}[/info]")

    # Handle --only-upgrade flag
    only_upgrade = "--only-upgrade" in extra_args
    if only_upgrade:
        extra_args = [a for a in extra_args if a != "--only-upgrade"]
        if apt_cmd == "install":
            pkgs_to_upgrade = []
            for pkg in extra_args:
                if alpm_helper.get_local_package(pkg) is not None:
                    pkgs_to_upgrade.append(pkg)
                else:
                    console.print(
                        f"[info]{_('Skipping')} {escape(str(pkg))} ({_('not installed')})[/info]"
                    )

            if not pkgs_to_upgrade:
                print_info(
                    _("0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.")
                )
                return

            extra_args = pkgs_to_upgrade

    pacman_args = COMMAND_MAP[apt_cmd]

    # Easter Eggs
    if apt_cmd == "moo":
        # Cute furry cow OwO
        console.print("        ^__^")
        console.print("        (oo)\\_______")
        console.print("        (__)\\       )\\")
        console.print("            ||----w | *")
        console.print("            ||     ||")
        console.print(_('..."Have you mooed today?"...'))
        return

    if apt_cmd == "pacman":
        # Cool Pacman!
        console.print("")
        if ui.is_linux_console(console):
            console.print("    C.... o  o  o")
        else:
            console.print("    ᗧ···· ᗣ  ᗣ  ᗣ")
        console.print("")
        console.print(_("...Waka waka!..."))
        return

    # Check safeguards before doing anything destructive
    if not is_simulation:
        check_safeguards(
            apt_cmd, extra_args, is_simulation=is_simulation, auto_confirm=auto_confirm
        )

    # Handle privilege check (Strict APT style) - skip in simulation mode
    is_readonly_apt_mark = apt_cmd in ("apt-mark", "mark") and (
        not extra_args
        or extra_args[0] in ("showhold", "hold", "unhold", "-h", "--help")
        or "-h" in extra_args
        or "--help" in extra_args
    )
    if (
        apt_cmd in NEED_SUDO
        and not is_readonly_apt_mark
        and os.getuid() != 0
        and not is_simulation
    ):
        if apt_cmd == "update":
            console.print(
                f"[red]{_('E:')}[/red] {_('Could not open lock file /var/lib/pacman/db.lck - open (13: Permission denied)')}"
            )
            console.print(
                f"[red]{_('E:')}[/red] {_('Unable to lock directory /var/lib/pacman/')}"
            )
        else:
            console.print(
                f"[red]{_('E:')}[/red] {_('Could not open lock file /var/lib/pacman/db.lck - open (13: Permission denied)')}"
            )
            console.print(
                f"[red]{_('E:')}[/red] {_('Unable to lock the administration directory (/var/lib/pacman/), are you root?')}"
            )
        sys.exit(100)

    is_local_install = False
    pacman_cmd: list[str] | None = None

    if apt_cmd == "list":
        pacman_cmd = _cmd_list(extra_args, config, quiet_level)
        if pacman_cmd is None:
            return
    elif apt_cmd == "install":
        install_res = _cmd_install(
            apt_cmd,
            extra_args,
            force_colors,
            download_only,
            auto_confirm,
            verbose,
            is_simulation,
        )
        if install_res is None:
            return
        pacman_cmd, is_local_install = install_res
    elif apt_cmd == "depends":
        _cmd_depends(extra_args)
        return
    elif apt_cmd == "rdepends":
        _cmd_rdepends(extra_args)
        return
    elif apt_cmd == "scripts":
        if shutil.which("pacscripts"):
            pacman_cmd = ["pacscripts"] + extra_args
        else:
            pacman_cmd = ["pacman", "-Qii"] + extra_args
    elif apt_cmd == "reinstall":
        pacman_cmd = ["pacman", "-S"] + extra_args
    elif apt_cmd == "clean":
        _cmd_clean(config)
        return
    elif apt_cmd == "autoclean":
        _cmd_autoclean(is_simulation, quiet_level)
        return
    elif apt_cmd == "policy":
        _cmd_policy(extra_args)
        return
    elif apt_cmd in ("apt-mark", "mark"):
        pacman_cmd = _cmd_apt_mark(extra_args, quiet_level=quiet_level)
        if pacman_cmd is None:
            return
    elif apt_cmd == "check":
        _cmd_check(extra_args)
        return
    elif apt_cmd == "pkgnames":
        _cmd_pkgnames(extra_args, quiet_level)
        return
    elif apt_cmd == "stats":
        _cmd_stats()
        return
    elif apt_cmd in ("history", "log"):
        _cmd_history(extra_args, config, quiet_level=quiet_level)
        return
    elif apt_cmd == "aur":
        _cmd_aur(extra_args, config, is_simulation=is_simulation, quiet_level=quiet_level)
        return
    elif apt_cmd == "repo":
        _cmd_repo(extra_args, is_simulation=is_simulation)
        return
    elif apt_cmd == "rollback":
        _cmd_rollback(
            extra_args,
            config,
            is_simulation=is_simulation,
            auto_confirm=auto_confirm,
        )
        return
    elif apt_cmd == "news":
        _cmd_news()
        return

    elif apt_cmd == "source":
        _cmd_source(extra_args, verbose)
        return
    elif apt_cmd == "build-dep":
        _cmd_build_dep(extra_args, verbose)
        return
    elif apt_cmd == "dotty":
        if shutil.which("pactree"):
            pacman_cmd = ["pactree", "-g"] + extra_args
        else:
            print_error(_("pactree (pacman-contrib) is required for dotty."))
            sys.exit(1)
    elif apt_cmd == "add-repository":
        _cmd_add_repository()
        return
    elif apt_cmd == "madison":
        _cmd_madison(extra_args)
        return
    elif apt_cmd == "config":
        _cmd_config(extra_args, config)
        return
    elif apt_cmd in ["config-diff", "pacdiff"]:
        _cmd_config_diff(extra_args, auto_confirm=auto_confirm)
        return
    elif apt_cmd in ["apt-key", "key"]:
        _cmd_apt_key(extra_args)
        return
    elif apt_cmd == "showsrc":
        _cmd_showsrc(extra_args, verbose)
        return
    elif apt_cmd == "help":
        _cmd_help(extra_args)
        return
    elif apt_cmd == "edit-sources":
        _cmd_edit_sources()
        return

    if pacman_cmd is None:
        if apt_cmd == "autoremove":
            orphan_pkgs = alpm_helper.get_orphan_packages()
            if not orphan_pkgs:
                print_info(_("No orphaned packages to remove."))
                return
            orphans = [pkg.name for pkg in orphan_pkgs]
            resolved_cmd = ["pacman", "-Rns"] + orphans
        else:
            resolved_cmd = ["pacman"] + pacman_args + extra_args
    else:
        resolved_cmd = pacman_cmd

    if apt_cmd in ["search", "show"]:
        _cmd_search_show(apt_cmd, extra_args, only_official, only_aur, aur_by)
        return

    show_output_mode = config.get("ui", "show_output", "apt-pac")

    if apt_cmd in ["install"] and (is_simulation or show_output_mode != "pacman"):
        summary_targets = (
            resolved_cmd[2:]
            if len(resolved_cmd) > 2 and resolved_cmd[:2] == ["pacman", "-S"]
            else extra_args
        )
        if is_simulation:
            if is_local_install:
                print_info(f"{_('Simulation:')} {' '.join(resolved_cmd)}")
            else:
                show_summary(apt_cmd, summary_targets, auto_confirm=True)
            return
        if not is_local_install:
            summary_result = show_summary(
                apt_cmd, summary_targets, auto_confirm=auto_confirm
            )
            if (summary_result or auto_confirm) and "--noconfirm" not in resolved_cmd:
                resolved_cmd.append("--noconfirm")
        elif auto_confirm and "--noconfirm" not in resolved_cmd:
            resolved_cmd.append("--noconfirm")

    if is_simulation:
        if apt_cmd == "update":
            print_info(f"{_('Simulation:')} pacman -Sy")
            if config.get("defaults", "always_sync_files", True):
                print_info(f"{_('Simulation:')} pacman -Fy")
            return
        if apt_cmd in ["remove", "purge", "autoremove"]:
            check_safeguards(apt_cmd, extra_args, is_simulation=False, auto_confirm=True)
            return
        if apt_cmd not in ["upgrade", "dist-upgrade", "full-upgrade"]:
            print_info(f"{_('Simulation:')} {' '.join(resolved_cmd)}")
            return

    if download_only and apt_cmd in [
        "install",
        "upgrade",
        "dist-upgrade",
        "full-upgrade",
    ]:
        if "-S" in resolved_cmd or "-Syu" in resolved_cmd or "-Sy" in resolved_cmd:
            resolved_cmd.append("-w")

    if config.get("ui", "show_pacman_command", False) or verbose:
        print_command(f"{_('Running:')} {' '.join(resolved_cmd)}")

    if quiet_level >= 1:
        resolved_cmd.append("-q")
    if quiet_level >= 2:
        resolved_cmd.append("-q")

    if force_colors and resolved_cmd and resolved_cmd[0] == "pacman":
        if "--color=always" not in resolved_cmd:
            resolved_cmd.append("--color=always")

    if auto_confirm and apt_cmd in [
        "install",
        "reinstall",
        "upgrade",
        "dist-upgrade",
        "full-upgrade",
        "remove",
        "purge",
        "autoremove",
    ]:
        if "--noconfirm" not in resolved_cmd:
            resolved_cmd.append("--noconfirm")

    if apt_cmd in ["remove", "purge", "autoremove"]:
        if "--noconfirm" not in resolved_cmd:
            resolved_cmd.append("--noconfirm")

    try:
        current_cmd = list(resolved_cmd)
        if apt_cmd in [
            "install",
            "reinstall",
            "upgrade",
            "dist-upgrade",
            "full-upgrade",
            "remove",
            "purge",
            "autoremove",
        ]:
            if "--noconfirm" not in resolved_cmd and auto_confirm:
                current_cmd.append("--noconfirm")

        if apt_cmd == "update":
            _cmd_update(
                resolved_cmd,
                current_cmd,
                config,
                show_output_mode,
                force_colors,
                quiet_level,
                only_aur,
                only_official,
            )
            return
        if apt_cmd in ["upgrade", "dist-upgrade", "full-upgrade"]:
            _cmd_upgrade(
                apt_cmd,
                extra_args,
                current_cmd,
                config,
                show_output_mode,
                is_simulation,
                auto_confirm,
                verbose,
                quiet_level,
                force_colors,
                only_official,
                only_aur,
                check_vcs=check_vcs,
            )
            return
        _cmd_exec_transaction(
            apt_cmd,
            current_cmd,
            config,
            show_output_mode,
            is_simulation,
            is_local_install,
            quiet_level,
            auto_confirm=auto_confirm,
        )
    except subprocess.CalledProcessError:
        sys.exit(1)
