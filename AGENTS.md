# Fovea

Developer setup, checks, test runtime, live tests, and release rules are in `CONTRIBUTING.md`.

## Compatibility before 1.0.0

Fovea is unreleased and has no version number yet. Before 1.0.0, Fovea carries zero machinery designed to support compatibility with sessions or state from older versions of Fovea: no legacy read fallbacks, cross-version locks, cleanup of old paths, or dual-path support for previous releases. Move files and formats outright and update their code and tests; keep only migrations an active milestone explicitly requires for a non-Fovea writer, such as dotfiles records.
