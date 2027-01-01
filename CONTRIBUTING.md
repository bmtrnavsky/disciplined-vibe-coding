# Contributing

Thanks for helping improve Disciplined Vibe Coding.

## Questions and ideas

Use [GitHub Discussions](https://github.com/bmtrnavsky/disciplined-vibe-coding/discussions) for setup questions, ideas, and show-and-tell. Keep Issues for bugs and concrete feature requests.

## Issues

Use the issue templates. For a bug, include the version or commit, OS, what you ran, what happened, and what you expected. Remove tokens, credentials, and private file contents.

For security problems, do not open a public issue. Use the repository's Security tab as described in SECURITY.md.

## Pull requests

Keep changes small and focused. Describe the problem and the behavior after the change. Add or update tests for behavior changes, and run both suites before opening the PR. The first line installs the test-only packages:

```bash
python -m pip install -r tests/requirements-test.txt
python tests/dvc_behavioural.py
bash scripts/selfcheck.sh
```

By contributing, you agree your contribution is licensed under the repository's MIT license.
