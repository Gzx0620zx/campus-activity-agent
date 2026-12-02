"""统一时间浮动、预留计算和评估建议提取。"""
import re
from decimal import Decimal


def get_time_policy(requirement):
    base = requirement.get("duration_minutes")
    enabled = requirement.get("allow_time_flex", False)

    if type(base) is not int or not 1 <= base <= 999999:
        raise ValueError("原定活动时长必须是1至999999的整数")

    if type(enabled) is not bool:
        raise ValueError("允许时间浮动必须是布尔值")

    extra = requirement.get(
        "time_flex_minutes", 10 if enabled else 0
    )

    if enabled:
        if type(extra) is not int or not 1 <= extra <= 999999:
            raise ValueError("允许超出的分钟数必须是正整数")
    else:
        extra = 0

    return {
        "base_limit_minutes": base,
        "allow_time_flex": enabled,
        "time_flex_minutes": extra,
        "limit_minutes": base + extra,
    }


def time_requirement_text(requirement):
    policy = get_time_policy(requirement)
    base = policy["base_limit_minutes"]
    extra = policy["time_flex_minutes"]
    final = policy["limit_minutes"]

    if policy["allow_time_flex"]:
        return (
            f"原定活动时长目标为{base}分钟；用户允许最多超出"
            f"{extra}分钟，包含流程和表外预留的最终上限为{final}分钟。"
            "策划仍应尽量控制在原定目标内，浮动只作为余量。"
        )

    return (
        "不允许时间浮动；从活动开始到结束，"
        f"包含流程和表外预留，不超过{base}分钟。"
    )


def extract_optional_advice(text):
    if not isinstance(text, str):
        return ""

    lines = text.splitlines()
    start = None
    level = 0

    for index, line in enumerate(lines):
        match = re.match(
            r"^[ \t]*(#{1,6})?[ \t]*[三四][、.．][ \t]*"
            r"待确认事项与可选建议[：:]?[ \t]*$",
            line,
        )
        if match:
            start = index + 1
            level = len(match.group(1) or "")
            break

    if start is None:
        return ""

    body = []
    for line in lines[start:]:
        if re.match(r"^[ \t]*REVIEW_DECISION[：:]", line):
            break
        heading = re.match(r"^[ \t]*(#{1,6})[ \t]+", line)
        if heading and level and len(heading.group(1)) <= level:
            break
        if not level and re.match(
            r"^[ \t]*[一二三四五六七八九十]+[、.．]", line
        ):
            break
        body.append(line)

    value = "\n".join(body).strip()
    return "" if value.strip(" \r\n。.-*") in {"", "无"} else value

def _flow_notes(plan):
    """提取流程章节说明，兼容引用块、列表及加粗等Markdown格式。"""

    def plain_line(line):
        # 去除行首引用标记，兼容 > 和 > >。
        # 只处理排版，不改变任何时间数字。
        value = re.sub(
            r"^[ \t]*(?:>[ \t]*)+",
            "",
            line,
        )

        value = (
            value.replace("**", "")
            .replace("__", "")
            .replace(chr(96), "")
            .strip()
        )

        # 去掉无序列表符号，以及1、1.、1)等编号。
        # (?!\d)避免把小数开头误当成列表编号。
        value = re.sub(
            r"^(?:[-+*][ \t]+|\d+[.)、](?!\d)[ \t]*)",
            "",
            value,
        )

        return value

    lines = [
        plain_line(line)
        for line in plan["plan_text"].splitlines()
    ]

    # 定位现场流程表。
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.startswith("|")
            and re.search(
                r"(?:^|\|)\s*"
                r"(?:环节|节目|节目名称|环节名称)\s*\|",
                line,
            )
            and re.search(r"时长|用时", line)
        ),
        None,
    )

    if start is None:
        return []

    # 记录流程章节的标题层级，
    # 避免把下一章节的数字误算成流程预留。
    level = 2

    for line in reversed(lines[:start]):
        heading = re.match(r"^(#{1,6})[ \t]+", line)

        if heading:
            level = len(heading.group(1))
            break

    notes = []

    for line in lines[start + 1:]:
        heading = re.match(r"^(#{1,6})[ \t]+", line)

        if heading:
            if len(heading.group(1)) <= level:
                break

            # 流程章节内的下级标题不作为时间声明。
            continue

        # 表内环节由原有流程表解析器计算，
        # 这里不再重复计算。
        if line.startswith("|"):
            continue

        notes.append(line)

    return notes
def _time_note_errors(notes):
    """检查流程章节的时间说明，不能确认时返回明确错误。"""
    labels = (
        r"环节合计|流程合计|表内合计|活动总时长|总时长|"
        r"预留(?:时间|时长)?"
    )

    declaration = re.compile(
        r"^(?:" + labels + r")(?:[（(][^）)]*[）)])?"
        r"[ \t]*[：:][ \t]*[0-9]+(?:\.[0-9]+)?"
        r"[ \t]*分钟(?P<tail>[ \t]*(?:[（(，,。；;].*)?)$"
    )

    extra_quantity = re.compile(
        r"(?:[0-9]+(?:\.[0-9]+)?|[零〇一二两三四五六七八九十百半几]+)"
        r"[ \t]*(?:分钟|小时|秒钟?|分(?![工组配享]))"
    )

    standard_reserves = {
        value.group(1)
        for line in notes
        if (value := re.match(
            r"^预留(?:时间|时长)?\s*[：:]\s*"
            r"([0-9]+(?:\.[0-9]+)?)\s*分钟",
            line.strip(),
        ))
    }

    errors = []

    for line in notes:
        plain = line.strip()

        if not plain:
            continue

        # 兼容旧方案明确写“无预留”的情况，不强制增加预留。
        plain = re.sub(
            r"^(预留(?:时间|时长)?\s*[：:]\s*)"
            r"(?:无|没有|不预留)(?=\s*(?:[（(，,。；;]|$))",
            r"\g<1>0分钟",
            plain,
        )

        match = declaration.fullmatch(plain)

        if match:
            tail = match.group("tail")

            if plain.startswith("预留"):
                inside = bool(re.search(
                    r"(?<!未)已计入|(?<!未)已包含|包含在|"
                    r"不重复相加|不重复计算",
                    tail,
                ))

                outside = bool(re.search(
                    r"未计入|未包含|表外|另加|单独增加|另行增加",
                    tail,
                ))

                contradictory = (
                    inside
                    and outside
                    and bool(re.search(
                        r"(?<!未)已计入|(?<!未)已包含|包含在",
                        tail,
                    ))
                )

                unclear_scope = (
                    bool(re.search(r"计入|包含|表内|计时", tail))
                    and not (inside or outside)
                )

                if contradictory or unclear_scope:
                    errors.append(
                        "预留是否计入表内无法确认，请统一口径：" + line
                    )
                    continue

            multiple_times = (
                bool(extra_quantity.search(tail))
                or bool(re.search(
                    r"(?:" + labels + r")\s*[：:]",
                    tail,
                ))
                or bool(re.search(
                    r"(?:另加|追加|额外增加|另行增加)"
                    r"\s*[0-9一二两三四五六七八九十半]",
                    tail,
                ))
            )

            if multiple_times:
                errors.append(
                    "一行中存在多项时间或追加时间，请分行明确：" + line
                )

            continue

        # 允许单独说明“预留已经计入表内”。
        if re.fullmatch(
            r"(?:预留|机动|缓冲)(?:时间|时长|环节|时段)?[：:，, ]*"
            r"(?:已计入|已包含|包含在)表内(?:合计|总时长|流程)?"
            r"(?:[，,；; ]*(?:不重复相加|不重复计算))?[。；;]?",
            plain,
        ):
            continue

        # 明确不额外安排预留是合法情况。
        if re.fullmatch(
            r"(?:本次|本活动|本方案)?"
            r"(?:不再|不另外|不额外|不另行|不另|不|无需|没有|无)"
            r"(?:安排|设置)?(?:额外|另外|单独|表外)?"
            r"(?:预留|留出|缓冲|机动)(?:时间|时长|环节|时段)?[。；;]?",
            plain,
        ):
            continue

        # 已有明确的同值预留声明时，允许再次解释用途。
        repeated = re.match(
            r"^(?:本次)?(?:已)?预留\s*"
            r"([0-9]+(?:\.[0-9]+)?)\s*分钟(?P<tail>.*)$",
            plain,
        )

        if repeated and standard_reserves == {repeated.group(1)}:
            tail = repeated.group("tail")

            ambiguous_repeat = (
                bool(extra_quantity.search(tail))
                or bool(re.search(
                    r"另加|追加|额外|未计入|已计入|包含在|"
                    r"表内|表外|是否|待定",
                    tail,
                ))
            )

            if not ambiguous_repeat:
                continue

        has_label = bool(re.match(
            r"(?:" + labels + r")",
            plain,
        ))

        has_reserve = bool(re.search(
            r"预留|留出|另留|机动|缓冲",
            plain,
        ))

        has_extra = bool(re.search(
            r"另外|另行|额外|另加|追加|另计",
            plain,
        ))

        has_time = bool(re.search(
            r"分钟|小时|秒|"
            r"[0-9零一二两三四五六七八九十半]\s*分|时间|时长",
            plain,
        ))

        if has_label or ((has_reserve or has_extra) and has_time):
            errors.append(
                "无法确认时间说明，请使用“预留时间：5分钟"
                "（未计入表内合计）”等明确格式：" + line
            )

    return errors
def apply_time_policy(plan, result):
    """复用流程表解析结果，核算实际总时长与最终上限。"""
    result.update({
        "consistency_issues": [],
        "consistency_notes": [],
        "declared_total_minutes": [],
        "declared_reserve_minutes": None,
        "actual_total_minutes": None,
        "reserve_outside_minutes": None,
        "used_flex_minutes": None,
    })

    try:
        policy = get_time_policy(plan["original_requirement"])
    except ValueError as exc:
        result["status"] = "unknown"
        result.setdefault("errors", []).append(str(exc))
        result["summary"] = "时间规则无效，未完成时间检查。"
        return result

    result.update(policy)

    if result["status"] == "unknown":
        result["summary"] = "流程表未完整解析，不能确定实际时长。"
        return result

    table = Decimal(str(result["total_minutes"]))
    notes = _flow_notes(plan)

    # 时间说明无法可靠解析时，不按预留0分钟继续计算。
    note_errors = _time_note_errors(notes)

    if note_errors:
        result["status"] = "unknown"
        result.setdefault("errors", []).extend(note_errors)
        result["summary"] = (
            "时间说明无法准确核算，请先统一格式和计时口径。"
        )
        return result

    totals = []
    reserves = set()
    explicit_inside = False
    explicit_outside = False

    for plain in notes:
        plain = re.sub(
            r"^(预留(?:时间|时长)?\s*[：:]\s*)"
            r"(?:无|没有|不预留)(?=\s*(?:[（(，,。；;]|$))",
            r"\g<1>0分钟",
            plain,
        )
        total = re.match(
            r"^(环节合计|流程合计|表内合计|活动总时长|总时长)"
            r"(?:[（(][^）)]*[）)])?\s*[：:]\s*"
           r"(\d+(?:\.\d+)?)\s*分钟(?![一-鿿A-Za-z0-9+*/=])",
            plain,
        )

        if total:
            totals.append((
                total.group(1),
                Decimal(total.group(2)),
            ))

        reserve = re.match(
            r"^预留(?:时间|时长)?\s*[：:]\s*"
           r"(\d+(?:\.\d+)?)\s*分钟(?![一-鿿A-Za-z0-9+*/=])",
            plain,
        )

        total_label = re.match(
            r"^(环节合计|流程合计|表内合计|活动总时长|总时长)"
            r"(?:[（(][^）)]*[）)])?\s*[：:]",
            plain,
        )
        reserve_label = re.match(
            r"^预留(?:时间|时长)?\s*[：:]",
            plain,
        )

        if (total_label and total is None) or (
                reserve_label and reserve is None
        ):
            result["status"] = "unknown"
            result["errors"].append(
                "无法解析时间声明：" + plain
            )
            result["summary"] = (
                "时间声明格式异常，不能直接判定通过。"
                "请使用非负数字和“分钟”单位，"
                "不使用负数、范围或算式。"
            )
            return result

        if reserve:
            reserves.add(Decimal(reserve.group(1)))

        if "预留" in plain:
            outside = bool(re.search(
                r"未计入|未包含|表外|另加|单独增加|另行增加",
                plain,
            ))

            inside = bool(re.search(
                r"(?<!未)已计入|(?<!未)已包含|包含在|"
                r"不重复相加|不重复计算",
                plain,
            ))

            explicit_outside |= outside
            explicit_inside |= inside and not outside

    result["declared_total_minutes"] = [
        float(value) for _, value in totals
    ]

    if len(reserves) > 1:
        result["status"] = "unknown"
        result["errors"].append(
            "流程章节存在多个不同的预留数字，请明确统一口径。"
        )
        result["summary"] = "预留时长口径不明确，无法核算实际总时长。"
        return result

    reserve = next(iter(reserves), Decimal("0"))

    result["declared_reserve_minutes"] = (
        float(reserve) if reserves else None
    )

    table_reserve = sum(
        (
            Decimal(str(row["minutes"]))
            for row in result["segments"]
            if re.fullmatch(
            r"(?:预留|机动|缓冲)(?:时间|时段|环节)?"
            r"(?:[（(][^）)]*[）)])?",
            row["title"].strip(),
        )
        ),
        Decimal("0"),
    )

    if explicit_inside and explicit_outside:
        result["status"] = "unknown"
        result["errors"].append(
            "预留同时被描述为表内和表外，请明确计时口径。"
        )
        result["summary"] = "预留是否计入表格存在歧义。"
        return result

    if explicit_inside and reserve > table:
        result["status"] = "unknown"
        result["errors"].append(
            "声称计入表内的预留大于表内总时长。"
        )
        result["summary"] = "表内预留数字不合理。"
        return result

    if explicit_inside:
        outside = Decimal("0")

    elif explicit_outside:
        outside = reserve

    elif table_reserve and reserves:
        if reserve != table_reserve:
            result["status"] = "unknown"
            result["errors"].append(
                "表内预留与正文预留不一致，无法判断是否重复。"
            )
            result["summary"] = "预留口径不明确。"
            return result

        outside = Decimal("0")

    else:
        # 表内无预留环节，但正文单独列出预留数字。
        outside = reserve

    actual = table + outside
    base = Decimal(policy["base_limit_minutes"])
    limit = Decimal(policy["limit_minutes"])
    used = max(Decimal("0"), actual - base)

    conflicts = []

    for label, declared in totals:
        allowed = {actual} if label == "活动总时长" else {table}

        if label == "总时长":
            # 兼容旧方案用“总时长”指代流程表合计。
            allowed.add(actual)

        if declared not in allowed:
            conflicts.append(f"{label}写为{declared}分钟")

    if conflicts:
        result["consistency_issues"].append({
            "issue_id": "T002",
            "title": "流程表与正文合计不一致",
            "detail": (
                f"表内合计{table}分钟，表外预留{outside}分钟，"
                f"实际总时长{actual}分钟；"
                + "；".join(conflicts)
                + "。请统一数字，不要求增加节目凑时长。"
            ),
        })

    if not totals:
        result["consistency_notes"].append(
            "未识别到标准合计说明；按流程表及已识别的预留核算，"
            "其他计时漏项仍需内容评估。"
        )

    if (
        reserves
        and not explicit_inside
        and not explicit_outside
        and not table_reserve
    ):
        result["consistency_notes"].append(
            "单独列出的预留按表外时间计算；建议明确注明计时口径。"
        )

    result.update({
        "actual_total_minutes": float(actual),
        "reserve_outside_minutes": float(outside),
        "used_flex_minutes": float(used),
        "remaining_minutes": float(limit - actual),
        "status": (
            "exceeds_limit" if actual > limit
            else "inconsistent" if conflicts
            else "within_limit"
        ),
    })

    detail = (
        f"原定上限{base}分钟，允许浮动"
        f"{policy['time_flex_minutes']}分钟，最终上限{limit}分钟；"
        f"流程{table}分钟＋表外预留{outside}分钟"
        f"＝实际{actual}分钟。"
    )

    if actual > limit:
        detail += (
            f"时间检查未通过，超过最终上限"
            f"{actual - limit}分钟。"
        )
    elif conflicts:
        detail += "未超过最终上限，但正文数字矛盾，时间检查未通过。"
    else:
        detail += f"时间检查通过，使用{used}分钟浮动。"

    result["summary"] = detail
    return result