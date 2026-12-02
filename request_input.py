"""Collect a new activity request without overwriting a shared input file."""
import re
from datetime import datetime
from uuid import uuid4
from evaluation.time_policy import (
    get_time_policy,
    time_requirement_text,
)
def normalize_headcounts(requirement):
    """新需求拆分人数；旧需求不自动推断工作人员人数。"""
    if not isinstance(requirement, dict):
        raise ValueError("需求必须是JSON对象")

    has_staff = "staff_count" in requirement
    mode = requirement.get("participant_count_mode")

    # 兼容以前保存的需求，不擅自补0或改变人数口径。
    if not has_staff and mode is None:
        if "total_attendees" in requirement:
            raise ValueError("缺少工作人员人数，不能确认现场总人数")
        return dict(requirement)

    if mode is not None and mode != "separate":
        raise ValueError("人数统计方式不正确")

    audience = requirement.get("expected_participants")
    staff = requirement.get("staff_count")

    # 使用type判断，防止True、False被当成整数。
    if type(audience) is not int or not 1 <= audience <= 999999:
        raise ValueError("观众／活动参与者人数须为1至999999的整数")

    if type(staff) is not int or not 1 <= staff <= 999999:
        raise ValueError("工作人员人数须为1至999999的整数")

    total = audience + staff

    if "total_attendees" in requirement:
        supplied = requirement["total_attendees"]
        if type(supplied) is not int or supplied != total:
            raise ValueError("现场总人数必须等于观众人数加工作人员人数")

    result = dict(requirement)
    result.update({
        "participant_count_mode": "separate",
        "expected_participants": audience,
        "staff_count": staff,
        "total_attendees": total,
    })
    return result


def headcount_text(requirement):
    data = normalize_headcounts(requirement)
    audience = data["expected_participants"]

    if data.get("participant_count_mode") != "separate":
        return (
            f"预计参加人数：{audience}人。"
            "旧需求未拆分观众和工作人员，口径待确认。"
        )

    return (
        f"观众／活动参与者：{audience}人（不含工作人员）。\n"
        f"工作人员：{data['staff_count']}人。\n"
        f"现场总人数：{data['total_attendees']}人。\n"
        "两类人员分开统计，不重复计数。"
        "分享者、表演者等非工作人员计入活动参与者；"
        "工作人员兼任其他角色时只在工作人员中计一次。"
        "工作人员人数是本次可安排的实际人数，"
        "岗位可兼任，但不得擅自增加人员。"
    )

def validate_requirement(requirement):
    if not isinstance(requirement, dict):
        raise ValueError("需求文件必须是JSON对象")
    requirement = normalize_headcounts(requirement)
    task_id = requirement.get("task_id")
    if not isinstance(task_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,100}", task_id
    ):
        raise ValueError("需求任务编号格式不正确")

    text = requirement.get("request_text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("需求正文不能为空")

    for name, label in (
        ("expected_participants", "预计人数"),
        ("duration_minutes", "最长活动时间"),
    ):
        value = requirement.get(name)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{label}必须是正整数")

    keywords = requirement.get("search_keywords")
    if (
        not isinstance(keywords, list)
        or not 1 <= len(keywords) <= 6
        or any(
            not isinstance(word, str)
            or not word.strip()
            or len(word.strip()) > 40
            for word in keywords
        )
    ):
        raise ValueError("需要1至6个非空检索关键词，每项不超过40字")

    maximum = requirement.get("max_articles", 4)
    if type(maximum) is not int or not 1 <= maximum <= 8:
        raise ValueError("最多读取文章数必须是1至8的整数")
    get_time_policy(requirement)
    return requirement


def ask_text(prompt, maximum, optional=False):
    while True:
        value = input(prompt).strip()
        if not value:
            if optional:
                return ""
            print("这一项不能为空，请重新填写。")
            continue
        if len(value) > maximum:
            print(f"请控制在{maximum}个字以内。")
            continue
        return value


def ask_positive_integer(prompt):
    while True:
        text = input(prompt).strip()
        if re.fullmatch(r"[0-9]{1,6}", text) and int(text) > 0:
            return int(text)
        print("请输入正整数，只填数字，不带单位。")


def collect_requirement():
    print("\n========== 填写本次活动需求 ==========")
    print("学校固定为聊城大学；不预测费用。按Ctrl+C可取消。")

    unit = ask_text("目标学院（可填简称）：", 80)
    theme = ask_text("活动主题（如读书、音乐节）：", 40)
    goal = ask_text("希望活动达到什么目标：", 500)
    participants = ask_positive_integer(
        "观众／活动参与者人数（不含工作人员）："
    )
    staff = ask_positive_integer("工作人员人数（至少1人）：")

    people = normalize_headcounts({
        "participant_count_mode": "separate",
        "expected_participants": participants,
        "staff_count": staff,
    })
    minutes = ask_positive_integer("最长活动时间（分钟）：")
    while True:
        answer = input(
            "允许时间浮动？[y/N]："
        ).strip().lower()

        if answer in {"", "n", "no", "否"}:
            allow_time_flex = False
            time_flex_minutes = 0
            break

        if answer in {"y", "yes", "是"}:
            allow_time_flex = True

            while True:
                extra_text = input(
                    "最多允许超出多少分钟？[默认10]："
                ).strip()

                if not extra_text:
                    time_flex_minutes = 10
                    break

                if (
                    re.fullmatch(r"[0-9]{1,6}", extra_text)
                    and int(extra_text) > 0
                ):
                    time_flex_minutes = int(extra_text)
                    break

                print("请输入正整数。")
            break

        print("请输入Y或N。")

    time_request = {
        "duration_minutes": minutes,
        "allow_time_flex": allow_time_flex,
        "time_flex_minutes": time_flex_minutes,
    }
    venue = ask_text("场地条件（可留空）：", 200, optional=True)
    restrictions = ask_text(
        "其他限制（可留空，如不依赖投影设备）：",
        1000, optional=True
    )

    while True:
        text = input(
            "检索关键词（逗号分隔，留空使用活动主题）："
        ).strip()
        keywords = (
            [word.strip() for word in re.split(r"[,，、]", text)
             if word.strip()]
            if text else [theme]
        )
        keywords = list(dict.fromkeys(keywords))
        if 1 <= len(keywords) <= 6 and all(
            len(word) <= 40 for word in keywords
        ):
            break
        print("请填写1至6个关键词，每项不超过40字。")

    while True:
        answer = input("这是否仅为模拟需求？[y/N]：").strip().lower()
        if answer in {"", "n", "no", "否"}:
            fictional = False
            break
        if answer in {"y", "yes", "是"}:
            fictional = True
            break
        print("请输入Y或N。")

    request_text = "\n".join([
        "请为聊城大学设计一份校园活动策划草案。",
        f"目标学院：{unit}。",
        f"活动主题：{theme}。",
        f"活动目标：{goal}。",
        headcount_text(people),
        time_requirement_text(time_request),
        f"场地条件：{venue or '待确认'}。",
        f"其他限制：{restrictions or '无额外指定'}。",
        "先检索目标学院、聊城大学官网和青春聊大的相关往届资料，"
        "提供借鉴建议，再生成活动策划方案。",
        "活动日期和人员姓名如未提供，保留待确认。",
        "不预测费用，物资只说明需求、建议获取方式和待确认条件。",
        (
            "本需求为虚构模拟，不代表已确定举办活动。"
            if fictional else
            "本需求为活动策划请求，不代表审批或资源已落实。"
        ),
    ])

    requirement = {
        "task_id": ("req_" + datetime.now().strftime("%Y%m%d_%H%M%S")
                    + "_" + uuid4().hex[:8]),
        "is_fictional_requirement": fictional,
        "target_unit": unit,
        "activity_theme": theme,
        "activity_goal": goal,
        "request_text": request_text,
        **people,
        "duration_minutes": minutes,
        "allow_time_flex": allow_time_flex,
        "time_flex_minutes": time_flex_minutes,
        "venue": venue or "待确认",
        "restrictions": restrictions or "无额外指定",
        "budget": None,
        "search_keywords": keywords,
        "max_articles": 4,
        "request_origin": "interactive",
    }

    requirement = validate_requirement(requirement)
    print("\n已整理本次需求：")
    print(request_text)
    return requirement
