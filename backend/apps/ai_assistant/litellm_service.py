"""
LiteLLM Integration Service for KIKokon Enterprise.
Acts as a standardized client for the corporate LiteLLM Proxy Gateway.

Supports:
- Virtual user keys / Team keys
- Guardrails & Policy compliance tracking (Bedrock, Azure, Google, local vLLM/Ollama)
- Automatic fallback & model routing
"""

import os
import logging
import time
import requests
from apps.ai_assistant import maintenance
from apps.system_settings.credential_targets import approved_target, default_target
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)


class LiteLLMService:
    def __init__(self, user_token: Optional[str] = None):
        base_url = default_target("litellm_base_url")
        approvals = {}
        default_model = os.getenv("LITELLM_DEFAULT_MODEL") or "bedrock/anthropic.claude-3-5-sonnet"
        audit_model = os.getenv("LITELLM_AUDIT_MODEL") or default_model
        try:
            from apps.system_settings.models import SystemSettings
            cfg = SystemSettings.get_solo()
            base_url = cfg.litellm_base_url or base_url
            approvals = cfg.approved_credential_targets
            default_model = cfg.litellm_default_model or default_model
            audit_model = cfg.litellm_audit_model or audit_model
        except Exception:
            pass
        # LiteLLM Proxy Base URL (OpenAI compatible endpoint, e.g. https://litellm.company.internal/v1)
        self.base_url = base_url.rstrip("/")
        # User-specific token or corporate master key / service account key
        self.destination_approved = approved_target("litellm_base_url", self.base_url, approvals)
        self.api_key = (user_token or os.getenv("LITELLM_API_KEY", "")) if self.destination_approved else ""
        # Default enterprise model (e.g. bedrock/anthropic.claude-3-5-sonnet, azure/gpt-4o, local/mistral-large)
        self.default_model = default_model
        self.audit_model = audit_model

    def is_configured(self) -> bool:
        return bool(self.api_key) and bool(self.base_url)

    def list_models(self) -> Dict[str, Any]:
        """Returns LiteLLM model aliases without exposing gateway credentials."""
        if not self.is_configured():
            return {"configured": False, "models": [], "error": "LiteLLM ist nicht konfiguriert."}
        try:
            response = requests.get(
                f"{self.base_url}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=5,
                allow_redirects=False,
            )
            response.raise_for_status()
            data = response.json()
            models = sorted({str(item.get("id", "")).strip() for item in data.get("data", []) if item.get("id")})
            return {"configured": True, "models": models, "error": None}
        except (requests.RequestException, ValueError, TypeError) as exc:
            logger.warning("[LiteLLMService] Model catalog unavailable: %s", exc)
            return {"configured": True, "models": [], "error": "Modellliste vom LiteLLM-Gateway ist nicht erreichbar."}

    @maintenance.guarded("KI-Aufruf über das Gateway")
    def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        user_id: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Executes a chat completion call against the corporate LiteLLM Gateway.
        Passes user_id and tags for LiteLLM budget tracking, guardrails and audit logging.
        """
        if not self.destination_approved:
            raise RuntimeError("LiteLLM-Zieladresse ist nicht freigegeben oder bestätigt.")
        endpoint = f"{self.base_url}/chat/completions"
        target_model = model or self.default_model

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        if user_id:
            headers["X-LiteLLM-User"] = str(user_id)

        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "user": str(user_id) if user_id else "kikokon-system",
        }

        if metadata:
            payload["metadata"] = metadata

        try:
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=60, allow_redirects=False)
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices", [])
            if choices and "message" in choices[0]:
                return choices[0]["message"].get("content", "").strip()
            return ""
        except requests.exceptions.RequestException as e:
            logger.error(f"[LiteLLMService] Request failed for model {target_model}: {e}")
            raise RuntimeError(f"LiteLLM Gateway error: {e}")

    @maintenance.guarded("KI-Aufruf über das Gateway")
    def chat_completion_meta(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        user_id: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 4096,
        metadata: Optional[Dict[str, Any]] = None,
        timeout_sec: int = 180,
    ) -> Dict[str, Any]:
        """
        Wie chat_completion, liefert aber zusätzlich das tatsächlich antwortende Modell und die Tokens.
        Wird von Konzept-Threads genutzt, um ein stilles Modell-Fallback des Gateways zu erkennen.
        """
        if not self.destination_approved:
            raise RuntimeError("LiteLLM-Zieladresse ist nicht freigegeben oder bestätigt.")
        endpoint = f"{self.base_url}/chat/completions"
        target_model = model or self.default_model
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if user_id:
            headers["X-LiteLLM-User"] = str(user_id)
        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "user": str(user_id) if user_id else "kikokon-system",
        }
        if metadata:
            payload["metadata"] = metadata
        try:
            resp = requests.post(endpoint, json=payload, headers=headers, timeout=timeout_sec, allow_redirects=False)
            resp.raise_for_status()
            data = resp.json()
        except requests.exceptions.RequestException as e:
            logger.error(f"[LiteLLMService] Request failed for model {target_model}: {e}")
            raise RuntimeError(f"LiteLLM Gateway error: {e}")
        choices = data.get("choices", []) or []
        text = ""
        if choices and "message" in choices[0]:
            text = (choices[0]["message"].get("content") or "").strip()
        usage = data.get("usage") or {}
        return {
            "text": text,
            "model": str(data.get("model") or ""),
            "requested_model": target_model,
            "tokens": int(usage.get("total_tokens") or 0),
            "finish_reason": str((choices[0].get("finish_reason") if choices else "") or ""),
        }

    def audit_changes(
        self, target_name: str, code_content: str, context_description: str = "", task=None, user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Sicherheits-, Regel- und Qualitätsprüfung über das Gateway (Vier-Augen-Prinzip)."""
        from apps.ai_assistant.audit_verdict import ANSWER_FORMAT, evaluate, not_assessable
        from apps.ai_assistant.models import PromptLog

        system_prompt = (
            "Du bist der leitende Enterprise-Softwarearchitekt und Sovereign-KI-Auditor. "
            "Überprüfe das folgende Code-Diff / die Spezifikation auf: "
            "1. Einhaltung von Sicherheitsstandards und Enterprise-Guardrails (z.B. OWASP, Keine Hardcoded Secrets) "
            "2. Architektur-Integrität und Modularität "
            f"3. Potenzielle Risiken oder Regressionen. {ANSWER_FORMAT}"
        )
        user_prompt = (
            f"Zu prüfende Komponente: {target_name}\nKontext: {context_description or 'Allgemeines Code-Audit'}\n\n"
            f"Diff / Code-Änderung:\n```\n{code_content}\n```"
        )
        started = time.monotonic()
        try:
            answer = self.chat_completion_meta(
                messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
                model=self.audit_model, user_id=user_id, temperature=0.1,
                metadata={"task_type": "code_audit", "source": "kikokon_enterprise"},
            )
        except RuntimeError as exc:
            return not_assessable(str(exc), auditor="LiteLLM Enterprise Gateway", model=self.audit_model)
        model = answer["model"] or answer["requested_model"]
        duration_ms = int((time.monotonic() - started) * 1000)
        try:
            PromptLog.objects.create(
                task=task, model_name=model[:100], prompt_purpose="CODE_REVIEW", system_prompt=system_prompt,
                user_prompt=user_prompt, response_text=answer["text"], duration_ms=duration_ms,
            )
        except Exception as exc:  # die Historie darf den Audit nie verhindern
            logger.warning("[LiteLLMService] Prompt-Historie nicht geschrieben: %s", exc)
        return evaluate(
            answer["text"], truncated=answer["finish_reason"] not in ("", "stop"),
            auditor=f"LiteLLM Enterprise Gateway ({model})", model=model, duration_ms=duration_ms,
        )
