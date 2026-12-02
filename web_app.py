"""本地网页入口：复用 workflow.py，不增加第三个 Agent。"""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from request_input import (
    validate_requirement,
    normalize_headcounts,
    headcount_text,
)
from terminal_report import load_saved_report
from evaluation.time_policy import (
    get_time_policy,
    time_requirement_text,
    extract_optional_advice,
)
ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "web"
PYTHON = sys.executable
STAGES = [
    {"name": "搜索官方活动资料", "label": "检索官方案例", "agent": "评估 Agent", "hint": "定位目标学院，仅检索学校官网、青春聊大和本学院网站"},
    {"name": "清理文章正文", "label": "读取与清理正文", "agent": "评估 Agent", "hint": "提取活动报道正文，保留来源"},
    {"name": "生成策划参考建议", "label": "整理借鉴建议", "agent": "评估 Agent", "hint": "区分历史事实、本次建议和待确认事项"},
    {"name": "策划Agent生成V1", "label": "生成初版方案", "agent": "策划 Agent", "hint": "根据你的需求与往届案例生成一份方案"},
    {"name": "评估Agent初审V1", "label": "初审与时间核算", "agent": "评估 Agent", "hint": "检查需求约束、引用依据和流程时长"},
    {"name": "策划Agent修改为V2", "label": "根据意见修改", "agent": "策划 Agent", "hint": "仅在需要修改时执行，最多修改一次"},
    {"name": "评估Agent复查V2", "label": "复查并交付", "agent": "评估 Agent", "hint": "核对旧问题与新增问题，如实给出最终结论"},
]
JOBS = {}
JOBS_LOCK = threading.RLock()
START_TOKEN = secrets.token_urlsafe(32)


def form_text(data, name, label, maximum, required=True):
    value = data.get(name, "")
    if not isinstance(value, str):
        raise ValueError(f"{label}格式不正确")
    value = value.strip()
    if required and not value:
        raise ValueError(f"请填写{label}")
    if len(value) > maximum:
        raise ValueError(f"{label}不能超过{maximum}字")
    return value


def build_requirement(data):
    unit = form_text(data, "target_unit", "目标学院", 80)
    theme = form_text(data, "activity_theme", "活动主题", 40)
    goal = form_text(data, "activity_goal", "活动目标", 500)
    venue = form_text(data, "venue", "场地条件", 200, False)
    restrictions = form_text(data, "restrictions", "其他限制", 1000, False)
    numbers = {}
    for name, label in [("expected_participants", "预计人数"), ("duration_minutes", "最长活动时间")]:
        value = data.get(name)
        if type(value) is not int or not 1 <= value <= 999999:
            raise ValueError(f"{label}须为1至999999的整数")
        numbers[name] = value
    time_request = {
        "duration_minutes": numbers["duration_minutes"],
        "allow_time_flex": data.get(
            "allow_time_flex", False
        ),
        "time_flex_minutes": data.get(
            "time_flex_minutes",
            10 if data.get("allow_time_flex") is True else 0,
        ),
    }

    time_policy = get_time_policy(time_request)
    raw = form_text(data, "search_keywords", "检索关键词", 250, False)
    keywords = list(dict.fromkeys(word.strip() for word in re.split(r"[,，、;；\n]", raw) if word.strip() and word.strip().lower() not in {"无", "没有", "默认", "none", "null"})) or [theme]
    fictional = data.get("is_fictional_requirement", False)
    if type(fictional) is not bool:
        raise ValueError("模拟需求选项格式不正确")
    text = "\n".join([
        "请为聊城大学设计一份校园活动策划草案。",
        f"目标学院：{unit}。", f"活动主题：{theme}。", f"活动目标：{goal}。",
        f"预计参加人数：{numbers['expected_participants']}人。",
        time_requirement_text(time_request),
        f"场地条件：{venue or '待确认'}。", f"其他限制：{restrictions or '无额外指定'}。",
        "先检索目标学院、聊城大学官网和青春聊大的相关往届资料，提供借鉴建议，再生成活动策划方案。",
        "活动日期和人员姓名如未提供，保留待确认。",
        "不预测费用，物资只说明需求、建议获取方式和待确认条件。",
        "本需求为虚构模拟，不代表已确定举办活动。" if fictional else "本需求为活动策划请求，不代表审批或资源已落实。",
    ])
    return validate_requirement({
        "task_id": "req_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(4),
        "request_text": text, "target_unit": unit, "activity_theme": theme,
        "activity_goal": goal, **numbers, "venue": venue or "待确认",
        "restrictions": restrictions or "无额外指定", "budget": None,
        "is_fictional_requirement": fictional, "search_keywords": keywords,
        "max_articles": 4, "request_origin": "web_form",
        "allow_time_flex": time_policy["allow_time_flex"],
        "time_flex_minutes": time_policy["time_flex_minutes"],
    })


def model_config():
    """模型配置仅由启动服务的终端提供。"""
    labels = {
        "CAMPUS_LLM_BASE_URL": "模型服务地址",
        "CAMPUS_LLM_MODEL": "模型名称",
        "CAMPUS_LLM_API_KEY": "API Key",
    }

    values = {}

    for name, label in labels.items():
        value = os.environ.get(name, "").strip()

        if not value:
            raise ValueError(
                f"缺少{label}，请在启动终端设置环境变量：{name}"
            )

        if (
            len(value) > 4096
            or any(char in value for char in ("\r", "\n", "\x00"))
        ):
            raise ValueError(f"{label}格式不正确，请检查终端配置")

        if name == "CAMPUS_LLM_API_KEY" and not value.isascii():
            raise ValueError(
                "API Key包含非英文字符，请从服务控制台重新复制真实密钥。"
            )

        values[name] = value

    try:
        address = urlsplit(values["CAMPUS_LLM_BASE_URL"])
        valid = (
            address.scheme == "https"
            and bool(address.hostname)
            and not address.username
            and not address.password
            and not address.query
            and not address.fragment
        )
    except ValueError:
        valid = False

    if not valid:
        raise ValueError(
            "模型服务地址格式不正确，请在终端填写有效的 HTTPS Base URL"
        )

    return values

def hide_service_values(value, config):
    """向浏览器展示内容前，隐藏模型服务配置值。"""
    if isinstance(value, dict):
        return {
            key: hide_service_values(item, config)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [
            hide_service_values(item, config)
            for item in value
        ]

    if not isinstance(value, str):
        return value

    replacements = set()

    for name in (
        "CAMPUS_LLM_BASE_URL",
        "CAMPUS_LLM_MODEL",
        "CAMPUS_LLM_API_KEY",
    ):
        configured = config.get(name, "")
        if configured:
            replacements.add(configured)

    base_url = config.get("CAMPUS_LLM_BASE_URL", "")
    if base_url:
        address = urlsplit(base_url)
        if address.hostname:
            replacements.add(address.hostname)

    for configured in sorted(
        replacements, key=len, reverse=True
    ):
        value = value.replace(
            configured, "[服务配置已隐藏]"
        )

    return value

def append_event(job, kind, **data):
    with JOBS_LOCK:
        job["events"].append({"type": kind, "time": datetime.now().strftime("%H:%M:%S"), **data})


def result_for(run_dir):
    report = load_saved_report(run_dir)
    state = json.loads((run_dir / "workflow_result.json").read_text(encoding="utf-8-sig"))
    plan = json.loads((run_dir / "final_plan.json").read_text(encoding="utf-8-sig"))
    review_path = run_dir / "final_review.json"
    if not review_path.is_file():
        review_path = Path(state["final_review_file"])
    review = json.loads(review_path.read_text(encoding="utf-8-sig"))
    return {
        "decision": state["decision"], "revision_count": state.get("revision_count", 0),
        "version": plan.get("version"), "plan_text": plan["plan_text"],
        "research_advice": plan.get("research_advice", ""),
        "revision_notes": plan.get("revision_notes", ""),
        "time_check": review.get("time_check", {}),
        "time_summary": (
            review.get("time_check", {}).get("summary", "")
        ),
        "optional_advice": (
                review.get("optional_advice")
                or extract_optional_advice(
            review.get("review_text", "")
        )
        ),
        "sources": [{k: s.get(k, "") for k in ("reference", "title", "url")} for s in plan.get("sources", [])],
        "report": report,
    }


def execute_job(job, config):
    secret = config["CAMPUS_LLM_API_KEY"]
    env = os.environ.copy()
    env.update(config)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    event_token = secrets.token_hex(24)
    env["CAMPUS_EVENT_TOKEN"] = event_token
    prefix = "@@CAMPUS_EVENT:" + event_token + "@@"
    run_dir = None
    failure_reason = None
    try:
        command = [str(PYTHON), "-X", "utf8", "-B", "-u", str(ROOT / "workflow.py"), "--request", str(job["request_file"]), "--events"]
        with subprocess.Popen(command, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as process:
            for line in process.stdout:
                line = line.rstrip("\r\n")
                if line.startswith(prefix):
                    event = json.loads(line[len(prefix):])
                    kind = event.pop("type")
                    if kind == "run_created":
                        candidate = Path(event["run_dir"]).resolve()
                        candidate.relative_to((ROOT / "workflow_runs").resolve())
                        run_dir = candidate
                    if kind == "stage_started":
                        job["current_stage"] = event["stage"]
                    if kind == "stage_completed":
                        job["completed_stages"].append(event["stage"])
                    if kind != "run_created":
                        append_event(
                            job,
                            kind,
                            **hide_service_values(event, config)
                        )
                elif line.strip():
                        safe_line = hide_service_values(
                            line, config
                        )
                        append_event(
                            job, "log", message=safe_line
                        )

                        if "ToolError:" in safe_line:
                            code = safe_line.rsplit(
                                "ToolError:", 1
                            )[1].strip()

                            if code.startswith(
                                    "robots_unavailable:"
                            ):
                                cause = code.split(":", 1)[1]

                                descriptions = {
                                    "http_connection_failed":
                                        "网络连接、超时或证书检查失败",
                                    "dns_failed":
                                        "域名解析失败",
                                    "http_403":
                                        "服务器拒绝了规则文件请求",
                                    "http_429":
                                        "网站请求过于频繁",
                                    "http_500":
                                        "网站服务器内部错误",
                                    "http_502":
                                        "网站网关异常",
                                    "http_503":
                                        "网站服务暂时不可用",
                                    "http_504":
                                        "网站网关超时",
                                }

                                detail = descriptions.get(
                                    cause, cause
                                )

                                failure_reason = (
                                    "检索尚未开始：网站访问规则"
                                    f"读取失败（{detail}）。"
                                    "请检查网络后重试。"
                                )

                            elif code == "robots_disallowed":
                                failure_reason = (
                                    "检索已停止：网站访问规则"
                                    "不允许当前程序读取该页面。"
                                )
            return_code = process.wait()
        if return_code or run_dir is None:
            raise RuntimeError(
                failure_reason
                or "本次流程未完成，请展开实时运行记录查看原因。"
            )
        state = json.loads((run_dir / "workflow_result.json").read_text(encoding="utf-8-sig"))
        if state.get("task_id") != job["task_id"]:
            raise ValueError("本轮结果与提交的需求不对应，停止展示")
        result = result_for(run_dir)
        result = hide_service_values(result, config)
        with JOBS_LOCK:
            job["result"] = result
            job["status"] = "completed"
            job["current_stage"] = None
        append_event(job, "ready", decision=result["decision"])
    except Exception as exc:
        message = (
            hide_service_values(str(exc), config)
            if isinstance(exc, (ValueError, RuntimeError))
            else "本次运行异常，请查看运行记录和终端。"
        )
        with JOBS_LOCK:
            job["status"] = "failed"
            job["error"] = message
        append_event(job, "failed", message=message)
    finally:
        config.clear()
        env.clear()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # 不记录请求正文、口令或 API Key。
        return

    def respond(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def valid_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def authorized(self):
        return secrets.compare_digest(self.headers.get("X-Campus-Token", ""), START_TOKEN)

    def do_GET(self):
        if not self.valid_host():
            return self.respond(403, {"error": "请从本机启动地址打开页面"})
        parsed = urlsplit(self.path)
        if parsed.path == "/api/config":
            return self.respond(200, {
                "token": START_TOKEN,
                "stages": STAGES,
            })
        if parsed.path == "/api/job":
            if not self.authorized():
                return self.respond(403, {"error": "页面已过期，请刷新后重试"})
            query = parse_qs(parsed.query)
            try:
                cursor = max(0, int(query.get("after", ["0"])[0]))
            except ValueError:
                return self.respond(400, {"error": "记录位置无效"})
            with JOBS_LOCK:
                job = JOBS.get(query.get("id", [""])[0])
                if not job:
                    return self.respond(404, {"error": "未找到这次运行，服务重启后请重新提交"})
                events = job["events"][cursor:cursor + 150]
                payload = {"id": job["id"], "status": job["status"], "current_stage": job["current_stage"], "completed_stages": list(job["completed_stages"]), "events": events, "cursor": cursor + len(events), "has_more": cursor + len(events) < len(job["events"]), "result": job.get("result"), "error": job.get("error")}
            return self.respond(200, payload)
        files = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/styles.css": ("styles.css", "text/css; charset=utf-8"), "/favicon.svg": ("favicon.svg", "image/svg+xml")}
        if parsed.path in files:
            name, mime = files[parsed.path]
            return self.respond(200, (STATIC / name).read_bytes(), mime)
        return self.respond(404, {"error": "页面不存在"})

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self.valid_host() or not self.authorized() or origin not in {None, f"http://{self.headers.get('Host')}"}:
            return self.respond(403, {"error": "请刷新本机页面后再提交"})
        if self.path != "/api/jobs":
            return self.respond(404, {"error": "操作不存在"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32768:
                raise ValueError("提交内容过长或为空")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("提交内容格式不正确")
            requirement = build_requirement(data)
            config = model_config()
            with JOBS_LOCK:
                if any(job["status"] == "running" for job in JOBS.values()) or (ROOT / ".workflow.lock").exists():
                    return self.respond(409, {"error": "已有任务正在运行，请等本轮结束后再提交"})
                job_id = secrets.token_urlsafe(24)
                folder = ROOT / "web_runs" / job_id
                folder.mkdir(parents=True, exist_ok=False)
                request_file = folder / "requirement_input.json"
                request_file.write_text(json.dumps(requirement, ensure_ascii=False, indent=2), encoding="utf-8")
                job = {"id": job_id, "task_id": requirement["task_id"], "status": "running", "current_stage": None, "completed_stages": [], "events": [], "request_file": request_file}
                JOBS[job_id] = job
                threading.Thread(target=execute_job, args=(job, config), daemon=True).start()
            return self.respond(202, {"id": job_id})
        except (ValueError, UnicodeError, TypeError) as exc:
            # 返回字段校验原因，不回显提交内容。
            message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else "提交内容格式不正确"
            return self.respond(400, {"error": message})
        except OSError:
            return self.respond(500, {"error": "无法保存本次需求，请检查项目目录的写入权限"})


def main():
    parser = argparse.ArgumentParser(description="聊大活动参谋 · 本地网页")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须为1至65535的整数")
    try:
        startup_config = model_config()
        startup_config.clear()
    except ValueError as exc:
        print(f"启动失败：{exc}", flush=True)
        return 1
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print("启动失败：端口可能已被占用。请更换 --port 后重试。")
        return 1
    print(f"聊大活动参谋已启动：http://127.0.0.1:{args.port}", flush=True)
    print("请保持此终端开启；按 Ctrl+C 关闭网页服务。运行中的策划请等待结束。", flush=True)
    if args.open:
        webbrowser.open(f"http://127.0.0.1:{args.port}")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n网页服务已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
