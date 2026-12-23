import os
import requests
from typing import Dict, Any, Optional
from config.outbound_http import credentialed_request
from apps.ai_assistant.models import PromptLog
from apps.ai_assistant.services import check_ai_execution_guard
from apps.ai_assistant.skills_registry import build_augmented_system_prompt


ANTHROPIC_API_BASE = "https://api.anthropic.com/v1"


class ClaudeAuditService:
    """
    Unabhängige Prüfinstanz (Vier-Augen-Prinzip) über Claude Code / Anthropic API.
    Überprüft Code, YAML und System-Änderungen auf Self-Destruction-Risiken.
    """
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.getenv('ANTHROPIC_API_KEY', '')
        self.api_url = f"{ANTHROPIC_API_BASE}/messages"
        self.model = os.getenv('CLAUDE_AUDIT_MODEL', 'claude-3-5-sonnet-20241022')

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def audit_changes(
        self,
        target_name: str,
        code_content: str,
        context_description: str = "",
        task=None
    ) -> Dict[str, Any]:
        """
        Führt ein automatisiertes Sicherheits- und Architektur-Audit durch.
        """
        guard = check_ai_execution_guard(task)
        if guard:
            status_code, guard_msg = guard
            return {
                "configured": self.is_configured(),
                "auditor": "Claude Code",
                "verdict": "BLOCKED",
                "risk_score": 1 if status_code == "HUMAN_RESERVED" else 5,
                "summary": guard_msg,
                "findings": [guard_msg],
                "raw_response": guard_msg,
                "status": status_code,
            }

        base_system_prompt = (
            "Du agierst als Claude Code, die unabhängige Prüfinstanz und Sicherheits-Auditor "
            "für 'KIKokon (Sovereign AI Task & Lifecycle Hub)'. Dein Ziel ist das Vier-Augen-Prinzip. "
            "Untersuche den vorgelegten Code bzw. die Konfiguration strikt auf: "
            "1. Self-Destruction-Risiken (Kann dies den Boot-Prozess, Gunicorn oder Portainer crashen?) "
            "2. ARM64- und Raspberry-Pi-Kompatibilität "
            "3. SQLite-Datenbank- und Migrationssicherheit "
            "4. Endlosschleifen oder unkontrollierte Webhook-Kaskaden. "
            "Antworte strukturiert mit: \n"
            "VERDICT: [APPROVED | WARNING | BLOCKED]\n"
            "RISK_SCORE: [1 bis 5]\n"
            "BEURTEILUNG: [Kurze Zusammenfassung]\n"
            "EMPFOHLENE MASSNAHMEN: [Punkte]"
        )

        project = getattr(task, 'project', None) if task else None
        thread = getattr(task, 'thread', None) if task else None
        required_skill = getattr(task, 'required_skill', 'verification-audit') if task else 'verification-audit'
        system_prompt = build_augmented_system_prompt(base_system_prompt, project=project, thread=thread, skill_id=required_skill)

        user_prompt = f"Ziel-Komponente: {target_name}\n"
        if context_description:
            user_prompt += f"Kontext: {context_description}\n"
        user_prompt += f"Code / Konfiguration:\n```\n{code_content}\n```"

        if not self.is_configured():
            # Lokale heuristische Vorprüfung (ohne API-Key niemals APPROVED nach Vier-Augen-Prinzip)
            simulated_verdict = "WARNING"
            risk = 2
            findings = [
                "Kein LLM-API-Key konfiguriert: Nur statische Vorprüfung durchgeführt (Vier-Augen-Prinzip erfordert echtes LLM-Audit oder manuelles Peer-Review)."
            ]

            # Einfache Heuristik-Checks
            if "migrate" in code_content and "drop" in code_content.lower():
                simulated_verdict = "WARNING"
                risk = 3
                findings.append("Achtung: DROP-Anweisung in Migrationsnähe erkannt.")
            if "while True" in code_content and "sleep" not in code_content:
                simulated_verdict = "BLOCKED"
                risk = 5
                findings.append("Kritisch: Mögliche unendliche Blockade ohne Sleep gefunden.")

            return {
                "configured": False,
                "auditor": "Statische Offline-Heuristik (Kein LLM-Key konfiguriert)",
                "model": "offline-heuristic",
                "verdict": simulated_verdict,
                "risk_score": risk,
                "summary": "Offline-Vorprüfung durchgeführt (WARNING: Kein echtes LLM-Audit ohne API-Key).",
                "findings": findings,
                "raw_response": f"VERDICT: {simulated_verdict}\nRISK_SCORE: {risk}"
            }

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        body = {
            "model": self.model,
            "max_tokens": 1500,
            "system": system_prompt,
            "messages": [
                {"role": "user", "content": user_prompt}
            ]
        }

        try:
            resp = credentialed_request(
                requests.post, self.api_url, base_url=ANTHROPIC_API_BASE,
                headers=headers, json=body, timeout=30,
            )
            if resp.status_code == 200:
                data = resp.json()
                content = data["content"][0]["text"]

                # Fail-Closed: Standard ist WARNING, nur bei explizitem VERDICT: APPROVED genehmigt
                verdict = "WARNING"
                if "VERDICT: BLOCKED" in content:
                    verdict = "BLOCKED"
                elif "VERDICT: APPROVED" in content:
                    verdict = "APPROVED"

                try:
                    PromptLog.objects.create(
                        task=task,
                        model_name=f"claude-code ({self.model})",
                        prompt_purpose="CODE_REVIEW",
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        response_text=content,
                        duration_ms=int(resp.elapsed.total_seconds() * 1000)
                    )
                except Exception:
                    pass

                return {
                    "configured": True,
                    "auditor": f"Claude Code ({self.model})",
                    "model": self.model,
                    "verdict": verdict,
                    "risk_score": 1 if verdict == "APPROVED" else 3 if verdict == "WARNING" else 5,
                    "summary": content[:200] + "...",
                    "raw_response": content
                }
            else:
                return {
                    "configured": True,
                    "auditor": "Claude Code",
                    "verdict": "WARNING",
                    "error": f"Anthropic API Fehler {resp.status_code}: {resp.text}"
                }
        except Exception as e:
            return {
                "configured": True,
                "auditor": "Claude Code",
                "verdict": "WARNING",
                "error": f"Verbindungsfehler: {str(e)}"
            }
