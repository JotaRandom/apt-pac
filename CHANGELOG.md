# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **PKGBUILD security review** before building AUR packages:
  - Static analysis detecting dangerous patterns (`curl|sh`, `rm -rf /`, base64 obfuscation, `sudo` inside PKGBUILD, etc.).
  - Interactive prompt: **Y**es / **n**o / **e**dit / **v**iew full.
  - Configurable modes via `review_pkgbuild`: `ask` (default), `auto`, `never`.
  - Critical findings combined with `--noconfirm` abort the build for safety.
- **Configuration file diffs** (`config-diff` / `pacdiff`): colored unified diffs and interactive apt/dpkg-style prompts for `.pacnew`, `.pacsave`, and `.pacorig` files.
- **AUR VCS package updates**: upstream revision tracking for `-git`, `-svn`, `-hg`, `-bzr`, and `-darcs` packages with `--devel` / `--no-devel` flags and `[defaults] check_vcs_updates`.
- **AUR conflict detection, interactive resolver & parallel source prefetch**: detects queue/official/installed conflicts before building, offers interactive removal/skip/abort choices, and clones/updates distinct `PackageBase` repos concurrently prior to sequential review/build.
- **`provides` and `replaces` resolution**: checks official repos and AUR RPC v5 before reporting a package missing.
- **Cache-only `pkg=version` installs/downgrades**: installs matching versions from `/var/cache/pacman/pkg/` via `pacman -U`, listing available cached versions when missing.
- **`apt-mark` / `mark` alias**: supports `auto`, `manual`, read-only `showhold` (from `IgnorePkg`), Arch `IgnorePkg` guidance for `hold`/`unhold`, and formatted quick help.
- **APT pinning compatibility note**: recognizes `-t`, `--target-release`, and `--default-release` and explains `[repo]` order in `/etc/pacman.conf` and `repo/pkg` syntax.
- **History & analytics** (`history` / `log`): parses `/var/log/pacman.log` (table, glob filter, `-n`/`--limit`, `--stats`/`--analytics`), inspects command history (`--commands`), adds `[logging]` config (`enabled`, `log_file`, `pacman_log`), and `--no-log`.
- **Grouped `apt-pac aur` command**: SSH `vote`, `unvote`, `flag` (`-m`/`--comment`), and `unflag` via `aur@aur.archlinux.org` (configured under `[aur]`), plus `search`/`show`/`update`/`upgrade` `--aur` mirror aliases.
- **Local custom repositories** (`apt-pac repo`): `init`, `add`, `remove`, and `list` wrapping `repo-add`/`repo-remove` with `/etc/pacman.conf` `file://` snippet generation.
- **Emergency rollback** (`apt-pac rollback`): `status`, `list`, `create`, and `restore` integration for `snapper` and `timeshift` (configured via `[safeguards] snapshot_tool`).
- **PKGBUILD/`.SRCINFO` parse cache & compiler cache hints**: stat-fingerprinted `<cache_dir>/pkgbuild_cache.json` cache and `ccache`/`sccache` hints (`[performance] compiler_cache_hints`).
- **Usage wiki & packaging updates**: added `docs/USAGE.md`, plain-text `docs/apt-pac-usage.txt` (installed to `/usr/share/doc/arch-wiki/text/apt-pac-usage.txt`), expanded `optdepends` (`snapper`, `timeshift`, `openssh`, `ccache`, `sccache`), refreshed `README.md`, and expanded `src/man/apt-pac.8` + shell completions.
- **Offline test suite & i18n**: expanded to 338 offline tests at 99.76% coverage (`--cov-fail-under=99`, 15/16 modules at 100%) and 100% Spanish translation coverage (589 strings).
- Standard development dotfiles: `.pre-commit-config.yaml`, `.editorconfig`, `.vscode/extensions.json`, CI workflow, and community files (`CONTRIBUTING.md`, `CHANGELOG.md`, `SECURITY.md`).

### Fixed

- Progress bar overflowing the terminal width (`Progress(..., expand=True)`, explicit percentage `min_width=4`, and `CandyBar` `bar_width` honoring/clamping).
- Removed obsolete `pyalpm` `PKG_VALIDATION_*` handling.
- Isolated color/ANSI handling in tests so the suite passes reliably under `TERM=xterm-256color`.
- Escaped literal brackets in Rich markup across quick-help tables (`mark`, `aur`, `repo`, `rollback`).
- Crashes when simulating upgrades (`SystemExit` in build simulation).
- Issues with `makepkg` flag assertions in tests.

## [2026.01.28] - 2026-01-28

### Added

- Recursive AUR package installation and dependency resolution.
- Dedicated unit tests for recursive AUR builds and interactive upgrade flows.
- CI workflow configuration (initial setup).

## [2026.01.27] - 2026-01-27

### Refactored

- Reimplemented `search` and `show` commands using `pyalpm` for better performance.
- Improved console output coloring (removed bold yellow from indices).
- Enhanced 'Hit' and 'Get' messages with clearer AUR path separation.

## [2026.01.20] - 2026-01-20

### Added

- Dynamic multi-column output for `apt-pac list`.
- Rich formatting for package listings (version display, highlighting).
- Detailed AUR installation output (showing built files and source URLs).
- Cache cleaning functionality.
- Portuguese (pt_BR) translations.

### Fixed

- Removal warning and autoremove summary conflicts.
- Separate handling of official vs AUR dependencies in AUR install flow.

## [2026.01.18] - 2026-01-18

### Added

- `apt-pac news` command to fetch Arch Linux news.
- Initial i18n support (es, fr, pt_BR).
- Shell completions for Bash and Fish.
- Man page generation.

### Changed

- Standardized all list subcommands to use `pyalpm`.
- Enforced consistent output formatting (4-space indent) across all commands.

## [2026.01.17] - 2026-01-17

### Added

- Initial release of `apt-pac` (Version 2026.01.17).
- Native `pyalpm` integration for version comparison and search.
- APT-style shortened URLs in update output.

### Refactored

- Massive migration from subprocess calls to `pyalpm`.
- Removed visual dependency on `madison` and `pkgnames`.

## [2026.01.04] - 2026-01-04

### Added

- Core application structure and RPC caching.
- AUR source package management (clone/build).
- `build_user` configuration option.

## [2025.12.31] - 2025-12-31

### Started

- Initial project implementation.
- Core command mapping (APT -> Pacman).
- Basic UI with Rich.
