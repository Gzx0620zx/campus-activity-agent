"""将已有方案和审查结果整理为中文文字，不调用模型。"""

import hashlib
import json
import re
from pathlib import Path
from evaluation.time_policy import extract_optional_advice

DECISIONS = {
    "PASS": "本轮审查通过",
    "REVISE": "仍需修改，本轮尚未通过",
    "INCOMPLETE": "审查未完成，暂时无法给出有效结论",
}


def plain_text(markdown):
    """保留正文，将表格展开成逐项说明，便于终端阅读。"""
    output = []
    headers = None
    row_number = 0
    for raw_line in str(markdown or "").splitlines():
        line = re.sub(r"^\s*#{1,6}\s+", "", raw_line).strip()
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（\2）", line)
        line = line.replace("**", "").replace("`", "")
        if line.startswith("|") and line.endswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if all(re.fullmatch(r"[:\- ]+", cell) for cell in cells):
                continue
            if headers is None:
                headers = cells
                row_number = 0
                continue
            row_number += 1
            output.append(f"  第{row_number}项")
            for index, cell in enumerate(cells):
                label = headers[index] if index < len(headers) else "补充"
                output.append(f"    {label}：{cell}")
        else:
            headers = None
            output.append(line)
    return "\n".join(output).strip()


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:g}"
    return str(value)


def build_report(state, plan, review):
    decision = state.get("decision")
    if decision not in DECISIONS or decision != review.get("decision"):
        raise ValueError("最终结论缺失或与审查记录不一致，不能展示为有效结论")
    if not isinstance(plan.get("plan_text"), str) or not plan["plan_text"].strip():
        raise ValueError("没有找到可展示的活动方案正文")

    lines = [
        "========== 本次活动策划结果 ==========",
        f"最终结论：{DECISIONS[decision]}",
        f"当前方案：第{plan.get('version', '未知')}版；已修改{state.get('revision_count', 0)}次。",
    ]
    if decision == "REVISE":
        lines.append("以下方案仍有待处理问题，请结合末尾评估意见阅读。已达到本轮修改上限，流程停止。")
    elif decision == "PASS":
        lines.append("通过表示本轮检查未发现必须修改的问题，场地、设备和审批仍需组织者确认。")
    else:
        lines.append("以下为已生成的草案，不能据此认为方案已通过检查。")

    time_check = review.get("time_check") or {}
    if time_check.get("summary"):
        lines.append(time_check["summary"])

    elif time_check.get("total_minutes") is not None:
        # 保持旧历史结果仍然可以查看。
        total = number(time_check["total_minutes"])
        limit = time_check.get("limit_minutes")

        lines.append(
            f"程序核算：流程表合计{total}分钟"
            + (
                f"；需求上限{number(limit)}分钟。"
                if limit is not None else "。"
            )
        )
    if time_check.get("status") == "inconsistent":
        lines.append("注意：方案中的时长说明与流程表不一致，具体见末尾程序检查意见。")

    lines.extend(["", "一、本次实际执行的步骤"])
    if state.get("research_mode") == "explicit_existing_research":
        lines.append("本轮明确复用已保存的研究材料，没有重新搜索。")
    for index, step in enumerate(state.get("steps", []), 1):
        lines.append(f"{index}. {step['stage']}")
    if not state.get("revision_count") and decision == "PASS":
        lines.append("初审已通过，本轮没有执行修改与复查。")

    requirement = plan.get("original_requirement") or {}
    lines.extend(["", "二、你提交的活动需求", plain_text(requirement.get("request_text", "需求原文未留存在方案中，请查看本轮需求记录。"))])
    lines.extend(["", "三、完整活动策划草案", plain_text(plan["plan_text"])])

    if plan.get("revision_notes"):
        lines.extend(["", "四、策划Agent的修改说明", "以下是策划Agent的修改自述；问题是否解决，以最终复查和程序检查为准。", plain_text(plan["revision_notes"])])

    lines.extend(["", "五、最终评估意见", f"最终结论：{DECISIONS[decision]}。"])
    groups = [
        ("程序检查发现的问题", review.get("program_issues", [])),
        ("评估Agent本轮提出的问题", review.get("new_issues", review.get("issues", []))),
    ]
    has_issues = False
    for label, issues in groups:
        if not issues:
            continue
        has_issues = True
        lines.append(f"\n{label}：")
        for index, issue in enumerate(issues, 1):
            lines.append(f"{index}. {issue.get('title') or issue.get('issue_id', '待处理问题')}")
            lines.append(plain_text(issue.get("detail", "请查看完整评估记录。")))

    old_issues = review.get("old_issue_results", [])
    if old_issues:
        lines.append("\n旧问题复查记录：")
        program_ids = {issue.get("issue_id") for issue in review.get("program_issues", [])}
        for issue in old_issues:
            issue_id = issue.get("issue_id", "未编号")
            lines.append(f"- {issue_id}：评估Agent标记为「{issue.get('status', '未说明')}」。")
            if issue_id in program_ids:
                lines.append("  但程序仍检出了这个编号的问题，不能认定已经解决。")
            if issue.get("status") != "已解决":
                has_issues = True
                lines.append(plain_text(issue.get("detail", "")))
        if review.get("program_issues"):
            lines.append("旧问题的模型判断与程序检查有冲突；最终结论仍以本轮综合结果为准。")

    if not has_issues:
        lines.append("本轮记录未列出待修改问题。" if decision == "PASS" else "本轮没有可直接展示的问题条目；请查看下面的审查说明，不可视为通过。")
    if decision == "INCOMPLETE" or (decision == "REVISE" and not has_issues):
        if review.get("review_text"):
            lines.append(plain_text(review["review_text"]))
    if review.get("processing_notes"):
        lines.append("\n审查补充说明：")
        lines.extend(f"- {plain_text(note)}" for note in review["processing_notes"])

    optional_advice = (
        review.get("optional_advice")
        or extract_optional_advice(
            review.get("review_text", "")
        )
    )

    if optional_advice:
        lines.extend([
            "",
            "【完善建议与待确认事项】",
            plain_text(optional_advice),
        ])
    lines.extend(["", "六、参考资料"])
    for source in plan.get("sources", []):
        lines.append(f"[{source.get('reference', '资料')}] {source.get('title', '未命名来源')}")
        lines.append(str(source.get("url", "")))
    lines.extend(["", "本轮结束。以上文字来自本次已保存的方案和审查记录。"])
    return "\n".join(lines) + "\n"


def load_saved_report(run_dir):
    """读取明确指定的完整历史运行，不选择最新目录，不访问网络。"""
    run_dir = Path(run_dir).expanduser().resolve()
    state = json.loads((run_dir / "workflow_result.json").read_text(encoding="utf-8-sig"))
    if state.get("status") not in {"completed_pass", "completed_with_open_issues", "incomplete"}:
        raise ValueError("此目录没有完整的最终结果，不能当作已结束的策划展示")
    plan = json.loads((run_dir / "final_plan.json").read_text(encoding="utf-8-sig"))
    review_path = run_dir / "final_review.json"
    if not review_path.is_file():
        review_path = Path(state["final_review_file"])
    review_bytes = review_path.read_bytes()
    expected_hash = next((step.get("result_sha256") for step in reversed(state.get("steps", [])) if step.get("result_file") == state.get("final_review_file")), None)
    if expected_hash and hashlib.sha256(review_bytes).hexdigest() != expected_hash:
        raise ValueError("评估文件与本轮保存的记录不一致，请检查文件是否被改动")
    review = json.loads(review_bytes.decode("utf-8-sig"))
    if review.get("plan_snapshot") != plan or review.get("task_id") != state.get("task_id"):
        raise ValueError("方案、评估和本轮任务不对应，停止展示")
    return build_report(state, plan, review)
