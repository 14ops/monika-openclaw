"""Desk companion config and secrets loading.

Config lives in config/desk.toml (no secrets). Secrets come from the
environment, which systemd fills from /etc/monika/secrets.env through
EnvironmentFile=. For a manual run, load_env_file() reads the same file.
"""

from __future__ import annotations

import logging
import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

KNOWN_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5")
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "desk.toml"
DEFAULT_SECRETS_PATH = Path("/etc/monika/secrets.env")
DEFAULT_GOOGLE_TOKEN_PATH = Path("/var/lib/monika/google_token.json")

#: Every secret the desk reads. Values are never logged.
SECRET_KEYS = ("ANTHROPIC_API_KEY", "GITHUB_TOKEN")


class ConfigError(RuntimeError):
    """Raised when the desk cannot start because config is missing or wrong."""


@dataclass
class DeskConfig:
    model: str = ""
    effort: str = "low"
    max_tokens: int = 8000
    max_tool_calls: int = 6
    timezone: str = "America/Toronto"
    github_repo: str = ""
    google_token_path: Path = DEFAULT_GOOGLE_TOKEN_PATH
    google_client_secret_path: Path = Path("/etc/monika/google_client_secret.json")
    session_idle_seconds: int = 300
    confirm_window_seconds: int = 20
    memory_enabled: bool = False
    # voice
    stt_model: str = "base.en"
    stt_language: str = "en"
    piper_voice: Path = Path("/opt/monika/voices/en_US-amy-medium.onnx")
    wake_word: str = "hey_jarvis"
    wake_threshold: float = 0.5
    mic_device: str = "plughw:1,0"
    speaker_device: str = "plughw:2,0"
    # hardware
    oled_i2c_port: int = 1
    oled_i2c_address: int = 0x3C
    led_count: int = 12
    led_spi_bus: int = 0
    led_spi_device: int = 0
    button_chip: str = "/dev/gpiochip1"
    button_line: int = 0
    long_press_seconds: float = 1.5
    extra: dict = field(default_factory=dict)


def load_config(path: Path | str | None = None, env: dict | None = None) -> DeskConfig:
    """Read desk.toml. MONIKA_MODEL in the environment overrides the model line."""
    env = os.environ if env is None else env
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    data: dict = {}
    if path.exists():
        with open(path, "rb") as f:
            data = tomllib.load(f)
    flat: dict = {}
    for section, values in data.items():
        if isinstance(values, dict):
            flat.update(values)
        else:
            flat[section] = values

    cfg = DeskConfig()
    for key, value in flat.items():
        if not hasattr(cfg, key):
            cfg.extra[key] = value
            continue
        current = getattr(cfg, key)
        if isinstance(current, Path):
            value = Path(value)
        setattr(cfg, key, value)
    if env.get("MONIKA_MODEL"):
        cfg.model = env["MONIKA_MODEL"]
    return cfg


def validate_config(cfg: DeskConfig) -> None:
    """Fail at startup with a clear message instead of mid-conversation."""
    if not cfg.model:
        raise ConfigError(
            "No model picked. Set model in config/desk.toml (or MONIKA_MODEL) to one of: "
            + ", ".join(KNOWN_MODELS)
        )
    if cfg.model not in KNOWN_MODELS:
        log.warning("Model %s is not one of the tested models %s", cfg.model, KNOWN_MODELS)
    if not 1 <= int(cfg.max_tool_calls) <= 6:
        raise ConfigError("max_tool_calls must be between 1 and 6")
    if cfg.memory_enabled:
        log.warning("memory_enabled is on. v1 ships with ChromaDB memory off.")


def load_env_file(path: Path | str = DEFAULT_SECRETS_PATH, env: dict | None = None) -> list[str]:
    """Load KEY=VALUE lines into env without overriding what is already set.

    Returns the keys that were loaded (never the values). Warns when the file
    can be read by group or others.
    """
    env = os.environ if env is None else env
    path = Path(path)
    if not path.exists():
        return []
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        log.warning("%s has loose permissions %o. Run: chmod 600 %s", path, mode, path)
    loaded = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in env:
            env[key] = value
            loaded.append(key)
    return loaded


def require_secret(key: str, env: dict | None = None) -> str:
    env = os.environ if env is None else env
    value = env.get(key, "")
    if not value:
        raise ConfigError(f"{key} is not set. Put it in /etc/monika/secrets.env (mode 600).")
    return value
