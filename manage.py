#!/usr/bin/env python
"""Django's command-line utility for Kanon."""

import os
import sys

from django.core.management import execute_from_command_line


def main() -> None:
    """Run a management command with Kanon's settings module."""
    # Selects the settings module only; every setting is read in kanon.config.env.
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kanon.config.settings")
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
