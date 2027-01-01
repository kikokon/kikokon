"""Die Zähler vor dem Fork anlegen, damit alle Gunicorn-Prozesse dieselben Werte sehen."""
from apps.doctor import api_errors


def on_starting(server):
    api_errors.counters = api_errors.new_counters()
