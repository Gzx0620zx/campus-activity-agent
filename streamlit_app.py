# -*- coding: utf-8 -*-
"""Streamlit 部署入口：复用现有 workflow.py 双 Agent 主流程，不新增第三个 Agent。

本地运行：
    streamlit run streamlit_app.py
云端部署：在 Streamlit Community Cloud 中把 Main file path 指向本文件，
模型参数在 Secrets 中配置，不要写入仓库。
"""
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from request_input import (  # noqa: E402
    validate_requirement,
    normalize_headcounts,
    headcount_text,
)
from terminal_report import load_saved_report  # noqa: E402
from evaluation.time_policy import (  # noqa: E402
    get_time_policy,
    time_requirement_text,
    extract_optional_advice,
)

MODEL_KEYS = ("CAMPUS_LLM_BASE_URL", "CAMPUS_LLM_MODEL", "CAMPUS_LLM_API_KEY")

STAGES = [
    {"name": "搜索官方活动资料", "label": "检索官方案例", "agent": "评估 Agent", "hint": "定位目标学院，仅检索学校官网、青春聊大和本学院网站"},
    {"name": "清理文章正文", "label": "读取与清理正文", "agent": "评估 Agent", "hint": "提取活动报道正文，保留来源"},
    {"name": "生成策划参考建议", "label": "整理借鉴建议", "agent": "评估 Agent", "hint": "区分历史事实、本次建议和待确认事项"},
    {"name": "策划Agent生成V1", "label": "生成初版方案", "agent": "策划 Agent", "hint": "根据你的需求与往届案例生成一份方案"},
    {"name": "评估Agent初审V1", "label": "初审与时间核算", "agent": "评估 Agent", "hint": "检查需求约束、引用依据和流程时长"},
    {"name": "策划Agent修改为V2", "label": "根据意见修改", "agent": "策划 Agent", "hint": "仅在需要修改时执行，最多修改一次"},
    {"name": "评估Agent复查V2", "label": "复查并交付", "agent": "评估 Agent", "hint": "核对旧问题与新增问题，如实给出最终结论"},
]

ROBOTS_FAILURE = {
    "http_connection_failed": "网络连接、超时或证书检查失败",
    "dns_failed": "域名解析失败",
    "http_403": "服务器拒绝了规则文件请求",
    "http_429": "网站请求过于频繁",
    "http_500": "网站服务器内部错误",
    "http_502": "网站网关异常",
    "http_503": "网站服务暂时不可用",
    "http_504": "网站网关超时",
}

VERDICT = {
    "PASS": ("本轮审查通过", "方案已完成本轮检查。场地、设备与审批仍需组织者确认。", "success"),
    "REVISE": ("方案已生成，仍有问题需要处理", "已完成一次修改和复查，仍有待处理事项。请查看“结论与评估”，本轮不会继续自动修改。", "warning"),
    "INCOMPLETE": ("草案已生成，审查尚未完成", "本次未完成有效审查，请阅读评估说明，不能将草案视为已通过。", "error"),
}

STAGE_STATE_LABEL = {
    "waiting": "等待中",
    "active": "进行中",
    "done": "已完成",
    "failed": "未完成",
    "skipped": "无需执行",
    "blocked": "未执行",
}

EXAMPLE = {
    "unit": "计算机学院",
    "theme": "草坪音乐节",
    "goal": "丰富同学课余生活，为同学提供音乐才艺展示和互动交流的机会，兼顾观众参与感。",
    "participants": 120,
    "staff": 10,
    "minutes": 120,
    "venue": "操场，具体位置和使用许可待确认",
    "restrictions": "设备与物资优先校内借用；日期、人员和审批尚未确定。",
    "keywords_raw": "音乐节,草坪音乐节",
    "fictional": True,
    "allow_flex": False,
    "flex_minutes": 10,
}

DEFAULTS = {
    "participants": 30,
    "staff": 5,
    "minutes": 60,
    "flex_minutes": 10,
    "allow_flex": False,
    "fictional": False,
}

CUSTOM_CSS = """
<style>
:root{--brand:#176d78;--ink:#172b43;--paper:#f3f6fa;--line:#e1e9f1;}
.stApp{background:var(--paper);color:var(--ink);}
header[data-testid="stHeader"]{background:transparent;}
#MainMenu{visibility:hidden;}
.block-container{padding-top:1.6rem;max-width:1280px;}

.hero{background:radial-gradient(ellipse at 95% 0%,rgba(71,172,168,.22),transparent 60%),linear-gradient(115deg,#152e47,#1c4858);border:1px solid #234a63;border-radius:24px;padding:38px 42px;color:#fff;margin:6px 0 24px;}
.hero .eyebrow{color:#9acfc9;letter-spacing:2.2px;font-size:10px;font-weight:650;margin:0 0 14px;}
.hero h1{font-size:clamp(26px,3vw,38px);font-weight:650;line-height:1.4;margin:0 0 14px;letter-spacing:1px;}
.hero p{color:#c3d4df;font-size:13px;line-height:1.9;margin:0;}
.hero-tags{display:flex;flex-wrap:wrap;gap:9px;margin-top:22px;}
.hero-tags span{padding:5px 11px;font-size:10px;color:#d4e5eb;border:1px solid rgba(211,235,238,.2);border-radius:6px;background:rgba(255,255,255,.035);}

.kicker{font-size:10px;letter-spacing:1.7px;color:#738b9f;}

[data-testid="stButton"] button[kind="primary"]{background:var(--brand);border-color:var(--brand);border-radius:9px;min-height:50px;font-weight:550;}
[data-testid="stButton"] button[kind="primary"]:hover{background:#125c66;border-color:#125c66;}
[data-testid="stButton"] button[kind="primary"][disabled]{background:#a9bdc1;border-color:#a9bdc1;color:#eef3f4;cursor:not-allowed;}
[data-testid="stButton"] button{border-radius:8px;}
[data-testid="stTextInput"] input,[data-testid="stTextArea"] textarea,[data-testid="stNumberInput"] input{background:#fbfcfe;border:1px solid #dce5ee;border-radius:9px;}
[data-testid="stTabs"] button[aria-selected="true"]{color:var(--brand);}
</style>
"""


def get_secret(name: str) -> str:
    """优先读 Streamlit Secrets，本地无 Secrets 时回退环境变量。"""
    try:
        return st.secrets.get(name, "") or os.environ.get(name, "")
    except Exception:
        return os.environ.get(name, "")


def _probe_host(host: str, port: int = 443, dns_timeout: float = 6.0,
                tcp_timeout: float = 5.0) -> None:
    """启动期网络自检：分别记录 DNS 解析与 TCP 连接结果，不阻塞业务流程。"""
    box: dict = {}

    def resolve() -> None:
        t0 = time.monotonic()
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            ips = list(dict.fromkeys(info[4][0] for info in infos))
            box["ips"] = ips
            box["dns_elapsed"] = time.monotonic() - t0
        except Exception as exc:  # noqa: BLE001 - 自检需记录任意解析异常
            box["error"] = f"{type(exc).__name__}: {exc}"
            box["dns_elapsed"] = time.monotonic() - t0

    resolver = threading.Thread(target=resolve, daemon=True)
    resolver.start()
    resolver.join(dns_timeout)

    if resolver.is_alive():
        print(f"[diag-net] DNS 超时未返回: {host}", flush=True)
        return

    ips = box.get("ips") or []
    dns_msg = f"DNS 完成: host={host} ips={ips} 用时={box.get('dns_elapsed', 0):.2f}s"
    if box.get("error"):
        dns_msg += f" 解析异常={box['error']}"
    print(f"[diag-net] {dns_msg}", flush=True)

    if not ips:
        return

    last_error = None
    for ip in ips[:2]:
        t0 = time.monotonic()
        try:
            sock = socket.create_connection((ip, port), timeout=tcp_timeout)
            sock.close()
            print(
                f"[diag-net] TCP 连通: {host} -> {ip}:{port} "
                f"用时={time.monotonic() - t0:.2f}s",
                flush=True,
            )
            return
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
    print(f"[diag-net] TCP 连接失败: {host} 最后错误={last_error}", flush=True)


@st.cache_resource
def run_startup_net_probe() -> None:
    """进程启动后跑一次网络自检；对照域名用于确认解析器本身是否可用。"""
    hosts = ["example.com", "www.lcu.edu.cn", "youth.lcu.edu.cn"]
    base_url = get_secret("CAMPUS_LLM_BASE_URL")
    if base_url:
        try:
            model_host = urlsplit(base_url).hostname
            if model_host:
                hosts.insert(1, model_host)
        except ValueError:
            pass
    for host in dict.fromkeys(hosts):
        _probe_host(host)


run_startup_net_probe()


def load_model_config() -> dict:
    """读取并校验模型配置；与本地 web_app.model_config 同一套规则。"""
    labels = {
        "CAMPUS_LLM_BASE_URL": "模型服务地址",
        "CAMPUS_LLM_MODEL": "模型名称",
        "CAMPUS_LLM_API_KEY": "API Key",
    }
    values = {}
    for name, label in labels.items():
        value = get_secret(name).strip()
        if not value:
            raise ValueError(f"缺少{label}，请在 Streamlit Secrets 或环境变量中配置：{name}")
        if len(value) > 4096 or any(char in value for char in ("\r", "\n", "\x00")):
            raise ValueError(f"{label}格式不正确，请检查配置")
        if name == "CAMPUS_LLM_API_KEY" and not value.isascii():
            raise ValueError("API Key包含非英文字符，请从服务控制台重新复制真实密钥。")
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
        raise ValueError("模型服务地址格式不正确，请填写有效的 HTTPS Base URL")
    return values


def hide_service_values(value, config: dict):
    """向界面展示内容前，隐藏模型服务配置值。"""
    if isinstance(value, dict):
        return {key: hide_service_values(item, config) for key, item in value.items()}
    if isinstance(value, list):
        return [hide_service_values(item, config) for item in value]
    if not isinstance(value, str):
        return value

    replacements = set()
    for name in MODEL_KEYS:
        configured = config.get(name, "")
        if configured:
            replacements.add(configured)
    base_url = config.get("CAMPUS_LLM_BASE_URL", "")
    if base_url:
        try:
            hostname = urlsplit(base_url).hostname
            if hostname:
                replacements.add(hostname)
        except ValueError:
            pass
    for configured in sorted(replacements, key=len, reverse=True):
        value = value.replace(configured, "[服务配置已隐藏]")
    return value


def find_run_dir(task_id: str):
    """按任务编号定位本轮运行目录；不按时间猜测最新目录。"""
    base = ROOT / "workflow_runs"
    if not base.is_dir():
        return None
    candidates = []
    for folder in base.iterdir():
        state_file = folder / "workflow_result.json"
        if not state_file.is_file():
            continue
        try:
            state = json.loads(state_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if state.get("task_id") == task_id:
            candidates.append(folder)
    if not candidates:
        return None
    return sorted(candidates, key=lambda f: f.stat().st_mtime)[-1]


def result_for(run_dir: Path, config: dict) -> dict:
    """汇总本轮方案、评估与来源，字段口径与本地 web_app.result_for 一致。"""
    report = load_saved_report(run_dir)
    state = json.loads((run_dir / "workflow_result.json").read_text(encoding="utf-8-sig"))
    plan = json.loads((run_dir / "final_plan.json").read_text(encoding="utf-8-sig"))
    review_path = run_dir / "final_review.json"
    if not review_path.is_file():
        review_path = Path(state["final_review_file"])
    review = json.loads(review_path.read_text(encoding="utf-8-sig"))
    result = {
        "decision": state["decision"],
        "revision_count": state.get("revision_count", 0),
        "version": plan.get("version"),
        "plan_text": plan["plan_text"],
        "research_advice": plan.get("research_advice", ""),
        "revision_notes": plan.get("revision_notes", ""),
        "time_check": review.get("time_check", {}),
        "time_summary": review.get("time_check", {}).get("summary", ""),
        "optional_advice": review.get("optional_advice")
        or extract_optional_advice(review.get("review_text", "")),
        "sources": [{k: s.get(k, "") for k in ("reference", "title", "url")} for s in plan.get("sources", [])],
        "report": report,
    }
    return hide_service_values(result, config)


def split_keywords(raw: str, theme: str) -> list:
    words = [w.strip() for w in re.split(r"[,，、;；\n]", raw) if w.strip()]
    words = [w for w in words if w.lower() not in {"无", "没有", "默认", "none", "null"}]
    words = list(dict.fromkeys(words)) or [theme.strip()]
    return words


def stage_label(title: str) -> str:
    for stage in STAGES:
        if stage["name"] == title:
            return stage["label"]
    return title


# ---------- 会话状态 ----------
for key, value in DEFAULTS.items():
    st.session_state.setdefault(key, value)
st.session_state.setdefault("busy", False)
st.session_state.setdefault("result", None)
st.session_state.setdefault("error", None)
st.session_state.setdefault("stage_states", {})
st.session_state.setdefault("output_lines", [])

st.set_page_config(page_title="聊大灵策 · 校园活动策划智能体", layout="wide")
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

st.markdown(
    """
<div class="hero">
  <div class="eyebrow">LIAOCHENG UNIVERSITY · ACTIVITY STUDIO</div>
  <h1>让校园灵感，<br>成为下一场精彩。</h1>
  <p>从聊大往届活动中寻找灵感，为你的班级与社团生成有依据的策划草案。</p>
  <div class="hero-tags"><span>官方案例参考</span><span>全过程可见</span><span>方案评估与完善</span></div>
</div>
""",
    unsafe_allow_html=True,
)

missing = [key for key in MODEL_KEYS if not get_secret(key)]
if missing:
    st.warning("未检测到完整模型配置（" + "、".join(missing) + "）。请在 Streamlit Secrets 或启动环境变量中配置后再提交。")

left, right = st.columns([1.5, 1], gap="large")

# ---------- 左侧：需求表单 ----------
with left:
    head_col, example_col = st.columns([3, 1])
    with head_col:
        st.markdown('<div class="kicker">01 / 活动需求</div>', unsafe_allow_html=True)
        st.subheader("先聊聊你想办的活动")
    with example_col:
        st.write("")
        if st.button("填入音乐节示例 ↗", disabled=st.session_state.busy):
            st.session_state.update(EXAMPLE)
            st.rerun()

    unit = st.text_input("目标学院（可填简称）*", key="unit", max_chars=80, placeholder="例如：计算机学院（支持简称）")
    theme = st.text_input("活动主题 *", key="theme", max_chars=40, placeholder="例如：读书交流、草坪音乐节")
    goal = st.text_area("你希望活动带来什么？*", key="goal", max_chars=500, height=90,
                        placeholder="描述想达到的效果。例如：让更多同学参与分享，避免只有少数人长时间发言。")

    f_col1, f_col2 = st.columns(2)
    with f_col1:
        participants = st.number_input("观众／活动参与者人数（不含工作人员）*", min_value=1, max_value=999999, step=1, key="participants")
        minutes = st.number_input("最长活动时间（分钟）*", min_value=1, max_value=999999, step=1, key="minutes")
        venue = st.text_input("场地条件（选填）", key="venue", max_chars=200, placeholder="例如：普通教室、操场；未确定可以留空")
        keywords_raw = st.text_input("检索关键词（选填）", key="keywords_raw", max_chars=250,
                                     placeholder="例如：音乐节,草坪音乐节",
                                     help="用逗号分隔，最多 6 项；留空或填写“无”时使用活动主题。")
    with f_col2:
        staff = st.number_input("工作人员人数 *", min_value=1, max_value=999999, step=1, key="staff",
                                help="同一人兼任多个岗位只计 1 人，不再计入观众人数。")
        allow_flex = st.checkbox("允许时间浮动", key="allow_flex")
        flex_minutes = st.number_input("最多允许超出（分钟）", min_value=1, max_value=999999, step=1,
                                       disabled=not allow_flex, key="flex_minutes",
                                       help="默认 10 分钟，可自行调整；仍优先按原定时长策划。")
        restrictions = st.text_area("其他限制或特别想法（选填）", key="restrictions", max_chars=1000, height=90,
                                    placeholder="例如：不依赖投影设备、希望分组互动、设备优先校内借用")
        fictional = st.checkbox("这是一条模拟需求，仅用于演示", key="fictional")

    # 实时预览
    total_attendees = int(participants) + int(staff)
    st.caption(f"现场总人数：{total_attendees} 人（观众／活动参与者 {int(participants)} 人＋工作人员 {int(staff)} 人）")
    time_limit = int(minutes) + (int(flex_minutes) if allow_flex else 0)
    if allow_flex:
        st.caption(f"本次可接受的最长时间：{time_limit} 分钟（原定 {int(minutes)} 分钟＋浮动 {int(flex_minutes)} 分钟）")
    else:
        st.caption(f"本次可接受的最长时间：{int(minutes)} 分钟（不允许超时）")

    st.caption("检索范围：学校官网 · 青春聊大 · 目标学院官网，不扩展至其他学院。")

    submitted = st.button("开始生成活动方案", type="primary", disabled=st.session_state.busy or bool(missing))
    if missing:
        st.caption("⚠ 模型配置未就绪，提交按钮已禁用；缺少：" + "、".join(missing))
    else:
        st.caption("✓ 模型配置已就绪（3/3）")
    st.caption("不预测费用。场地、设备和审批保留待确认。")

# ---------- 提交并执行 ----------
if submitted and not st.session_state.busy:
    if missing:
        st.error("模型配置不完整（" + "、".join(missing) + "）。请在 Streamlit Secrets 或启动环境变量中配置后再提交。")
        st.stop()

    try:
        unit_v = unit.strip()
        theme_v = theme.strip()
        goal_v = goal.strip()
        if not unit_v:
            raise ValueError("请填写目标学院")
        if not theme_v:
            raise ValueError("请填写活动主题")
        if not goal_v:
            raise ValueError("请填写活动目标")

        people = normalize_headcounts({
            "participant_count_mode": "separate",
            "expected_participants": int(participants),
            "staff_count": int(staff),
        })
        time_request = {
            "duration_minutes": int(minutes),
            "allow_time_flex": bool(allow_flex),
            "time_flex_minutes": int(flex_minutes) if allow_flex else 0,
        }
        get_time_policy(time_request)

        keywords = split_keywords(keywords_raw, theme_v)
        if not (1 <= len(keywords) <= 6) or any(len(word) > 40 for word in keywords):
            raise ValueError("需要 1 至 6 个非空检索关键词，每项不超过 40 字")

        request_text = "\n".join([
            "请为聊城大学设计一份校园活动策划草案。",
            f"目标学院：{unit_v}。",
            f"活动主题：{theme_v}。",
            f"活动目标：{goal_v}。",
            headcount_text(people),
            time_requirement_text(time_request),
            f"场地条件：{venue.strip() or '待确认'}。",
            f"其他限制：{restrictions.strip() or '无额外指定'}。",
            "先检索目标学院、聊城大学官网和青春聊大的相关往届资料，提供借鉴建议，再生成活动策划方案。",
            "活动日期和人员姓名如未提供，保留待确认。",
            "不预测费用，物资只说明需求、建议获取方式和待确认条件。",
            "本需求为虚构模拟，不代表已确定举办活动。" if fictional else "本需求为活动策划请求，不代表审批或资源已落实。",
        ])

        requirement = {
            "task_id": "req_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(4),
            "is_fictional_requirement": bool(fictional),
            "target_unit": unit_v,
            "activity_theme": theme_v,
            "activity_goal": goal_v,
            "request_text": request_text,
            **people,
            "duration_minutes": int(minutes),
            "allow_time_flex": bool(allow_flex),
            "time_flex_minutes": time_request["time_flex_minutes"],
            "venue": venue.strip() or "待确认",
            "restrictions": restrictions.strip() or "无额外指定",
            "budget": None,
            "search_keywords": keywords,
            "max_articles": 4,
            "request_origin": "streamlit",
        }
        requirement = validate_requirement(requirement)
        config = load_model_config()
    except (ValueError, TypeError) as exc:
        st.error(f"需求校验未通过：{exc}")
        st.stop()

    task_id = requirement["task_id"]
    run_folder = ROOT / "web_runs" / task_id
    try:
        run_folder.mkdir(parents=True, exist_ok=True)
        request_file = run_folder / "requirement_input.json"
        request_file.write_text(json.dumps(requirement, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        traceback.print_exc()
        st.error(f"无法在运行目录写入需求文件：{type(exc).__name__}: {exc}")
        st.stop()

    env = os.environ.copy()
    env.update(config)
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    event_token = secrets.token_hex(24)
    env["CAMPUS_EVENT_TOKEN"] = event_token
    prefix = "@@CAMPUS_EVENT:" + event_token + "@@"

    st.session_state.busy = True
    st.session_state.result = None
    st.session_state.error = None
    st.session_state.stage_states = {}
    st.session_state.output_lines = []

    run_dir = None
    failure_reason = None
    output_lines = []
    stage_states = {}
    command = [
        sys.executable, "-X", "utf8", "-B", "-u",
        str(ROOT / "workflow.py"), "--request", str(request_file), "--events",
    ]

    print(f"[submit] 启动主流程 task_id={task_id}", flush=True)
    status = st.status("正在执行检索、生成、初审与复查…", expanded=True)
    live = st.empty()
    try:
        with subprocess.Popen(
            command, cwd=str(ROOT), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        ) as proc:
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                if line.startswith(prefix):
                    event = json.loads(line[len(prefix):])
                    kind = event.pop("type")
                    if kind == "run_created":
                        candidate = Path(event["run_dir"]).resolve()
                        candidate.relative_to((ROOT / "workflow_runs").resolve())
                        run_dir = candidate
                        print(f"[submit] run_dir={candidate}", flush=True)
                    elif kind == "stage_started":
                        stage_states[event["stage"]] = "active"
                        print(f"[submit] 阶段开始：{event['stage']}", flush=True)
                        live.info(f"进行中：{stage_label(event['stage'])}")
                    elif kind == "stage_completed":
                        stage_states[event["stage"]] = "done"
                        print(f"[submit] 阶段完成：{event['stage']}", flush=True)
                    else:
                        output_lines.append(json.dumps(hide_service_values(event, config), ensure_ascii=False))
                elif line.strip():
                    safe_line = hide_service_values(line, config)
                    output_lines.append(safe_line)
                    status.write(safe_line)
                    print(f"[submit] {safe_line}", flush=True)
                    if "ToolError:" in safe_line:
                        code = safe_line.rsplit("ToolError:", 1)[1].strip()
                        if code.startswith("robots_unavailable:"):
                            cause = code.split(":", 1)[1]
                            detail = ROBOTS_FAILURE.get(cause, cause)
                            failure_reason = f"检索尚未开始：网站访问规则读取失败（{detail}）。请检查网络后重试。"
                        elif code == "robots_disallowed":
                            failure_reason = "检索已停止：网站访问规则不允许当前程序读取该页面。"
        return_code = proc.wait()
        print(f"[submit] 子进程退出码={return_code}", flush=True)
    except Exception as exc:
        traceback.print_exc()
        st.session_state.busy = False
        st.session_state.output_lines = output_lines
        try:
            status.update(state="error")
        except Exception:
            pass
        st.error(f"执行异常：{type(exc).__name__}: {exc}")
        st.stop()

    if return_code != 0 or run_dir is None:
        if run_dir is None:
            run_dir = find_run_dir(task_id)
        if run_dir is None:
            failure_reason = failure_reason or "本次流程未完成，请展开实时运行记录查看原因。"
            st.session_state.busy = False
            st.session_state.error = failure_reason
            st.session_state.output_lines = output_lines
            st.session_state.stage_states = stage_states
            status.update(state="error")
            st.error(failure_reason)
            with st.expander("查看本轮运行日志"):
                st.code("\n".join(output_lines[-40:]), language="text")
            st.stop()

    try:
        state = json.loads((run_dir / "workflow_result.json").read_text(encoding="utf-8-sig"))
        if state.get("task_id") != task_id:
            raise ValueError("本轮结果与提交的需求不对应，停止展示")
        result = result_for(run_dir, config)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        st.session_state.busy = False
        st.session_state.output_lines = output_lines
        status.update(state="error")
        st.error(f"结果读取失败：{exc}")
        st.code("\n".join(output_lines[-40:]), language="text")
        st.stop()

    # 收尾：未执行步骤按最终结论标注
    for stage in STAGES:
        name = stage["name"]
        if name not in stage_states:
            stage_states[name] = "skipped" if result["decision"] == "PASS" else "blocked"
        elif stage_states[name] == "active":
            stage_states[name] = "done" if result["decision"] != "INCOMPLETE" else "failed"

    status.update(state="complete", label="流程执行完成")
    st.session_state.busy = False
    st.session_state.result = result
    st.session_state.stage_states = stage_states
    st.session_state.output_lines = output_lines
    st.rerun()

# ---------- 右侧：实时进度 ----------
with right:
    st.markdown('<div class="kicker">02 / 实时进度</div>', unsafe_allow_html=True)
    st.subheader("从检索到交付，实时可见")

    if st.session_state.stage_states:
        for index, stage in enumerate(STAGES):
            state = st.session_state.stage_states.get(stage["name"], "waiting")
            icon = {"done": "✓", "failed": "!", "active": "▶", "skipped": "—"}.get(state, str(index + 1).zfill(2))
            st.write(f"{icon} **{stage['label']}** · {stage['agent']} ｜ {STAGE_STATE_LABEL.get(state, '等待中')}")
            if state == "active":
                st.caption(stage["hint"])
    else:
        st.caption("等待你的第一个想法。处理进度会随提交实时更新。")

    st.caption("初审通过时，无需修改和复查；最多修改一轮，未解决的问题会如实列出。")

    if st.session_state.output_lines:
        with st.expander("查看实时运行记录"):
            st.code("\n".join(st.session_state.output_lines), language="text")

# ---------- 下方：策划成果 ----------
result = st.session_state.result
if result:
    decision = result["decision"]
    title, description, style = VERDICT.get(decision, ("结论待确认", "请检查本次记录。", "error"))
    advice = str(result.get("optional_advice") or "").strip().replace("**", "")
    if decision == "PASS" and advice:
        title = "本轮审查通过 · 附完善建议"

    st.markdown('<div class="kicker">03 / 策划成果</div>', unsafe_allow_html=True)
    st.subheader("方案，在这里成形")
    banner = getattr(st, style)
    banner(f"**{title}**\n\n{description}")

    meta_cols = st.columns([2, 1])
    with meta_cols[0]:
        if result.get("version") is not None:
            st.caption(f"方案 V{result['version']} ｜ 已修改 {result.get('revision_count', 0)} 次")
        time_summary = str(result.get("time_summary") or "").strip()
        if time_summary:
            st.caption(time_summary)
    with meta_cols[1]:
        st.download_button(
            "下载文字结果 ↓",
            data=result["report"].encode("utf-8-sig"),
            file_name="聊大活动策划结果.txt",
            mime="text/plain;charset=utf-8",
        )

    if advice:
        st.info("完善建议与待确认事项：\n" + advice)

    tab_plan, tab_review, tab_sources = st.tabs(["完整活动方案", "结论与评估", "借鉴依据"])

    with tab_plan:
        st.markdown(result.get("plan_text", "（未找到方案正文）"))

    with tab_review:
        report_text = str(result.get("report") or "")
        start = report_text.find("五、最终评估意见")
        end = report_text.find("六、参考资料", start) if start >= 0 else -1
        review_text = report_text[start:end if end >= 0 else None].strip() if start >= 0 else report_text
        st.text(review_text)
        if result.get("revision_notes"):
            st.markdown("**策划 Agent 的修改说明**")
            st.caption("以下为修改自述，问题是否解决以最终评估为准。")
            st.markdown(result["revision_notes"])

    with tab_sources:
        st.markdown("**本次策划参考建议**")
        st.markdown(result.get("research_advice") or "本轮没有单独保存参考建议。")
        st.markdown("**原文来源**")
        sources = result.get("sources", [])
        if not sources:
            st.write("本轮未取得可引用来源。")
        for source in sources:
            reference = source.get("reference", "资料")
            title_text = source.get("title", "未命名来源")
            url = source.get("url", "")
            line = f"[{reference}] {title_text}"
            if url:
                line += f"  \n{url}"
            st.markdown(line)

elif not st.session_state.busy:
    st.markdown('<div class="kicker">03 / 策划成果</div>', unsafe_allow_html=True)
    st.subheader("方案，在这里成形")
    st.info("把想法写下来，剩下的交给我们。完成检索、策划与评估后，这里会展示完整方案与真实结论。")

if st.session_state.error:
    st.error(st.session_state.error)
