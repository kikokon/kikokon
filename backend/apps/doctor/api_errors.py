"""Anteil der HTTP-5xx-Antworten in den letzten fünf Minuten, ohne Health-Abfragen."""
from multiprocessing import Array
from time import monotonic

WINDOW = 300


def new_counters():
    # Ein Ringpuffer mit Zeitstempel, Antworten und Fehlern je Sekunde.
    try:
        return Array("q", WINDOW * 3)
    except (OSError, ImportError):
        # Ohne Prozess-Semaphoren bleibt die Quote unbekannt.
        return None


counters = new_counters()


def record(status_code):
    if counters is None:
        return
    second = int(monotonic())
    offset = (second % WINDOW) * 3
    lock = counters.get_lock()
    if not lock.acquire(timeout=0.05):
        return
    try:
        if counters[offset] != second:
            counters[offset:offset + 3] = [second, 0, 0]
        counters[offset + 1] += 1
        counters[offset + 2] += 500 <= status_code < 600
    finally:
        lock.release()


def rate():
    if counters is None:
        return None
    cutoff = int(monotonic()) - WINDOW
    lock = counters.get_lock()
    if not lock.acquire(timeout=0.05):
        return None
    try:
        snapshot = counters[:]
    finally:
        lock.release()
    total = errors = 0
    for offset in range(0, len(snapshot), 3):
        if snapshot[offset] > cutoff:
            total += snapshot[offset + 1]
            errors += snapshot[offset + 2]
    return errors / total if total else None
