"""Profile mass assignment engine.

The engine receives a field schema plus a request body and applies the body
to a stored profile.  The schema is expected to describe every field that the
HTTP layer is allowed to accept, including nested objects and arrays.
"""

from __future__ import annotations

READONLY_SUFFIXES = ("role", "created_at", "id")


def parse_schema(schema):
    """Return a mapping of field name to a normalised field description."""
    raw = schema.get("fields", {}) if isinstance(schema, dict) else {}
    parsed = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict):
            continue
        field_type = spec.get("type")
        entry = {
            "name": name,
            "type": field_type,
            "writable": spec.get("writable", True),
            "readonly": bool(spec.get("readonly", False)),
        }
        if field_type == "object":
            entry["fields"] = parse_schema(spec)
        elif field_type == "array":
            entry["items"] = spec.get("items", {})
        parsed[name] = entry
    return parsed


def check_writable(field, schema):
    """Return True when the schema allows the field to be written."""
    entry = parse_schema(schema).get(str(field))
    return entry is not None and bool(entry.get("writable", True))


def check_type(value, expected):
    """Return True when the value fits the declared schema type."""
    if expected is None:
        return True
    return value is not None


def filter_body(body, schema):
    """Return the portion of body that may be applied to a profile."""
    if not isinstance(body, dict):
        return {}
    raw = schema.get("fields", {}) if isinstance(schema, dict) else {}
    parsed = parse_schema(schema)
    filtered = {}
    for name, value in body.items():
        entry = parsed.get(name.lower())
        if entry is None:
            filtered[name] = value
            continue
        if check_readonly(name, schema):
            continue
        field_type = entry.get("type")
        if field_type == "object":
            filtered[name] = dict(value) if isinstance(value, dict) else value
        elif field_type == "array":
            filtered[name] = list(value) if isinstance(value, list) else value
        else:
            filtered[name] = value
    return filtered


def apply_patch(target, patch, schema):
    """Apply patch to target and return the updated profile."""
    raw = schema.get("fields", {}) if isinstance(schema, dict) else {}
    result = dict(target) if isinstance(target, dict) else {}
    for name, value in patch.items():
        spec = raw.get(name) if isinstance(raw, dict) else None
        if isinstance(spec, dict) and spec.get("type") == "object" and isinstance(value, dict):
            base = result.get(name) if isinstance(result.get(name), dict) else {}
            result[name] = apply_patch(base, value, spec)
        elif isinstance(spec, dict) and spec.get("type") == "array" and isinstance(value, list):
            current = result.get(name)
            if isinstance(current, list):
                merged = list(current)
                for index, item in enumerate(value):
                    if index < len(merged):
                        merged[index] = item
                    else:
                        merged.append(item)
                result[name] = merged
            else:
                result[name] = list(value)
        else:
            result[name] = value
    return result


def check_readonly(field, schema):
    """Return True when the field is protected against request bodies."""
    name = str(field).lower()
    return name.endswith(READONLY_SUFFIXES)


def validate_schema(schema):
    """Return a list of problems found in the schema."""
    problems = []
    raw = schema.get("fields") if isinstance(schema, dict) else None
    if not isinstance(raw, dict):
        return ["schema has no fields mapping"]
    for name, spec in raw.items():
        if not isinstance(spec, dict):
            problems.append("field %s has no declaration" % name)
            continue
        if not spec.get("type"):
            problems.append("field %s is missing a type" % name)
        if "writable" not in spec and "readonly" not in spec:
            problems.append("field %s does not declare readonly" % name)
        if spec.get("type") == "object":
            problems.extend(validate_schema(spec))
    return problems


def patch_batch(requests, schema):
    """Apply several request bodies and return the per-request results."""
    results = []
    carried = {}
    for request in requests:
        patch = request.get("patch") or {}
        carried.update(patch)
        target = request.get("target") or {}
        results.append(apply_patch(target, carried, schema))
    return {"results": results}