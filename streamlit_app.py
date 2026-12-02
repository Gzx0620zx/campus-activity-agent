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
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from request_input import (  # noqa: E402
    validate_requirement,
    normalize_headcounts,
    headcount_text,
)
from terminal_report import load_saved_report, DECISIONS  # noqa: E402
from evaluation.time_policy import (  # noqa: E402
    get_time_policy,
    time_requirement_text,
)

MODEL_KEYS = ("CAMPUS_LLM_BASE_URL", "CAMPUS_LLM_MODEL", "CAMPUS_LLM_API_KEY")


def get_secret(name: str) -> str:
    """优先读 Streamlit Secrets，本地无 Secrets 时回退环境变量。"""
    try:
        return st.secrets.get(name, "") or os.environ.get(name, "")
    except Exception:
        return os.environ.get(name, "")


def build_env() -> dict:
    env = os.environ.copy()
    for key in MODEL_KEYS:
        value = get_secret(key)
        if value:
            env[key] = value
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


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


st.set_page_config(page_title="聊大灵策 · 校园活动策划智能体", layout="wide")
st.title("聊大灵策 · 校园活动策划智能体")
st.caption("双 Agent 协作：官方资料检索 → 方案生成 → 初审 → 一轮修改 → 复查留档。课程模拟项目，不预测费用，不代表审批或资源已落实。")

missing = [key for key in MODEL_KEYS if not get_secret(key)]
if missing:
    st.warning("未检测到完整模型配置（" + "、".join(missing) + "）。请在 Streamlit Secrets 或启动环境变量中配置后再提交。")

with st.form("requirement_form"):
    col1, col2 = st.columns(2)
    with col1:
        unit = st.text_input("目标学院（可填简称）", placeholder="如：人工智能与计算机学院")
        theme = st.text_input("活动主题", placeholder="如：读书交流 / 辩论赛 / 草坪音乐节")
        goal = st.text_area("活动目标", placeholder="希望活动达到什么效果", height=90)
        participants = st.number_input("观众／活动参与者人数（不含工作人员）", min_value=1, max_value=999999, value=30, step=1)
        staff = st.number_input("工作人员人数", min_value=1, max_value=999999, value=5, step=1)
        minutes = st.number_input("最长活动时间（分钟）", min_value=1, max_value=999999, value=60, step=1)
    with col2:
        allow_flex = st.checkbox("允许时间浮动")
        flex_minutes = st.number_input("最多浮动（分钟）", min_value=0, max_value=999999, value=10, step=1, disabled=not allow_flex)
        venue = st.text_input("场地条件（可留空）", placeholder="如：操场 / 教室 / 报告厅")
        restrictions = st.text_area("其他限制（可留空）", placeholder="如：不依赖投影设备", height=90)
        keywords_raw = st.text_input("检索关键词（逗号分隔，留空用活动主题）")
        fictional = st.checkbox("本次为虚构模拟需求")
    submitted = st.form_submit_button("生成活动策划草案", type="primary")

if submitted:
    if missing:
        st.error("模型配置不完整（" + "、".join(missing) + "）。请在 Streamlit Secrets 或启动环境变量中配置后再提交。")
        st.stop()
    try:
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

        keywords = [
            word.strip() for word in re.split(r"[,，、;；\n]", keywords_raw) if word.strip()
        ] or [theme.strip()]
        keywords = list(dict.fromkeys(keywords))

        request_text = "\n".join([
            "请为聊城大学设计一份校园活动策划草案。",
            f"目标学院：{unit.strip()}。",
            f"活动主题：{theme.strip()}。",
            f"活动目标：{goal.strip()}。",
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
            "target_unit": unit.strip(),
            "activity_theme": theme.strip(),
            "activity_goal": goal.strip(),
            "request_text": request_text,
            **people,
            "duration_minutes": int(minutes),
            "allow_time_flex": bool(allow_flex),
            "time_flex_minutes": int(flex_minutes) if allow_flex else 0,
            "venue": venue.strip() or "待确认",
            "restrictions": restrictions.strip() or "无额外指定",
            "budget": None,
            "search_keywords": keywords,
            "max_articles": 4,
            "request_origin": "streamlit",
        }
        requirement = validate_requirement(requirement)
    except (ValueError, TypeError) as exc:
        st.error(f"需求校验未通过：{exc}")
        st.stop()

    run_folder = ROOT / "web_runs" / requirement["task_id"]
    run_folder.mkdir(parents=True, exist_ok=True)
    request_file = run_folder / "requirement_input.json"
    request_file.write_text(
        json.dumps(requirement, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    env = build_env()
    command = [
        sys.executable, "-X", "utf8", "-B", "-u",
        str(ROOT / "workflow.py"), "--request", str(request_file),
    ]

    status = st.status("正在执行检索、生成、初审与复查…", expanded=True)
    output_lines = []
    try:
        with subprocess.Popen(
            command, cwd=str(ROOT), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        ) as proc:
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                if line:
                    output_lines.append(line)
                    status.write(line)
        return_code = proc.wait()
    except OSError as exc:
        status.update(state="error")
        st.error(f"无法启动主流程：{exc}")
        st.stop()

    run_dir = find_run_dir(requirement["task_id"])
    if return_code != 0 or run_dir is None:
        status.update(state="error")
        st.error("本轮流程未完成。以下为运行输出末尾，可据此排查配置或网络问题。")
        st.code("\n".join(output_lines[-40:]), language="text")
        st.stop()

    try:
        report = load_saved_report(run_dir)
        state = json.loads((run_dir / "workflow_result.json").read_text(encoding="utf-8-sig"))
        plan = json.loads((run_dir / "final_plan.json").read_text(encoding="utf-8-sig"))
        review_path = run_dir / "final_review.json"
        if not review_path.is_file():
            review_path = Path(state["final_review_file"])
        review = json.loads(review_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, KeyError) as exc:
        st.error(f"结果读取失败：{exc}")
        st.code("\n".join(output_lines[-40:]), language="text")
        st.stop()

    status.update(state="complete", label="流程执行完成")

    decision = state.get("decision")
    st.subheader(f"最终结论：{DECISIONS.get(decision, decision)}")

    tab_report, tab_plan, tab_review, tab_sources = st.tabs(
        ["完整报告", "方案草案", "评估结论", "参考来源"]
    )
    with tab_report:
        st.text(report)
    with tab_plan:
        st.markdown(plan.get("plan_text", "（未找到方案正文）"))
        if plan.get("revision_notes"):
            st.markdown("**修改说明**")
            st.markdown(plan["revision_notes"])
    with tab_review:
        time_summary = (review.get("time_check") or {}).get("summary", "")
        if time_summary:
            st.write(time_summary)
        issues = review.get("new_issues", review.get("issues", []))
        program_issues = review.get("program_issues", [])
        if program_issues:
            st.markdown("**程序检查发现的问题**")
            for issue in program_issues:
                st.write(f"- {issue.get('title') or issue.get('issue_id', '问题')}：{issue.get('detail', '')}")
        if issues:
            st.markdown("**评估 Agent 提出的问题**")
            for issue in issues:
                st.write(f"- {issue.get('title') or issue.get('issue_id', '问题')}：{issue.get('detail', '')}")
        if not program_issues and not issues:
            st.write("本轮记录未列出待修改问题。")
    with tab_sources:
        sources = plan.get("sources", [])
        if not sources:
            st.write("本轮未取得可引用来源。")
        for source in sources:
            st.markdown(
                f"[{source.get('reference', '资料')}] {source.get('title', '未命名来源')}  \n{source.get('url', '')}"
            )

    with st.expander("查看本轮运行日志"):
        st.code("\n".join(output_lines), language="text")
