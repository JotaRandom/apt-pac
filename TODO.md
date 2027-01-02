# apt-pac TODO & Roadmap

## Recently Completed ✅

- [x] **Internationalization (i18n)**:
    - Complete gettext implementation with `_()` wrappers across all modules.
    - Automated `.pot` template generation via `scripts/update-translations.sh`.
    - 100% string coverage including help texts, errors, and status messages.

- [x] **Output Standardization**:
    - Unified message prefixes: `E:` (Red/Error), `W:` (Yellow/Warning), `N:` (Magenta/Note).
    - Consistent "Reading package lists... Done" status blocks.
    - Fixed specific "WARNING:" and "Abort" message inconsistencies.

- [x] **AUR Build System Fixes**:
    - Visible `makepkg` output for better debugging.
    - Correct working directory preservation for `makepkg`.
    - Fixed permissions issues when running as root (dropping to `SUDO_USER` or configured build user).

- [x] **Easter Eggs & Polish**:
    - Improved `apt moo` with a cute furry cow.
    - Added `apt pacman` with Unicode animation.
    - "Did you mean?" suggestions for typos.

- [x] **Dependency Cycle Detection**: 
    - Implementation: 3-color DFS algorithm to detect circular dependencies in AUR packages.
    - Provides clear error messages with full cycle path.

- [x] **Split Package Support**:
    - Detects packages with same `PackageBase`, builds only once, and handles sub-packages correctly.

- [x] **Automatic + Interactive PKGBUILD Review**:
    - Static analysis for dangerous patterns (curl|sh, rm -rf /, base64 obfuscation, sudo inside PKGBUILD, etc.).
    - Interactive prompt: Yes / No / Edit / View full.
    - Modes: `ask` (default), `auto` (only on findings), `never`.
    - Critical findings + `--noconfirm` → abort for safety.

## Critical Features (To Match Full APT/Helper Experience)

- [x] **AUR Upgrades (`apt upgrade`)**: 
    - Checks official packages via `pacman -Syu` and then checks AUR updates via RPC.

- [x] **APT Repositories (`add-apt-repository`)**:
    - Shows educational guide for `pacman.conf` and offers to launch `$EDITOR`.
    - Includes examples for Chaotic AUR and generic repos.

- [x] **Source Management (`apt source`, `apt build-dep`) for AUR**:
    - `apt source` tries ABS first, then falls back to AUR.
    - `apt build-dep` installs dependencies required for building.

- [x] **Cache Maintenance**:
    - `apt clean` cleans both pacman cache and apt-pac sources.

## Enhancements

- [x] **Smart Provider Selection**:
    - Removed forceful `--noconfirm` from `makepkg` to allow provider selection.

- [x] **GPG Key Import**:
    - Automatically detects PGP errors and attempts to import keys via `gpg --recv-keys`.

- [x] **Performance**:
    - [x] Parallel download simulation.
    - [x] Aggressive RPC result caching.

## Advanced Features
- [x] **Dependency Graphs**: `apt depends` / `apt rdepends` with pactree integration
- [x] **GraphViz Export**: `apt dotty` generates visual dependency graphs
- [x] **Package Statistics**: `apt stats` shows system package analytics
- [x] **Version Policy**: `apt policy` displays installed vs candidate versions
- [x] **Download-Only Mode**: `--download-only` flag for package caching
- [x] **Automatic PKGBUILD Review**: Security prompts before building
- [x] **AUR Voting**: `apt-pac aur vote|unvote <pkg>...` via official `aurweb` SSH interface (`aur@aur.archlinux.org`, configurable via `[aur]` in `config.toml`), plus `apt-pac aur search|show|update|upgrade` mirrors
- [x] **Local Repository**: `apt-pac repo init|add|remove|list <dir> <name>` wraps `repo-add`/`repo-remove`, prints the `/etc/pacman.conf` `file://` snippet, and reads `.db.tar.gz`/`.db` tarballs
- [x] **Change Analytics**: `apt-pac history` / `log` parses `/var/log/pacman.log` (table, glob filter, `-n/--limit`, `--stats/--analytics`) and `--commands` reads `history.log` (with `[logging]` config & `--no-log`)

## Planned Features

### AUR Enhancements
- [x] **Conflict Detection**: Detect conflicts between AUR packages (and with official/installed packages) before building
- [x] **Provides/Replaces Handling**: Check provides and replaces lists (official repos + AUR RPC v5) before declaring "not found"
- [x] **PKGBUILD Review Prompts**: Security-focused review before building untrusted code
- [x] **VCS Package Updates**: Smart version checking for `-git`, `-svn`, `-hg`, `-bzr`, `-darcs` packages
- [x] **Out-of-date Flagging**: `apt-pac aur flag <pkg> <comment>` / `unflag <pkg>...` via official `aurweb` SSH interface (`-m`/`--comment`, automatic `PackageBase` resolution)

### Package Management
- [x] **Downgrade Support**: `apt install package=version` syntax (cache-only for Arch rolling-release safety, with downgrade warnings and cached version listing)
- [x] **Hold/Unhold Packages**: `apt-mark` (and `mark` alias, with `-h`/`--help` quick help) supports `auto`/`manual` (`-D --asdeps`/`--asexplicit`), read-only `showhold` via `IgnorePkg`, and Arch `IgnorePkg` guidance for `hold`/`unhold` (pacman has no native hold flag)
- [x] **Package Pinning**: Recognizes `-t` / `--target-release` / `--default-release` and prints a short note explaining Arch's `[repo]` order in `/etc/pacman.conf` and `repo/pkg` syntax
- [x] **Emergency Rollback**: `apt-pac rollback status|list|create|restore` integrates `snapper`/`timeshift` (configured via `[safeguards] snapshot_tool` in `config.toml`)
- [x] **Orphan Detection**: `apt autoremove` removes orphaned dependencies

### Output & UI
- [x] **Progress Bars**: Simulated download progress
- [x] **Parallel AUR Source Downloads**: Download/update multiple AUR PKGBUILD git repositories concurrently (`git clone`/`git pull` across distinct `PackageBase` directories) before running sequential review/build
- [x] **Config File Diffs**: Colored diff and interactive apt-get/dpkg-style conffile review for `.pacnew`/`.pacsave`/`.pacorig` files
- [x] **Interactive Resolver**: When AUR conflicts arise interactively, offers choices to remove/skip conflicting packages (including transitive dependents) or abort

### Performance
- [x] **PKGBUILD Cache**: `<cache_dir>/pkgbuild_cache.json` caches parsed `.SRCINFO`/`PKGBUILD` `makedepends` and info fingerprinted by `[st_mtime_ns, st_size]`
- [x] **ccache/sccache Hints**: Suggest compiler cache for frequent C/C++ and Rust AUR rebuilds (inspects `makepkg.conf` / `RUSTC_WRAPPER`, configurable via `compiler_cache_hints`)

## Documentation & Refactoring
- [x] **Man Pages**: Comprehensive documentation for all commands
- [x] **Completion Scripts**: Bash/Zsh/Fish auto-completion
- [x] **Test Coverage**: Comprehensive offline unit & integration test suite (337 tests, 99.76% coverage, `--cov-fail-under=99`, 15/16 modules at 100%, real git/PTY tests)
- [x] **Usage Wiki**: Comprehensive guide in `docs/USAGE.md`, plain-text `docs/apt-pac-usage.txt` (installed to `/usr/share/doc/arch-wiki/text/apt-pac-usage.txt`), and expanded `src/man/apt-pac.8`
