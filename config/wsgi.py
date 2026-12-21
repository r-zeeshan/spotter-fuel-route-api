"""
WSGI config for config project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

application = get_wsgi_application()

# Load the station index at boot so the first request after a deploy or wake-up is fast.
from contextlib import suppress  # noqa: E402

from django.db import DatabaseError  # noqa: E402

from fuel.services.stations import get_index  # noqa: E402

with suppress(DatabaseError):  # not migrated yet: the index loads on first use instead
    get_index()
