"""配置文件与环境变量的读取/保存。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .errors import CliError

DEFAULT_BASE_URL = "https://api.moark.com/v1"
KEYS = ("api_key", "base_url", "model", "system_prompt", "reasoning_effort")
DEFAULTS = {
    "api_key": None,
    "base_url": DEFAULT_BASE_URL,
    "model": None,
    "system_prompt": None,
    "reasoning_effort": None,
}

_KEY_ALIASES = {
    "api-key": "api_key",
    "api_key": "api_key",
    "token": "api_key",
    "key": "api_key",
    "base-url": "base_url",
    "base_url": "base_url",
    "url": "base_url",
    "model": "model",
    "default-model": "model",
    "default_model": "model",
    "system-prompt": "system_prompt",
    "system_prompt": "system_prompt",
    "system": "system_prompt",
    "reasoning-effort": "reasoning_effort",
    "reasoning_effort": "reasoning_effort",
    "effort": "reasoning_effort",
}

KEY_HELP = "api-key, base-url, model, system-prompt, reasoning-effort"


def normalize_key(name: str) -> str:
    key = _KEY_ALIASES.get((name or "").strip().lower())
    if not key:
        raise CliError(f"未知配置项：{name}（可用：{KEY_HELP}）")
    return key


def config_dir() -> Path:
    override = os.environ.get("MOARK_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "moark"


def config_path() -> Path:
    return config_dir() / "config.json"


def load_config() -> dict:
    path = config_path()
    cfg = dict(DEFAULTS)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return cfg
    except OSError as exc:
        raise CliError(f"无法读取配置文件 {path}：{exc}")
    try:
        data = json.loads(raw)
    except ValueError:
        raise CliError(f"配置文件不是合法 JSON：{path}")
    if isinstance(data, dict):
        for key in KEYS:
            value = data.get(key)
            if value is not None:
                cfg[key] = value
    return cfg


def save_config(cfg: dict) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    data = {key: cfg.get(key) for key in KEYS if cfg.get(key) is not None}
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def get_api_key(cfg: dict):
    return (
        os.environ.get("MOARK_API_KEY")
        or os.environ.get("GITEE_AI_API_KEY")
        or cfg.get("api_key")
        or None
    )


def get_base_url(cfg: dict) -> str:
    return (
        os.environ.get("MOARK_BASE_URL") or cfg.get("base_url") or DEFAULT_BASE_URL
    ).rstrip("/")


def mask_secret(value) -> str:
    if not value:
        return ""
    value = str(value)
    if len(value) < 16:
        return "*" * len(value)
    return f"{value[:4]}…{value[-4:]}"


def ssh_password_path() -> Path:
    return config_dir() / "ssh_credentials.json"


def _load_ssh_passwords() -> dict:
    path = ssh_password_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise CliError(f"无法读取 SSH 凭据文件 {path}：{exc}")
    try:
        data = json.loads(raw)
    except ValueError:
        raise CliError(f"SSH 凭据文件不是合法 JSON：{path}")
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items() if value}


def _save_ssh_passwords(mapping: dict) -> Path:
    path = ssh_password_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(mapping, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def save_ssh_password(instance_id: str, password: str) -> Path:
    mapping = _load_ssh_passwords()
    mapping[str(instance_id)] = password
    return _save_ssh_passwords(mapping)


def get_ssh_password(instance_id: str):
    env_password = os.environ.get("MOARK_SSH_PASSWORD")
    if env_password:
        return env_password
    return _load_ssh_passwords().get(str(instance_id)) or None
