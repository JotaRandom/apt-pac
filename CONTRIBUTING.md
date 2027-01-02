# Contributing to apt-pac

First off, thanks for taking the time to contribute! 🎉

## How do I contribute?

Since this project is a fun experiment (and partially AI-generated), we don't have super strict rules, but here are some guidelines to keep things smooth:

### 1. Reporting Bugs

- Check if the issue has already been reported.
- Open a new issue with a clear title and description.
- Include your Arch-based distribution (e.g., Arch Linux, CachyOS, Manjaro, EndeavourOS).
- Run `apt-pac --version full` and include the output.

### 2. Suggesting Enhancements

- Have an idea? Open an issue to discuss it first!
- We generally want to avoid scope creep—this tool is meant to be a *simple* wrapper.

### 3. Pull Requests

- Fork the repo and create your branch from `main`.
- **Code Style**: We use `black`, `isort`, and `ruff`. Please run `pre-commit run --all-files` before submitting.
- **Tests**: Add offline unit tests in `tests/`. Total coverage must remain at least **99%** (`--cov-fail-under=99`).
- **Docs & Completions**: When adding or changing CLI commands/flags, update `src/man/apt-pac.8`, `docs/USAGE.md`, and the shell completions under `src/completions/`.
- **Translations**: When changing user-facing strings wrapped in `_()`, run `bash scripts/update-translations.sh`, update `locales/es.po` (keep 0 fuzzy / 0 untranslated), and do **not** commit compiled `locales/*.mo` files.
- **AI Usage**: If you use AI to write code, that's totally fine! Just make sure you verify it works. 😉

## Development Setup

1. Clone the repo:

    ```bash
    git clone https://github.com/JotaRandom/apt-pac.git
    cd apt-pac
    ```

2. Install development dependencies:

    ```bash
    # Install the package in editable mode with dev tools
    pip install -e .[dev]
    ```

3. Install git hooks (for code style):

    ```bash
    pre-commit install
    ```

4. Run tests:

    ```bash
    TERM=xterm-256color PYTHONPATH=src python3 tests/run_tests.py
    ```

5. Check PKGBUILD syntax:

    ```bash
    bash -n PKGBUILD-STABLE PKGBUILD-GIT
    ```

6. Build the package (generates wheel in `dist/`):

    ```bash
    python3 -m build
    ```

Thanks! 🚀
