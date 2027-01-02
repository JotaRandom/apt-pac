"""Local custom pacman repository management for apt-pac."""

from pathlib import Path
import re
import shutil
import subprocess
import tarfile

from .i18n import _

_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._+-]+$")


def is_valid_repo_name(name: str) -> bool:
    """Return True if name is a valid pacman repository identifier."""
    if not name or name.startswith("-") or name in (".", ".."):
        return False
    return bool(_REPO_NAME_RE.match(name))


def get_repo_db_path(repo_dir: Path, name: str) -> Path:
    """Return the canonical .db.tar.gz path for a local repository."""
    return repo_dir / f"{name}.db.tar.gz"


def format_pacman_conf_snippet(name: str, repo_dir: Path) -> str:
    """Return a ready-to-paste /etc/pacman.conf snippet for the local repository."""
    resolved = repo_dir.resolve()
    return f"[{name}]\nSigLevel = Optional TrustAll\nServer = file://{resolved}\n"


def _run_repo_tool(cmd: list[str], simulate: bool = False) -> tuple[bool, str]:
    """Run repo-add or repo-remove, returning (ok, message)."""
    if simulate:
        return True, " ".join(cmd)
    if not shutil.which(cmd[0]):
        return False, _("{tool} not found (install pacman).").format(tool=cmd[0])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as e:
        return False, str(e)
    output = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    return res.returncode == 0, output


def init_local_repo(
    repo_dir: Path, name: str, simulate: bool = False
) -> tuple[bool, str]:
    """Create a local repository directory and initialize its empty database."""
    if not is_valid_repo_name(name):
        return False, _("Invalid repository name: '{name}'.").format(name=name)
    db_path = get_repo_db_path(repo_dir, name)
    if simulate:
        return True, f"repo-add {db_path}"
    try:
        repo_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return False, str(e)
    if db_path.exists():
        return True, str(db_path)
    ok, output = _run_repo_tool(["repo-add", str(db_path)], simulate=False)
    if not ok:
        return False, output or _("Failed to initialize repository database.")
    return True, str(db_path)


def add_packages_to_repo(
    repo_dir: Path,
    name: str,
    packages: list[Path],
    simulate: bool = False,
) -> tuple[bool, str]:
    """Copy package archives into repo_dir (if outside) and register them with repo-add."""
    if not is_valid_repo_name(name):
        return False, _("Invalid repository name: '{name}'.").format(name=name)
    if not packages:
        return False, _("No package archives specified.")

    missing = [str(p) for p in packages if not p.is_file()]
    if missing:
        return False, _("Package file(s) not found: {files}").format(
            files=", ".join(missing)
        )

    db_path = get_repo_db_path(repo_dir, name)
    if simulate:
        targets = [str(repo_dir / p.name) for p in packages]
        return True, " ".join(["repo-add", str(db_path)] + targets)

    try:
        repo_dir.mkdir(parents=True, exist_ok=True)
        resolved_dir = repo_dir.resolve()
        staged_paths: list[str] = []
        for pkg in packages:
            dest = repo_dir / pkg.name
            if pkg.resolve().parent != resolved_dir:
                shutil.copy2(pkg, dest)
            staged_paths.append(str(dest))
    except OSError as e:
        return False, str(e)

    return _run_repo_tool(["repo-add", str(db_path)] + staged_paths, simulate=False)


def remove_packages_from_repo(
    repo_dir: Path,
    name: str,
    pkg_names: list[str],
    simulate: bool = False,
) -> tuple[bool, str]:
    """Remove packages from a local repository database using repo-remove."""
    if not is_valid_repo_name(name):
        return False, _("Invalid repository name: '{name}'.").format(name=name)
    if not pkg_names:
        return False, _("No package names specified.")
    db_path = get_repo_db_path(repo_dir, name)
    if not simulate and not db_path.exists():
        return False, _("Repository database not found: {path}").format(path=db_path)
    return _run_repo_tool(["repo-remove", str(db_path)] + pkg_names, simulate=simulate)


def _parse_desc_text(text: str) -> dict[str, str]:
    """Parse a pacman repo DB 'desc' entry into a key->value dict."""
    meta: dict[str, str] = {}
    key: str | None = None
    values: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("%") and line.endswith("%") and len(line) > 2:
            if key and values:
                meta[key] = " ".join(values)
            key = line[1:-1].lower()
            values = []
        elif line and key is not None:
            values.append(line)
    if key and values:
        meta[key] = " ".join(values)
    return meta


def list_repo_packages(repo_dir: Path, name: str) -> tuple[bool, list[dict[str, str]], str]:
    """List packages registered inside a local repository tarball."""
    if not is_valid_repo_name(name):
        return False, [], _("Invalid repository name: '{name}'.").format(name=name)

    db_path = get_repo_db_path(repo_dir, name)
    if not db_path.exists():
        alt_db = repo_dir / f"{name}.db"
        if alt_db.exists():
            db_path = alt_db
        else:
            return False, [], _("Repository database not found: {path}").format(path=db_path)

    packages: list[dict[str, str]] = []
    try:
        with tarfile.open(db_path, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile() or not member.name.endswith("/desc"):
                    continue
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                content = extracted.read().decode("utf-8", errors="replace")
                meta = _parse_desc_text(content)
                if meta.get("name"):
                    packages.append(meta)
    except (tarfile.TarError, OSError) as e:
        return False, [], str(e)

    packages.sort(key=lambda item: item.get("name", ""))
    return True, packages, ""
