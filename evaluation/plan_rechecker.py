import getpass
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from openai import OpenAI

from plan_reviewer import SYSTEM_PROMPT, check_time, save_json, parse_review

from time_policy import extract_optional_advice

ROOT = Path(__file__).resolve().parent

RECHECK_PROMPT = """
本轮是创意方案V2复查，沿用上面的创意评估边界。

检查原问题是否解决，以及是否产生新的明确条件冲突或数字错误。
以plan_v2实际正文为准，revision_notes只作为修改说明。

因审批、人员未落实、设备未落实、原创内容没有来源、
缺少“虚构”“待确认”等标注而提出的旧意见，
可以判为已解决，并解释该意见不属于当前创意平台评估范围。

不要求用户证明有歌手、舞者、演员或设备。
不因为审美偏好或一般优化空间反复要求修改。
继续遵守用户明确的人数、时间、场地和其他限制。

输出中文Markdown：

## 一、复查概述
简要说明V2的编排效果及改进。

## 二、原问题逐条核对
保留每个原问题编号，例如：
### P001：已解决
- 判断依据：V2具体改动，或原意见不属于当前评估范围的理由
- 剩余事项：没有则写无

状态只能使用“已解决”“未解决”“无法确认”。
T开头的原编号同样保留，不遗漏、不重复。

## 三、新发现的必须处理问题
没有写“无”。
有用户明确条件冲突、数字错误或明显执行矛盾时使用：
### N001：问题标题
- 位置：具体环节
- 问题：具体错误
- 依据：用户条件或计算
- 处理要求：怎么改

## 四、待确认事项与可选建议
最多3条编排优化建议，不列审批和资源落实清单。
普通列表，不使用N编号。

最后单独一行且只写一次：
REVIEW_DECISION: PASS
或 REVIEW_DECISION: REVISE
或 REVIEW_DECISION: INCOMPLETE

旧问题已处理且没有新的实质问题时PASS。
仍有实质问题时REVISE。
确实无法完成必要判断时INCOMPLETE。
复查后结束，不要求生成V3。
"""

def parse_recheck(text, expected_ids):
    """只读取问题状态，不要求模型生成复杂JSON。"""
    errors = []
    old_results = {}
    new_issues = []
    seen = set()

    decisions = list(dict.fromkeys(
        re.findall(
            r"^[ \t]*REVIEW_DECISION:[ \t]*"
            r"(PASS|REVISE|INCOMPLETE)[ \t]*$",
            text,
            flags=re.M
        )
    ))

    model_decision = (
        decisions[0] if len(decisions) == 1 else "INCOMPLETE"
    )

    if len(decisions) != 1:
        errors.append("没有读取到唯一的复查结论")

    pattern = (
        r"^#{1,6}[ \t]+([PTN]\d{3})[ \t]*[：:][ \t]*"
        r"([^\r\n]+)\r?\n"
        r"(.*?)(?=^#{1,6}[ \t]+|\Z)"
    )

    for match in re.finditer(pattern, text, flags=re.M | re.S):
        identifier, title, detail = match.groups()
        title = title.strip()
        detail = detail.strip()

        if identifier in seen:
            errors.append(f"问题编号重复：{identifier}")
        seen.add(identifier)

        if not detail:
            errors.append(f"{identifier}缺少判断说明")

        if identifier.startswith("N"):
            new_issues.append({
                "issue_id": identifier,
                "title": title,
                "detail": detail
            })
            continue

        if identifier not in expected_ids:
            errors.append(f"出现不属于本次初审的编号：{identifier}")
            continue

        if title not in {"已解决", "未解决", "无法确认"}:
            errors.append(f"{identifier}的处理状态无法识别")

        old_results[identifier] = {
            "issue_id": identifier,
            "status": title,
            "detail": detail
        }

    for identifier in expected_ids:
        if identifier not in old_results:
            errors.append(f"遗漏旧问题：{identifier}")

    return model_decision, old_results, new_issues, errors


def recheck_from_revision(plan_path, review_path=None):
    plan_path = Path(plan_path).expanduser().resolve()
    plan_bytes = plan_path.read_bytes()
    plan = json.loads(plan_bytes.decode("utf-8-sig"))

    if (
        plan.get("version") != 2
        or plan.get("revision_count") != 1
        or plan.get("parent_version") != 1
    ):
        raise ValueError("本入口只复查经过一次修改的V2")

    if review_path is None:
        review_path = plan.get("revision_review_file")
        if not review_path:
            raise ValueError("请用--review指定对应初审结果")

    review_path = Path(review_path).expanduser().resolve()
    review_bytes = review_path.read_bytes()
    review = json.loads(review_bytes.decode("utf-8-sig"))

    if (
        hashlib.sha256(review_bytes).hexdigest()
        != plan.get("revision_review_sha256")
    ):
        raise ValueError("初审文件与生成V2时使用的文件不一致")

    if (
        review.get("decision") != "REVISE"
        or review.get("status") != "needs_revision"
    ):
        raise ValueError("该初审结果不是有效的修改请求")

    old_plan = review["plan_snapshot"]

    if old_plan.get("version") != 1 or review.get("plan_version") != 1:
        raise ValueError("初审对应的方案不是V1")

    if not (
        review["task_id"] == old_plan["task_id"] == plan["task_id"]
        == plan["original_requirement"]["task_id"]
        and review["plan_id"] == old_plan["plan_id"] == plan["plan_id"]
    ):
        raise ValueError("初审、V1和V2的任务或方案编号不一致")

    # 修改方案不能悄悄改变需求、来源和偏好。
    for field in (
        "original_requirement",
        "sources",
        "research_advice",
        "planning_preferences",
        "resolved_unit",
        "is_test_fixture"
    ):
        if plan.get(field) != old_plan.get(field):
            raise ValueError(f"V2改变了应保留的信息：{field}")

    issues = review.get("issues", [])
    issue_ids = [issue["issue_id"] for issue in issues]

    if not issue_ids or len(issue_ids) != len(set(issue_ids)):
        raise ValueError("初审问题为空或编号重复")

    if set(plan.get("reviewed_issue_ids", [])) != set(issue_ids):
        raise ValueError("V2关联的问题与初审问题不一致")

    if not plan.get("plan_text") or not plan.get("revision_notes"):
        raise ValueError("缺少V2正文或修改说明")

    time_check = check_time(plan)

    payload = {
        "original_requirement": plan["original_requirement"],
        "resolved_unit": plan.get("resolved_unit"),
        "planning_preferences": plan.get("planning_preferences", {}),
        "plan_v1": old_plan["plan_text"],
        "original_issues": issues,
        "plan_v2": plan["plan_text"],
        "revision_notes": plan["revision_notes"],
        "research_advice": plan.get("research_advice", ""),
        "sources": plan.get("sources", []),
        "program_time_check_v2": time_check
    }

    base_url = os.getenv("CAMPUS_LLM_BASE_URL", "").strip()
    model = os.getenv("CAMPUS_LLM_MODEL", "").strip()
    key = os.getenv("CAMPUS_LLM_API_KEY", "").strip()

    if not base_url:
        base_url = input("请输入模型服务的Base URL：").strip()
    if not model:
        model = input("请输入评估模型名称：").strip()
    if not key:
        key = getpass.getpass("请输入API Key（不显示）：")

    address = urlsplit(base_url)
    if (
        address.scheme != "https"
        or not address.hostname
        or address.username
        or address.password
        or address.query
        or address.fragment
    ):
        raise ValueError("请填写有效的HTTPS接口基础地址")

    if not model or not key:
        raise ValueError("模型名称或API Key为空")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = ROOT / "runs" / (
        f"recheck_{stamp}_{uuid4().hex[:6]}"
    )
    output_dir.mkdir(parents=True, exist_ok=False)

    save_json(output_dir / "recheck_input.json", payload)
    save_json(output_dir / "time_check.json", time_check)

    client = OpenAI(
        api_key=key,
        base_url=base_url,
        timeout=120,
        max_retries=1
    )

    try:
        print("评估Agent正在复查V2……")

        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT + "\n\n" + RECHECK_PROMPT
                },
                {
                    "role": "user",
                    "content": json.dumps(payload, ensure_ascii=False)
                }
            ],
            max_tokens=5000
        )

        choice = response.choices[0]
        text = (choice.message.content or "").strip()

        (output_dir / "model_recheck.md").write_text(
            text, encoding="utf-8"
        )

        if choice.finish_reason != "stop" or not text:
            raise ValueError("复查输出为空或未完整结束")

        model_decision, old_results, new_issues, errors = (
            parse_recheck(text, issue_ids)
        )

        unresolved = [
            row for row in old_results.values()
            if row["status"] == "未解决"
        ]
        uncertain = [
            row for row in old_results.values()
            if row["status"] == "无法确认"
        ]

        notes = list(errors)
        program_issues = list(
            time_check.get("consistency_issues", [])
        )

        notes.extend(
            time_check.get("consistency_notes", [])
        )

        if time_check["status"] == "exceeds_limit":
            program_issues.insert(0, {
                "issue_id": "T001",
                "title": "V2实际总时长超过用户允许的最终上限",
                "detail": time_check["summary"],
            })

        for issue in program_issues:
            notes.append(
                f"程序问题 {issue['issue_id']}："
                f"{issue['detail']}"
            )

        # 模型不能覆盖时间计算，也不能漏查旧问题后直接通过。
        if (
            errors
            or uncertain
            or (
                time_check["status"] == "unknown"
                and not time_check.get("requires_plan_revision", False)
            )
            or model_decision == "INCOMPLETE"
        ):
            decision = "INCOMPLETE"

        elif (
            unresolved
            or new_issues
            or program_issues
        ):
            decision = "REVISE"

        elif model_decision == "REVISE":
            decision = "INCOMPLETE"
            notes.append("模型要求修改，但未列出未解决或新增问题")

        else:
            decision = "PASS"

        if time_check["status"] == "unknown":
            notes.append("程序没有完成流程表时间核对")

        if time_check["status"] == "exceeds_limit":
            notes.append("V2流程表仍超时，不能判为通过")

        if decision != model_decision:
            notes.append("最终结论已依据程序检查或问题清单调整")

        result = {
            "task_id": plan["task_id"],
            "plan_id": plan["plan_id"],
            "plan_version": 2,
            "decision": decision,
            "model_decision": model_decision,
            "old_issue_results": [
                old_results[identifier]
                for identifier in issue_ids
                if identifier in old_results
            ],
            "new_issues": new_issues,
            "program_issues": program_issues,
            "time_check": time_check,
            "processing_notes": notes,
            "review_text": text,
            "optional_advice": extract_optional_advice(text),
            "is_test_fixture": plan.get("is_test_fixture", False),
            "plan_input_file": str(plan_path),
            "plan_input_sha256":
                hashlib.sha256(plan_bytes).hexdigest(),
            "initial_review_file": str(review_path),
            "plan_snapshot": plan,
            "revision_limit_reached": True,
            "automatic_revision_allowed": False,
            "next_action": "end_with_report"
        }

        save_json(output_dir / "recheck_result.json", result)

        report = (
            "# 活动方案V2复查\n\n"
            f"最终结论：{decision}\n\n"
            "本轮修改次数已用完，不自动生成V3。\n"
            "通过仅表示草案检查通过，不代表学校批准。\n\n"
            "## 程序时间检查\n\n"
            + json.dumps(time_check, ensure_ascii=False, indent=2)
            + "\n\n## 复查意见\n\n"
            + text
            + "\n\n## 处理说明\n\n"
            + ("\n".join(f"- {note}" for note in notes) or "无")
        )

        (output_dir / "recheck_report.md").write_text(
            report, encoding="utf-8"
        )

        print(f"复查结论：{decision}")
        print(f"旧问题已核对：{len(old_results)}/{len(issue_ids)}")
        print(f"未解决旧问题：{len(unresolved)}")
        print(f"新增问题：{len(new_issues)}")
        print(f"程序检查问题：{len(program_issues)}")

        if time_check["total_minutes"] is not None:
            print(
                f"V2流程表：{time_check['total_minutes']}分钟；"
                f"上限：{time_check['limit_minutes']}分钟"
            )

        print("本轮结束，不再自动修改。")
        print(f"阅读报告：{output_dir / 'recheck_report.md'}")
        print(f"结果文件：{output_dir / 'recheck_result.json'}")

    except Exception as exc:
        save_json(output_dir / "failure.json", {
            "status": "failed",
            "error_type": type(exc).__name__,
            "message": (
                str(exc) if isinstance(exc, ValueError)
                else "模型调用或复查处理失败"
            ),
            "automatic_revision_allowed": False
        })
        print(f"复查失败：{type(exc).__name__}")
        print(f"记录目录：{output_dir}")

    finally:
        client.close()