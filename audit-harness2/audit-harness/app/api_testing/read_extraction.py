"""Extract a scalar from a documented JSON structure and classify missing data."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api_testing.json_tools import _resolve_part, get_json_path, value_matches_type

_PART = re.compile(r"(?:[^.\[\]]+)?(?:\[\d*\])?|[^.\[\]]+")


class ItemSelector(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=128)
    equals: str | int | bool


class ReadExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    json_path: str = Field(min_length=1, max_length=255)
    selector: ItemSelector | None = None
    value_type: Literal["string", "integer"] | None = None

    def parts(self):
        parts = self.json_path.removeprefix("$.").split(".")
        if any(not part or not _PART.fullmatch(part) for part in parts):
            raise ValueError("unsupported extraction path")
        if self.selector and not any(part.endswith("[]") for part in parts):
            raise ValueError("selector requires an array wildcard")
        return parts


def extract_read(payload, rule: ReadExtraction):
    """Return (status, value). Look for a usable scalar across all candidates."""
    parts = rule.parts()
    last_array = max((i for i, part in enumerate(parts) if part.endswith("[]")), default=-1)
    nodes = [payload]
    invalid = False
    for i, part in enumerate(parts):
        bracket = re.fullmatch(r"(.*?)\[(\d*)\]", part)
        next_nodes = []
        for node in nodes:
            if bracket:
                array, index = bracket.groups()
                values = (
                    node.get(array)
                    if array and isinstance(node, dict)
                    else node
                    if not array
                    else None
                )
                if not isinstance(values, list):
                    invalid = True
                elif index == "":
                    next_nodes.extend(values)
                elif int(index) < len(values):
                    next_nodes.append(values[int(index)])
                elif values:
                    invalid = True
            elif isinstance(node, list) and not node and part.isdigit():
                continue
            else:
                found, values = _resolve_part(node, part)
                invalid |= not found
                next_nodes.extend(values)
        if i == last_array and rule.selector:
            selected = []
            for node in next_nodes:
                found, value = get_json_path(node, rule.selector.path)
                invalid |= not found
                if (
                    found
                    and type(value) is type(rule.selector.equals)
                    and value == rule.selector.equals
                ):
                    selected.append(node)
            next_nodes = selected
        nodes = next_nodes
    for value in nodes:
        if (
            type(value) in (str, int)
            and value != ""
            and (not rule.value_type or value_matches_type(value, rule.value_type))
        ):
            return "extracted", value
    return ("extraction_failed" if invalid or nodes else "no_sample"), None


def response_shape(payload):
    """Return a bounded shape, omitting values and unrecognized field spellings."""
    paths = set()

    def visit(value, path, depth):
        if len(paths) >= 24 or depth > 8:
            return
        if isinstance(value, dict):
            for key, child in list(value.items())[:8]:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,30}", key):
                    visit(child, f"{path}.{key}", depth + 1)
        elif isinstance(value, list):
            paths.add(f"{path}: array")
            for child in value[:2]:
                visit(child, f"{path}[]", depth + 1)
        else:
            paths.add(f"{path}: {type(value).__name__}")

    visit(payload, "$", 0)
    return sorted(paths)[:24]
