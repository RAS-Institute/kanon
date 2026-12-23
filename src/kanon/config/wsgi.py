"""WSGI entry point: exposes `application` for the application server."""

import os

from django.core.wsgi import get_wsgi_application

# Selects the settings module only; every setting is read in kanon.config.env.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kanon.config.settings")

application = get_wsgi_application()
