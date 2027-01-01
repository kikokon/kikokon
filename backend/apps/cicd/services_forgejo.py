"""Weiterleitung: Der Code liegt seit TW-668 in `apps/git_server/forgejo/webhooks.py`.

Der alte Pfad ist dasselbe Modul. Damit wirken Importe und Test-Patches wie bisher.
"""
import sys

from apps.git_server.forgejo import webhooks

sys.modules[__name__] = webhooks
