import uuid
import time
import requests
from typing import Dict, Any, Optional, Tuple
from django.conf import settings
from apps.ai_assistant import maintenance
from apps.ai_assistant.models import PromptLog
from apps.tasks.services import validate_yaml_content
from apps.ai_assistant.skills_registry import build_augmented_system_prompt


def check_ai_execution_guard(task=None) -> Optional[Tuple[str, str]]:
    """
    Zentrale Prüfung für Not-Aus (Kill-Switch) auf Task-, Thread- und Projekt-Ebene
    sowie Human-Challenge-Reservierung.
    Gibt (status_code, message) zurück, falls blockiert, sonst None.
    """
    if not task:
        return None
    if getattr(task, 'is_paused', False):
        return ("PAUSED", "[NOT-AUS AKTIV: Dieser Task ist aktuell pausiert. Keine KI-Verarbeitung.]")
    if getattr(task, 'is_for_developer', False):
        return ("HUMAN_RESERVED", "[HUMAN-CHALLENGE: Dieser Task ist für menschliche Entwickler reserviert. KI-Ausführung gesperrt.]")
    if getattr(task, 'thread', None) and getattr(task.thread, 'is_paused', False):
        return ("THREAD_PAUSED", f"[NOT-AUS AKTIV: Feature-Thread '{task.thread.title}' ist pausiert.]")
    if getattr(task, 'project', None) and getattr(task.project, 'is_paused', False):
        return ("PROJECT_PAUSED", f"[NOT-AUS AKTIV: Projekt '{task.project.name}' ist pausiert.]")
    return None


class OllamaService:
    def __init__(self, base_url: Optional[str] = None, default_model: Optional[str] = None):
        self.base_url = (base_url or getattr(settings, 'OLLAMA_BASE_URL', 'http://host.docker.internal:11434')).rstrip('/')
        self.default_model = default_model or getattr(settings, 'OLLAMA_DEFAULT_MODEL', 'llama3:latest')
        self.timeout = 60  # seconds for local LLM inference

    def check_connection(self) -> Dict[str, Any]:
        """Test Ollama reachable and retrieve installed models."""
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                models = [m.get('name') for m in data.get('models', [])]
                return {
                    "is_online": True,
                    "base_url": self.base_url,
                    "available_models": models,
                    "default_model": self.default_model,
                }
            return {
                "is_online": False,
                "base_url": self.base_url,
                "error": f"Ollama HTTP {resp.status_code}",
                "available_models": [],
                "default_model": self.default_model,
            }
        except Exception as e:
            return {
                "is_online": False,
                "base_url": self.base_url,
                "error": str(e),
                "available_models": [],
                "default_model": self.default_model,
            }

    @maintenance.guarded("KI-Aufruf (Ollama)")
    def execute_prompt(
        self,
        user_prompt: str,
        system_prompt: str = "",
        model: Optional[str] = None,
        task=None,
        purpose: str = "CUSTOM"
    ) -> Dict[str, Any]:
        """Send prompt to Ollama, measure execution time, and save PromptLog."""
        # --- Not-Aus / Kill-Switch & Developer-Fun-Factor Checks ---
        active_model = model or self.default_model
        guard = check_ai_execution_guard(task)
        if guard:
            status_code, guard_msg = guard
            return {
                "id": uuid.uuid4(),
                "log_id": None,
                "model": active_model,
                "response": guard_msg,
                "raw_response": guard_msg,
                "duration_ms": 0,
                "tokens_used": 0,
                "status": status_code,
                "status_ok": False,
                "error": guard_msg,
            }

        start_time = time.time()
        
        payload = {
            "model": active_model,
            "prompt": user_prompt,
            "stream": False,
        }
        if system_prompt:
            payload["system"] = system_prompt

        response_text = ""
        tokens_used = 0
        status_ok = True
        error_msg = ""

        try:
            resp = requests.post(f"{self.base_url}/api/generate", json=payload, timeout=self.timeout)
            if resp.status_code == 200:
                data = resp.json()
                response_text = data.get("response", "")
                tokens_used = data.get("eval_count", 0) + data.get("prompt_eval_count", 0)
            else:
                status_ok = False
                error_msg = f"Ollama Fehler (HTTP {resp.status_code}): {resp.text}"
                response_text = f"[ERROR: {error_msg}]"
        except Exception as e:
            status_ok = False
            error_msg = f"Verbindung zu Ollama fehlgeschlagen: {str(e)}"
            response_text = f"[SIMULIERTER FALLBACK - Ollama offline: {error_msg}]"

        duration_ms = int((time.time() - start_time) * 1000)

        # Log only real LLM responses to PromptLog (do not pollute activity with offline fallbacks)
        log_entry = None
        if status_ok:
            log_entry = PromptLog.objects.create(
                task=task,
                model_name=active_model,
                prompt_purpose=purpose,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_text=response_text,
                tokens_used=tokens_used,
                duration_ms=duration_ms,
            )

        return {
            "id": log_entry.id if log_entry else None,
            "model": active_model,
            "response": response_text,
            "duration_ms": duration_ms,
            "tokens_used": tokens_used,
            "status_ok": status_ok,
            "error": error_msg if not status_ok else None,
        }

    def generate_yaml_snippet(
        self,
        prompt_instruction: str,
        snippet_type: str = "HA_AUTOMATION",
        device_context: str = "",
        task=None,
        model: Optional[str] = None
    ) -> Dict[str, Any]:
        """Specialized prompt generator for Home Assistant and ESPHome YAML."""
        base_system_prompt = (
            "Du bist ein Experte für Home Automation (Home Assistant YAML, ESPHome, Node-RED). "
            "Antworte AUSSCHLIESSLICH mit syntaktisch fehlerfreiem YAML Code innerhalb von ```yaml Codeblöcken. "
            "Füge keine überflüssigen Begrüßungen oder Erläuterungen hinzu. "
            "Halte dich strikt an offizielle Home Assistant bzw. ESPHome Konventionen."
        )

        project = getattr(task, 'project', None) if task else None
        thread = getattr(task, 'thread', None) if task else None
        required_skill = getattr(task, 'required_skill', 'none') if task else 'none'
        system_prompt = build_augmented_system_prompt(base_system_prompt, project=project, thread=thread, skill_id=required_skill)

        user_prompt = f"Kontext/Zielgerät: {device_context or 'Nicht spezifiziert'}\n"
        user_prompt += f"Format-Typ: {snippet_type}\n"
        user_prompt += f"Anforderung:\n{prompt_instruction}\n"

        result = self.execute_prompt(
            user_prompt=user_prompt,
            system_prompt=system_prompt,
            model=model,
            task=task,
            purpose="YAML_GEN"
        )

        raw_text = result["response"]
        
        # Extract YAML code block if present
        clean_yaml = raw_text
        if "```yaml" in raw_text:
            clean_yaml = raw_text.split("```yaml")[1].split("```")[0].strip()
        elif "```" in raw_text:
            clean_yaml = raw_text.split("```")[1].split("```")[0].strip()

        # Validate extracted YAML
        val_result = validate_yaml_content(clean_yaml, snippet_type)

        return {
            "log_id": result["id"],
            "model": result["model"],
            "raw_response": raw_text,
            "extracted_yaml": clean_yaml,
            "is_valid_yaml": val_result["is_valid"],
            "validation_errors": val_result["errors"],
            "parsed_keys": val_result["parsed_keys"],
            "duration_ms": result["duration_ms"],
        }
