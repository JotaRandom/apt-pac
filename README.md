# apt-pac

**APT-style package manager wrapper for Arch Linux**

![License](https://img.shields.io/github/license/JotaRandom/apt-pac)
![CI](https://github.com/JotaRandom/apt-pac/actions/workflows/ci.yml/badge.svg)
![Issues](https://img.shields.io/github/issues/JotaRandom/apt-pac)
![Pull Requests](https://img.shields.io/github/issues-pr/JotaRandom/apt-pac)
![Last Commit](https://img.shields.io/github/last-commit/JotaRandom/apt-pac)
![Repo Size](https://img.shields.io/github/repo-size/JotaRandom/apt-pac)
![Contributors](https://img.shields.io/github/contributors/JotaRandom/apt-pac)
![Python: 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)
![Platform: Arch Linux](https://img.shields.io/badge/Platform-Arch_Linux-blue)
![Code Style: Black](https://img.shields.io/badge/code%20style-black-000000.svg)

![Stars](https://img.shields.io/github/stars/JotaRandom/apt-pac?style=social)
![Forks](https://img.shields.io/github/forks/JotaRandom/apt-pac?style=social)
![Watchers](https://img.shields.io/github/watchers/JotaRandom/apt-pac?style=social)

> [!NOTE]
> This project was developed with AI assistance / Vibe-coding. It's a fun experiment to make Arch feel a bit more like Debian!

## What is this?

**apt-pac** is a wrapper that lets you use familiar `apt` commands on Arch Linux. If you're coming from Debian/Ubuntu and miss typing `apt install` instead of `pacman -S`, this tool is for you.

It translates APT commands into their `pacman` equivalents while adding AUR support, safety checks, snapshot integration, and rich APT-style output.

## Features

- **APT-style interface & output**: Familiar commands (`update`, `upgrade`, `install`, `search`, `show`, `list`, etc.) with colorized Debian-like formatting and terminal-width adaptation.
- **Hybrid Official + AUR support**: Seamlessly install, search, and upgrade packages from official repos and the AUR (`--official`, `--aur`, `--devel` / `--no-devel`).
- **AUR VCS package tracking**: Checks upstream revisions for `-git`, `-svn`, `-hg`, `-bzr`, and `-darcs` packages during upgrades.
- **Parallel AUR source prefetch**: Clones and updates distinct `PackageBase` git repositories concurrently before sequential review and building.
- **PKGBUILD security review & conflict resolver**: Static analysis with interactive review prompts (`ask` / `auto` / `never`), cycle detection, split-package handling, `provides`/`replaces` lookup, and an interactive AUR conflict resolver.
- **AUR SSH actions**: Vote, unvote, flag out-of-date, and unflag AUR packages via `aur@aur.archlinux.org` (`apt-pac aur`), plus `--aur` mirror subcommands.
- **Cache-only downgrades & local files**: Supports local `.pkg.tar.zst` installs and `pkg=version` installs/downgrades from `/var/cache/pacman/pkg/` with rolling-release guidance.
- **System safety & maintenance**: Mass-removal and partial-upgrade warnings, `config-diff` (`.pacnew`/`.pacsave`/`.pacorig` colored diffs & interactive merge), `mark`/`apt-mark` (`auto`/`manual` and read-only `IgnorePkg` `showhold`), and APT pinning notes (`-t` / `--target-release`).
- **History & analytics**: `apt-pac history` / `log` parses `/var/log/pacman.log` (filters, limits, `--stats`) and inspects the `apt-pac` command log (`--commands`, `--no-log`).
- **Local custom repositories**: Create and manage `file://` pacman repositories via `apt-pac repo` (`init`, `add`, `remove`, `list`).
- **Emergency rollback**: Integrates with `snapper` or `timeshift` via `apt-pac rollback` (`status`, `list`, `create`, `restore`).
- **Performance helpers**: RPC caching, stat-fingerprinted PKGBUILD/`.SRCINFO` parse cache, and `ccache`/`sccache` setup hints for C/C++ and Rust AUR builds.
- **Privilege handling, i18n & completions**: Uses `run0`, `doas`, or `sudo` automatically, ships gettext translations (including 100% Spanish coverage), man page, and Bash/Zsh/Fish completions.

## Installation

### Requirements

- Arch Linux (or derivatives like Manjaro, EndeavourOS, etc.)
- Python 3.11 or newer
- `pacman`, `git`, `base-devel`, `python-rich`, `pyalpm`

### Optional Dependencies

- `devtools` — official Arch source downloads via `pkgctl` (`apt-pac source`)
- `pacman-contrib` — `pactree` (`dotty`, `depends --tree`), `pacscripts`, and `paclist`
- `man-db` — displays package manual pages via `apt-pac help`
- `snapper` or `timeshift` — system snapshots and emergency rollback (`apt-pac rollback`)
- `openssh` — AUR voting and out-of-date flagging via SSH (`apt-pac aur vote/flag`)
- `ccache` / `sccache` — compiler caches for faster C/C++ and Rust AUR rebuilds

### Quick Install

The best way to install is "The Arch Way" (building a package with `makepkg`), so `pacman` manages it for you:

```bash
git clone https://github.com/JotaRandom/apt-pac.git
cd apt-pac
makepkg -p PKGBUILD-GIT -si
```

For a tagged release build, use `PKGBUILD-STABLE` instead:

```bash
makepkg -p PKGBUILD-STABLE -si
```

This builds and installs the package, dependencies, translations, shell completions, man page, and usage documentation.

## Commands

| APT Command | What it does | Pacman Equivalent / Mechanism |
| :--- | :--- | :--- |
| `apt-pac update` | Sync package and file databases | `pacman -Sy` and `pacman -Fy` |
| `apt-pac upgrade` | Upgrade official + AUR packages (`--official`, `--aur`, `--devel`) | `pacman -Syu` + AUR check |
| `apt-pac install <pkg>` | Install from repos, AUR, `.pkg.tar.zst`, or cached `pkg=version` | `pacman -S` / `pacman -U` / AUR |
| `apt-pac remove <pkg>` | Remove a package | `pacman -R` |
| `apt-pac purge <pkg>` | Remove package, configs, and unused deps | `pacman -Rns` |
| `apt-pac autoremove` | Remove orphaned packages | `pacman -Rns $(pacman -Qdtq)` |
| `apt-pac search <query>` | Search official repos + AUR (`--official`, `--aur`) | `pacman -Ss` + AUR RPC |
| `apt-pac show <pkg>` | Show package info | `pacman -Si` / `-Qi` / AUR RPC |
| `apt-pac list --installed` | List packages (`--upgradable`, `--manual-installed`, `--all-versions`, `--repo`) | `pacman -Q` / `-Qu` / `-Qe` / `-Sl` |
| `apt-pac depends <pkg>` | Show dependencies (`--tree` uses `pactree`) | `pacman -Qi` / `pactree` |
| `apt-pac rdepends <pkg>` | Show reverse dependencies | `pacman -Sii` / `pactree -r` |
| `apt-pac policy <pkg>` | Show installed and candidate versions | `pacman -Si` and `pacman -Qi` |
| `apt-pac mark <subcmd>` | Mark `auto`/`manual` or inspect `IgnorePkg` (`showhold`, `hold`, `unhold`) | `pacman -D` / `/etc/pacman.conf` |
| `apt-pac aur <subcmd>` | SSH actions (`vote`, `unvote`, `flag`, `unflag`) and `--aur` mirrors | `aur@aur.archlinux.org` / `--aur` |
| `apt-pac config-diff` | Diff and interactively merge `.pacnew`/`.pacsave`/`.pacorig` (alias: `pacdiff`) | Unified diff + conffile prompt |
| `apt-pac history` | View `/var/log/pacman.log`, `--stats`, or `--commands` (alias: `log`) | Log parser & analytics |
| `apt-pac repo <subcmd>` | Manage local custom repos (`init`, `add`, `remove`, `list`) | `repo-add` / `repo-remove` |
| `apt-pac rollback <subcmd>` | Manage system snapshots (`status`, `list`, `create`, `restore`) | `snapper` / `timeshift` |
| `apt-pac source <pkg>` | Download PKGBUILD source (ABS or AUR) | `pkgctl repo clone` / AUR git |
| `apt-pac build-dep <pkg>` | Install build dependencies (`makedepends`) | Parses `.SRCINFO` / `PKGBUILD` |
| `apt-pac showsrc <pkg>` | Display source package metadata | Parses `.SRCINFO` / `PKGBUILD` |
| `apt-pac clean` / `autoclean` | Clear cache + sources / keep last 3 cached versions | `pacman -Scc` / cache trim |
| `apt-pac news` | Read latest Arch Linux news | `feeds.archlinux.org` RSS |
| `apt-pac stats` | Show system package statistics | `pyalpm` / pacman queries |

When searching AUR repositories, search terms must contain at least two characters.
If the AUR RPC reports too many matches, refine the search term to narrow the results.
An optional AUR search field can be selected with `--aur-by=<field>`; supported fields
include `name`, `name-desc`, `keywords`, `groups`, `comaintainers`, dependencies,
provides, conflicts, replaces, and maintainer-related searches.

## Configuration

You can customize behavior with TOML config files:

- System-wide: `/etc/apt-pac/config.toml`
- User-specific: `~/.config/apt-pac/config.toml` (auto-created on first run)

Example:

```toml
[safeguards]
mass_removal_threshold = 20   # Warn if removing more than 20 packages
warn_partial_upgrades = true
review_pkgbuild = "ask"       # "ask", "auto", or "never"
snapshot_tool = "auto"        # "auto", "snapper", "timeshift", or "none"

[tools]
privilege_tool = "auto"       # "auto", "run0", "doas", or "sudo"
build_user = "auto"
editor = ""

[ui]
show_output = "apt-pac"       # "apt-pac", "apt", or "pacman"
force_colors = false
verbosity = 1
show_pacman_command = false

[defaults]
always_sync_files = true
check_vcs_updates = true

[performance]
rpc_cache_ttl = 30
compiler_cache_hints = true   # Suggest ccache/sccache for AUR builds

[logging]
enabled = true
log_file = ""                 # Empty = auto-detect
pacman_log = "/var/log/pacman.log"

[aur]
ssh_key = ""                  # Empty = default ~/.ssh/config or ssh-agent
ssh_host = "aur.archlinux.org"
ssh_user = "aur"
```

## Documentation

- **Usage Wiki**: [docs/USAGE.md](docs/USAGE.md) (installed at `/usr/share/doc/apt-pac/USAGE.md`)
- **Manual page**: `man 8 apt-pac` ([src/man/apt-pac.8](src/man/apt-pac.8))
- **Plain-text guide**: `/usr/share/doc/arch-wiki/text/apt-pac-usage.txt` ([docs/apt-pac-usage.txt](docs/apt-pac-usage.txt)), compatible with `arch-wiki-lite` under a non-conflicting filename
- **Project docs**: [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)

## License

MIT License - do whatever you want with it!

## Contributing

This is a casual project made with AI. Feel free to open issues or PRs if you want to improve it!
