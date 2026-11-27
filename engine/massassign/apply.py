"""Profile mass assignment engine.

The engine receives a field schema plus a request body and applies the body
to a stored profile.  The schema is expected to describe every field that the
HTTP layer is allowed to accept, including nested objects and arrays.

Security contract enforced here:

* only fields declared in the schema are ever written (server-side whitelist);
* nested objects are filtered field by field, never replaced wholesale;
* unknown fields are dropped silently instead of being stored;
* readonly / non-writable fields can never be changed by a request body;
* every value is checked against the type declared in the schema;
* each request in a batch is applied independently of the others;
* applying the same patch twice yields the same result (idempotent).
"""

from __future__ import annotations

import copy

READONLY_SUFFIXES = ("role", "created_at", "id")


def _raw_fields(schema):
    """Return the raw ``fields`` mapping of a schema or field spec."""
    if not isinstance(schema, dict):
        return {}
    raw = schema.get("fields")
    return raw if isinstance(raw, dict) else {}


def parse_schema(schema):
    """Return a mapping of field name to a normalised field description."""
    parsed = {}
    for name, spec in _raw_fields(schema).items():
        if not isinstance(spec, dict):
            continue
        field_type = spec.get("type")
        entry = {
            "name": name,
            "type": field_type,
            # A field marked readonly is never writable, even if the schema
            # also contains a (stale) ``writable: true`` flag.
            "writable": bool(spec.get("writable", True))
            and not bool(spec.get("readonly", False)),
            "readonly": bool(spec.get("readonly", False)),
        }
        if field_type == "object":
            entry["fields"] = parse_schema(spec)
        elif field_type == "array":
            items = spec.get("items")
            entry["items"] = items if isinstance(items, dict) else {}
        parsed[name] = entry
    return parsed


def check_writable(field, schema):
    """Return True when the schema allows the field to be written."""
    entry = parse_schema(schema).get(str(field))
    return entry is not None and bool(entry.get("writable", False))


def _matches_type(value, expected, items=None):
    """Return True when *value* fits the JSON type named by *expected*."""
    if expected is None:
        return True
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        # ``bool`` is a subclass of ``int`` but is not an integer value.
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        if not isinstance(value, list):
            return False
        item_type = items.get("type") if isinstance(items, dict) else None
        if item_type is None:
            return True
        return all(_matches_type(item, item_type) for item in value)
    if expected == "null":
        return value is None
    # Unknown type declarations do not constrain the value.
    return True


def check_type(value, expected):
    """Return True when the value fits the declared schema type."""
    if expected is None:
        return True
    return _matches_type(value, expected)


def _array_items_parsed(items):
    """Return the parsed schema of an array's object items, if declared."""
    if not isinstance(items, dict) or items.get("type") != "object":
        return None
    if not isinstance(items.get("fields"), dict):
        return None
    return parse_schema(items)


def _apply_array(value, items):
    """Return a sanitised copy of an array, validating object item fields.

    Arrays are replaced wholesale, but object items still go through the
    whitelist field by field: unknown keys are dropped and a wrongly typed
    value raises ``TypeError``.
    """
    items_parsed = _array_items_parsed(items)
    if items_parsed is None:
        return copy.deepcopy(list(value))
    applied = []
    for item in value:
        if not isinstance(item, dict):
            raise TypeError(
                "array items expect objects, got %s" % type(item).__name__
            )
        # Empty base: array items are values, not partial patches.
        applied.append(_apply_parsed({}, item, items_parsed))
    return applied


def _filter_array(value, items):
    """Return a copy of *value* with object items filtered field by field."""
    items_parsed = _array_items_parsed(items)
    if items_parsed is None:
        return list(value)
    return [_filter_with_parsed(item, items_parsed) for item in value]


def _filter_with_parsed(body, parsed):
    """Filter *body* against an already parsed mapping of field entries."""
    filtered = {}
    if not isinstance(body, dict):
        return filtered
    for name, value in body.items():
        entry = parsed.get(name)
        if entry is None or not entry.get("writable"):
            continue
        field_type = entry.get("type")
        if field_type == "object":
            if not isinstance(value, dict):
                continue
            nested = _filter_with_parsed(value, entry.get("fields", {}))
            if nested:
                filtered[name] = nested
            continue
        if field_type == "array":
            items = entry.get("items") or {}
            if not _matches_type(value, "array", items):
                continue
            filtered[name] = _filter_array(value, items)
            continue
        if not _matches_type(value, field_type):
            continue
        filtered[name] = value
    return filtered


def filter_body(body, schema):
    """Return the portion of body that may be applied to a profile.

    Unknown fields, readonly fields and values whose type does not match the
    schema are dropped; nothing outside the whitelist is returned.
    """
    if not isinstance(body, dict):
        return {}
    return _filter_with_parsed(body, parse_schema(schema))


def apply_patch(target, patch, schema):
    """Apply patch to target and return the updated profile.

    Only whitelisted, writable fields are written; nested objects are merged
    field by field and arrays are replaced wholesale.  A value whose type does
    not match the schema raises ``TypeError``.
    """
    if not isinstance(patch, dict):
        return copy.deepcopy(target) if isinstance(target, dict) else {}
    return _apply_parsed(target, patch, parse_schema(schema))


def _apply_parsed(target, patch, parsed):
    """Recursive apply helper operating on an already parsed schema level."""
    result = copy.deepcopy(target) if isinstance(target, dict) else {}
    for name, value in patch.items():
        entry = parsed.get(name)
        if entry is None or not entry.get("writable"):
            continue
        field_type = entry.get("type")
        if field_type == "object":
            if not isinstance(value, dict):
                raise TypeError(
                    "field %r expects an object, got %s"
                    % (name, type(value).__name__)
                )
            base = result.get(name)
            base = base if isinstance(base, dict) else {}
            merged = _apply_parsed(base, value, entry.get("fields", {}))
            if base or merged or name in result:
                result[name] = merged
            continue
        if field_type == "array":
            items = entry.get("items") or {}
            if not _matches_type(value, "array", items):
                raise TypeError(
                    "field %r expects an array of %r"
                    % (name, items.get("type"))
                )
            result[name] = _apply_array(value, items)
            continue
        if not _matches_type(value, field_type):
            raise TypeError(
                "field %r expects %r, got %s"
                % (name, field_type, type(value).__name__)
            )
        result[name] = copy.deepcopy(value)
    return result


def check_readonly(field, schema):
    """Return True when the field is protected against request bodies.

    The decision is driven purely by the schema at the queried level: a field
    carrying ``readonly: true`` or ``writable: false`` is protected, and a
    field absent from that level is not (``False``).
    """
    entry = parse_schema(schema).get(str(field))
    if entry is None:
        return False
    return not bool(entry.get("writable", False))


def validate_schema(schema):
    """Return a list of problems found in the schema."""
    problems = []
    raw = schema.get("fields") if isinstance(schema, dict) else None
    if not isinstance(raw, dict):
        return ["schema has no whitelist (fields) mapping"]
    if not raw:
        problems.append("schema declares an empty whitelist")
        return problems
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
        elif spec.get("type") == "array":
            items = spec.get("items")
            if not isinstance(items, dict) or not items.get("type"):
                problems.append("field %s array items are missing a type" % name)
            elif items.get("type") == "object":
                problems.extend(validate_schema(items))
    return problems


def patch_batch(requests, schema):
    """Apply several request bodies and return the per-request results.

    Each request is applied against its own target only: nothing is carried
    over from a previous request in the batch.
    """
    results = []
    for request in requests or []:
        if not isinstance(request, dict):
            results.append({})
            continue
        patch = request.get("patch") or {}
        target = request.get("target") or {}
        results.append(apply_patch(target, patch, schema))
    return {"results": results}
