# apt-pac Usage Wiki

Practical workflows and examples for using **apt-pac**, an APT-style wrapper for `pacman` and the AUR on Arch Linux.

---

## Table of Contents

1. [Debian / Ubuntu Command Equivalents](#debian--ubuntu-command-equivalents)
2. [Daily System Upgrades & Selective Scopes](#daily-system-upgrades--selective-scopes)
3. [Installing Packages, Downgrades & Provides](#installing-packages-downgrades--provides)
4. [AUR & VCS Packages (`-git`, `-svn`, `-hg`)](#aur--vcs-packages--git--svn--hg)
5. [AUR SSH Actions (`vote`, `unvote`, `flag`, `unflag`)](#aur-ssh-actions-vote-unvote-flag-unflag)
6. [Interactive Conflict Resolver & Parallel Prefetch](#interactive-conflict-resolver--parallel-prefetch)
7. [Configuration Files (`.pacnew` / `.pacsave`)](#configuration-files-pacnew--pacsave)
8. [Marks, Holds (`IgnorePkg`) & Pinning Notes](#marks-holds-ignorepkg--pinning-notes)
9. [History, Analytics & Logging](#history-analytics--logging)
10. [Local Custom Repositories (`apt-pac repo`)](#local-custom-repositories-apt-pac-repo)
11. [Emergency Rollback & Snapshots (`apt-pac rollback`)](#emergency-rollback--snapshots-apt-pac-rollback)
12. [Compiler Caches (`ccache` / `sccache`) & PKGBUILD Cache](#compiler-caches-ccache--sccache--pkgbuild-cache)
13. [Configuration Hierarchy](#configuration-hierarchy)

---

## Debian / Ubuntu Command Equivalents

| Debian / Ubuntu (`apt`) | `apt-pac` | Underlying `pacman` / mechanism |
| --- | --- | --- |
| `apt update` | `apt-pac update` | `pacman -Sy` and `pacman -Fy` |
| `apt upgrade` / `full-upgrade` | `apt-pac upgrade` | `pacman -Syu` + AUR check |
| `apt install <pkg>` | `apt-pac install <pkg>` | `pacman -S` (or AUR build / `pacman -U`) |
| `apt install pkg=ver` | `apt-pac install pkg=ver` | Cache-only `pacman -U` from `/var/cache/pacman/pkg/` |
| `apt remove <pkg>` | `apt-pac remove <pkg>` | `pacman -R` |
| `apt purge <pkg>` | `apt-pac purge <pkg>` | `pacman -Rns` |
| `apt autoremove` | `apt-pac autoremove` | `pacman -Rns $(pacman -Qdtq)` |
| `apt search <term>` | `apt-pac search <term>` | Official + AUR search |
| `apt show <pkg>` | `apt-pac show <pkg>` | `pacman -Si` / `-Qi` / AUR RPC |
| `apt list --upgradable` | `apt-pac list --upgradable` | `pyalpm` sync DB comparison |
| `apt-mark auto\|manual\|showhold` | `apt-pac mark auto\|manual\|showhold` | `pacman -D --asdeps/--asexplicit` or `IgnorePkg` |
| `apt source <pkg>` | `apt-pac source <pkg>` | `pkgctl repo clone` (ABS) or AUR git clone |
| `apt build-dep <pkg>` | `apt-pac build-dep <pkg>` | Parses `.SRCINFO`/`PKGBUILD` `makedepends` |
| `apt clean` / `autoclean` | `apt-pac clean` / `autoclean` | `pacman -Scc` + source cache / keep last 3 |
| `apt-key add\|del\|list` | `apt-pac key add\|del\|list` | `pacman-key` |

---

## Daily System Upgrades & Selective Scopes

Arch Linux is a rolling-release distribution. Always update and upgrade the full system rather than performing partial upgrades:

```bash
sudo apt-pac update
sudo apt-pac upgrade
```

Selective flags when needed:

```bash
sudo apt-pac upgrade --official     # Skip AUR checks
sudo apt-pac upgrade --aur          # Skip official pacman -Syu, upgrade AUR only
sudo apt-pac upgrade --devel        # Force upstream revision checks on VCS packages
sudo apt-pac upgrade --no-devel     # Skip upstream revision checks on VCS packages
apt-pac upgrade --simulate          # Dry-run summary without modifying the system
```

Mirror aliases under `apt-pac aur` match `--aur`:

```bash
apt-pac aur search neovim
apt-pac aur show yay
apt-pac aur update
sudo apt-pac aur upgrade
```

---

## Installing Packages, Downgrades & Provides

Install from official repositories, the AUR, or a local package file:

```bash
sudo apt-pac install vim
sudo apt-pac install ./my-pkg-1.0.0-1-x86_64.pkg.tar.zst
```

Install or downgrade a cached version (`pkg=version`):

```bash
sudo apt-pac install mesa=24.3.0-1
```

Because Arch repositories only keep the latest release, `pkg=version` looks inside `/var/cache/pacman/pkg/` and installs the matching archive with `pacman -U`. If the requested version is missing, `apt-pac` prints the cached versions available locally.

If a package name is not found directly, `apt-pac` checks `provides` and `replaces` in both official repositories and AUR RPC v5 before reporting it missing.

---

## AUR & VCS Packages (`-git`, `-svn`, `-hg`)

`apt-pac` tracks installed VCS packages ending in `-git`, `-svn`, `-hg`, `-bzr`, or `-darcs` and compares upstream commits during upgrades. Set the default behavior in `config.toml`:

```toml
[defaults]
check_vcs_updates = true
```

Before building any AUR package, `apt-pac` runs static PKGBUILD security checks and respects `[safeguards] review_pkgbuild`:

- `"ask"` (default): show PKGBUILD and prompt before building.
- `"auto"`: prompt only when suspicious patterns are found.
- `"never"`: skip interactive review (not recommended).

---

## AUR SSH Actions (`vote`, `unvote`, `flag`, `unflag`)

Upload your SSH public key to your AUR account (<https://aur.archlinux.org>), then optionally configure `[aur]` in `~/.config/apt-pac/config.toml`:

```toml
[aur]
ssh_key = "~/.ssh/aur"
ssh_host = "aur.archlinux.org"
ssh_user = "aur"
```

Common actions (split packages resolve to their `PackageBase` automatically):

```bash
apt-pac aur vote yay paru
apt-pac aur unvote yay
apt-pac aur flag some-pkg "Upstream released 2.0.0"
apt-pac aur flag some-pkg -m "Upstream released 2.0.0"
apt-pac aur unflag some-pkg
```

---

## Interactive Conflict Resolver & Parallel Prefetch

When installing or upgrading multiple AUR packages:

1. Distinct `PackageBase` git repositories are cloned/updated **concurrently** (`git clone` / `git pull`) to speed up fetching.
2. Security review and `makepkg` builds still run **sequentially** for safety and clean output.
3. If conflicts are detected between queued AUR packages, official packages, or installed packages during an interactive upgrade (without `-y`), `apt-pac` offers choices to keep/skip conflicting items (including transitive dependents) or abort.

---

## Configuration Files (`.pacnew` / `.pacsave`)

Review, diff, and merge configuration files left behind by pacman upgrades:

```bash
apt-pac config-diff --list    # List pending .pacnew/.pacsave/.pacorig files
apt-pac config-diff --diff    # Print colored unified diffs without prompting
sudo apt-pac config-diff      # Interactive apt/dpkg-style conffile prompt
```

`pacdiff` is available as an alias for `config-diff`.

---

## Marks, Holds (`IgnorePkg`) & Pinning Notes

Change install reasons or inspect `IgnorePkg` entries:

```bash
apt-pac mark --help
sudo apt-pac mark auto python-pytest
sudo apt-pac mark manual neovim
apt-pac mark showhold         # Read-only; reads IgnorePkg from /etc/pacman.conf
apt-pac mark hold mesa        # Shows Arch IgnorePkg guidance (no native hold flag)
```

`apt-pac` also recognizes APT pinning flags (`-t`, `--target-release`, `--default-release`) and prints a short note explaining that Arch Linux prioritizes repositories by `[repo]` section order in `/etc/pacman.conf` and supports explicit `repo/package` syntax (e.g. `apt-pac install extra/vim`).

---

## History, Analytics & Logging

Inspect ALPM transactions from `/var/log/pacman.log` or the `apt-pac` command history log:

```bash
apt-pac history                      # Last 20 transactions from /var/log/pacman.log
apt-pac history -n 50 'linux*'       # Filter by glob pattern and limit rows
apt-pac history --stats              # Action counts, top changed packages, active dates
apt-pac history --commands           # Read apt-pac's own history.log
apt-pac --no-log search vim          # Skip logging for a single invocation
```

Logging settings live in `config.toml`:

```toml
[logging]
enabled = true
log_file = ""                        # Empty = auto-detect
pacman_log = "/var/log/pacman.log"
```

---

## Local Custom Repositories (`apt-pac repo`)

Manage personal or LAN pacman repositories backed by `repo-add` / `repo-remove`:

```bash
apt-pac repo init ~/myrepo myrepo
apt-pac repo add ~/myrepo myrepo ./foo-1.0-1-x86_64.pkg.tar.zst
apt-pac repo list ~/myrepo myrepo
apt-pac repo remove ~/myrepo myrepo foo
```

`init` prints a ready-to-paste `/etc/pacman.conf` snippet:

```ini
[myrepo]
SigLevel = Optional TrustAll
Server = file:///home/user/myrepo
```

Use `--simulate` (`-s`) to preview the underlying `repo-add`/`repo-remove` command.

---

## Emergency Rollback & Snapshots (`apt-pac rollback`)

Integrate with `snapper` or `timeshift` before risky updates or system changes:

```bash
apt-pac rollback status
apt-pac rollback list
apt-pac rollback create "before kernel upgrade"
apt-pac rollback restore 42
```

Choose a specific backend (or disable detection) in `config.toml`:

```toml
[safeguards]
snapshot_tool = "auto"   # auto | snapper | timeshift | none
```

After a restore, reboot the system to activate the rolled-back snapshot.

---

## Compiler Caches (`ccache` / `sccache`) & PKGBUILD Cache

- **PKGBUILD parse cache:** `parse_pkgbuild_makedepends` and `parse_pkgbuild_info` store parsed `.SRCINFO`/`PKGBUILD` metadata in `<cache_dir>/pkgbuild_cache.json` fingerprinted by file modification time and size (`[st_mtime_ns, st_size]`), avoiding repeated parsing on unchanged sources.
- **Compiler cache hints:** When building C/C++ or Rust AUR packages without `ccache`/`sccache` configured, `apt-pac` displays a concise setup hint. Disable via:

```toml
[performance]
compiler_cache_hints = false
```

---

## Configuration Hierarchy

1. **Built-in defaults** in `src/apt_pac/config.py`.
2. **Global system config:** `/etc/apt-pac/config.toml`.
3. **User config:** `$XDG_CONFIG_HOME/apt-pac/config.toml` (typically `~/.config/apt-pac/config.toml`), auto-created on first run.

Run `man 8 apt-pac` for the full command and option reference.
