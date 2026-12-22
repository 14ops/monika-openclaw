"""Config, secrets loading, .gitignore and log redaction."""

import logging
import os
import subprocess
from pathlib import Path

import pytest

from monika.desk.config import ConfigError, KNOWN_MODELS, load_config, load_env_file, require_secret, validate_config
from monika.desk.logsafe import RedactingFilter, redact_trace
from monika.desk.tools.google import write_private

REPO = Path(__file__).resolve().parents[1]


def test_shipped_config_has_blank_model_and_fails_clearly():
    cfg = load_config(REPO / "config" / "desk.toml", env={})
    assert cfg.model == ""
    assert cfg.github_repo == "14ops/just-monika2" and cfg.memory_enabled is False
    with pytest.raises(ConfigError) as e:
        validate_config(cfg)
    for m in KNOWN_MODELS:
        assert m in str(e.value)


def test_model_env_override():
    cfg = load_config(REPO / "config" / "desk.toml", env={"MONIKA_MODEL": "claude-haiku-5-5"})
    assert cfg.model == "claude-haiku-5-5"
    validate_config(cfg)


def test_config_has_no_secrets():
    text = (REPO / "config" / "desk.toml").read_text()
    assert "sk-ant" not in text and "ghp_" not in text and "github_pat" not in text


def test_env_file_loads_without_override(tmp_path, caplog):
    f = tmp_path / "secrets.env"
    f.write_text("# comment\nANTHROPIC_API_KEY=sk-ant-test123456\nexport GITHUB_TOKEN='gh-abc'\n")
    os.chmod(f, 0o644)
    env = {"GITHUB_TOKEN": "already"}
    with caplog.at_level(logging.WARNING):
        loaded = load_env_file(f, env)
    assert loaded == ["ANTHROPIC_API_KEY"]
    assert env == {"GITHUB_TOKEN": "already", "ANTHROPIC_API_KEY": "sk-ant-test123456"}
    assert "loose permissions" in caplog.text
    assert "sk-ant-test123456" not in caplog.text


def test_require_secret():
    with pytest.raises(ConfigError):
        require_secret("ANTHROPIC_API_KEY", {})


def test_write_private_is_mode_600(tmp_path):
    p = tmp_path / "sub" / "google_token.json"
    write_private(p, "{}")
    assert oct(p.stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("path", ["secrets.env", "config/secrets.env", "google_token.json",
                                  "monika/desk/google_token.json", "client_secret_123.json"])
def test_gitignore_blocks_secrets(path):
    r = subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=REPO)
    assert r.returncode == 0, f"{path} is not ignored"


def test_log_filter_redacts_secrets_and_pii():
    filt = RedactingFilter(secrets=["sk-ant-supersecretvalue"])
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "key %s mail %s",
                            ("sk-ant-supersecretvalue", "lee@example.com"), None)
    filt.filter(rec)
    msg = rec.getMessage()
    assert "supersecret" not in msg and "lee@" not in msg and "[SECRET]" in msg


def test_trace_redaction():
    filt = RedactingFilter(secrets=[])
    out = redact_trace({"spans": [{"meta": "from seth@example.com"}]}, filt)
    assert "seth@example.com" not in str(out)
