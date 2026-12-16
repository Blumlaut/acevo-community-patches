# AGENTS.md

1. Keep things clean and easy to understand. Prefer small, focused functions and clear names over clever abstractions or duplicated logic.
2. For reverse engineering work, use REA (the `reverse-engineer-anything` skill).
3. Update the docs whenever an API is added or changed, including recipe fields, CLI commands, engine behavior, and app features.
4. Releases are cut by pushing a `vX.Y.Z` tag after bumping `version` in `pyproject.toml` and `__version__` in `acpatches/__init__.py`; the `release` workflow builds, signs when a certificate is configured, zips and creates the GitHub release. Test a build without releasing via `gh workflow run release.yml --ref main` and `gh run watch` (the zip and checksum land as workflow artifacts).
