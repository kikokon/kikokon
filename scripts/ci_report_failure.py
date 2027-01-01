#!/usr/bin/env python3
"""Meldet einen gescheiterten CI-Job samt Log-Ende an KIKokon, damit Automatiklauf und KI die Ursache kennen.

Aufruf im letzten Schritt eines Jobs, nur bei Fehlern (if: failure()):
    python3 scripts/ci_report_failure.py --job "Name des Jobs wie im Workflow"

Umgebung: KIKOKON_API_URL (z. B. https://kikokon.example.org/api/v1), WEBHOOK_SECRET, GITHUB_REPOSITORY,
CI_HEAD_SHA (Stand des Pull-Requests, sonst GITHUB_SHA), CI_PR_NUMBER und CI_RUN_URL (optional).
Das Ergebnis des Jobs bleibt unberührt: Das Skript endet immer mit 0. Es braucht nur die Standardbibliothek.
"""
import argparse
import json
import os
import re
import sys
import urllib.request

MAX_LOG_BYTES = 300_000
SECRET_NAME_RE = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|CREDENTIAL", re.IGNORECASE)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):  # Das Secret geht nur an die eingestellte Adresse
        return None


def read_log(path, env):
    """Ende der Logdatei ohne die Werte geheimer Umgebungsvariablen."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - MAX_LOG_BYTES))
        text = fh.read().decode("utf-8", "replace")
    values = {v.strip() for k, v in env.items() if SECRET_NAME_RE.search(k) and len(v.strip()) >= 6}
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, "***")
    return text


def report(job, log_path, env):
    base = env.get("KIKOKON_API_URL", "").strip().rstrip("/")
    secret = env.get("WEBHOOK_SECRET", "").strip()
    if not base or not secret:
        return "KIKOKON_API_URL oder WEBHOOK_SECRET fehlt"
    if not re.match(r"https?://", base):
        return "KIKOKON_API_URL ist keine http(s)-Adresse"
    pr_number = env.get("CI_PR_NUMBER", "").strip()
    payload = {
        "repository": env.get("GITHUB_REPOSITORY", ""),
        "commit_sha": env.get("CI_HEAD_SHA", "").strip() or env.get("GITHUB_SHA", ""),
        "pr_number": int(pr_number) if pr_number.isdigit() else None,
        "job": job,
        "run_url": env.get("CI_RUN_URL", ""),
        "log": read_log(log_path, env),
    }
    request = urllib.request.Request(
        f"{base}/cicd/job-failure", data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "X-Webhook-Secret": secret},
    )
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as response:
        response.read(1000)
    return ""


def main(argv=None):
    parser = argparse.ArgumentParser(description="Gescheiterten CI-Job an KIKokon melden")
    parser.add_argument("--job", required=True)
    parser.add_argument("--log", default=os.environ.get("CI_JOB_LOG") or "/tmp/ci-job.log")
    args = parser.parse_args(argv)
    try:
        problem = report(args.job, args.log, dict(os.environ))
    except Exception as exc:  # Die Meldung ist Zusatzinformation und darf den Job nie beeinflussen
        problem = f"{type(exc).__name__}: {exc}"
    print(f"Meldung an KIKokon übersprungen: {problem}" if problem else "Fehler an KIKokon gemeldet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
