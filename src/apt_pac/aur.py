import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rich.markup import escape

from . import __version__, ui, vcs
from .config import get_config
from .i18n import _
from .ui import print_error, print_info, print_transaction_summary


def is_valid_package(path: str) -> bool:
    """
    Check if a file is a valid pacman package (compressed tar with .PKGINFO).
    Content-based check rather than extension.
    """
    if not os.path.isfile(path):
        return False

    try:
        with tarfile.open(path, "r:*") as tar:
            for member in tar:
                if member.name == ".PKGINFO":
                    return True
            return False
    except tarfile.TarError:
        if shutil.which("bsdtar"):
            try:
                res = subprocess.run(
                    ["bsdtar", "-tf", path, ".PKGINFO"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                return res.returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
        if shutil.which("pacman"):
            try:
                res = subprocess.run(
                    ["pacman", "-Qp", path],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                return res.returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
        return False
    except OSError:
        return False


class CyclicDependencyError(Exception):
    """Raised when a circular dependency is detected in AUR packages."""

    def __init__(self, cycle_path: list[str]):
        self.cycle = cycle_path
        sep = " -> " if ui.is_linux_console(ui.console) else " → "
        cycle_str = sep.join(cycle_path)
        super().__init__(f"Dependency cycle detected: {cycle_str}")


@dataclass(frozen=True)
class AurConflict:
    package: str
    target: str
    constraint: str
    scope: Literal["queue", "official", "installed"]
    reverse: bool = False


class PackageConflictError(Exception):
    """Raised when conflicting packages are detected in an AUR transaction."""

    def __init__(self, conflicts: list[AurConflict]):
        self.conflicts = conflicts
        summary = ", ".join(f"{c.package} <-> {c.target}" for c in conflicts)
        super().__init__(f"Package conflicts detected: {summary}")


_DEP_SPEC_RE = re.compile(r"^([^<>=]+?)(?:(>=|<=|=|>|<)(.+))?$")


def parse_dep_spec(spec: str) -> tuple[str, str | None, str | None]:
    """Parse a pacman dependency/conflict/provides specifier."""
    raw = str(spec).strip()
    if not raw:
        return "", None, None
    m = _DEP_SPEC_RE.match(raw)
    if not m:
        return raw, None, None
    name = m.group(1).strip()
    op = m.group(2)
    ver = m.group(3).strip() if m.group(3) else None
    return name, op, ver


def satisfies_constraint(
    pkg_version: str, op: str | None, req_version: str | None
) -> bool:
    """Return True if pkg_version satisfies the comparison operator and req_version."""
    if op is None or not req_version:
        return True
    if not pkg_version:
        return False
    cmp = version_compare(pkg_version, req_version)
    if op == "=":
        return cmp == 0
    if op == ">=":
        return cmp >= 0
    if op == "<=":
        return cmp <= 0
    if op == ">":
        return cmp > 0
    if op == "<":
        return cmp < 0
    return False


def _pkg_matches_conflict(
    pkg_name: str,
    pkg_version: str,
    pkg_provides: Sequence[str],
    conflict_spec: str,
) -> bool:
    c_name, c_op, c_ver = parse_dep_spec(conflict_spec)
    if not c_name:
        return False

    if pkg_name == c_name:
        return satisfies_constraint(pkg_version, c_op, c_ver)

    for prov in pkg_provides or ():
        p_name, _p_op, p_ver = parse_dep_spec(prov)
        if p_name != c_name:
            continue
        if c_op is None:
            return True
        if p_ver and satisfies_constraint(p_ver, c_op, c_ver):
            return True

    return False


def detect_aur_conflicts(
    build_queue: Sequence[dict],
    official_deps: Sequence[str] | set[str] | None = None,
    installed_packages: Sequence | None = None,
) -> list[AurConflict]:
    """Detect conflicts within the AUR queue, with official deps, and with installed packages."""
    from . import alpm_helper

    conflicts: list[AurConflict] = []
    seen: set[tuple[frozenset[str], str]] = set()

    def _add(
        package: str,
        target: str,
        constraint: str,
        scope: Literal["queue", "official", "installed"],
        reverse: bool = False,
    ) -> None:
        key = (frozenset({package, target}), scope)
        if key in seen:
            return
        seen.add(key)
        conflicts.append(
            AurConflict(
                package=package,
                target=target,
                constraint=constraint,
                scope=scope,
                reverse=reverse,
            )
        )

    # 1. Intra-queue conflicts
    for pkg_a in build_queue:
        name_a = pkg_a.get("Name", "")
        if not name_a:
            continue
        for c_spec in pkg_a.get("Conflicts", []) or ():
            for pkg_b in build_queue:
                name_b = pkg_b.get("Name", "")
                if not name_b or name_b == name_a:
                    continue
                if _pkg_matches_conflict(
                    name_b,
                    pkg_b.get("Version", ""),
                    pkg_b.get("Provides", []) or (),
                    c_spec,
                ):
                    _add(name_a, name_b, c_spec, "queue", reverse=False)

    # 2. AUR vs official dependencies
    for dep_name in sorted(official_deps or ()):
        try:
            off_pkg = alpm_helper.get_package(dep_name)
        except Exception:
            off_pkg = None
        if off_pkg is None:
            continue
        off_name = getattr(off_pkg, "name", dep_name) or dep_name
        off_ver = getattr(off_pkg, "version", "") or ""
        off_provides = getattr(off_pkg, "provides", None) or ()
        off_conflicts = getattr(off_pkg, "conflicts", None) or ()

        for pkg in build_queue:
            p_name = pkg.get("Name", "")
            if not p_name or p_name == off_name:
                continue
            for c_spec in pkg.get("Conflicts", []) or ():
                if _pkg_matches_conflict(off_name, off_ver, off_provides, c_spec):
                    _add(p_name, off_name, c_spec, "official", reverse=False)
            for c_spec in off_conflicts:
                if _pkg_matches_conflict(
                    p_name,
                    pkg.get("Version", ""),
                    pkg.get("Provides", []) or (),
                    c_spec,
                ):
                    _add(p_name, off_name, c_spec, "official", reverse=True)

    # 3. AUR vs installed local packages
    local_pkgs = installed_packages
    if local_pkgs is None:
        try:
            local_pkgs = alpm_helper.get_installed_packages()
        except Exception:
            local_pkgs = []

    queued_names = {p.get("Name", "") for p in build_queue if p.get("Name")}
    for loc_pkg in local_pkgs or ():
        loc_name = getattr(loc_pkg, "name", "")
        if not loc_name or loc_name in queued_names:
            continue
        loc_ver = getattr(loc_pkg, "version", "") or ""
        loc_provides = getattr(loc_pkg, "provides", None) or ()
        loc_conflicts = getattr(loc_pkg, "conflicts", None) or ()

        for pkg in build_queue:
            p_name = pkg.get("Name", "")
            if not p_name:
                continue
            for c_spec in pkg.get("Conflicts", []) or ():
                if _pkg_matches_conflict(loc_name, loc_ver, loc_provides, c_spec):
                    _add(p_name, loc_name, c_spec, "installed", reverse=False)
            for c_spec in loc_conflicts:
                if _pkg_matches_conflict(
                    p_name,
                    pkg.get("Version", ""),
                    pkg.get("Provides", []) or (),
                    c_spec,
                ):
                    _add(p_name, loc_name, c_spec, "installed", reverse=True)

    return conflicts


def _confirm_no_aur(prompt: str) -> bool:
    """Confirm [y/N] prompt defaulting to No on Enter, EOF, or interrupt."""
    try:
        resp = ui.console.input(prompt)
    except (EOFError, KeyboardInterrupt):
        ui.console.print()
        return False
    if isinstance(resp, str):
        ans = resp.strip().lower()
        return ans.startswith("y")
    return bool(resp)


def check_aur_conflicts(
    build_queue: Sequence[dict],
    official_deps: Sequence[str] | set[str] | None = None,
    auto_confirm: bool = False,
    installed_packages: Sequence | None = None,
) -> bool:
    """Report conflicts; raise PackageConflictError for fatal queue/official conflicts."""
    conflicts = detect_aur_conflicts(
        build_queue,
        official_deps=official_deps,
        installed_packages=installed_packages,
    )
    fatal = [c for c in conflicts if c.scope in ("queue", "official")]
    installed = [c for c in conflicts if c.scope == "installed"]

    if fatal:
        print_error(
            f"[bold red]{_('E:')}[/bold red] "
            f"{_('Conflicting packages detected in AUR build queue:')}"
        )
        for c in fatal:
            if c.reverse:
                print_error(
                    f"   {escape(c.target)} {_('conflicts with')} {escape(c.package)} "
                    f"({_('conflict')}: {escape(c.constraint)})"
                )
            else:
                print_error(
                    f"   {escape(c.package)} {_('conflicts with')} {escape(c.target)} "
                    f"({_('conflict')}: {escape(c.constraint)})"
                )
        print_error(
            f"   {_('Cannot install conflicting packages in the same transaction.')}"
        )
        raise PackageConflictError(fatal)

    if installed:
        ui.console.print(
            f"\n[bold yellow]{_('W:')}[/bold yellow] "
            f"{_('Package conflicts detected with installed packages:')}",
            highlight=False,
        )
        for c in installed:
            if c.reverse:
                ui.console.print(
                    f"   {_('Installed package')} {escape(c.target)} {_('conflicts with')} "
                    f"{escape(c.package)} ({_('conflict')}: {escape(c.constraint)})",
                    highlight=False,
                )
            else:
                ui.console.print(
                    f"   {escape(c.package)} {_('conflicts with installed package')} "
                    f"{escape(c.target)} ({_('conflict')}: {escape(c.constraint)})",
                    highlight=False,
                )
        if auto_confirm:
            ui.console.print(
                f"[bold yellow]{_('W:')}[/bold yellow] "
                f"{_('Proceeding with build despite conflicts because of --noconfirm.')}",
                highlight=False,
            )
            return True
        if not _confirm_no_aur(
            f"{_('Continue building despite conflicts with installed packages?')} [y/N] "
        ):
            return False

    return True


def _drop_from_queue(
    build_queue: Sequence[dict], target_names: set[str]
) -> tuple[list[dict], list[str]]:
    """Drop target packages and any queued packages transitively depending on them."""
    dropped: set[str] = {n for n in target_names if n}
    dropped_order: list[str] = []
    remaining = list(build_queue)

    while True:
        next_remaining: list[dict] = []
        newly_dropped: list[str] = []
        for pkg in remaining:
            name = pkg.get("Name", "")
            if name in dropped:
                if name not in dropped_order:
                    dropped_order.append(name)
                continue
            deps = (
                (pkg.get("Depends") or [])
                + (pkg.get("MakeDepends") or [])
                + (pkg.get("CheckDepends") or [])
            )
            dep_names = {parse_dep_spec(str(d))[0] for d in deps if d}
            if dep_names & dropped:
                if name:
                    dropped.add(name)
                    newly_dropped.append(name)
                    if name not in dropped_order:
                        dropped_order.append(name)
                continue
            next_remaining.append(pkg)
        remaining = next_remaining
        if not newly_dropped:
            break

    return remaining, dropped_order


def resolve_aur_conflicts_interactive(
    build_queue: Sequence[dict],
    official_deps: Sequence[str] | set[str] | None = None,
    auto_confirm: bool = False,
    installed_packages: Sequence | None = None,
    interactive: bool | None = None,
) -> tuple[list[dict], bool]:
    """
    Resolve AUR conflicts interactively when running in a TTY without -y.
    Falls back to check_aur_conflicts() (raising PackageConflictError on fatal
    queue/official conflicts) in non-interactive mode.
    """
    is_interactive = (
        (not auto_confirm and sys.stdin.isatty())
        if interactive is None
        else (interactive and not auto_confirm)
    )
    queue = list(build_queue)

    while queue:
        conflicts = detect_aur_conflicts(
            queue,
            official_deps=official_deps,
            installed_packages=installed_packages,
        )
        fatal = [c for c in conflicts if c.scope in ("queue", "official")]
        installed = [c for c in conflicts if c.scope == "installed"]

        if fatal:
            if not is_interactive:
                ok = check_aur_conflicts(
                    queue,
                    official_deps=official_deps,
                    auto_confirm=auto_confirm,
                    installed_packages=installed_packages,
                )
                return queue, ok

            c = fatal[0]
            print_error(
                f"\n[bold red]{_('E:')}[/bold red] "
                f"{_('Conflicting packages detected in AUR build queue:')}"
            )
            if c.reverse:
                print_error(
                    f"   {escape(c.target)} {_('conflicts with')} {escape(c.package)} "
                    f"({_('conflict')}: {escape(c.constraint)})"
                )
            else:
                print_error(
                    f"   {escape(c.package)} {_('conflicts with')} {escape(c.target)} "
                    f"({_('conflict')}: {escape(c.constraint)})"
                )

            options: list[tuple[str, str, set[str]]] = []
            if c.scope == "queue":
                options.append(
                    (
                        "1",
                        _("Remove '{pkg}' from this transaction").format(pkg=c.package),
                        {c.package},
                    )
                )
                options.append(
                    (
                        "2",
                        _("Remove '{pkg}' from this transaction").format(pkg=c.target),
                        {c.target},
                    )
                )
            else:
                options.append(
                    (
                        "1",
                        _("Skip '{pkg}' from this transaction").format(pkg=c.package),
                        {c.package},
                    )
                )

            ui.console.print(f"\n[bold]{_('Choose how to resolve this conflict:')}[/bold]")
            for key, label, _targets in options:
                ui.console.print(f"  [{key}] {escape(label)}", highlight=False)
            ui.console.print(f"  [0] {_('Abort transaction')}", highlight=False)

            valid_map = {key: targets for key, _label, targets in options}
            while True:
                try:
                    choice = ui.console.input(
                        f"{_('Enter selection')} [0]: "
                    ).strip()
                except (EOFError, KeyboardInterrupt):
                    ui.console.print()
                    return [], False

                if choice in ("", "0"):
                    return [], False
                if choice in valid_map:
                    queue, dropped = _drop_from_queue(queue, valid_map[choice])
                    ui.console.print(
                        f"[magenta]{_('N:')}[/magenta] "
                        + _("Removed from this transaction: {pkgs}").format(
                            pkgs=escape(", ".join(dropped))
                        ),
                        highlight=False,
                    )
                    break
                ui.console.print(
                    f"[yellow]{_('Please enter a valid option.')}[/yellow]",
                    highlight=False,
                )
            continue

        if installed:
            ui.console.print(
                f"\n[bold yellow]{_('W:')}[/bold yellow] "
                f"{_('Package conflicts detected with installed packages:')}",
                highlight=False,
            )
            for c in installed:
                if c.reverse:
                    ui.console.print(
                        f"   {_('Installed package')} {escape(c.target)} {_('conflicts with')} "
                        f"{escape(c.package)} ({_('conflict')}: {escape(c.constraint)})",
                        highlight=False,
                    )
                else:
                    ui.console.print(
                        f"   {escape(c.package)} {_('conflicts with installed package')} "
                        f"{escape(c.target)} ({_('conflict')}: {escape(c.constraint)})",
                        highlight=False,
                    )
            if auto_confirm:
                ui.console.print(
                    f"[bold yellow]{_('W:')}[/bold yellow] "
                    f"{_('Proceeding with build despite conflicts because of --noconfirm.')}",
                    highlight=False,
                )
                return queue, True
            try:
                ans = (
                    ui.console.input(
                        f"{_('Continue building despite conflicts with installed packages?')} [y/N/s(kip)] "
                    )
                    .strip()
                    .lower()
                )
            except (EOFError, KeyboardInterrupt):
                ui.console.print()
                return [], False

            if ans in ("y", "yes"):
                return queue, True
            if ans in ("s", "skip"):
                skip_names = {c.package for c in installed}
                queue, dropped = _drop_from_queue(queue, skip_names)
                ui.console.print(
                    f"[magenta]{_('N:')}[/magenta] "
                    + _("Removed from this transaction: {pkgs}").format(
                        pkgs=escape(", ".join(dropped))
                    ),
                    highlight=False,
                )
                continue
            return [], False

        return queue, True

    return [], True


AUR_RPC_URL = "https://aur.archlinux.org/rpc/v5/"
AUR_INFO_BATCH_SIZE = 200
AUR_MAX_SEARCH_RESULTS = 5000
AUR_INFO_URI_LIMIT = 4000
_last_rpc_error: str | None = None
CACHE_FILE = (
    Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    / "apt-pac"
    / "rpc_cache.json"
)


def _load_cache() -> dict:
    if not CACHE_FILE.exists():
        return {}
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(cache: dict):
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        if hasattr(os, "getuid") and os.getuid() == 0:
            real_user = _get_real_build_user()
            if real_user:
                import pwd

                try:
                    pw = pwd.getpwnam(real_user)
                    os.chown(CACHE_FILE, pw.pw_uid, pw.pw_gid)
                    os.chown(CACHE_FILE.parent, pw.pw_uid, pw.pw_gid)
                except (KeyError, OSError):
                    pass
    except Exception:
        pass


def _get_cached(key: str) -> list[dict] | None:
    config = get_config()
    ttl_minutes = config.get("performance", "rpc_cache_ttl", 30)
    if ttl_minutes <= 0:
        return None
    ttl_seconds = ttl_minutes * 60

    cache = _load_cache()
    if key in cache:
        entry = cache[key]
        if time.time() - entry.get("timestamp", 0) < ttl_seconds:
            return entry.get("data")
        else:
            del cache[key]
            _save_cache(cache)
    return None


def _set_cached(key: str, data: list[dict]):
    config = get_config()
    if config.get("performance", "rpc_cache_ttl", 30) <= 0:
        return
    cache = _load_cache()
    cache[key] = {"timestamp": time.time(), "data": data}
    _save_cache(cache)


AUR_SEARCH_FIELDS = {
    "name",
    "name-desc",
    "depends",
    "checkdepends",
    "optdepends",
    "makedepends",
    "maintainer",
    "submitter",
    "provides",
    "conflicts",
    "replaces",
    "keywords",
    "groups",
    "comaintainers",
}


def search_aur(query: str, by: str | None = None) -> list[dict]:
    global _last_rpc_error
    _last_rpc_error = None
    try:
        if len(query.strip()) < 2:
            _last_rpc_error = _("AUR search terms must be at least two characters.")
            return []
        if by is not None and by not in AUR_SEARCH_FIELDS:
            _last_rpc_error = _("Invalid AUR search field: {field}").format(field=by)
            return []

        safe_query = urllib.parse.quote(query.strip(), safe="")
        cache_key = f"search:{by or 'name-desc'}:{safe_query}"

        cached = _get_cached(cache_key)
        if cached is not None:
            return cached

        url = f"{AUR_RPC_URL}search/{safe_query}"
        if by:
            url += f"?by={urllib.parse.quote(by, safe='')}"

        req = urllib.request.Request(url)
        req.add_header("User-Agent", f"apt-pac/{__version__}")

        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status != 200:
                return []

            data = json.loads(response.read().decode("utf-8"))

            if data.get("type") == "search" and "results" in data:
                if data.get("resultcount", 0) >= AUR_MAX_SEARCH_RESULTS:
                    _last_rpc_error = _(
                        "AUR search returned too many results; refine your search."
                    )
                    return []
                results = data["results"]
                _set_cached(cache_key, results)
                return results
            if data.get("type") == "error":
                _last_rpc_error = data.get("error") or _("AUR RPC search error")

    except Exception:
        return []

    return []


def _aur_suggestions(term: str, endpoint: str) -> list[str]:
    if len(term.strip()) < 2:
        return []

    safe_term = urllib.parse.quote(term.strip(), safe="")
    url = f"{AUR_RPC_URL}{endpoint}/{safe_term}"
    try:
        req = urllib.request.Request(url)
        req.add_header("User-Agent", f"apt-pac/{__version__}")
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status != 200:
                return []
            data = json.loads(response.read().decode("utf-8"))
            return data if isinstance(data, list) else []
    except Exception:
        return []


def suggest_aur(term: str) -> list[str]:
    return _aur_suggestions(term, "suggest")


def suggest_pkgbase(term: str) -> list[str]:
    return _aur_suggestions(term, "suggest-pkgbase")


def _aur_info_batches(package_names: list[str]) -> list[list[str]]:
    batches = []
    current = []

    for package_name in package_names:
        candidate = current + [package_name]
        candidate_params = [("arg[]", name) for name in candidate]
        candidate_uri = (
            f"{AUR_RPC_URL}info?"
            f"{urllib.parse.urlencode(candidate_params)}"
        )
        if current and len(candidate_uri) > AUR_INFO_URI_LIMIT:
            batches.append(current)
            current = [package_name]
        else:
            current = candidate

        if len(current) >= AUR_INFO_BATCH_SIZE:
            batches.append(current)
            current = []

    if current:
        batches.append(current)

    return batches


def get_aur_info(package_names: list[str]) -> list[dict]:
    global _last_rpc_error
    _last_rpc_error = None
    if not package_names:
        return []

    unique_names = list(dict.fromkeys(package_names))
    sorted_names = ",".join(sorted(unique_names))
    cache_key = f"info:{sorted_names}"

    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    results = []
    had_error = False
    for batch in _aur_info_batches(unique_names):
        params = [("arg[]", package_name) for package_name in batch]
        query_string = urllib.parse.urlencode(params)
        url = f"{AUR_RPC_URL}info?{query_string}"

        try:
            req = urllib.request.Request(url)
            req.add_header("User-Agent", f"apt-pac/{__version__}")

            with urllib.request.urlopen(req, timeout=10) as response:
                if response.status != 200:
                    had_error = True
                    continue

                data = json.loads(response.read().decode("utf-8"))

                if data.get("type") == "multiinfo" and "results" in data:
                    results.extend(data["results"])
                elif data.get("type") == "error":
                    had_error = True
                    _last_rpc_error = data.get("error") or _("AUR RPC info error")

        except Exception:
            had_error = True
            continue

    if not had_error:
        _set_cached(cache_key, results)
    return results


def is_installed(package: str) -> bool:
    from . import alpm_helper
    return alpm_helper.is_package_installed(package)


def is_in_official_repos(package: str) -> bool:
    from . import alpm_helper
    return alpm_helper.is_in_official_repos(package)


def get_installed_packages() -> dict[str, str]:
    from . import alpm_helper
    try:
        packages = {}
        for pkg in alpm_helper.get_installed_packages():
            packages[pkg.name] = pkg.version
        return packages
    except Exception:
        return {}


def get_installed_aur_packages() -> list[str]:
    from . import alpm_helper
    try:
        packages = [
            pkg.name for pkg in alpm_helper.get_installed_packages(foreign_only=True)
        ]
        return packages
    except Exception:
        return []


def version_compare(ver1: str, ver2: str) -> int:
    import pyalpm
    return pyalpm.vercmp(ver1, ver2)


def check_updates(verbose=False, check_vcs: bool | None = None) -> list[dict]:
    installed_aur = get_installed_aur_packages()
    if not installed_aur:
        return []

    try:
        from . import alpm_helper

        raw_ignored = alpm_helper.get_pacman_conf("IgnorePkg")
        ignore_pkgs = [tok for line in raw_ignored for tok in line.split()]
    except Exception:
        ignore_pkgs = []

    if ignore_pkgs:
        installed_aur = [
            name
            for name in installed_aur
            if not any(fnmatch.fnmatchcase(name, pat) for pat in ignore_pkgs)
        ]
        if not installed_aur:
            return []

    if verbose:
        ui.console.print(
            f"[dim]{_('Checking')} {len(installed_aur)} {_('foreign packages for updates...')}[/dim]"
        )

    installed_map = get_installed_packages()

    updates = []
    all_aur_info: list[dict] = []
    chunk_size = 50

    for i in range(0, len(installed_aur), chunk_size):
        chunk = installed_aur[i : i + chunk_size]
        try:
            aur_info_list = get_aur_info(chunk)
            all_aur_info.extend(aur_info_list)

            for info in aur_info_list:
                name = info["Name"]
                aur_ver = info["Version"]
                local_ver = installed_map.get(name)

                if local_ver and version_compare(local_ver, aur_ver) < 0:
                    updates.append({"name": name, "current": local_ver, "new": aur_ver})
        except Exception as e:
            if verbose:
                print_error(
                    _("Error checking updates for chunk: {error}").format(error=e)
                )

    do_vcs = (
        get_config().get("defaults", "check_vcs_updates", True)
        if check_vcs is None
        else check_vcs
    )
    if do_vcs:
        updating_names = {u["name"] for u in updates}
        vcs_candidates = [
            info
            for info in all_aur_info
            if info.get("Name")
            and vcs.is_vcs_package(info["Name"])
            and info["Name"] not in updating_names
        ]
        if vcs_candidates:
            cache_dir = get_config().get_cache_dir()
            local_aur_dir = (
                cache_dir / "sources" / "aur" if cache_dir is not None else None
            )
            updates.extend(
                vcs.check_vcs_updates(
                    vcs_candidates,
                    installed_map,
                    verbose=verbose,
                    local_aur_dir=local_aur_dir,
                )
            )
        vcs.prune_vcs_db(set(installed_aur))

    return updates


def _get_real_build_user(config=None) -> str | None:
    """Return the unprivileged user to build AUR packages as."""
    if config is None:
        config = get_config()
    build_user_config = config.get("tools", "build_user", "auto")
    if build_user_config and build_user_config != "auto":
        return build_user_config
    return os.environ.get("SUDO_USER") or os.environ.get("DOAS_USER")


def get_real_build_user(config=None) -> str | None:
    """Return the unprivileged user to build AUR packages as."""
    return _get_real_build_user(config)


def _confirm_yes_aur(prompt: str) -> bool:
    """Confirm [Y/n] prompt accepting Enter (empty) or yes."""
    try:
        resp = ui.console.input(prompt)
    except (EOFError, KeyboardInterrupt):
        ui.console.print()
        return False
    if isinstance(resp, str):
        ans = resp.strip().lower()
        return ans == "" or ans.startswith("y")
    return bool(resp)


def get_privilege_command(target_user: str, cmd: list[str]) -> list[str]:
    config = get_config()
    tool = config.get("tools", "privilege_tool", "auto")

    if tool == "auto":
        has_systemd = os.path.isdir("/run/systemd/system")
        if shutil.which("run0") and (
            has_systemd or not (shutil.which("doas") or shutil.which("sudo"))
        ):
            tool = "run0"
        elif shutil.which("doas"):
            tool = "doas"
        else:
            tool = "sudo"

    if tool == "run0":
        return ["run0", f"--user={target_user}"] + cmd
    elif tool == "doas":
        return ["doas", "-u", target_user] + cmd
    else:
        return ["sudo", "-u", target_user] + cmd


def download_aur_source(
    package_name: str, target_dir: Path | None = None, force=False
) -> Path | None:
    base_url = "https://aur.archlinux.org"
    clone_url = f"{base_url}/{package_name}.git"

    if target_dir is None:
        config = get_config()
        if not config.cache_dir:
            print_error(_("Cache directory is not available."))
            return None
        target_dir = config.cache_dir / "sources" / "aur" / package_name

    if target_dir.exists():
        if force:
            shutil.rmtree(target_dir)
        elif (target_dir / ".git").exists():
            try:
                subprocess.run(["git", "pull"], cwd=target_dir, check=True)
                return target_dir
            except (subprocess.CalledProcessError, OSError):
                ui.console.print(
                    f"[yellow]{_('Pull failed for')} {escape(package_name)}, {_('re-cloning...')}[/yellow]"
                )
                shutil.rmtree(target_dir)
        else:
            ui.console.print(
                f"[yellow]{_('Removing incomplete directory for')} {escape(package_name)}...[/yellow]"
            )
            shutil.rmtree(target_dir)

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(["git", "clone", clone_url, str(target_dir)], check=True)
        return target_dir
    except (subprocess.CalledProcessError, OSError):
        print_error(
            _("Failed to clone {pkg} from AUR").format(pkg=escape(package_name))
        )
        return None


def _pkg_satisfies_dep(pkg_info: dict, dep_spec: str) -> bool:
    return _pkg_matches_conflict(
        pkg_info.get("Name", ""),
        pkg_info.get("Version", ""),
        pkg_info.get("Provides", []) or (),
        dep_spec,
    )


def find_aur_providers(dep_spec: str, limit: int = 25) -> list[dict]:
    """Search AUR RPC v5 for packages providing dep_spec, verified via info."""
    dep_name, _op, _ver = parse_dep_spec(dep_spec)
    if len(dep_name) < 2:
        return []

    matches = search_aur(dep_name, by="provides")
    if not matches:
        return []

    ranked = sorted(
        matches,
        key=lambda m: (
            1 if m.get("OutOfDate") else 0,
            -(m.get("NumVotes") or 0),
            -(m.get("Popularity") or 0),
        ),
    )
    names = list(dict.fromkeys(m["Name"] for m in ranked if m.get("Name")))[:limit]
    if not names:
        return []

    infos = get_aur_info(names)
    valid = [info for info in infos if _pkg_satisfies_dep(info, dep_spec)]
    valid.sort(
        key=lambda info: (
            1 if info.get("OutOfDate") else 0,
            0 if info.get("Name") == dep_name else 1,
            -(info.get("NumVotes") or 0),
            -(info.get("Popularity") or 0),
        )
    )
    return valid


def find_aur_replacements(pkg_name: str, limit: int = 25) -> list[dict]:
    """Search AUR RPC v5 for packages declaring Replaces for pkg_name."""
    target_name, _op, _ver = parse_dep_spec(pkg_name)
    if len(target_name) < 2:
        return []

    matches = search_aur(target_name, by="replaces")
    if not matches:
        return []

    ranked = sorted(
        matches,
        key=lambda m: (
            1 if m.get("OutOfDate") else 0,
            -(m.get("NumVotes") or 0),
            -(m.get("Popularity") or 0),
        ),
    )
    names = list(dict.fromkeys(m["Name"] for m in ranked if m.get("Name")))[:limit]
    if not names:
        return []

    infos = get_aur_info(names)
    valid = [
        info
        for info in infos
        if any(
            parse_dep_spec(r)[0] == target_name
            for r in (info.get("Replaces", []) or ())
        )
    ]
    valid.sort(
        key=lambda info: (
            1 if info.get("OutOfDate") else 0,
            -(info.get("NumVotes") or 0),
            -(info.get("Popularity") or 0),
        )
    )
    return valid


def select_aur_provider(
    dep_spec: str,
    candidates: Sequence[dict],
    kind: Literal["provides", "replaces"] = "provides",
    auto_confirm: bool = False,
) -> dict | None:
    """Select an AUR provider or replacement (interactive menu on TTY)."""
    if not candidates:
        return None

    is_interactive = bool(
        not auto_confirm
        and getattr(ui.console, "is_terminal", False)
        and sys.stdin.isatty()
    )
    if len(candidates) == 1 or not is_interactive:
        chosen = candidates[0]
        if kind == "replaces":
            ui.console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _("Package '{pkg}' is replaced by '{replacement}'.").format(
                    pkg=escape(dep_spec), replacement=escape(chosen["Name"])
                ),
                highlight=False,
            )
        else:
            ui.console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _("Selecting '{provider}' providing '{dep}'.").format(
                    provider=escape(chosen["Name"]), dep=escape(dep_spec)
                ),
                highlight=False,
            )
        return chosen

    shown = list(candidates[:10])
    if kind == "replaces":
        ui.console.print(
            f"[bold]{_('There are {count} replacement packages available for {pkg}:').format(count=len(shown), pkg=escape(dep_spec))}[/bold]",
            highlight=False,
        )
    else:
        ui.console.print(
            f"[bold]{_('There are {count} providers available for {pkg}:').format(count=len(shown), pkg=escape(dep_spec))}[/bold]",
            highlight=False,
        )

    for idx, pkg in enumerate(shown, 1):
        name = escape(str(pkg.get("Name", "")))
        ver = escape(str(pkg.get("Version", "")))
        votes = pkg.get("NumVotes", 0)
        badge = (
            f" [bold red]\\[{_('Out of Date')}][/bold red]"
            if pkg.get("OutOfDate")
            else ""
        )
        ui.console.print(
            f"  [bold cyan]{idx})[/bold cyan] [bold green]{name}[/bold green] "
            f"[bold]{ver}[/bold] [dim]({_('Votes')}: {votes})[/dim]{badge}",
            highlight=False,
        )

    prompt = f"{_('Enter a number')} ({_('default=1')}): "
    while True:
        try:
            raw = ui.console.input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            ui.console.print()
            return None
        if raw == "":
            return shown[0]
        if raw.isdigit():
            choice = int(raw)
            if 1 <= choice <= len(shown):
                return shown[choice - 1]
        ui.console.print(
            f"[yellow]{_('Please enter a valid number.')}[/yellow]",
            highlight=False,
        )


class AurResolver:
    def __init__(self, auto_confirm: bool = False):
        self.auto_confirm = auto_confirm
        self.visiting = set()
        self.visited = set()
        self.queue = []
        self.aur_info_cache = {}
        self.official_deps = set()
        self.package_bases = {}
        self.base_to_info = {}

    def resolve(self, packages: list[str]) -> list[dict]:
        for pkg in packages:
            self._visit(pkg, force_visit=True)
        return self.queue

    def _visit(self, dep_spec: str, force_visit=False, path=None):
        if path is None:
            path = []

        pkg_name, dep_op, _dep_ver = parse_dep_spec(dep_spec)
        if not pkg_name:
            return

        if pkg_name in self.visiting:
            cycle_path = path + [pkg_name]
            raise CyclicDependencyError(cycle_path)

        if pkg_name in self.visited:
            return

        if not force_visit:
            for cached_info in self.aur_info_cache.values():
                if _pkg_satisfies_dep(cached_info, dep_spec):
                    self.visited.add(pkg_name)
                    return

        check_target = dep_spec if dep_op else pkg_name
        if not force_visit and is_installed(check_target):
            self.visited.add(pkg_name)
            return

        if is_in_official_repos(check_target):
            self.official_deps.add(pkg_name)
            self.visited.add(pkg_name)
            return

        if dep_op is None:
            from . import alpm_helper

            rep = alpm_helper.find_official_replacement(pkg_name)
            if rep is not None:
                ui.console.print(
                    f"[magenta]{_('N:')}[/magenta] "
                    + _(
                        "Package '{pkg}' is replaced by official package '{replacement}'."
                    ).format(pkg=escape(pkg_name), replacement=escape(rep.name)),
                    highlight=False,
                )
                self.official_deps.add(rep.name)
                self.visited.add(pkg_name)
                return

        if pkg_name not in self.aur_info_cache:
            info = get_aur_info([pkg_name])
            if info:
                pkg_info = info[0]
            else:
                selected = None
                providers = find_aur_providers(dep_spec)
                if providers:
                    selected = select_aur_provider(
                        dep_spec,
                        providers,
                        kind="provides",
                        auto_confirm=self.auto_confirm,
                    )
                if selected is None and not providers:
                    replacements = find_aur_replacements(pkg_name)
                    if replacements:
                        selected = select_aur_provider(
                            pkg_name,
                            replacements,
                            kind="replaces",
                            auto_confirm=self.auto_confirm,
                        )
                if selected is None:
                    print_error(
                        _("Package '{pkg}' not found in AUR or official repos.").format(
                            pkg=pkg_name
                        )
                    )
                    sys.exit(1)
                pkg_info = selected
            self.aur_info_cache[pkg_name] = pkg_info

        pkg_info = self.aur_info_cache[pkg_name]
        real_name = pkg_info.get("Name", pkg_name)
        if real_name != pkg_name:
            if real_name in self.visiting:
                raise CyclicDependencyError(path + [real_name])
            if real_name in self.visited:
                self.visited.add(pkg_name)
                return
            self.aur_info_cache[real_name] = pkg_info

        base = pkg_info.get("PackageBase", real_name)

        if base not in self.package_bases:
            self.package_bases[base] = set()
            self.base_to_info[base] = pkg_info
        self.package_bases[base].add(real_name)

        self.visiting.add(pkg_name)
        if real_name != pkg_name:
            self.visiting.add(real_name)

        deps = (
            pkg_info.get("Depends", [])
            + pkg_info.get("MakeDepends", [])
            + pkg_info.get("CheckDepends", [])
        )

        for dep in deps:
            clean_spec = str(dep).strip()
            if clean_spec:
                self._visit(clean_spec, force_visit=False, path=path + [real_name])

        self.visiting.discard(pkg_name)
        self.visiting.discard(real_name)
        self.visited.add(pkg_name)
        self.visited.add(real_name)

        if base not in [p.get("PackageBase", p["Name"]) for p in self.queue]:
            self.queue.append(self.base_to_info[base])


class AurInstaller:
    def __init__(self):
        self.config = get_config()
        if os.getuid() == 0:
            real_user = _get_real_build_user(self.config)
            if real_user:
                import pwd

                try:
                    user_info = pwd.getpwnam(real_user)
                    user_home = Path(user_info.pw_dir)
                    self.build_dir = (
                        user_home / ".cache" / "apt-pac" / "sources" / "aur"
                    )
                except KeyError:
                    if not self.config.cache_dir:
                        print_error(_("Cache directory is not available."))
                        sys.exit(1)
                    self.build_dir = self.config.cache_dir / "sources" / "aur"
            else:
                if not self.config.cache_dir:
                    print_error(_("Cache directory is not available."))
                    sys.exit(1)
                self.build_dir = self.config.cache_dir / "sources" / "aur"
        else:
            if not self.config.cache_dir:
                print_error(_("Cache directory is not available."))
                sys.exit(1)
            self.build_dir = self.config.cache_dir / "sources" / "aur"

        if not self.build_dir.exists():
            self.build_dir.mkdir(parents=True, exist_ok=True)

        self.resolver = None
        self._prefetched_bases: set[str] = set()

    def _prefetch_sources(
        self, build_queue: Sequence[dict], verbose: bool = False
    ) -> set[str]:
        """Download/update distinct AUR PackageBase git repos concurrently."""
        del verbose
        unique_bases: list[tuple[str, Path]] = []
        seen: set[str] = set()
        for pkg_info in build_queue:
            base = pkg_info.get("PackageBase") or pkg_info.get("Name", "")
            if not base or base in seen:
                continue
            seen.add(base)
            unique_bases.append((base, self.build_dir / base))

        if len(unique_bases) <= 1:
            return set()

        for idx, (base, _pkg_dir) in enumerate(unique_bases, 1):
            ui.console.print(
                f"[bold cyan]Get:[/bold cyan]{idx} [blue]https://aur.archlinux.org/{escape(str(base))}.git[/blue] {escape(str(base))}-source",
                highlight=False,
            )

        max_workers = min(4, len(unique_bases))
        results: dict[str, bool] = {}
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                base: executor.submit(
                    self._download_source_silent, base, pkg_dir, False
                )
                for base, pkg_dir in unique_bases
            }
            for base, fut in futures.items():
                try:
                    results[base] = bool(fut.result())
                except Exception:
                    results[base] = False

        failed = [base for base, _dir in unique_bases if not results.get(base, False)]
        if failed:
            for base in failed:
                print_error(
                    _("Failed to download source for {base}").format(
                        base=escape(str(base))
                    )
                )
            sys.exit(1)

        return {base for base, _dir in unique_bases}

    def install(
        self,
        packages: list[str],
        verbose=False,
        auto_confirm=False,
        build_queue=None,
        official_deps=None,
        skip_summary=False,
        confirm_pacman: bool | None = None,
    ):
        pacman_noconfirm = auto_confirm if confirm_pacman is None else confirm_pacman
        self._prefetched_bases = set()

        if build_queue is None:
            resolver = AurResolver(auto_confirm=auto_confirm)
            with ui.status(f"[blue]{_('Resolving AUR dependencies...')}[/blue]"):
                try:
                    build_queue = resolver.resolve(packages)
                except CyclicDependencyError as e:
                    print_error(str(e))
                    ui.console.print(f"\n[yellow]{_('Possible solutions:')}[/yellow]")
                    ui.console.print(
                        f"  1. {_('One of these packages may list the other as a dependency incorrectly')}"
                    )
                    ui.console.print(
                        f"  2. {_('Try installing packages individually')}"
                    )
                    ui.console.print(
                        f"  3. {_('Report this to')} AUR {_('maintainers:')} {', '.join(escape(x) for x in set(e.cycle))}"
                    )
                    sys.exit(1)
            official_deps = resolver.official_deps
            self.resolver = resolver
        else:
            official_deps = official_deps or set()
            self.resolver = None

        if not build_queue:
            print_info(_("Nothing to do."))
            return

        try:
            if not auto_confirm and sys.stdin.isatty():
                build_queue, can_proceed = resolve_aur_conflicts_interactive(
                    build_queue,
                    official_deps=official_deps,
                    auto_confirm=auto_confirm,
                )
                if not can_proceed:
                    print_info(_("Aborted."))
                    sys.exit(0)
                if not build_queue:
                    print_info(_("Nothing to do."))
                    return
            elif not check_aur_conflicts(
                build_queue, official_deps=official_deps, auto_confirm=auto_confirm
            ):
                print_info(_("Aborted."))
                sys.exit(0)
        except PackageConflictError:
            sys.exit(1)

        if not skip_summary:
            ui.console.print(_("Building dependency tree... Done"))
            ui.console.print(_("Reading state information... Done"))

            install_info = get_resolved_package_info(build_queue, official_deps)
            explicit_set = set(packages)

            print_transaction_summary(
                new_pkgs=install_info, explicit_names=explicit_set
            )

            count = len(install_info)
            count_str = f"[bold]{count}[/bold]" if count > 0 else "0"
            ui.console.print(
                _(
                    "0 upgraded, {count} newly installed, 0 to remove and 0 not upgraded."
                ).format(count=count_str),
                highlight=False,
            )

            if auto_confirm:
                ui.console.print(
                    f"{_('Do you want to continue?')} [Y/n] [bold green]{_('Yes')}[/bold green]"
                )
            elif not _confirm_yes_aur(f"{_('Do you want to continue?')} [Y/n] "):
                print_info(_("Aborted."))
                sys.exit(0)

        if official_deps:
            cmd = ["pacman", "-S", "--needed", "--asdeps"] + list(official_deps)
            if pacman_noconfirm:
                cmd.append("--noconfirm")

            from .commands import run_pacman_with_apt_output

            if not run_pacman_with_apt_output(cmd, show_hooks=True):
                print_error(_("Failed to install official dependencies"))
                sys.exit(1)

        final_batch_paths = []
        final_batch_names = []
        final_vcs_entries: list[tuple[str, Path, dict]] = []

        emit_compiler_cache_hints(build_queue)

        queue_deps = {}
        for i, pkg in enumerate(build_queue):
            pname = pkg["Name"]
            deps = set()
            deps.update(pkg.get("Depends", []))
            deps.update(pkg.get("MakeDepends", []))
            deps.update(pkg.get("CheckDepends", []))

            clean_deps = set()
            for d in deps:
                clean = d.split(">")[0].split("<")[0].split("=")[0].strip()
                clean_deps.add(clean)
            queue_deps[pname] = clean_deps

        if getattr(self._build_pkg, "__func__", None) is AurInstaller._build_pkg:
            self._prefetched_bases = self._prefetch_sources(
                build_queue, verbose=verbose
            )

        for i, pkg in enumerate(build_queue):
            pkg_name = pkg["Name"]
            base = pkg.get("PackageBase", pkg_name)
            pkg_dir = self.build_dir / base
            base_names = (
                self.resolver.package_bases.get(base, {pkg_name})
                if self.resolver and hasattr(self.resolver, "package_bases")
                else {pkg_name}
            )

            needed_by_future = False
            for j in range(i + 1, len(build_queue)):
                future_pkg = build_queue[j]
                future_name = future_pkg["Name"]
                if any(n in queue_deps[future_name] for n in base_names):
                    needed_by_future = True
                    break

            built_files = self._build_pkg(pkg, verbose, auto_confirm)

            if not built_files:
                print_error(_("Build failed for {pkg}").format(pkg=pkg_name))
                sys.exit(1)

            if needed_by_future:
                cmd = ["pacman", "-U", "--asdeps", "--needed"] + [
                    str(f) for f in built_files
                ]
                if pacman_noconfirm:
                    cmd.append("--noconfirm")
                from .commands import run_pacman_with_apt_output

                if not run_pacman_with_apt_output(cmd, show_hooks=True):
                    print_error(
                        _("Failed to install intermediate dependency {pkg}").format(
                            pkg=pkg_name
                        )
                    )
                    sys.exit(1)
                if vcs.is_vcs_package(pkg_name):
                    vcs.record_installed_vcs(pkg_name, pkg_dir, pkg)
            else:
                final_batch_paths.extend(built_files)
                final_batch_names.append(pkg_name)
                if vcs.is_vcs_package(pkg_name):
                    final_vcs_entries.append((pkg_name, pkg_dir, pkg))

        if final_batch_paths:
            cmd = ["pacman", "-U", "--needed"] + [str(f) for f in final_batch_paths]
            if pacman_noconfirm:
                cmd.append("--noconfirm")
            from .commands import run_pacman_with_apt_output

            if not run_pacman_with_apt_output(cmd, show_hooks=True):
                print_error(_("Failed to install final packages"))
                sys.exit(1)
            for v_name, v_dir, v_info in final_vcs_entries:
                vcs.record_installed_vcs(v_name, v_dir, v_info)

    def _collect_built_packages(self, pkg_dir: Path, name: str) -> list[Path]:
        all_pkg_files = list(pkg_dir.glob("*.pkg.tar.*"))
        valid_pkg_files = []
        for f in all_pkg_files:
            fname = f.name
            if isinstance(fname, str):
                if fname.endswith(".sig"):
                    continue
                if "-debug-" in fname and not name.endswith("-debug"):
                    continue
            valid_pkg_files.append(f)
        return valid_pkg_files

    def _detect_missing_gpg_keys(
        self, output: str, pkg_dir: Path, real_user: str | None
    ) -> list[str]:
        keys = list(dict.fromkeys(re.findall(r"unknown public key ([0-9A-F]+)", output)))
        if keys:
            return keys

        # When makepkg output goes directly to TTY (uncaptured), check validpgpkeys
        valid_keys: list[str] = []
        srcinfo_path = pkg_dir / ".SRCINFO"
        if srcinfo_path.is_file():
            try:
                for line in srcinfo_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines():
                    stripped = line.strip()
                    if stripped.startswith("validpgpkeys ="):
                        val = stripped.split("=", 1)[1].strip()
                        if val:
                            valid_keys.append(val)
            except OSError:
                pass
        if not valid_keys:
            pkgbuild_path = pkg_dir / "PKGBUILD"
            if pkgbuild_path.is_file():
                try:
                    text = pkgbuild_path.read_text(encoding="utf-8", errors="replace")
                    m = re.search(r"validpgpkeys\s*=\s*\(([^)]+)\)", text, re.S)
                    if m:
                        valid_keys = re.findall(r"[0-9A-Fa-f]{8,}", m.group(1))
                except OSError:
                    pass

        missing: list[str] = []
        for key in valid_keys:
            check_cmd = ["gpg", "--list-keys", key]
            if os.getuid() == 0 and real_user:
                check_cmd = get_privilege_command(real_user, check_cmd)
            try:
                res = subprocess.run(check_cmd, capture_output=True)
                if res.returncode != 0:
                    missing.append(key)
            except OSError:
                pass
        return missing

    def _build_pkg(
        self, pkg_info: dict, verbose: bool, auto_confirm: bool
    ) -> list[Path]:
        base = pkg_info.get("PackageBase", pkg_info["Name"])
        name = pkg_info["Name"]
        pkg_dir = self.build_dir / base

        if base in self._prefetched_bases:
            self._prefetched_bases.discard(base)
        else:
            ui.console.print(
                f"[bold cyan]Get:[/bold cyan]1 [blue]https://aur.archlinux.org/{escape(str(base))}.git[/blue] {escape(str(base))}-source",
                highlight=False,
            )

            if not self._download_source_silent(base, pkg_dir, verbose):
                print_error(
                    _("Failed to download source for {base}").format(
                        base=escape(str(base))
                    )
                )
                sys.exit(1)

        config = get_config()
        real_user = _get_real_build_user(config)

        if os.getuid() == 0 and real_user:
            try:
                subprocess.run(
                    ["chown", "-R", f"{real_user}:", str(self.build_dir)], check=False
                )
            except OSError:
                pass

        # 1.5 Security review of the downloaded PKGBUILD
        from .pkgbuild_review import review_pkgbuild

        if not review_pkgbuild(pkg_dir, name, auto_confirm=auto_confirm):
            print_info(_("Build aborted."))
            sys.exit(1)

        cmd = ["makepkg", "-f", "--needed"]

        if auto_confirm:
            cmd.append("--noconfirm")

        if ui.console.no_color:
            cmd.append("-m")

        if os.getuid() == 0:
            if real_user:
                shell_cmd = f"cd {shlex.quote(str(pkg_dir))} && {shlex.join(cmd)}"
                cmd = get_privilege_command(real_user, ["sh", "-c", shell_cmd])
                run_cwd = None
            else:
                print_error(_("Cannot build as root without SUDO_USER"))
                sys.exit(1)
        else:
            run_cwd = pkg_dir

        try:
            for existing_pkg in pkg_dir.glob("*.pkg.tar.*"):
                try:
                    existing_pkg.unlink()
                except OSError:
                    pass

            subprocess.run(cmd, cwd=run_cwd, check=True)
            return self._collect_built_packages(pkg_dir, name)

        except OSError as e:
            print_error(
                _("Failed to build {pkg}: {error}").format(
                    pkg=escape(str(name)), error=escape(str(e))
                )
            )
            sys.exit(1)

        except subprocess.CalledProcessError as e:
            output = e.stderr.decode("utf-8", errors="ignore") if e.stderr else ""
            if not output and e.stdout:
                output = e.stdout.decode("utf-8", errors="ignore")

            missing_keys = self._detect_missing_gpg_keys(output, pkg_dir, real_user)
            if missing_keys:
                for key_id in missing_keys:
                    ui.console.print(
                        f"[yellow]{_('Missing GPG Key detected:')} {escape(key_id)}[/yellow]"
                    )
                    ui.console.print(_("Attempting to import key..."))
                    gpg_cmd = ["gpg", "--recv-keys", key_id]
                    if os.getuid() == 0 and real_user:
                        gpg_cmd = get_privilege_command(real_user, gpg_cmd)
                    try:
                        subprocess.run(gpg_cmd, check=True)
                    except (subprocess.CalledProcessError, OSError):
                        print_error(
                            _(
                                "Failed to import key {key_id} or rebuild failed."
                            ).format(key_id=escape(key_id))
                        )
                        sys.exit(1)

                try:
                    ui.console.print(_("Key imported. Retrying build..."))
                    subprocess.run(cmd, cwd=run_cwd, check=True)
                    return self._collect_built_packages(pkg_dir, name)
                except (subprocess.CalledProcessError, OSError):
                    print_error(
                        _("Failed to import key {key_id} or rebuild failed.").format(
                            key_id=escape(missing_keys[0])
                        )
                    )
                    sys.exit(1)

            print_error(_("Failed to build {pkg}").format(pkg=escape(str(name))))
            sys.exit(1)

    def _download_source_silent(self, package_name, target_dir, verbose):
        base_url = "https://aur.archlinux.org"
        clone_url = f"{base_url}/{package_name}.git"

        if target_dir.exists():
            if (target_dir / ".git").exists():
                cmd = ["git", "pull"]
                cwd = target_dir
            else:
                shutil.rmtree(target_dir)
                target_dir.parent.mkdir(parents=True, exist_ok=True)
                cmd = ["git", "clone", clone_url, str(target_dir)]
                cwd = None
        else:
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            cmd = ["git", "clone", clone_url, str(target_dir)]
            cwd = None

        try:
            capture = not verbose
            subprocess.run(cmd, cwd=cwd, check=True, capture_output=capture)
            return True
        except (subprocess.CalledProcessError, OSError):
            return False


_CC_MAKEDEPS = {
    "gcc",
    "clang",
    "cmake",
    "meson",
    "ninja",
    "make",
    "automake",
    "autoconf",
    "base-devel",
    "llvm",
    "scons",
}
_RUST_MAKEDEPS = {
    "cargo",
    "rust",
    "rustup",
    "cargo-nightly",
    "rust-nightly",
}


def detect_compiler_cache_needs(
    build_queue: Sequence[dict],
) -> set[Literal["ccache", "sccache"]]:
    """Return compiler caches ('ccache', 'sccache') useful for building build_queue."""
    needs: set[Literal["ccache", "sccache"]] = set()
    for pkg in build_queue:
        name = str(pkg.get("Name", ""))
        if name.endswith("-bin"):
            continue
        makedeps = {
            parse_dep_spec(d)[0]
            for d in (pkg.get("MakeDepends", []) or ())
            if str(d).strip()
        }
        if makedeps & _RUST_MAKEDEPS:
            needs.add("sccache")
        if makedeps & _CC_MAKEDEPS:
            needs.add("ccache")
    return needs


def _resolve_build_user_home() -> Path:
    if hasattr(os, "getuid") and os.getuid() == 0:
        real_user = _get_real_build_user()
        if real_user:
            import pwd

            try:
                return Path(pwd.getpwnam(real_user).pw_dir)
            except KeyError:
                pass
    return Path.home()


def _get_makepkg_conf_paths(home_dir: Path | None = None) -> list[Path]:
    home = home_dir if home_dir is not None else _resolve_build_user_home()
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    xdg_makepkg = (
        Path(xdg_config) / "pacman" / "makepkg.conf"
        if xdg_config and home_dir is None
        else home / ".config" / "pacman" / "makepkg.conf"
    )
    return [Path("/etc/makepkg.conf"), xdg_makepkg, home / ".makepkg.conf"]


def _strip_shell_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def is_ccache_enabled_in_makepkg(conf_paths: Sequence[Path] | None = None) -> bool:
    """Return True if BUILDENV enables 'ccache' across makepkg.conf hierarchy."""
    paths = list(conf_paths) if conf_paths is not None else _get_makepkg_conf_paths()
    enabled = False
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = _strip_shell_comments(
                path.read_text(encoding="utf-8", errors="replace")
            )
        except OSError:
            continue
        for match in re.finditer(
            r"^\s*BUILDENV\s*=\s*\(([^)]*)\)", text, re.MULTILINE | re.DOTALL
        ):
            for raw_tok in match.group(1).split():
                tok = raw_tok.strip("'\"")
                if tok == "ccache":
                    enabled = True
                elif tok == "!ccache":
                    enabled = False
    return enabled


def is_sccache_enabled(
    conf_paths: Sequence[Path] | None = None,
    cargo_config_path: Path | None = None,
) -> bool:
    """Return True if sccache is configured via env, makepkg.conf, or Cargo config."""
    if "sccache" in os.environ.get("RUSTC_WRAPPER", ""):
        return True

    paths = list(conf_paths) if conf_paths is not None else _get_makepkg_conf_paths()
    wrapper_val = ""
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = _strip_shell_comments(
                path.read_text(encoding="utf-8", errors="replace")
            )
        except OSError:
            continue
        for match in re.finditer(
            r"^\s*(?:export\s+)?RUSTC_WRAPPER\s*=\s*['\"]?([^'\"\n]+)",
            text,
            re.MULTILINE,
        ):
            wrapper_val = match.group(1).strip()
    if "sccache" in wrapper_val:
        return True

    cargo_candidates: list[Path]
    if cargo_config_path is not None:
        cargo_candidates = [cargo_config_path]
    else:
        home = _resolve_build_user_home()
        cargo_candidates = [
            home / ".cargo" / "config.toml",
            home / ".cargo" / "config",
        ]

    for cpath in cargo_candidates:
        if not cpath.is_file():
            continue
        try:
            import tomllib

            data = tomllib.loads(cpath.read_text(encoding="utf-8", errors="replace"))
            rustc_wrapper = str(data.get("build", {}).get("rustc-wrapper", ""))
            if "sccache" in rustc_wrapper:
                return True
        except Exception:
            try:
                raw = cpath.read_text(encoding="utf-8", errors="replace")
                m = re.search(
                    r'^\s*rustc-wrapper\s*=\s*"([^"]+)"', raw, re.MULTILINE
                )
                if m and "sccache" in m.group(1):
                    return True
            except OSError:
                continue

    return False


def emit_compiler_cache_hints(
    build_queue: Sequence[dict],
    conf_paths: Sequence[Path] | None = None,
    cargo_config_path: Path | None = None,
) -> list[str]:
    """Print helpful ccache/sccache hints when building C/C++ or Rust AUR packages."""
    if not get_config().get("performance", "compiler_cache_hints", True):
        return []

    needs = detect_compiler_cache_needs(build_queue)
    if not needs:
        return []

    emitted: list[str] = []
    if "ccache" in needs:
        if not shutil.which("ccache"):
            ui.console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _(
                    "Building C/C++ AUR packages? Installing 'ccache' and enabling 'ccache' in BUILDENV (/etc/makepkg.conf) speeds up rebuilds."
                ),
                highlight=False,
            )
            emitted.append("install_ccache")
        elif not is_ccache_enabled_in_makepkg(conf_paths):
            ui.console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _(
                    "'ccache' is installed but disabled in makepkg.conf. Replace '!ccache' with 'ccache' in BUILDENV to speed up C/C++ rebuilds."
                ),
                highlight=False,
            )
            emitted.append("enable_ccache")

    if "sccache" in needs:
        if not shutil.which("sccache"):
            ui.console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _(
                    "Building Rust AUR packages? Installing 'sccache' and setting RUSTC_WRAPPER=sccache speeds up Cargo rebuilds."
                ),
                highlight=False,
            )
            emitted.append("install_sccache")
        elif not is_sccache_enabled(conf_paths, cargo_config_path):
            ui.console.print(
                f"[magenta]{_('N:')}[/magenta] "
                + _(
                    "'sccache' is installed but RUSTC_WRAPPER is not configured. Set RUSTC_WRAPPER=/usr/bin/sccache in makepkg.conf or ~/.cargo/config.toml to speed up Rust rebuilds."
                ),
                highlight=False,
            )
            emitted.append("enable_sccache")

    return emitted


def get_resolved_package_info(
    build_queue: list[dict], official_deps: set
) -> list[tuple]:
    install_info = []

    for p in build_queue:
        ver = p.get("Version", "")
        install_info.append((p["Name"], ver))

    if official_deps:
        try:
            cmd = ["pacman", "-S", "--print", "--print-format", "%n %v"] + list(
                official_deps
            )
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 2:
                        install_info.append((parts[0], parts[1]))
                    else:
                        install_info.append((line.strip(), ""))
            else:
                for dep in official_deps:
                    install_info.append((dep, ""))
        except Exception:
            for dep in official_deps:
                install_info.append((dep, ""))

    return install_info


_AUR_SSH_ACTIONS = ("vote", "unvote", "flag", "unflag")


def resolve_aur_pkgbase(package_name: str) -> str | None:
    """Resolve an AUR package name to its PackageBase via RPC v5."""
    target = package_name.strip()
    if not target:
        return None
    infos = get_aur_info([target])
    if not infos:
        return None
    info = infos[0]
    return info.get("PackageBase") or info.get("Name") or None


def _expand_aur_ssh_key(raw_key: str) -> str:
    key = raw_key.strip()
    if not key:
        return ""
    if key.startswith("~"):
        if hasattr(os, "getuid") and os.getuid() == 0:
            home = _resolve_build_user_home()
            if key == "~":
                return str(home)
            if key.startswith("~/"):
                return str(home / key[2:])
        return os.path.expanduser(key)
    return key


def build_aur_ssh_command(
    action: str,
    pkgbase: str,
    comment: str | None = None,
    config=None,
) -> list[str]:
    """Build the ssh command for official aurweb SSH actions."""
    cfg = config if config is not None else get_config()
    ssh_key = cfg.get("aur", "ssh_key", "")
    ssh_host = cfg.get("aur", "ssh_host", "aur.archlinux.org") or "aur.archlinux.org"
    ssh_user = cfg.get("aur", "ssh_user", "aur") or "aur"

    cmd = ["ssh"]
    expanded_key = _expand_aur_ssh_key(ssh_key) if isinstance(ssh_key, str) else ""
    if expanded_key:
        cmd.extend(["-i", expanded_key, "-o", "IdentitiesOnly=yes"])

    cmd.append(f"{ssh_user}@{ssh_host}")
    if action == "flag":
        cmd.extend(["flag", shlex.quote(pkgbase), shlex.quote((comment or "").strip())])
    else:
        cmd.extend([action, shlex.quote(pkgbase)])
    return cmd


def run_aur_ssh_action(
    action: str,
    pkgbase: str,
    comment: str | None = None,
    config=None,
    simulate: bool = False,
) -> tuple[bool, str]:
    """Execute an AUR SSH action (vote, unvote, flag, unflag)."""
    if action not in _AUR_SSH_ACTIONS:
        return False, f"invalid_action:{action}"
    if action == "flag" and not (comment and comment.strip()):
        return False, "empty_comment"

    cfg = config if config is not None else get_config()
    cmd = build_aur_ssh_command(action, pkgbase, comment=comment, config=cfg)

    if simulate:
        return True, shlex.join(cmd)

    if not shutil.which("ssh"):
        return False, "ssh_missing"

    raw_key = cfg.get("aur", "ssh_key", "")
    expanded_key = _expand_aur_ssh_key(raw_key) if isinstance(raw_key, str) else ""
    if expanded_key and not Path(expanded_key).is_file():
        return False, f"key_missing:{expanded_key}"

    run_cmd = cmd
    if hasattr(os, "getuid") and os.getuid() == 0:
        real_user = _get_real_build_user(cfg)
        if real_user:
            run_cmd = get_privilege_command(real_user, cmd)

    try:
        res = subprocess.run(
            run_cmd,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)

    output = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    if res.returncode == 0:
        return True, output
    return False, output or f"ssh exited with code {res.returncode}"
