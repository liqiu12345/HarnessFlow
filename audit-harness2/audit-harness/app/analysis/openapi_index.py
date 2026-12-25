"""Read operation identities and declared contracts from OpenAPI JSON."""

import json
import re

MATERIAL = "audit-input/openapi.json"
_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def index_openapi(text):
    try:
        document = json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith("3."):
        return {}
    paths = document.get("paths")
    if not isinstance(paths, dict):
        return {}
    return {
        f"{method.upper()} {path}": {
            "parameters": [path_item.get("parameters", []), operation.get("parameters", [])],
            "security": operation.get("security", document.get("security", [])),
            "responses": operation.get("responses", {}),
            "request_body": "requestBody" in operation,
            "document": document,
        }
        for path, path_item in paths.items()
        if 1 <= len(path) <= 500
        and path.startswith("/")
        and not path.startswith("//")
        and isinstance(path_item, dict)
        for method, operation in path_item.items()
        if method in _METHODS and isinstance(operation, dict)
    }


def sanitize_openapi(text, settings):
    """Remove example values and redact secrets before serializing valid JSON."""
    from app.environments.security import Redactor
    from app.security.artifacts import redactor_for

    def strip_values(value):
        if isinstance(value, dict):
            return {
                key: strip_values(child)
                for key, child in value.items()
                if key not in {"example", "examples", "default"}
            }
        if isinstance(value, list):
            return [strip_values(child) for child in value]
        return value

    document = strip_values(json.loads(text))
    document = Redactor([settings.llm_api_key]).clean(redactor_for(settings).clean(document))
    return json.dumps(document, ensure_ascii=False, indent=2)


def resolve(value, document):
    seen = set()
    while isinstance(value, dict) and "$ref" in value:
        ref = value["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
            return {}
        seen.add(ref)
        value = document
        for part in ref[2:].split("/"):
            value = (
                value.get(part.replace("~1", "/").replace("~0", "~"))
                if isinstance(value, dict)
                else None
            )
    return value if isinstance(value, dict) else {}


def success_schemas(operation):
    document = operation["document"]
    for code, response in sorted(resolve(operation["responses"], document).items()):
        if not re.fullmatch(r"2[0-9]{2}", code):
            continue
        content = resolve(response, document).get("content", {})
        schema = resolve(resolve(content.get("application/json"), document).get("schema"), document)
        if schema:
            yield code, schema


def binding_facts(operations):
    """Expose bounded field paths and required parameters without choosing a binding."""
    facts = {}
    for key, operation in sorted(operations.items()):
        if not key.startswith("GET ") or len(facts) >= 40:
            continue
        document = operation["document"]
        params = {}
        for group in operation["parameters"]:
            if not isinstance(group, list):
                continue
            for item in group:
                param = resolve(item, document)
                if param.get("in") in ("path", "query") and isinstance(param.get("name"), str):
                    params[param["in"], param["name"]] = param
        required = [
            [location, name[:100], resolve(param.get("schema"), document).get("type")]
            for (location, name), param in params.items()
            if param.get("required")
        ][:12]
        fields = response_fields(operation)
        if required or fields:
            facts[key] = {"required_parameters": required, "response_fields": fields}
    return facts


def response_fields(operation):
    document = operation["document"]
    fields = {}
    remaining = 160

    def walk(schema, path, depth):
        nonlocal remaining
        if depth > 8 or len(fields) >= 24 or remaining <= 0:
            return
        remaining -= 1
        schema = resolve(schema, document)
        kind = schema.get("type")
        if kind in ("string", "integer") and path:
            fields[path] = kind
        elif kind == "array":
            walk(schema.get("items"), path + "[]", depth + 1)
        elif isinstance(schema.get("properties"), dict):
            for name, child in sorted(schema["properties"].items()):
                if re.fullmatch(r"[\w-]{1,64}", name):
                    walk(child, f"{path}.{name}" if path else name, depth + 1)

    for _, schema in success_schemas(operation):
        walk(schema, "", 0)
    return fields
