#!/usr/bin/env python3
"""Attrappe für Claude Code: Aufrufform und Ereignisse wie beobachtet bei Version 2.1.352, ohne Modell und ohne Netz."""
import json
import os
import subprocess
import sys
import time

args = sys.argv[1:]
if args == ["--version"]:
    print("0.0.0 (Claude Code)")
    sys.exit()

prompt = sys.stdin.read()
own = dict(os.environ)
os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None)  # Auch das Original gibt die Anmeldung nicht an Befehle weiter.


def event(kind, **data):
    print(json.dumps({"type": kind, **data}), flush=True)


def say(text, model="claude-attrappe-1", **data):
    event("assistant", message={"model": model, "content": [{"type": "text", "text": text}]}, parent_tool_use_id=None, **data)


def end(text, error=False, **data):
    # Hauptmodell und ein kleines für Nebenaufgaben
    usage = {} if error else {
        "claude-attrappe-1": {"inputTokens": 10, "outputTokens": 200, "cacheReadInputTokens": 3000, "cacheCreationInputTokens": 400, "costUSD": 0.1},
        "claude-klein": {"inputTokens": 5, "outputTokens": 6, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0, "costUSD": 0.01}}
    event("result", subtype="success", is_error=error, result=text, modelUsage=usage, **data)
    sys.exit(1 if error else 0)


event("system", subtype="init", model="claude-attrappe-1")
answer = "Fertig."
for line in prompt.splitlines():
    word, _, rest = line.partition(" ")
    if word == "BEFEHL":
        subprocess.run(rest, shell=True)
    elif word == "WARTE":
        time.sleep(float(rest))
    elif word == "SAGE":
        say(rest)
    elif word == "UNTERAGENT":
        event("assistant", message={"model": "claude-attrappe-1", "content": [{"type": "text", "text": rest}]}, parent_tool_use_id="t0")
    elif word == "GESPERRT":
        event("assistant", message={"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": rest}}]}, parent_tool_use_id=None)
        event("system", subtype="permission_denied", tool_name="Bash", tool_use_id="t1", message="Permission to use Bash has been denied.")
    elif word == "FEHLT":  # Werkzeug, das dieser Lauf nicht hat
        tool, _, url = rest.partition(" ")
        event("assistant", message={"content": [{"type": "tool_use", "id": "t2", "name": tool, "input": {"url": url}}]}, parent_tool_use_id=None)
        text = f"<tool_use_error>Error: No such tool available: {tool}. {tool} is disabled for this session, in subagents as well as here.</tool_use_error>"
        event("user", message={"role": "user", "content": [{"type": "tool_result", "content": text, "is_error": True, "tool_use_id": "t2"}]})
    elif word == "LIMIT":
        event("rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": int(time.time() + float(rest)), "rateLimitType": "seven_day"})
        text = "You've hit your weekly limit · resets Dec 31, 3pm (UTC)"
        say(text, model="<synthetic>", error="rate_limit")
        end(text, error=True, api_error_status=429, api_error="usage_limit_reached")
    elif word == "UEBERLASTET":
        event("system", subtype="api_retry", attempt=3, max_retries=10, error_status=529, error="overloaded")
    elif word == "FEHLER":
        end(rest, error=True)
    elif word == "ZEIGE":
        answer = json.dumps({"aufruf": args, "umgebung": own, "prompt": prompt})
say(answer)
end(answer)
