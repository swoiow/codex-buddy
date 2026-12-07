import hashlib

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent

from codex_buddy.runtime.facts import normalize, prepare_providers
from codex_buddy.wire import encode


def test_fact_policy_and_digest():
    with pytest.raises(ValueError):
        prepare_providers((("external", {"url": "http://example.com/mcp", "tool": "read"}),))
    with pytest.raises(ValueError):
        prepare_providers((("external", {"url": "https://example.com/mcp", "tool": "read"}),))
    with pytest.raises(ValueError):
        prepare_providers((("local", {"url": "http://127.0.0.1:8000/mcp", "tool": ""}),))
    body = {"count": 12, "items": [1, 2, 3]}
    result = CallToolResult(is_error=False, structured_content=body, content=[])
    fact = normalize("local", "read", result)
    assert fact.data == body
    assert fact.sha256 == hashlib.sha256(encode(body).encode("utf-8")).hexdigest()
    changed = CallToolResult(content=[], structured_content={**body, "count": 13})
    assert normalize("local", "read", changed).sha256 != fact.sha256
    oversized = CallToolResult(content=[], structured_content={"data": "x" * 64001})
    with pytest.raises(ValueError):
        normalize("local", "read", oversized)
    with pytest.raises(RuntimeError):
        normalize("local", "read", CallToolResult(content=[], is_error=True))


def test_mcp_content_discriminant_keeps_only_text_blocks():
    result = CallToolResult(
        is_error=False,
        structured_content=None,
        content=[
            TextContent(text="Relevant fact"),
            ImageContent(data="AA==", mime_type="image/png"),
        ],
    )
    assert normalize("local", "read", result).data == {"text": ["Relevant fact"]}


def test_provider_contract_rejects_undeclared_fields_and_retains_authority():
    providers = prepare_providers(
        (("local", {"url": "http://127.0.0.1:8000/mcp", "tool": "read"}),)
    )
    assert providers["local"].tool == "read"
    with pytest.raises(ValueError):
        prepare_providers(
            (("local", {"url": "http://127.0.0.1:8000/mcp", "tool": "read", "write": True}),)
        )
