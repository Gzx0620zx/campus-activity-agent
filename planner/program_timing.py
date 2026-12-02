"""新创意方案统一表内计时，由程序生成合计。"""
import re
import sys
from decimal import Decimal
from pathlib import Path


MARKER = "<!-- PROGRAM_TIME_SUMMARY -->"


def finalize_plan_timing(plan_text):
    evaluation_dir = str(
        Path(__file__).resolve().parents[1] / "evaluation"
    )

    if evaluation_dir not in sys.path:
        sys.path.insert(0, evaluation_dir)

    from plan_reviewer import _read_flow_table

    if plan_text.count(MARKER) != 1:
        raise ValueError(
            "方案须在流程表后保留一个时间汇总标记"
        )

    # 不悄悄删除已有的表外时间，以免把超时方案错误放行。
    for raw in plan_text.splitlines():
        line = re.sub(
            r"^[ \t]*(?:>[ \t]*)+",
            "",
            raw,
        )

        line = (
            line.replace("**", "")
            .replace("__", "")
            .replace(chr(96), "")
            .strip()
        )

        line = re.sub(
            r"^(?:[-+*]\s+|\d+[.)、](?!\d)\s*)",
            "",
            line,
        )

        if re.match(
            r"^(?:表内合计|流程合计|环节合计|"
            r"活动总时长|总时长|预留(?:时间|时长)?)"
            r"\s*[：:]",
            line,
        ):
            raise ValueError(
                "不要由模型填写时间汇总；"
                "预留请列入流程表，合计由程序生成"
            )

        if re.search(
            r"(?:表外预留|表外缓冲|"
            r"另加\s*\d+\s*分钟|另行预留|另外预留)",
            line,
        ):
            raise ValueError(
                "新方案不另设表外预留，"
                "请将需要的缓冲列为流程表环节"
            )

    rows, errors = _read_flow_table({
        "plan_text": plan_text
    })

    if errors:
        raise ValueError("；".join(errors))

    # 汇总标记必须放在完整流程表之后。
    prefix, suffix = plan_text.split(MARKER, 1)

    prefix_rows, prefix_errors = _read_flow_table({
        "plan_text": prefix
    })

    if prefix_errors or prefix_rows != rows:
        raise ValueError(
            "时间汇总标记必须放在完整流程表之后"
        )

    if re.search(
        r"^[ \t]*\|[ \t]*SEG\d+\b",
        suffix,
        flags=re.M,
    ):
        raise ValueError(
            "时间汇总标记之后仍有流程环节，"
            "请只保留一张完整流程表"
        )

    total = sum(
        (
            Decimal(str(row["minutes"]))
            for row in rows
        ),
        Decimal("0"),
    )

    reserve = sum(
        (
            Decimal(str(row["minutes"]))
            for row in rows
            if re.fullmatch(
                r"(?:预留|机动|缓冲)"
                r"(?:时间|时段|环节)?"
                r"(?:[（(][^）)]*[）)])?",
                row["title"].strip(),
            )
        ),
        Decimal("0"),
    )

    def number(value):
        text = format(value, "f")

        if "." in text:
            return text.rstrip("0").rstrip(".")

        return text

    summary = (
        f"表内合计：{number(total)}分钟\n"
        f"预留时间：{number(reserve)}分钟"
        "（已计入表内，不重复相加）\n"
        f"活动总时长：{number(total)}分钟"
    )

    return plan_text.replace(MARKER, summary)