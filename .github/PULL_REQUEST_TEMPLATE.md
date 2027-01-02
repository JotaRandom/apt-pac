## Description

Please include a summary of the change and which issue is fixed.

## Type of change

- [ ] Bug fix (non-breaking change which fixes an issue)
- [ ] New feature (non-breaking change which adds functionality)
- [ ] Breaking change (fix or feature that would cause existing functionality to not work as expected)
- [ ] Documentation / packaging / maintenance

## Checklist

- [ ] I have performed a self-review of my own code
- [ ] I have run `pre-commit run --all-files`
- [ ] I have run `TERM=xterm-256color PYTHONPATH=src python3 tests/run_tests.py` (338+ tests, ≥99% coverage)
- [ ] I have updated `locales/es.po` if user-facing strings changed (and did not commit `locales/*.mo`)
- [ ] I have updated `src/man/apt-pac.8`, `docs/USAGE.md`, and shell completions if CLI commands/flags changed
