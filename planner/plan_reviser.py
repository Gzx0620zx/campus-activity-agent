import getpass
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
import re
from openai import OpenAI

from activity_planner import SYSTEM_PROMPT
from program_timing import finalize_plan_timing

ROOT = Path(__file__).resolve().parent
NOTES_MARKER = "<!-- REVISION_NOTES -->"

REVISION_INSTRUCTION = """
本轮修改创意方案V1，输出完整V2。

要求：
1. 遵守用户填写的主题、人数、时间、场地和其他明确限制。
2. 在原方案上改进，保留有价值的节目与主要结构。
3. 优先解决明确条件冲突、数字错误和明显执行矛盾。
4. 可以根据评估建议优化开场、节目搭配、互动和收尾，
   不需要把所有建议机械照搬。
5. 不检查人才是否存在、设备是否借到、场地是否审批。
6. 不要求逐项标注“虚构”“待定”“待确认”。
7. 对旧评估中超出创意平台范围的要求，可以不采纳，
   在修改说明中解释即可。
8. 人数保持原始口径，时间表和正文数字同步更新。
9. 不预测费用。
10. 尽量保留原环节编号，只保留一张最终流程表。
    表头为：
    | 环节编号 | 环节 | 时长（分钟） | 内容及组织方式 | 负责岗位 |

输出：
先写完整活动方案V2。
随后单独一行写：
<!-- REVISION_NOTES -->
再写简洁的修改说明。

修改说明保留原问题编号。
同一修改解决多个问题时可合并说明，但列出全部相关编号。
说明改了什么；未采纳的意见说明原因。
不声称复查已经通过。

分隔标记只出现一次。
不输出JSON，不用代码围栏包裹全文。
"""
REVISION_INSTRUCTION += """

时间修改统一规则：
1. 保留有价值的节目，按需要安排各环节时长。
2. 时间上限不要求填满。
   不得使用“上限减表内合计”自动生成大量预留。
3. 所有实际占用的时间都列入流程表。
   需要缓冲时增加“缓冲时间”环节，不另设表外预留。
4. 不自行输出表内合计、预留汇总或活动总时长。
5. 在完整流程表后，单独一行原样输出：
<!-- PROGRAM_TIME_SUMMARY -->
6. 标记只出现一次，由程序生成真实时间汇总。
7. 即使旧方案有手写合计和表外预留，
   V2也应改用上述统一格式，不保留旧汇总。
8. 修改说明不再自行计算或重复填写时间合计，
   写“时间汇总已交由程序根据最终流程表计算”即可。
9. 不能声称删除了实际仍存在的句子。
10. 不采纳要求填满上限、强制三列等错误旧意见；
    在修改说明中解释即可。
"""

def save_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def revise_from_review(review_path):
    review_path = Path(review_path).expanduser().resolve()
    review_bytes = review_path.read_bytes()
    review = json.loads(review_bytes.decode("utf-8-sig"))

    decision = review.get("decision")

    # 先判断是否需要修改，不调用模型。
    if decision == "PASS":
        print("初审已通过，不触发修改，不调用模型。")
        return

    if decision != "REVISE":
        print("初审未形成有效修改结论，请先处理评估问题。")
        return

    if review.get("status") != "needs_revision":
        raise ValueError("初审状态与修改结论不一致")

    plan = review.get("plan_snapshot")
    issues = review.get("issues")

    if not isinstance(plan, dict):
        raise ValueError("初审结果缺少原方案快照")

    if not isinstance(issues, list) or not issues:
        raise ValueError("没有可供修改的问题清单")

    if (
        plan.get("version") != 1
        or review.get("plan_version") != 1
        or plan.get("revision_count", 0) != 0
    ):
        raise ValueError("本版只允许V1修改一次为V2")

    if (
        review["task_id"] != plan["task_id"]
        or review["plan_id"] != plan["plan_id"]
        or plan["task_id"] != plan["original_requirement"]["task_id"]
    ):
        raise ValueError("初审、方案和需求的关联不一致")

    issue_ids = []
    for issue in issues:
        if (
            not isinstance(issue, dict)
            or not isinstance(issue.get("issue_id"), str)
            or not issue["issue_id"]
            or not isinstance(issue.get("detail"), str)
            or not issue["detail"]
        ):
            raise ValueError("初审问题缺少编号或具体内容")
        issue_ids.append(issue["issue_id"])

    if len(issue_ids) != len(set(issue_ids)):
        raise ValueError("初审问题编号重复")

    payload = {
        "original_requirement": plan["original_requirement"],
        "resolved_unit": plan.get("resolved_unit"),
        "planning_preferences": plan.get(
            "planning_preferences", {}
        ),
        "original_plan_v1": plan["plan_text"],
        "review_issues": issues,
        "review_text": review.get("review_text", ""),
        "program_time_check": review.get("time_check"),
        "research_advice": plan.get("research_advice", ""),
        "sources": plan.get("sources", [])
    }

    base_url = os.getenv("CAMPUS_LLM_BASE_URL", "").strip()
    model = os.getenv("CAMPUS_LLM_MODEL", "").strip()
    key = os.getenv("CAMPUS_LLM_API_KEY", "").strip()

    if not base_url:
        base_url = input("请输入模型服务的Base URL：").strip()
    if not model:
        model = input("请输入策划模型名称：").strip()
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
        f"revision_{stamp}_{uuid4().hex[:6]}"
    )
    output_dir.mkdir(parents=True, exist_ok=False)

    save_json(output_dir / "revision_input.json", payload)

    client = OpenAI(
        api_key=key,
        base_url=base_url,
        timeout=120,
        max_retries=1
    )

    try:
        print("策划Agent正在按初审意见修改V1……")

        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        SYSTEM_PROMPT.replace("V1", "V2")
                        + "\n"
                        + REVISION_INSTRUCTION
                    )
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        payload, ensure_ascii=False
                    )
                }
            ],
            max_tokens=7000
        )

        choice = response.choices[0]
        text = (choice.message.content or "").strip()

        # 保留实际返回，即使后续拆分失败也方便排查。
        (output_dir / "model_revision.md").write_text(
            text, encoding="utf-8"
        )

        if choice.finish_reason != "stop" or not text:
            raise ValueError("修改结果为空或未完整结束")

        if text.count(NOTES_MARKER) != 1:
            raise ValueError("未正确分隔完整方案与修改说明")

        plan_text, notes = text.split(NOTES_MARKER, 1)
        plan_text = plan_text.strip()
        notes = notes.strip()

        if not plan_text or not notes:
            raise ValueError("方案或修改说明为空")
        plan_text = finalize_plan_timing(plan_text)

        # 说明遗漏编号不等于方案没修改。
        # 保存实际结果，留给评估Agent逐项复查。
        missing_note_ids = [
            identifier
            for identifier in issue_ids
            if not re.search(
                r"(?<![A-Za-z0-9_])"
                + re.escape(identifier)
                + r"(?![A-Za-z0-9_])",
                notes
            )
        ]

        if missing_note_ids:
            print(
                "提醒：修改说明未明确回应这些编号："
                + "、".join(missing_note_ids)
                + "。已记录，等待复查，不视为已经解决。"
            )

        # 保留原方案信息，只更新版本和本次修改内容。
        revised = dict(plan)
        revised.update({
            "version": 2,
            "revision_count": 1,
            "status": "draft_pending_recheck",
            "plan_text": plan_text,
            "revision_notes": notes,

            # 这些是本次需要复查的关联问题，
            # 不是已经解决的问题。
            "reviewed_issue_ids": issue_ids,

            # 如实记录修改说明没有提到的编号。
            "revision_note_missing_ids": missing_note_ids,
            "parent_version": 1,
            "revision_review_file": str(review_path),
            "revision_review_sha256":
                hashlib.sha256(review_bytes).hexdigest()
        })

        references = "\n".join(
            f"- [{source['reference']}] "
            f"[{source['title']}]({source['url']})"
            for source in plan.get("sources", [])
        )

        report = (
            "# 活动策划草案 V2\n\n"
            "状态：已修改，待评估Agent复查。\n\n"
            + plan_text
            + "\n\n## 研究端提供的资料\n\n"
            + references
        )

        (output_dir / "plan_v2.md").write_text(
            report, encoding="utf-8"
        )
        (output_dir / "revision_notes.md").write_text(
            notes, encoding="utf-8"
        )
        save_json(output_dir / "plan_v2.json", revised)

        print("方案V2已生成，尚未复查。")
        print(f"完整方案：{output_dir / 'plan_v2.md'}")
        print(f"修改说明：{output_dir / 'revision_notes.md'}")
        print(f"复查输入：{output_dir / 'plan_v2.json'}")

    except Exception as exc:
        save_json(output_dir / "failure.json", {
            "status": "failed",
            "error_type": type(exc).__name__,
            "message": (
                str(exc) if isinstance(exc, ValueError)
                else "模型调用失败，请检查接口或稍后重试"
            )
        })
        print(f"修改失败：{type(exc).__name__}")
        print(f"记录目录：{output_dir}")

    finally:
        client.close()