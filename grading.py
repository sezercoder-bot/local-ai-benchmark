"""Case loading, multi-mode answer grading, and minimal stdlib JSON Schema validation."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

SUPPORTED_MODES = frozenset({"exact", "contains", "regex", "numeric_tolerance", "json_schema"})
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\r?\n?(.*?)\r?\n?```\s*$", re.DOTALL)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?(?![A-Za-z0-9_])")
_REGEX_FLAGS = {
    "i": re.IGNORECASE,
    "m": re.MULTILINE,
    "s": re.DOTALL,
    "a": re.ASCII,
}
_VALID_JSON_TYPES = frozenset({"object", "array", "string", "number", "integer", "boolean", "null"})


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _reject_nonfinite_constant(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token}")


def _json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values per JSON Schema semantics without conflating bool and int."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left is right
    if _is_number(left) and _is_number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    return left == right


def _canonical_json_key(value: Any) -> Any:
    """Build a hashable canonical key preserving JSON bool vs number distinctions."""
    if value is None:
        return ("null", None)
    if isinstance(value, bool):
        return ("bool", value)
    if _is_number(value):
        return ("num", float(value) if isinstance(value, float) and value.is_integer() else value)
    if isinstance(value, str):
        return ("str", value)
    if isinstance(value, list):
        return ("arr", tuple(_canonical_json_key(item) for item in value))
    if isinstance(value, dict):
        return ("obj", tuple(sorted((k, _canonical_json_key(v)) for k, v in value.items())))
    return ("other", str(value))


def _matches_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return _is_strict_int(value)
    if expected_type == "number":
        return _is_number(value)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return False


def validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate a decoded JSON value against a minimal subset of JSON Schema.

    Returns a list of human-readable error strings (empty list means valid).
    """
    if not isinstance(schema, dict):
        return [f"{path}: schema must be an object"]

    errors: list[str] = []

    if "type" in schema:
        expected = schema["type"]
        allowed = [expected] if isinstance(expected, str) else list(expected)
        if not any(_matches_type(value, t) for t in allowed):
            errors.append(f"{path}: expected type {expected!r}, got {type(value).__name__}")
            # Type mismatch makes type-specific keywords noisy, though combinators still run below.

    if "const" in schema and not _json_equal(value, schema["const"]):
        errors.append(f"{path}: value must equal {schema['const']!r}")

    if "enum" in schema:
        options = schema["enum"]
        if not any(_json_equal(value, opt) for opt in options):
            errors.append(f"{path}: value {value!r} not in enum {options!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: string length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string length {len(value)} > maxLength {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(f"{path}: string does not match pattern {schema['pattern']!r}")

    if _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {value} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: {value} >= exclusiveMaximum {schema['exclusiveMaximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems"):
            seen: set[Any] = set()
            for idx, item in enumerate(value):
                key = _canonical_json_key(item)
                if key in seen:
                    errors.append(f"{path}[{idx}]: duplicate item violates uniqueItems")
                    break
                seen.add(key)
        if "items" in schema and isinstance(schema["items"], dict):
            for idx, item in enumerate(value):
                errors.extend(validate_json_schema(item, schema["items"], f"{path}[{idx}]"))

    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: object size {len(value)} < minProperties {schema['minProperties']}")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(f"{path}: object size {len(value)} > maxProperties {schema['maxProperties']}")
        for req in schema.get("required", ()):
            if req not in value:
                errors.append(f"{path}: missing required property {req!r}")
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            for prop, prop_schema in properties.items():
                if prop in value and isinstance(prop_schema, dict):
                    errors.extend(validate_json_schema(value[prop], prop_schema, f"{path}.{prop}"))
        if "additionalProperties" in schema:
            additional = schema["additionalProperties"]
            extras = [k for k in value if not isinstance(properties, dict) or k not in properties]
            if additional is False and extras:
                errors.append(f"{path}: unexpected properties {extras!r}")
            elif isinstance(additional, dict):
                for key in extras:
                    errors.extend(validate_json_schema(value[key], additional, f"{path}.{key}"))

    if "allOf" in schema:
        for idx, sub in enumerate(schema["allOf"]):
            errors.extend(validate_json_schema(value, sub, f"{path}.allOf[{idx}]"))

    if "anyOf" in schema:
        if not any(not validate_json_schema(value, sub, path) for sub in schema["anyOf"]):
            errors.append(f"{path}: value did not match anyOf")

    if "oneOf" in schema:
        matches = sum(not validate_json_schema(value, sub, path) for sub in schema["oneOf"])
        if matches != 1:
            errors.append(f"{path}: value matched {matches} oneOf schemas (expected 1)")

    if "not" in schema:
        if not validate_json_schema(value, schema["not"], path):
            errors.append(f"{path}: value matched forbidden 'not' schema")

    return errors


def _validate_schema_definition(schema: Any, path: str = "$") -> None:
    if not isinstance(schema, dict):
        raise ValueError(f"Invalid json_schema at {path}: schema must be a JSON object")
    if "type" in schema:
        t = schema["type"]
        types = [t] if isinstance(t, str) else t
        if (
            not isinstance(types, list)
            or not types
            or any(not isinstance(item, str) or item not in _VALID_JSON_TYPES for item in types)
        ):
            raise ValueError(f"Invalid json_schema at {path}: unsupported type {t!r}")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise ValueError(f"Invalid json_schema at {path}: pattern must be a string")
        try:
            re.compile(schema["pattern"])
        except re.error as err:
            raise ValueError(f"Invalid json_schema pattern at {path}: {err}") from err
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if key in schema and not _is_number(schema[key]):
            raise ValueError(f"Invalid json_schema at {path}: {key} must be a finite number")
    for key in ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"):
        if key in schema and (not _is_strict_int(schema[key]) or schema[key] < 0):
            raise ValueError(f"Invalid json_schema at {path}: {key} must be a non-negative integer")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ValueError(f"Invalid json_schema at {path}: enum must be a non-empty list")
    if "required" in schema and (
        not isinstance(schema["required"], list)
        or any(not isinstance(item, str) for item in schema["required"])
    ):
        raise ValueError(f"Invalid json_schema at {path}: required must be a list of strings")
    if "uniqueItems" in schema and not isinstance(schema["uniqueItems"], bool):
        raise ValueError(f"Invalid json_schema at {path}: uniqueItems must be a boolean")
    if "properties" in schema:
        if not isinstance(schema["properties"], dict):
            raise ValueError(f"Invalid json_schema at {path}: properties must be an object")
        for prop, sub in schema["properties"].items():
            _validate_schema_definition(sub, f"{path}.{prop}")
    if "additionalProperties" in schema:
        ap = schema["additionalProperties"]
        if not isinstance(ap, (bool, dict)):
            raise ValueError(f"Invalid json_schema at {path}: additionalProperties must be bool or object")
        if isinstance(ap, dict):
            _validate_schema_definition(ap, f"{path}.additionalProperties")
    if "items" in schema:
        _validate_schema_definition(schema["items"], f"{path}.items")
    for key in ("allOf", "anyOf", "oneOf"):
        if key in schema:
            if not isinstance(schema[key], list) or not schema[key]:
                raise ValueError(f"Invalid json_schema at {path}: {key} must be a non-empty list")
            for idx, sub in enumerate(schema[key]):
                _validate_schema_definition(sub, f"{path}.{key}[{idx}]")
    if "not" in schema:
        _validate_schema_definition(schema["not"], f"{path}.not")


def _parse_regex_flags(case: dict[str, Any]) -> int:
    flags = 0 if case.get("case_sensitive", True) else re.IGNORECASE
    raw = case.get("flags")
    if raw is None:
        return flags
    items = list(raw) if isinstance(raw, str) else raw
    if not isinstance(items, list):
        raise ValueError("regex flags must be a string or list of flag characters")
    for item in items:
        if not isinstance(item, str) or item.lower() not in _REGEX_FLAGS:
            raise ValueError(f"Unsupported regex flag: {item!r}")
        flags |= _REGEX_FLAGS[item.lower()]
    return flags


def _parse_expected_number(value: Any) -> float:
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        parsed = float(value.strip())
        if math.isfinite(parsed):
            return parsed
    raise ValueError("numeric_tolerance expected value must be a finite number")


def extract_number(text: str) -> float | None:
    """Extract a finite numeric value from an answer string."""
    cleaned = text.strip()
    if not cleaned:
        return None
    try:
        direct = float(cleaned)
        return direct if math.isfinite(direct) else None
    except ValueError:
        pass
    matches = _NUMBER_RE.findall(cleaned)
    if not matches:
        return None
    try:
        parsed = float(matches[-1])
        return parsed if math.isfinite(parsed) else None
    except ValueError:
        return None


def parse_json_answer(text: str, allow_code_fence: bool = True) -> Any:
    """Parse JSON from a model response, optionally stripping a single markdown code fence."""
    raw = text.strip()
    if not raw:
        raise ValueError("Empty JSON response")
    try:
        return json.loads(raw, parse_constant=_reject_nonfinite_constant)
    except json.JSONDecodeError:
        if not allow_code_fence:
            raise
    match = _CODE_FENCE_RE.match(raw)
    if not match:
        raise ValueError("Response is not valid JSON")
    return json.loads(match.group(1).strip(), parse_constant=_reject_nonfinite_constant)


def validate_case(case: Any, index: int | None = None) -> dict[str, Any]:
    """Validate a single benchmark case definition."""
    label = f"case {index}" if index is not None else "case"
    if not isinstance(case, dict):
        raise ValueError(f"Invalid {label}: expected a JSON object")
    prompt = case.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(f"Invalid {label}: prompt must be a non-empty string")
    mode = case.get("match", "exact")
    if not isinstance(mode, str) or mode not in SUPPORTED_MODES:
        raise ValueError(
            f"Invalid {label}: unsupported match mode {mode!r} "
            f"(expected one of {', '.join(sorted(SUPPORTED_MODES))})"
        )

    if "case_sensitive" in case and not isinstance(case["case_sensitive"], bool):
        raise ValueError(f"Invalid {label}: case_sensitive must be a boolean")
    if "category" in case and (not isinstance(case["category"], str) or not case["category"].strip()):
        raise ValueError(f"Invalid {label}: category must be a non-empty string")
    if "id" in case and (not isinstance(case["id"], str) or not case["id"].strip()):
        raise ValueError(f"Invalid {label}: id must be a non-empty string")
    if "tags" in case and (
        not isinstance(case["tags"], list)
        or any(not isinstance(t, str) or not t.strip() for t in case["tags"])
    ):
        raise ValueError(f"Invalid {label}: tags must be a list of non-empty strings")
    if "num_predict" in case and (not _is_strict_int(case["num_predict"]) or case["num_predict"] < 1):
        raise ValueError(f"Invalid {label}: num_predict must be a positive integer")

    if mode == "exact":
        exp = case.get("expected")
        if not isinstance(exp, str) or not exp.strip():
            raise ValueError(f"Invalid {label}: exact mode requires a non-empty expected string")
    elif mode == "contains":
        exp = case.get("expected")
        if isinstance(exp, str):
            if not exp.strip():
                raise ValueError(f"Invalid {label}: contains expected string must be non-empty")
        elif isinstance(exp, list) and exp and all(isinstance(s, str) and s.strip() for s in exp):
            pass
        else:
            raise ValueError(
                f"Invalid {label}: contains mode requires expected to be a non-empty string or list of strings"
            )
    elif mode == "regex":
        exp = case.get("expected")
        if not isinstance(exp, str) or not exp.strip():
            raise ValueError(f"Invalid {label}: regex mode requires a non-empty expected pattern")
        if "fullmatch" in case and not isinstance(case["fullmatch"], bool):
            raise ValueError(f"Invalid {label}: fullmatch must be a boolean")
        flags = _parse_regex_flags(case)
        try:
            re.compile(exp, flags)
        except re.error as err:
            raise ValueError(f"Invalid {label}: bad regex pattern: {err}") from err
    elif mode == "numeric_tolerance":
        if "expected" not in case:
            raise ValueError(f"Invalid {label}: numeric_tolerance requires expected")
        _parse_expected_number(case["expected"])
        tol = case.get("tolerance", 1e-6)
        rel_tol = case.get("rel_tol", 0.0)
        if not _is_number(tol) or tol < 0:
            raise ValueError(f"Invalid {label}: tolerance must be a non-negative finite number")
        if not _is_number(rel_tol) or rel_tol < 0:
            raise ValueError(f"Invalid {label}: rel_tol must be a non-negative finite number")
    elif mode == "json_schema":
        if "schema" not in case:
            raise ValueError(f"Invalid {label}: json_schema mode requires a schema object")
        _validate_schema_definition(case["schema"])
        if "allow_code_fence" in case and not isinstance(case["allow_code_fence"], bool):
            raise ValueError(f"Invalid {label}: allow_code_fence must be a boolean")

    return case


def load_cases(path: Path) -> list[dict[str, Any]]:
    """Load and validate benchmark cases from a JSONL file."""
    text = path.read_text(encoding="utf-8-sig")
    cases = [
        validate_case(json.loads(line), idx)
        for idx, line in enumerate(text.splitlines(), start=1)
        if line.strip()
    ]
    if not cases:
        raise ValueError("No benchmark cases found")
    return cases


def grade_answer(answer: str, case: dict[str, Any]) -> tuple[bool, str]:
    """Grade a model answer against a validated case definition.

    Returns (passed, reason) where reason is "" on success or a concise failure detail.
    """
    mode = case.get("match", "exact")
    case_sensitive = case.get("case_sensitive", True)

    if mode == "exact":
        actual = answer.strip()
        expected = case["expected"].strip()
        if not case_sensitive:
            ok = actual.casefold() == expected.casefold()
        else:
            ok = actual == expected
        return (True, "") if ok else (False, f"expected {expected!r}, got {actual!r}")

    if mode == "contains":
        targets = [case["expected"]] if isinstance(case["expected"], str) else list(case["expected"])
        haystack = answer if case_sensitive else answer.casefold()
        missing = [t for t in targets if (t if case_sensitive else t.casefold()) not in haystack]
        return (True, "") if not missing else (False, f"missing substring(s): {missing!r}")

    if mode == "regex":
        flags = _parse_regex_flags(case)
        pattern = re.compile(case["expected"], flags)
        matched = pattern.fullmatch(answer.strip()) if case.get("fullmatch") else pattern.search(answer)
        return (True, "") if matched else (False, f"did not match /{case['expected']}/")

    if mode == "numeric_tolerance":
        expected = _parse_expected_number(case["expected"])
        tol = float(case.get("tolerance", 1e-6))
        rel_tol = float(case.get("rel_tol", 0.0))
        actual = extract_number(answer)
        if actual is None:
            return False, "no finite number found"
        ok = math.isclose(actual, expected, rel_tol=rel_tol, abs_tol=tol)
        return (True, "") if ok else (False, f"expected {expected} (±{tol}, rel={rel_tol}), got {actual}")

    if mode == "json_schema":
        allow_fence = case.get("allow_code_fence", True)
        try:
            parsed = parse_json_answer(answer, allow_code_fence=allow_fence)
        except (ValueError, json.JSONDecodeError) as err:
            return False, f"invalid json: {err}"
        errors = validate_json_schema(parsed, case["schema"])
        return (True, "") if not errors else (False, "; ".join(errors[:3]))

    raise ValueError(f"Unsupported match mode: {mode!r}")
