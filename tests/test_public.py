"""Public behaviour tests for the profile update engine."""

from engine.massassign.apply import (
    apply_patch,
    check_type,
    filter_body,
    parse_schema,
    patch_batch,
)

SCHEMA = {
    "fields": {
        "name": {"type": "string", "writable": True},
        "email": {"type": "string", "writable": True},
        "age": {"type": "integer", "writable": True},
        "verified": {"type": "boolean", "writable": False},
        "role": {"type": "string", "writable": False},
        "created_at": {"type": "string", "readonly": True},
        "status": {"type": "string", "readonly": True},
        "tags": {"type": "array", "writable": True, "items": {"type": "string"}},
        "profile": {
            "type": "object",
            "writable": True,
            "fields": {
                "nickname": {"type": "string", "writable": True},
                "role": {"type": "string", "writable": False},
            },
        },
    }
}


def test_parse_schema_exposes_mutability():
    parsed = parse_schema(SCHEMA)
    assert parsed["created_at"]["writable"] is False
    assert parsed["profile"]["fields"]["role"]["writable"] is False


def test_filter_body_keeps_whitelisted_fields():
    body = {"name": "bob", "role": "admin", "is_admin": True}
    assert filter_body(body, SCHEMA) == {"name": "bob"}


def test_check_type_validates_integer():
    assert check_type("31", "integer") is False
    assert check_type(31, "integer") is True


def test_apply_patch_keeps_readonly_field():
    target = {"name": "alice", "status": "active"}
    result = apply_patch(target, {"status": "banned"}, SCHEMA)
    assert result["status"] == "active"


def test_patch_batch_keeps_requests_independent():
    result = patch_batch(
        [
            {"target": {"name": "alice"}, "patch": {"age": 30}},
            {"target": {"name": "bob"}, "patch": {"name": "carol"}},
        ],
        SCHEMA,
    )
    assert result["results"][1] == {"name": "carol"}