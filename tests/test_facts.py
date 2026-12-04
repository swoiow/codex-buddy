from types import SimpleNamespace

import pytest

from codex_buddy.facts import normalize, prepare_providers


def test_fact_policy_and_digest():
    with pytest.raises(ValueError):
        prepare_providers((("external", {"url": "http://example.com/mcp", "tool": "read"}),))
    providers = prepare_providers(
        (("local", {"url": "http://127.0.0.1:8000/mcp", "tool": "read"}),)
    )
    assert providers["local"]["tool"] == "read"
    result = SimpleNamespace(is_error=False, structured_content={"state": "pending"}, content=[])
    fact = normalize("local", "read", result)
    assert fact["data"] == {"state": "pending"}
    assert len(fact["sha256"]) == 64
    with pytest.raises(RuntimeError):
        normalize("local", "read", SimpleNamespace(is_error=True))
