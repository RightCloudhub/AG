#!/usr/bin/env python3
"""Configure and launch the Web application; invoked by run_webapp.sh."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from pydantic import ValidationError

from agentic_graphrag.bootstrap import ProfileError, missing_credentials, resolve_runtime_profile
from agentic_graphrag.config import get_config, get_settings, runtime_dir
from agentic_graphrag.observability.logging_setup import setup_logging
from agentic_graphrag.webapp.settings import WebSettings

ROOT = Path(__file__).resolve().parents[1]
TRUTHY = {"1", "true", "yes", "on"}


def configure_environment() -> tuple[str, int]:
    """Load dotenv as data and preserve explicit environment overrides."""
    os.chdir(ROOT)
    load_dotenv(ROOT / ".env", override=False)
    os.environ.setdefault("AGR_ALLOW_LLM", "1")
    os.environ.setdefault("AGR_INGEST_INLINE", "1")
    os.environ.setdefault("AGR_PERSIST_LOCAL_STORES", "1")
    host = os.environ.get("AGR_API_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("AGR_API_PORT", "8000"))
    except ValueError:
        raise ValueError("AGR_API_PORT 必须是 1–65535 之间的整数") from None
    if not 1 <= port <= 65535:
        raise ValueError("AGR_API_PORT 必须是 1–65535 之间的整数")
    browser_host = "localhost" if host in {"127.0.0.1", "0.0.0.0", "::", "::1"} else host
    if ":" in browser_host:
        browser_host = f"[{browser_host}]"
    os.environ.setdefault("AGR_WEB_ORIGIN", f"http://{browser_host}:{port}")
    return host, port


def validate_configuration() -> WebSettings:
    """Check local settings without initializing stores or issuing model requests."""
    settings, cfg = get_settings(), get_config()
    profile = resolve_runtime_profile(
        llm_api_key=settings.llm_api_key,
        llm_auth_required=settings.llm_auth_required,
        model_roles_configured=bool(cfg.models.roles),
    )
    wants_llm = os.environ.get("AGR_ALLOW_LLM", "").strip().lower() in TRUTHY
    if wants_llm and not profile.allow_llm:
        raise ValueError("请在 .env 配置 LLM_API_KEY；离线运行可设置 AGR_ALLOW_LLM=0")
    missing = missing_credentials(profile, settings)
    if missing:
        raise ValueError("缺少存储配置：" + ", ".join(missing))
    web = WebSettings()
    print(f"访问地址：{web.public_origin}（请使用此来源登录）", flush=True)
    inline = os.environ["AGR_INGEST_INLINE"].lower() in {"1", "true", "yes"}
    print(
        f"存储：{profile.profile.value}；真实模型：{'开启' if profile.allow_llm else '关闭'}；"
        f"上传自动处理：{'开启' if inline else '关闭'}",
        flush=True,
    )
    persistent = settings.persist_local_stores and profile.profile.value != "eval"
    print(
        f"本地持久化：{'开启' if persistent else '关闭'}；数据目录：{runtime_dir(cfg)}",
        flush=True,
    )
    return web


def run(*, check_only: bool = False) -> int:
    host, port = configure_environment()
    validate_configuration()
    # Reserve the port before the app creates stores or starts an ingest worker.
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.create_server((host, port), family=family) as listener:
        if check_only:
            print("本地配置和端口检查通过；未测试远程服务连接。", flush=True)
            return 0
        setup_logging()
        print("按 Ctrl+C 停止应用。", flush=True)
        server = uvicorn.Server(
            uvicorn.Config(
                "agentic_graphrag.webapp.app:create_app",
                factory=True,
                host=host,
                port=port,
                lifespan="on",
            )
        )
        server.run(sockets=[listener])
        return 0 if server.started else 1


def main(*, check_only: bool = False) -> int:
    try:
        return run(check_only=check_only)
    except KeyboardInterrupt:
        return 130
    except ProfileError:
        print("AGR_PROFILE 必须是 offline、live、hybrid 或 eval", file=sys.stderr)
    except ValidationError as exc:
        # Pydantic input values can contain credentials; only report field names.
        fields = [".".join(map(str, error["loc"])) for error in exc.errors(include_input=False)]
        print("配置无效，请检查：" + ", ".join(fields), file=sys.stderr)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    except OSError as exc:
        print(
            f"启动失败：{exc.strerror}。请检查端口占用和文件权限；可用 AGR_API_PORT 更换端口。",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(check_only="--check" in sys.argv[1:]))
