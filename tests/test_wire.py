"""Exercise Cells projection and exact record construction through real domain objects."""

from uuid import uuid4

import pytest
from cells import json

from codex_buddy.domain.composition import Role, RoleContent
from codex_buddy.domain.models import ModelSelection
from codex_buddy.wire import construct_record, encode, project


def test_role_fields_are_bound_by_constructor_and_serialized_by_cells():
    raw = {"id": "role-1", "name": "Architect", "base_prompt": "Design the system."}
    role = construct_record(Role, raw)
    assert project(role) == raw
    assert json.loads(encode(role)) == raw
    for fields in (
        {**raw, "extra": "unexpected"},
        {"id": "role-1", "name": "Architect", "wrong_field": "Design"},
        {**raw, "base_prompt": 42},
        ["role-1", "Architect", "Design"],
    ):
        with pytest.raises(ValueError):
            construct_record(Role, fields)


def test_cells_serializes_nested_slots_without_handwritten_field_projection():
    role = RoleContent(name="Developer", base_prompt="Implement the feature.")
    selection = ModelSelection(model="model-a", provider=None)
    key = uuid4()
    data = {"id": key, "role": role, "models": (selection,)}
    assert json.loads(encode(data)) == {
        "id": str(key),
        "role": {"name": "Developer", "base_prompt": "Implement the feature."},
        "models": [{"model": "model-a", "provider": None, "effort": None}],
    }
