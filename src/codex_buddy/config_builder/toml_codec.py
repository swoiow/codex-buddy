"""Native TOML serialization is only used at application time (or in-memory validation)."""

import json
import math
import re
import tomllib
from datetime import date, datetime, time
from typing import Any


def toml_value(value: Any) -> str:
    """Encode TOML primitives and inline tables without lossy string interpolation."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite values are not supported")
        return repr(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{ " + ", ".join(f"{toml_value(k)} = {toml_value(v)}" for k, v in value.items()) + " }"
        )
    raise ValueError(f"Unsupported TOML type: {type(value).__name__}")


def toml_key(key: str) -> str:
    """Quote keys that cannot use the bare TOML key syntax."""
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else toml_value(key)


def dump_toml(config: dict[str, Any], schema: bool = True, *, multiline: bool = False) -> bytes:
    """Preserve nested tables, quoted Windows paths, arrays and Unicode."""
    lines = ["#:schema https://developers.openai.com/codex/config-schema.json"] if schema else []

    def section(data: dict[str, Any], path: tuple[str, ...]) -> None:
        if path and (not data or any(not isinstance(value, dict) for value in data.values())):
            lines.extend(["", "[" + ".".join(toml_key(key) for key in path) + "]"])
        for key, value in data.items():
            if not isinstance(value, dict):
                encoded = toml_value(value)
                if (
                    multiline
                    and isinstance(value, str)
                    and "\n" in value
                    and "\r" not in value
                    and "'''" not in value
                    and not value.endswith("'")
                    and all(ord(c) >= 32 or c in "\n\t" for c in value)
                    and "\x7f" not in value
                ):
                    encoded = "'''\n" + value + "'''"
                lines.append(f"{toml_key(key)} = {encoded}")
        for key, value in data.items():
            if isinstance(value, dict):
                section(value, (*path, key))

    section(config, ())
    result = ("\n".join(lines).lstrip("\n") + "\n").encode("utf-8")
    if tomllib.loads(result.decode()) != config:
        raise ValueError("TOML round-trip changed configuration")
    return result


def materialize(configs: dict, documents: dict[str, str]) -> dict[str, bytes]:
    """Serialize compiled native artifacts into bytes without writing files."""
    return {
        **{name: dump_toml(cfg) for name, cfg in configs.items()},
        **{name: text.encode("utf-8") for name, text in documents.items()},
    }
