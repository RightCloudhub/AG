"""Offline checks for the one-command Web launcher and safe startup failures."""

from __future__ import annotations

import errno
import importlib.util
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agentic_graphrag.config import get_config, get_settings

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("run_webapp", ROOT / "scripts/run_webapp.py")
assert SPEC and SPEC.loader
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


@pytest.fixture
def isolated_launcher(tmp_path, monkeypatch):
    # Never let pytest tracebacks render credentials inherited from the host.
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("LLM_API_KEY=launcher-test-value\n", encoding="utf-8")
    get_settings.cache_clear()
    get_config.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
    get_config.cache_clear()


def test_dotenv_is_data_and_exported_settings_win(isolated_launcher, monkeypatch):
    env_file = isolated_launcher / ".env"
    content = (
        "LLM_API_KEY='$(touch should-not-exist)'\n"
        "AGR_ALLOW_LLM=0\nAGR_API_PORT=8001\nAGR_PROFILE=hybrid\n"
        "AGR_INGEST_INLINE=0\nAGR_PERSIST_LOCAL_STORES=0\n"
    )
    env_file.write_text(content, encoding="utf-8")
    monkeypatch.setenv("AGR_API_PORT", "8002")

    assert launcher.configure_environment() == ("127.0.0.1", 8002)
    assert os.environ["AGR_WEB_ORIGIN"] == "http://localhost:8002"
    assert os.environ["AGR_ALLOW_LLM"] == "0"
    assert os.environ["AGR_INGEST_INLINE"] == "0"
    assert os.environ["AGR_PERSIST_LOCAL_STORES"] == "0"
    assert os.environ["AGR_PROFILE"] == "hybrid"
    assert os.environ["LLM_API_KEY"] == "$(touch should-not-exist)"
    assert not (isolated_launcher / "should-not-exist").exists()
    assert env_file.read_text(encoding="utf-8") == content


def test_defaults_enable_models_and_uploads(isolated_launcher, capsys):
    assert launcher.configure_environment() == ("127.0.0.1", 8000)
    assert launcher.validate_configuration().public_origin == "http://localhost:8000"
    output = capsys.readouterr().out
    assert "真实模型：开启" in output
    assert "上传自动处理：开启" in output
    assert "存储：offline" in output
    assert os.environ["AGR_PERSIST_LOCAL_STORES"] == "1"
    assert "本地持久化：开启" in output
    assert "launcher-test-value" not in output


def test_explicit_origin_and_legacy_profile_are_preserved(isolated_launcher, monkeypatch, capsys):
    monkeypatch.setenv("AGR_WEB_ORIGIN", "https://graphrag.example.com")
    monkeypatch.setenv("AGR_USE_LIVE_STORES", "1")
    launcher.configure_environment()
    assert launcher.validate_configuration().public_origin == "https://graphrag.example.com"
    assert "存储：live" in capsys.readouterr().out


@pytest.mark.parametrize("port", ["abc", "0", "65536"])
def test_invalid_port_fails_before_binding(isolated_launcher, monkeypatch, capsys, port):
    monkeypatch.setenv("AGR_API_PORT", port)
    bind = MagicMock()
    monkeypatch.setattr(launcher.socket, "create_server", bind)
    assert launcher.main(check_only=True) == 1
    bind.assert_not_called()
    assert "AGR_API_PORT" in capsys.readouterr().err


def test_missing_key_fails_but_explicit_offline_is_allowed(isolated_launcher, monkeypatch, capsys):
    (isolated_launcher / ".env").write_text("", encoding="utf-8")
    assert launcher.main(check_only=True) == 1
    assert "LLM_API_KEY" in capsys.readouterr().err
    monkeypatch.setenv("AGR_ALLOW_LLM", "0")
    launcher.validate_configuration()


def test_validation_errors_do_not_print_secret_input(isolated_launcher, monkeypatch, capsys):
    monkeypatch.setenv("MODEL_SECRETS", "secret-value-that-is-not-json")
    assert launcher.main(check_only=True) == 1
    output = capsys.readouterr()
    assert "secret-value-that-is-not-json" not in output.out + output.err


def test_unknown_profile_is_reported_without_starting(isolated_launcher, monkeypatch, capsys):
    monkeypatch.setenv("AGR_PROFILE", "unknown")
    assert launcher.main(check_only=True) == 1
    assert "AGR_PROFILE" in capsys.readouterr().err


def test_check_only_never_constructs_application(isolated_launcher, monkeypatch):
    listener = MagicMock()
    monkeypatch.setattr(launcher.socket, "create_server", MagicMock(return_value=listener))
    server = MagicMock()
    monkeypatch.setattr(launcher.uvicorn, "Server", server)
    assert launcher.main(check_only=True) == 0
    server.assert_not_called()
    listener.__exit__.assert_called_once()


def test_occupied_port_does_not_start_a_second_worker(isolated_launcher, monkeypatch, capsys):
    bind = MagicMock(side_effect=OSError(errno.EADDRINUSE, "Address already in use"))
    monkeypatch.setattr(launcher.socket, "create_server", bind)
    server = MagicMock()
    monkeypatch.setattr(launcher.uvicorn, "Server", server)
    assert launcher.main() == 1
    server.assert_not_called()
    assert "端口占用" in capsys.readouterr().err


@pytest.mark.parametrize("started", [True, False])
def test_server_uses_reserved_socket_and_reports_startup_failure(
    isolated_launcher, monkeypatch, started
):
    listener = MagicMock()
    monkeypatch.setattr(launcher.socket, "create_server", MagicMock(return_value=listener))
    monkeypatch.setattr(launcher, "setup_logging", MagicMock())
    server = MagicMock(started=started)
    factory = MagicMock(return_value=server)
    monkeypatch.setattr(launcher.uvicorn, "Server", factory)
    assert launcher.main() == (0 if started else 1)
    server.run.assert_called_once_with(sockets=[listener.__enter__.return_value])
    config = factory.call_args.args[0]
    assert config.app == "agentic_graphrag.webapp.app:create_app"
    assert config.factory and config.lifespan == "on"


def test_shell_help_works_from_another_directory_without_setup(tmp_path):
    script = ROOT / "scripts/run_webapp.sh"
    assert script.stat().st_mode & 0o111
    subprocess.run(["bash", "-n", str(script)], check=True)
    result = subprocess.run(
        [str(script), "--help"],
        cwd=tmp_path,
        env={"PATH": os.defpath},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "AGR_ALLOW_LLM" in result.stdout
    assert "--check" in result.stdout


def test_ctrl_c_exits_cleanly(monkeypatch):
    monkeypatch.setattr(launcher, "run", MagicMock(side_effect=KeyboardInterrupt))
    assert launcher.main() == 130
