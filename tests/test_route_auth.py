"""Route auth is structural: registry manifest, guard decorators, fail-closed."""

import ast
import asyncio
from pathlib import Path

import pytest
from beeapi import HTTPError

import codex_buddy.app as app_module
from codex_buddy.app import Auth, BuddyController, register
from codex_buddy.config import Config


# The only routes that are not operator-guarded, with their declared level.
# Adding a public/hook/read route means extending this enumeration on
# purpose; anything else must carry an operator guard decorator.
NON_OPERATOR_ROUTES = {
    "health": "PUBLIC",
    "hook": "HOOK_TOKEN",
    "stop": "HOOK_TOKEN",
    "stream": "READ",
}


def manifest():
    """Extract (decorated handler names, {registered handler: auth}) from app.py."""
    tree = ast.parse(Path(app_module.__file__).read_text())
    controller = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "BuddyController"
    )
    decorated = set()
    for node in controller.body:
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            name = decorator.id if isinstance(decorator, ast.Name) else None
            if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Name):
                name = decorator.func.id
            if name in {"operator_guard", "operator_fallback"}:
                decorated.add(node.name)
    create_app = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "create_app"
    )
    registered = {}
    for node in ast.walk(create_app):
        if not isinstance(node, ast.Call):
            continue
        # The old registration shape app.get(path)(handler) declares no auth
        # level and must not come back.
        if isinstance(node.func, ast.Call) and isinstance(node.func.func, ast.Attribute):
            assert node.func.func.attr not in {"get", "post", "websocket"}
        if isinstance(node.func, ast.Name) and node.func.id == "register":
            assert len(node.args) == 3, "every route must declare its auth level"
            handler, auth = node.args[1], node.args[2]
            assert isinstance(handler, ast.Attribute)
            assert isinstance(auth, ast.Attribute)
            assert isinstance(auth.value, ast.Name) and auth.value.id == "Auth"
            registered[handler.attr] = auth.attr
    return decorated, registered


def test_registry_is_the_auth_manifest():
    decorated, registered = manifest()
    operator_routes = {name for name, auth in registered.items() if auth == "OPERATOR"}
    # Decorator coverage == operator route count: a handler registered as
    # operator without a guard (or guarded but never registered) fails here.
    assert operator_routes == decorated
    assert len(operator_routes) == len(decorated)
    non_operator = {name: auth for name, auth in registered.items() if auth != "OPERATOR"}
    assert non_operator == NON_OPERATOR_ROUTES
    assert len(registered) == len(decorated) + len(NON_OPERATOR_ROUTES)


class StubRequest:
    """Headers only; body access proves auth ran too late."""

    def __init__(self, headers=None):
        self.headers = headers or {}
        self.params = {}

    async def json(self):
        raise AssertionError("body parsed before auth")


def controller(enable_write=True) -> BuddyController:
    cfg = Config(
        database=":memory:",
        hook_token="h" * 32,
        read_token="r" * 32,
        origins=(),
        enable_write=enable_write,
        operator_token="o" * 32,
    )
    return BuddyController(cfg)


def test_public_route_reachable_and_operator_route_rejected_without_token():
    async def scenario():
        buddy = controller()
        assert (await buddy.health(StubRequest()))["status"] == "ok"
        for handler in (buddy.threads, buddy.create_session):
            with pytest.raises(HTTPError) as caught:
                await handler(StubRequest())
            assert caught.value.status_code == 401
        # Write mode disabled rejects before the credential is even checked.
        with pytest.raises(HTTPError) as caught:
            await controller(enable_write=False).threads(StubRequest())
        assert caught.value.status_code == 403

    asyncio.run(scenario())


def test_hook_token_checked_before_body_parse():
    async def scenario():
        buddy = controller()
        for handler in (buddy.hook, buddy.stop):
            with pytest.raises(HTTPError) as caught:
                await handler(StubRequest({"authorization": "Bearer wrong"}))
            assert caught.value.status_code == 401

    asyncio.run(scenario())


def test_register_fails_closed_on_auth_mismatch():
    buddy = controller()
    calls = []
    with pytest.raises(RuntimeError):
        register(calls.append, buddy.health, Auth.OPERATOR)
    with pytest.raises(RuntimeError):
        register(calls.append, buddy.threads, Auth.PUBLIC)
    assert calls == []
    register(calls.append, buddy.threads, Auth.OPERATOR)
    register(calls.append, buddy.health, Auth.PUBLIC)
    assert len(calls) == 2
