import os
import requests
import json
import time
from typing import Dict, Any, Optional
from config.outbound_http import credentialed_request
from apps.ai_assistant.models import PromptLog
from apps.ai_assistant.services import check_ai_execution_guard
from apps.ai_assistant.skills_registry import build_augmented_system_prompt


GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"


class GeminiAuditService:
    """
    Souveräne Prüfinstanz & Lead-Architekt über die kostenlose Google Gemini API.
    Führt Sicherheits- und Architektur-Audits durch und generiert Code-Vorschläge.
    """
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.getenv('GEMINI_API_KEY', '')
        self.model = os.getenv('GEMINI_MODEL', 'gemini-1.5-flash')
        # Google Generative Language REST Endpoint
        self.api_url = f"{GEMINI_API_BASE}/models/{self.model}:generateContent"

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
        Führt ein automatisiertes Sicherheits- und Architektur-Audit durch (Google Gemini).
        """
        guard = check_ai_execution_guard(task)
        if guard:
            status_code, guard_msg = guard
            return {
                "configured": self.is_configured(),
                "auditor": f"Google Gemini ({self.model})",
                "verdict": "BLOCKED",
                "risk_score": 1 if status_code == "HUMAN_RESERVED" else 5,
                "summary": guard_msg,
                "findings": [guard_msg],
                "recommendations": [],
                "raw_response": guard_msg,
                "status": status_code,
            }

        base_system_prompt = (
            "Du agierst als Google Gemini AI Lead-Architekt und unabhängiger Sicherheits-Auditor "
            "für KIKokon (Sovereign Lifecycle Platform). Dein Ziel ist das Vier-Augen-Prinzip. "
            "Untersuche den vorgelegten Code bzw. die Konfiguration strikt auf: "
            "1. Self-Destruction-Risiken (Kann dies den Boot-Prozess, Gunicorn oder Portainer crashen?) "
            "2. ARM64- und Raspberry-Pi-Kompatibilität "
            "3. SQLite-Datenbank- und Migrationssicherheit "
            "4. Endlosschleifen oder unkontrollierte Webhook-Kaskaden. "
            "Antworte strukturiert mit: \n"
            "VERDICT: [APPROVED | WARNING | BLOCKED]\n"
            "RISK_SCORE: [1-5] (1=harmlos, 5=kritisch/destruktiv)\n"
            "SUMMARY: [Kurze Zusammenfassung für den Entwickler auf Deutsch]\n"
            "RECOMMENDATIONS: [Konkrete Verbesserungsvorschläge falls nötig]"
        )

        project = getattr(task, 'project', None) if task else None
        thread = getattr(task, 'thread', None) if task else None
        required_skill = getattr(task, 'required_skill', 'verification-audit') if task else 'verification-audit'
        system_prompt = build_augmented_system_prompt(base_system_prompt, project=project, thread=thread, skill_id=required_skill)

        user_content = (
            f"Zu prüfende Komponente / Task: {target_name}\n"
            f"Kontext / Anforderung: {context_description or 'Allgemeines Review'}\n\n"
            f"Code / Konfiguration:\n```\n{code_content}\n```"
        )

        if not self.is_configured():
            return {
                "configured": False,
                "auditor": f"Google Gemini ({self.model} - Key fehlt)",
                "verdict": "WARNING",
                "risk_score": 2,
                "summary": "Google Gemini API-Key nicht konfiguriert. Audit wurde im passiven Simulations-Modus bestanden.",
                "findings": ["Hinterlege deinen kostenlosen GEMINI_API_KEY in den Systemeinstellungen oder Portainer."],
                "recommendations": ["Hinterlege deinen kostenlosen GEMINI_API_KEY in den Systemeinstellungen oder Portainer."],
                "raw_response": "Simulation: Kein GEMINI_API_KEY gesetzt.",
                "model": self.model,
                "duration_ms": 0,
            }

        start_time = time.time()
        try:
            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": f"{system_prompt}\n\n---\n\n{user_content}"}
                        ]
                    }
                ],
                "generationConfig": {
                    "temperature": 0.2,
                    "maxOutputTokens": 1024,
                }
            }

            resp = credentialed_request(
                requests.post,
                self.api_url,
                base_url=GEMINI_API_BASE,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.api_key,
                },
                timeout=30
            )

            duration_ms = int((time.time() - start_time) * 1000)

            if resp.status_code == 200:
                data = resp.json()
                text = ""
                candidates = data.get("candidates", [])
                if candidates and "content" in candidates[0]:
                    parts = candidates[0]["content"].get("parts", [])
                    if parts:
                        text = parts[0].get("text", "")

                parsed = self._parse_audit_response(text)
                parsed["configured"] = True
                parsed["auditor"] = f"Google Gemini ({self.model})"
                parsed["findings"] = parsed.get("recommendations", [])
                parsed["model"] = self.model
                parsed["duration_ms"] = duration_ms
                parsed["raw_response"] = text

                try:
                    PromptLog.objects.create(
                        model_name=self.model,
                        task=task,
                        prompt_purpose="CODE_REVIEW",
                        system_prompt=system_prompt,
                        user_prompt=user_content,
                        response_text=text,
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
                return parsed
            else:
                return {
                    "configured": True,
                    "auditor": f"Google Gemini ({self.model})",
                    "verdict": "WARNING",
                    "risk_score": 3,
                    "summary": f"Gemini API Fehler ({resp.status_code}): {resp.text[:200]}",
                    "findings": [],
                    "recommendations": [],
                    "raw_response": resp.text,
                    "model": self.model,
                    "duration_ms": int((time.time() - start_time) * 1000),
                }

        except Exception as exc:
            return {
                "configured": True,
                "auditor": f"Google Gemini ({self.model})",
                "verdict": "WARNING",
                "risk_score": 3,
                "summary": f"Audit-Aufruf fehlgeschlagen: {str(exc)}",
                "findings": [],
                "recommendations": [],
                "raw_response": str(exc),
                "model": self.model,
                "duration_ms": int((time.time() - start_time) * 1000),
            }

    def _parse_audit_response(self, text: str) -> Dict[str, Any]:
        verdict = "WARNING"
        risk_score = 3
        summary = text
        recommendations = []

        for line in text.splitlines():
            line_str = line.strip()
            if line_str.startswith("VERDICT:"):
                v = line_str.replace("VERDICT:", "").strip().upper()
                if "APPROVED" in v: verdict = "APPROVED"
                elif "BLOCKED" in v: verdict = "BLOCKED"
                else: verdict = "WARNING"
            elif line_str.startswith("RISK_SCORE:"):
                try:
                    risk_score = int(line_str.replace("RISK_SCORE:", "").strip()[:1])
                except: pass
            elif line_str.startswith("SUMMARY:"):
                summary = line_str.replace("SUMMARY:", "").strip()
            elif line_str.startswith("- ") or line_str.startswith("* "):
                recommendations.append(line_str.lstrip("-* ").strip())

        return {
            "verdict": verdict,
            "risk_score": risk_score,
            "summary": summary,
            "recommendations": recommendations,
        }
