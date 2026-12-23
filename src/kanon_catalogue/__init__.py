"""The catalogue file format, its validator and hashing.

Pure Python: this package must not import Django or `kanon`, so that the server and the
`kanon` CLI can share it. An import-linter contract in pyproject.toml enforces this.
"""
