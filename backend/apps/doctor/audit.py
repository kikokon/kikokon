"""Audit-Einträge der Konsole im bestehenden KIKokon-Systemlog."""

import logging

ACTOR = "doctor (Konsole)"


def record_admin_unlock():
    logging.getLogger("kikokon.api").info("[AUDIT] doctor_admin | Konto entsperrt")


def record_automation_change(action):
    logging.getLogger("kikokon.api").info(
        "[AUDIT] doctor_automation | action=%s | user=%s", action, ACTOR,
    )


def record_worker_change(action):
    logging.getLogger("kikokon.api").info(
        "[AUDIT] doctor_worker | action=%s | user=%s", action, ACTOR,
    )


def record_run_change(kind, run_id, action, target):
    logging.getLogger("kikokon.api").info(
        "[AUDIT] doctor_runs | kind=%s | run_id=%s | action=%s | target=%s | user=%s",
        kind, run_id, action, target, ACTOR,
    )


def record_lock_release(kind, lock_id, forced):
    logging.getLogger("kikokon.api").info(
        "[AUDIT] doctor_locks | kind=%s | lock_id=%s | action=release | forced=%s | user=%s",
        kind, lock_id, forced, ACTOR,
    )
