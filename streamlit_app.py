# -*- coding: utf-8 -*-
"""Streamlit Cloud 云端入口（路线 A）。

设计原则：
- 原版前端 web/index.html、app.js、styles.css、favicon.svg 原样保留；
- 后端核心 workflow.py、evaluation/、planner/ 与本地 web_app.py 不改；
- 本文件只提供一层云端路由：把原版前端需要的 /api/config、/api/jobs、
  /api/job 接口接到 web_app.py 里已有的需求组装、任务执行、结果读取逻辑上。

本地运行：
    streamlit run streamlit_app.py
云端部署：Main file path 指向本文件，模型参数填在 Streamlit Secrets。
"""
import asyncio
import json
import os
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import streamlit as st
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))

import web_app as wa  # noqa: E402

MODEL_KEYS = (
    "CAMPUS_LLM_BASE_URL",
    "CAMPUS_LLM_MODEL",
    "CAMPUS_LLM_API_KEY",
)

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}


def _secret(name: str) -> str:
    """优先读 Streamlit Secrets，回退进程环境变量。"""
    try:
        value = st.secrets.get(name, "")
        if value:
            return str(value)
    except Exception:
        pass
    return os.environ.get(name, "")


def ensure_env() -> None:
    """把 Secrets 合并进进程环境，供 web_app.model_config() 读取。"""
    for key in MODEL_KEYS:
        value = _secret(key)
        if value:
            os.environ[key] = value


# ---------------------------------------------------------------------------
# 静态页面：直接托管原版 web/ 目录，HTML/CSS/JS 不做改动
# ---------------------------------------------------------------------------


async def serve_static(request: Request) -> Response:
    name, mime = STATIC_FILES[request.url.path]
    body = (wa.STATIC / name).read_bytes()
    return Response(
        body,
        media_type=mime,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


# ---------------------------------------------------------------------------
# 后端接口：与原版 web_app.py 的行为保持一致
# ---------------------------------------------------------------------------


async def api_config(request: Request) -> JSONResponse:
    return JSONResponse({"token": wa.START_TOKEN, "stages": wa.STAGES})


async def api_jobs(request: Request) -> JSONResponse:
    try:
        length = int(request.headers.get("Content-Length", "0"))
        if not 0 < length <= 32768:
            raise ValueError("提交内容过长或为空")
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("提交内容格式不正确")

        requirement = wa.build_requirement(data)
        ensure_env()
        config = wa.model_config()

        with wa.JOBS_LOCK:
            if any(job["status"] == "running" for job in wa.JOBS.values()) or (
                wa.ROOT / ".workflow.lock"
            ).exists():
                return JSONResponse(
                    {"error": "已有任务正在运行，请等本轮结束后再提交"}, status_code=409
                )

            job_id = secrets.token_urlsafe(24)
            folder = wa.ROOT / "web_runs" / job_id
            folder.mkdir(parents=True, exist_ok=False)
            request_file = folder / "requirement_input.json"
            request_file.write_text(
                json.dumps(requirement, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            job = {
                "id": job_id,
                "task_id": requirement["task_id"],
                "status": "running",
                "current_stage": None,
                "completed_stages": [],
                "events": [],
                "request_file": request_file,
            }
            wa.JOBS[job_id] = job
            threading.Thread(
                target=wa.execute_job, args=(job, config), daemon=True
            ).start()

        return JSONResponse({"id": job_id}, status_code=202)
    except (ValueError, UnicodeError, TypeError, json.JSONDecodeError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "提交内容格式不正确"
        return JSONResponse({"error": message}, status_code=400)
    except OSError:
        return JSONResponse(
            {"error": "无法保存本次需求，请检查项目目录的写入权限"}, status_code=500
        )


async def api_job(request: Request) -> JSONResponse:
    query = request.query_params
    try:
        cursor = max(0, int(query.get("after", ["0"])[0]))
    except (ValueError, TypeError):
        return JSONResponse({"error": "记录位置无效"}, status_code=400)

    with wa.JOBS_LOCK:
        job = wa.JOBS.get(query.get("id", [""])[0])
        if not job:
            return JSONResponse(
                {"error": "未找到这次运行，服务重启后请重新提交"}, status_code=404
            )
        events = job["events"][cursor : cursor + 150]
        payload = {
            "id": job["id"],
            "status": job["status"],
            "current_stage": job["current_stage"],
            "completed_stages": list(job["completed_stages"]),
            "events": events,
            "cursor": cursor + len(events),
            "has_more": cursor + len(events) < len(job["events"]),
            "result": job.get("result"),
            "error": job.get("error"),
        }
    return JSONResponse(payload)


ROUTES = [
    Route("/", serve_static, methods=["GET"]),
    Route("/app.js", serve_static, methods=["GET"]),
    Route("/styles.css", serve_static, methods=["GET"]),
    Route("/favicon.svg", serve_static, methods=["GET"]),
    Route("/api/config", api_config, methods=["GET"]),
    Route("/api/jobs", api_jobs, methods=["POST"]),
    Route("/api/job", api_job, methods=["GET"]),
]


@asynccontextmanager
async def _lifespan(app):
    ensure_env()
    yield


# st.App 实例会被 `streamlit run` 的 ASGI 发现机制识别，
# 自定义路由优先于 Streamlit 内部路由生效。
app = st.App(
    "cloud_ui.py",
    routes=ROUTES,
    lifespan=_lifespan,
)
