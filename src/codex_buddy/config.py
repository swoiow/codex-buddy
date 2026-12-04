"""Environment overrides explicit TOML overrides defaults."""
import os
import tomllib
from dataclasses import dataclass

@dataclass(frozen=True)
class Config:
    database: str
    hook_token: str
    read_token: str
    origins: tuple[str, ...]
    capture_text: bool = False

    @classmethod
    def load(cls):
        path = os.getenv("BUDDY_CONFIG")
        if path:
            with open(path, "rb") as f:
                settings = tomllib.load(f).get("server", {})
        else:
            settings = {}
        def setting(key, default):
            return os.getenv("BUDDY_" + key.upper(), settings.get(key, default))
        hook, read = setting("hook_token", ""), setting("read_token", "")
        if min(len(hook), len(read)) < 32 or hook == read:
            raise ValueError("Configure distinct hook/read tokens of at least 32 characters")
        return cls(str(setting("database", "data/buddy.sqlite3")), hook, read,
                   tuple(str(setting("origins", "http://127.0.0.1:5173")).split(",")),
                   str(setting("capture_text", "false")).lower() in ("true", "1"))
