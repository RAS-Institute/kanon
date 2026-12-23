"""Kanon: maps an organisation's documents to the requirements of EU cybersecurity law."""

from importlib.metadata import version

# `project.version` in pyproject.toml, the one place that states it, as the installed package
# carries it.
__version__ = version("kanon")
