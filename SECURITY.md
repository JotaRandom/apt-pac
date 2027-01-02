# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 2027.x  | :white_check_mark: |
| 2026.x  | :white_check_mark: |
| < 2026  | :x:                |

## Built-in Safeguards

Because `apt-pac` wraps `pacman` and `makepkg` (often with elevated privileges), it includes several safety mechanisms:

- **PKGBUILD security review**: static analysis for dangerous patterns with interactive prompts before building AUR packages (`[safeguards] review_pkgbuild = "ask"` by default).
- **Privilege dropping**: AUR builds run as `SUDO_USER` (or configured `[tools] build_user`) rather than `root`.
- **Mass-removal & protected-package checks**: warns or requires extra confirmation before removing critical or large sets of packages.
- **Partial-upgrade warnings**: alerts you when installing/removing packages while full system updates are pending.

## Reporting a Vulnerability

**USE AT YOUR OWN RISK.** This tool is an experimental wrapper around `pacman` and `makepkg`; bugs could theoretically damage your system.

If you discover a security issue, please report it via GitHub Security Advisories or open a GitHub Issue tagged with **Security** at <https://github.com/JotaRandom/apt-pac/issues> with reproduction steps and the output of `apt-pac --version full`.
