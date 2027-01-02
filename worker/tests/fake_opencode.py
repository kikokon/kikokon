#!/usr/bin/env python3
"""Attrappe für OpenCode: gleiche Aufrufform und Ausgabe, aber ohne Modell und ohne Netz."""
import base64
import json
import os
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

args = sys.argv[1:]
if args == ["--version"]:
    print("opencode v0.0.0-attrappe")
    sys.exit()

prompt = sys.stdin.read()


def event(kind, **data):
    print(json.dumps({"type": kind, "timestamp": int(time.time() * 1000), **data}), flush=True)


event("step_start", part={"type": "step-start"})
for line in prompt.splitlines():
    word, _, rest = line.partition(" ")
    if word == "SCHREIBE":
        with open(rest, "w", encoding="utf-8") as fh:
            fh.write("von der Attrappe\n")
    elif word == "BEFEHL":
        subprocess.run(rest, shell=True)
    elif word == "WARTE":
        time.sleep(float(rest))
    elif word == "GESPERRT":
        event("tool_use", part={"type": "tool", "tool": "shell", "state": {
            "status": "error", "input": {"command": rest}, "error": "Blocked by configuration policy"}})
    elif word == "WEBGESPERRT":
        event("tool_use", part={"type": "tool", "tool": "webfetch", "state": {
            "status": "error", "input": {"url": rest}, "error": "Blocked by configuration policy"}})
    elif word == "FEHLER":
        event("error", error={"name": "UnknownError", "data": {"message": rest}})
        sys.exit(1)
    elif word == "ROH":  # Anfrage Byte für Byte, Antwort als Base64
        provider = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])["providers"]["attrappe"]["settings"]
        request = Request(provider["baseURL"] + "/chat/completions", data=base64.b64decode(rest),
                          headers={"Authorization": "Bearer " + provider["apiKey"]})
        with urlopen(request, timeout=20) as answer:
            event("text", part={"type": "text", "text": base64.b64encode(answer.read()).decode()})
    elif word == "MODELL":  # Anfrage an den Vermittler, wie OpenCode sie stellt
        provider = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])["providers"]["attrappe"]["settings"]
        path, model, text = rest.split(" ", 2)
        request = Request(provider["baseURL"] + path, headers={"Authorization": "Bearer " + provider["apiKey"]},
                          data=json.dumps({"model": model, "messages": [{"role": "user", "content": text}]}).encode())
        try:
            with urlopen(request, timeout=20) as answer:
                times = [(time.time(), line.decode().strip()) for line in answer if line.strip()]
            result = [answer.status, [line for _, line in times], times[-1][0] - times[0][0] > 0.2]
        except HTTPError as error:
            result = [error.code, error.read().decode(), False]
        event("text", part={"type": "text", "text": json.dumps(result)})
    elif word == "SCHRITT":
        event("step_finish", part={"type": "step-finish", "reason": "tool-calls", "tokens": json.loads(rest)})
    elif word == "STUMM":
        sys.exit()
    elif word == "ZEIGE":
        value = {
            "aufruf": args, "cwd": os.getcwd(), "umgebung": sorted(os.environ),
            "konfiguration": json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT", "{}")), "prompt": prompt,
        }
        event("text", part={"type": "text", "text": json.dumps(value)})
event("text", part={"type": "text", "text": "Fertig."})
event("step_finish", part={"type": "step-finish", "reason": "stop"})
