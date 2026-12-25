import json
import re
import secrets
from pathlib import Path

from log_agent import FolderSource

from .agent_client import AgentSource
from .rules import RuleError, Rules

RESERVED = {"status", "latest", "log"}


class ConfigError(Exception):
    pass


class Machine:
    def __init__(self, item, rules):
        self.name = item.get("name", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,49}", self.name) or self.name.lower().startswith("log to "):
            raise ConfigError(f'Machine name "{self.name}": use letters, numbers, spaces, - and _ only.')
        self.start = item.get("start", "end")
        if self.start not in ("end", "beginning"):
            raise ConfigError(f'{self.name}: "start" must be "end" or "beginning".')
        rule_name = item.get("rules", "default")
        if rule_name not in rules:
            raise ConfigError(f'{self.name}: there are no rules called "{rule_name}".')
        self.rules = rules[rule_name]
        if item.get("agent"):
            self.source = AgentSource(item["agent"], item.get("agent_key", ""))
        elif item.get("folder"):
            self.source = FolderSource(item["folder"], item.get("files", "**/*.log"))
        else:
            raise ConfigError(f'{self.name}: give either "folder" or "agent".')


class Config:
    def __init__(self, data):
        rules = {}
        for name, item in data.get("rules", {}).items():
            try:
                rules[name] = Rules(item)
            except RuleError as e:
                raise ConfigError(f'Rules "{name}": {e}') from None
        self.machines = [Machine(item, rules) for item in data.get("machines", [])]
        names = [m.name.lower() for m in self.machines]
        if not names:
            raise ConfigError('"machines" is empty.')
        if len(set(names)) < len(names) or RESERVED & set(names):
            raise ConfigError("Machine names must differ from each other and from Status, Latest and Log.")
        self.port = int(data.get("dashboard_port", 8765))
        self.poll_seconds = max(1, float(data.get("poll_seconds", 10)))
        self.publish_seconds = max(10, float(data.get("publish_seconds", 60)))
        sheet = data.get("sheet", {})
        self.sheet_url = sheet.get("url", "").strip()
        self.sheet_key = sheet.get("key", "")
        if self.sheet_url and not self.sheet_url.startswith("https://script.google.com/"):
            raise ConfigError('"sheet" "url" must be the Web app URL that starts with https://script.google.com/')
        if len(self.sheet_key) < 32:
            raise ConfigError('"sheet" "key" must have at least 32 characters.')


def create(path, example):
    data = json.loads(Path(example).read_text(encoding="utf-8"))
    data["sheet"]["key"] = secrets.token_hex(24)
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path}, line {e.lineno}: {e.msg}. In folder paths write / instead of \\.") from None
    return Config(data)
