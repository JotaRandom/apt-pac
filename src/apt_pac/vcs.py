"""
Smart upstream revision checking for AUR VCS packages (-git, -svn, -hg, -bzr, -darcs).

Parses .SRCINFO safely in pure Python (never executes bash on PKGBUILDs) and
tracks installed source revisions in vcs.json under the user cache directory.
"""

import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import __version__, ui
from .config import get_config
from .i18n import _

VCS_SUFFIXES: tuple[str, ...] = ("-git", "-svn", "-hg", "-bzr", "-darcs")

VcsProtocol = Literal["git", "svn", "hg", "bzr"]

_PINNED_FRAGMENT_PREFIXES = ("commit=", "tag=", "revision=")
_G_HASH_RE = re.compile(r"(?:^|[.+_-])g([0-9a-fA-F]{7,40})$")
_BARE_HASH_RE = re.compile(r"(?:^|[.+_-])([0-9a-fA-F]{7,40})$")
_HEX_LETTER_RE = re.compile(r"[a-fA-F]")


@dataclass(frozen=True)
class VcsSource:
    protocol: VcsProtocol
    url: str
    branch: str = "HEAD"


def is_vcs_package(name: str) -> bool:
    """Return True if package name ends with a known VCS suffix."""
    lower = name.lower()
    return any(lower.endswith(suffix) for suffix in VCS_SUFFIXES)


def parse_vcs_source(entry: str) -> VcsSource | None:
    """Parse a PKGBUILD/.SRCINFO source entry into a VcsSource if floating VCS."""
    raw = entry.strip()
    if not raw:
        return None

    # Strip optional rename prefix (e.g. "repo::git+https://..." or "repo::lp:...")
    if "::" in raw:
        prefix, rest = raw.split("::", 1)
        if "://" in rest or rest.startswith(("lp:", "git+", "svn+", "hg+", "bzr+")):
            raw = rest.strip()
        elif "://" not in prefix and not prefix.startswith("lp:"):
            return None

    branch = "HEAD"
    if "#" in raw:
        raw, fragment = raw.split("#", 1)
        frag = fragment.strip()
        if any(frag.startswith(p) for p in _PINNED_FRAGMENT_PREFIXES):
            return None
        if frag.startswith("branch="):
            branch = frag.split("=", 1)[1].strip() or "HEAD"

    # Strip trailing ?signed query parameter
    if raw.endswith("?signed"):
        raw = raw[: -len("?signed")]
    raw = raw.strip()
    if not raw:
        return None

    protocol: VcsProtocol | None = None
    url = raw

    if raw.startswith("git+"):
        protocol = "git"
        url = raw[len("git+") :]
    elif raw.startswith("git://"):
        protocol = "git"
    elif raw.startswith("svn+"):
        protocol = "svn"
        url = raw[len("svn+") :]
    elif raw.startswith("svn://"):
        protocol = "svn"
    elif raw.startswith("hg+"):
        protocol = "hg"
        url = raw[len("hg+") :]
    elif raw.startswith("bzr+"):
        protocol = "bzr"
        url = raw[len("bzr+") :]
    elif raw.startswith("lp:"):
        protocol = "bzr"
    else:
        return None

    if not url:
        return None

    return VcsSource(protocol=protocol, url=url, branch=branch)


def parse_srcinfo_vcs_sources(srcinfo_text: str) -> list[VcsSource]:
    """Extract and deduplicate floating VCS sources from .SRCINFO text."""
    sources: list[VcsSource] = []
    seen: set[tuple[str, str, str]] = set()

    for raw_line in srcinfo_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if key != "source" and not key.startswith("source_"):
            continue
        src = parse_vcs_source(val)
        if src is None:
            continue
        sig = (src.protocol, src.url, src.branch)
        if sig in seen:
            continue
        seen.add(sig)
        sources.append(src)

    return sources


def extract_commit_from_version(version: str) -> str | None:
    """
    Extract a git commit hash embedded in a pacman pkgver-pkgrel string.
    Avoids mistaking pure-digit calendar dates (e.g. 20270102) for commits.
    """
    if not version:
        return None

    base = version.strip()
    if "-" in base:
        base = base.rsplit("-", 1)[0]
    if ":" in base:
        base = base.split(":", 1)[1]

    m = _G_HASH_RE.search(base)
    if m:
        return m.group(1).lower()

    m = _BARE_HASH_RE.search(base)
    if m:
        candidate = m.group(1)
        if _HEX_LETTER_RE.search(candidate):
            return candidate.lower()

    return None


def fetch_srcinfo_text(pkgbase: str, local_aur_dir: Path | None = None) -> str | None:
    """Read .SRCINFO from local AUR cache if present, otherwise fetch from AUR cgit."""
    if local_aur_dir is not None:
        local_srcinfo = local_aur_dir / pkgbase / ".SRCINFO"
        if local_srcinfo.is_file():
            try:
                return local_srcinfo.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass

    safe_base = urllib.parse.quote(pkgbase, safe="")
    url = f"https://aur.archlinux.org/cgit/aur.git/plain/.SRCINFO?h={safe_base}"
    try:
        req = urllib.request.Request(url)
        req.add_header("User-Agent", f"apt-pac/{__version__}")
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status != 200:
                return None
            return response.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def get_remote_revision(src: VcsSource, timeout: int = 10) -> str | None:
    """Query the latest upstream revision identifier for a VCS source."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"

    try:
        if src.protocol == "git":
            ref = (
                f"refs/heads/{src.branch}"
                if src.branch and src.branch != "HEAD"
                else "HEAD"
            )
            res = subprocess.run(
                ["git", "ls-remote", src.url, ref],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            first_line = res.stdout.strip().splitlines()[0]
            return first_line.split()[0].strip() or None

        if src.protocol == "svn":
            if not shutil.which("svn"):
                return None
            res = subprocess.run(
                ["svn", "info", "--show-item", "revision", src.url],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            return res.stdout.strip().splitlines()[0].strip() or None

        if src.protocol == "hg":
            if not shutil.which("hg"):
                return None
            res = subprocess.run(
                ["hg", "identify", "-i", src.url],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            return res.stdout.strip().splitlines()[0].strip() or None

        if src.protocol == "bzr":
            if not shutil.which("bzr"):
                return None
            res = subprocess.run(
                ["bzr", "revno", src.url],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            return res.stdout.strip().splitlines()[0].strip() or None
    except (subprocess.SubprocessError, OSError):
        return None

    return None


def get_vcs_db_path() -> Path | None:
    """Locate persistent vcs.json path, honoring sudo user cache when running as root."""
    if hasattr(os, "getuid") and os.getuid() == 0:
        from .aur import _get_real_build_user

        real_user = _get_real_build_user()
        if real_user:
            import pwd

            try:
                user_info = pwd.getpwnam(real_user)
                return Path(user_info.pw_dir) / ".cache" / "apt-pac" / "vcs.json"
            except KeyError:
                pass

    cache_dir = get_config().get_cache_dir()
    if cache_dir is None:
        return None
    return cache_dir / "vcs.json"


def load_vcs_db(db_path: Path | None = None) -> dict:
    path = db_path if db_path is not None else get_vcs_db_path()
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_vcs_db(data: dict, db_path: Path | None = None) -> None:
    path = db_path if db_path is not None else get_vcs_db_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        if hasattr(os, "getuid") and os.getuid() == 0:
            from .aur import _get_real_build_user

            real_user = _get_real_build_user()
            if real_user:
                try:
                    shutil.chown(path, user=real_user)
                except (OSError, LookupError):
                    pass
    except OSError:
        pass


def prune_vcs_db(
    installed_packages: set[str], db_path: Path | None = None
) -> None:
    """Remove entries for uninstalled packages if vcs.json already exists."""
    path = db_path if db_path is not None else get_vcs_db_path()
    if path is None or not path.is_file():
        return
    data = load_vcs_db(path)
    if not data:
        return
    pruned = {k: v for k, v in data.items() if k in installed_packages}
    if len(pruned) != len(data):
        save_vcs_db(pruned, path)


def _source_from_dict(item: dict) -> VcsSource | None:
    proto = item.get("protocol")
    url = item.get("url")
    if proto not in ("git", "svn", "hg", "bzr") or not isinstance(url, str) or not url:
        return None
    branch = item.get("branch")
    if not isinstance(branch, str) or not branch:
        branch = "HEAD"
    return VcsSource(protocol=proto, url=url, branch=branch)


def _source_to_dict(src: VcsSource, sha: str = "") -> dict:
    entry = {"protocol": src.protocol, "url": src.url, "branch": src.branch}
    if sha:
        entry["sha"] = sha
    return entry


def check_vcs_updates(
    aur_infos: Sequence[dict],
    installed_map: dict[str, str],
    verbose: bool = False,
    db_path: Path | None = None,
    local_aur_dir: Path | None = None,
) -> list[dict]:
    """Check upstream revisions for installed VCS AUR packages."""
    candidates = [
        info
        for info in aur_infos
        if info.get("Name")
        and is_vcs_package(info["Name"])
        and info["Name"] in installed_map
    ]
    if not candidates:
        return []

    if verbose:
        ui.console.print(
            f"[dim]{_('Checking')} {len(candidates)} {_('VCS packages for upstream updates...')}[/dim]",
            highlight=False,
        )

    db_file = db_path if db_path is not None else get_vcs_db_path()
    vcs_db = load_vcs_db(db_file)
    db_dirty = False

    pkg_sources: dict[str, tuple[str, list[tuple[VcsSource, str]]]] = {}
    unique_sources: dict[tuple[str, str, str], VcsSource] = {}

    for info in candidates:
        name = info["Name"]
        pkgbase = info.get("PackageBase") or name
        stored_entry = vcs_db.get(name) if isinstance(vcs_db.get(name), dict) else None
        resolved_pairs: list[tuple[VcsSource, str]] = []

        if stored_entry and isinstance(stored_entry.get("sources"), list):
            for raw_src in stored_entry["sources"]:
                if not isinstance(raw_src, dict):
                    continue
                src = _source_from_dict(raw_src)
                if src is not None:
                    sha = str(raw_src.get("sha") or "")
                    resolved_pairs.append((src, sha))

        if not resolved_pairs:
            srcinfo_text = fetch_srcinfo_text(pkgbase, local_aur_dir=local_aur_dir)
            if srcinfo_text:
                for src in parse_srcinfo_vcs_sources(srcinfo_text):
                    resolved_pairs.append((src, ""))

        if resolved_pairs:
            pkg_sources[name] = (pkgbase, resolved_pairs)
            for src, _sha in resolved_pairs:
                sig = (src.protocol, src.url, src.branch)
                unique_sources[sig] = src

    if not unique_sources:
        return []

    remote_revs: dict[tuple[str, str, str], str | None] = {}
    source_items = list(unique_sources.items())
    max_workers = min(4, len(source_items))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            sig: executor.submit(get_remote_revision, src)
            for sig, src in source_items
        }
        for sig, future in futures.items():
            try:
                remote_revs[sig] = future.result()
            except Exception:
                remote_revs[sig] = None

    updates: list[dict] = []
    for name, (pkgbase, pairs) in pkg_sources.items():
        local_ver = installed_map[name]
        updated_rev: str | None = None
        updated_proto: VcsProtocol | None = None
        seeded_sources: list[dict] = []
        changed_entry = False

        for src, stored_sha in pairs:
            sig = (src.protocol, src.url, src.branch)
            remote_rev = remote_revs.get(sig)
            if not remote_rev:
                seeded_sources.append(_source_to_dict(src, stored_sha))
                continue

            if stored_sha:
                seeded_sources.append(_source_to_dict(src, stored_sha))
                if remote_rev != stored_sha and updated_rev is None:
                    updated_rev = remote_rev
                    updated_proto = src.protocol
            else:
                local_hash = (
                    extract_commit_from_version(local_ver)
                    if src.protocol == "git"
                    else None
                )
                if local_hash:
                    if remote_rev.lower().startswith(local_hash):
                        seeded_sources.append(_source_to_dict(src, remote_rev))
                        changed_entry = True
                    else:
                        seeded_sources.append(_source_to_dict(src, stored_sha))
                        if updated_rev is None:
                            updated_rev = remote_rev
                            updated_proto = src.protocol
                else:
                    # Baseline seed on first run when pkgver has no git hash
                    seeded_sources.append(_source_to_dict(src, remote_rev))
                    changed_entry = True

        if changed_entry:
            vcs_db[name] = {"pkgbase": pkgbase, "sources": seeded_sources}
            db_dirty = True

        if updated_rev is not None:
            short_rev = updated_rev[:7] if updated_proto == "git" else updated_rev
            updates.append(
                {
                    "name": name,
                    "current": local_ver,
                    "new": f"latest ({short_rev})",
                    "vcs": True,
                }
            )

    if db_dirty:
        save_vcs_db(vcs_db, db_file)

    return updates


def record_installed_vcs(
    pkg_name: str,
    pkg_dir: Path,
    pkg_info: dict | None = None,
    db_path: Path | None = None,
) -> None:
    """Record current upstream revisions after installing/upgrading a VCS package."""
    if not is_vcs_package(pkg_name):
        return

    srcinfo_path = pkg_dir / ".SRCINFO"
    if not srcinfo_path.is_file():
        return

    try:
        srcinfo_text = srcinfo_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return

    sources = parse_srcinfo_vcs_sources(srcinfo_text)
    if not sources:
        return

    recorded: list[dict] = []
    for src in sources:
        rev = get_remote_revision(src)
        if rev:
            recorded.append(_source_to_dict(src, rev))

    if not recorded:
        return

    db_file = db_path if db_path is not None else get_vcs_db_path()
    vcs_db = load_vcs_db(db_file)
    pkgbase = (pkg_info or {}).get("PackageBase") or pkg_name
    vcs_db[pkg_name] = {"pkgbase": pkgbase, "sources": recorded}
    save_vcs_db(vcs_db, db_file)
