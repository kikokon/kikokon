import yaml
from typing import Dict, Any, List


def validate_yaml_content(code_content: str, snippet_type: str = "GENERIC_YAML") -> Dict[str, Any]:
    """
    Validates YAML syntax and checks structure expectations for Home Assistant or ESPHome.
    Returns:
        {
            "is_valid": bool,
            "errors": List[str],
            "parsed_keys": List[str],
            "details": Dict[str, Any]
        }
    """
    if not code_content or not code_content.strip():
        return {
            "is_valid": True,
            "errors": [],
            "parsed_keys": [],
            "details": {"message": "Empty content considered valid"}
        }

    # Non-YAML code types (Python/TS/SQL) should not be parsed as YAML
    if snippet_type in ('BACKEND_CODE', 'FRONTEND_CODE', 'SQL_MIGRATION', 'PYTHON_CODE', 'TYPESCRIPT_CODE'):
        lines = [line.strip() for line in code_content.splitlines() if line.strip() and not line.strip().startswith(('#', '//'))]
        return {
            "is_valid": True,
            "errors": [],
            "parsed_keys": [f"lines:{len(lines)}"],
            "details": {"type_checked": snippet_type, "mode": "code_passthrough"},
        }

    # Step 1: Syntactic parsing via PyYAML SafeLoader
    try:
        parsed_data = yaml.safe_load(code_content)
    except yaml.YAMLError as exc:
        error_msg = str(exc)
        if hasattr(exc, 'problem_mark'):
            mark = exc.problem_mark
            error_msg = f"Zeile {mark.line + 1}, Spalte {mark.column + 1}: {exc.problem}"
        return {
            "is_valid": False,
            "errors": [f"YAML-Syntaxfehler: {error_msg}"],
            "parsed_keys": [],
            "details": {}
        }

    errors: List[str] = []
    parsed_keys: List[str] = []

    if isinstance(parsed_data, dict):
        parsed_keys = list(parsed_data.keys())
    elif isinstance(parsed_data, list):
        parsed_keys = [f"Item[{i}]" for i in range(len(parsed_data))]
        if parsed_data and isinstance(parsed_data[0], dict):
            parsed_keys += [f"item.0.{k}" for k in parsed_data[0].keys()]

    # Step 2: Semantic check based on snippet type
    if snippet_type in ('HA_AUTOMATION', 'HOME_ASSISTANT'):
        # In Home Assistant automations (dict or list of dicts), we expect 'trigger' and 'action'
        check_obj = parsed_data[0] if isinstance(parsed_data, list) and parsed_data else parsed_data
        if isinstance(check_obj, dict):
            if 'trigger' not in check_obj and 'triggers' not in check_obj:
                errors.append("Hinweis (Home Assistant): 'trigger' (oder 'triggers') fehlt in der Automation.")
            if 'action' not in check_obj and 'actions' not in check_obj:
                errors.append("Hinweis (Home Assistant): 'action' (oder 'actions') fehlt in der Automation.")
        elif not isinstance(parsed_data, (dict, list)):
            errors.append("Home Assistant Automation muss ein YAML-Dictionary oder eine Liste sein.")

    elif snippet_type == 'ESPHOME_YAML':
        if isinstance(parsed_data, dict):
            if 'esphome' not in parsed_data:
                errors.append("Hinweis (ESPHome): 'esphome'-Stammkonfiguration fehlt.")
            if 'wifi' not in parsed_data and 'ethernet' not in parsed_data:
                errors.append("Hinweis (ESPHome): Kein Netzwerk konfiguriert ('wifi' oder 'ethernet' fehlt).")
        else:
            errors.append("ESPHome-Konfiguration muss ein YAML-Dictionary sein.")

    return {
        "is_valid": len(errors) == 0,
        "errors": errors,
        "parsed_keys": parsed_keys[:20],
        "details": {
            "type_checked": snippet_type,
            "is_dictionary": isinstance(parsed_data, dict),
            "is_list": isinstance(parsed_data, list),
        }
    }
