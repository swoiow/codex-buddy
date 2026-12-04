"""Environment overrides explicit TOML overrides defaults."""
import os
import tomllib
from dataclasses import dataclass
from urllib.parse import urlsplit

@dataclass(frozen=True)
class Config:
    database: str
    hook_token: str
    read_token: str
    origins: tuple[str, ...]
    capture_text: bool = False
    enable_write: bool = False
    operator_token: str = ""
    app_server_url: str = ""
    thread_id: str = ""
    schedules: tuple = ()

    @classmethod
    def load(cls):
        path = os.getenv("BUDDY_CONFIG")
        doc = {}
        if path:
            with open(path, "rb") as f:
                doc = tomllib.load(f)
        settings = doc.get("server", {})
        def setting(key, default):
            return os.getenv("BUDDY_" + key.upper(), settings.get(key, default))
        def flag(key):
            return str(setting(key,"false")).lower() in ("true","1")
        return cls(str(setting("database", "data/buddy.sqlite3")),
                   str(setting("hook_token","")), str(setting("read_token","")),
                   tuple(x.strip() for x in str(setting("origins","http://127.0.0.1:5173")).split(",")),
                   flag("capture_text"), flag("enable_write"),
                   str(setting("operator_token","")),str(setting("app_server_url","")),
                   str(setting("thread_id","")),tuple(doc.get("schedules",[]))).validated()

    def validated(self):
        if min(len(self.hook_token),len(self.read_token))<32 or self.hook_token==self.read_token:
            raise ValueError("Configure distinct hook/read tokens of at least 32 characters")
        if self.enable_write and (len(self.operator_token)<32 or self.operator_token in (self.hook_token,self.read_token)):
            raise ValueError("Write mode needs a distinct operator token")
        if bool(self.app_server_url)!=bool(self.thread_id):
            raise ValueError("Configure both App Server URL and dedicated thread ID")
        if self.app_server_url:
            url=urlsplit(self.app_server_url)
            if url.scheme!="ws" or url.hostname not in ("127.0.0.1","::1","localhost") or url.username or url.password:
                raise ValueError("App Server must be a local WS endpoint")
        return self
