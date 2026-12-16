# AGENTS.md

1. Keep things clean and easy to understand. Prefer small, focused functions and clear names over clever abstractions or duplicated logic.
2. For reverse engineering work, use REA (the `reverse-engineer-anything` skill).
3. Update the docs whenever an API is added or changed, including recipe fields, CLI commands, engine behavior, and app features.
4. Releases are cut by pushing a `vX.Y.Z` tag after bumping `version` in `pyproject.toml` and `__version__` in `acpatches/__init__.py`; the `release` workflow builds, signs when a certificate is configured, zips and creates the GitHub release. Test a build without releasing via `gh workflow run release.yml --ref main` and `gh run watch` (the zip and checksum land as workflow artifacts).
5. When the user asks for a release changelog, write it to the GitHub release notes with `gh release edit vX.Y.Z --title ... --notes-file ...`. Match previous releases (`gh release view vX.Y.Z --json name,body` for recent tags): a `vX.Y.Z — short summary` title, the standard download link, sections for new patches, app changes and fixes, and the standard Notes about closing the game and the unsigned build. Base it on the commits and docs since the previous tag, and update the release notes in place; do not add a separate changelog file unless asked.
