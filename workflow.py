import argparse
import getpass
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from request_input import collect_requirement, validate_requirement
from terminal_report import build_report, load_saved_report


ROOT = Path(__file__).resolve().parent
# 复用当前解释器：本机为项目虚拟环境，云端部署为系统 Python；不再写死 Windows 路径。
PYTHON = sys.executable
EVALUATION = ROOT / "evaluation"
PLANNER = ROOT / "planner"
EVENTS_ENABLED = False


def emit_event(kind, **data):
    if EVENTS_ENABLED:
        token = os.environ.get("CAMPUS_EVENT_TOKEN", "")
        print("@@CAMPUS_EVENT:" + token + "@@" + json.dumps(
            {"type": kind, **data}, ensure_ascii=False
        ), flush=True)


def read_json(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8-sig")
    )


def save_json(path, value):
    Path(path).write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def model_environment():
    """只在内存中准备配置，传给子程序，不保存Key。"""
    env = os.environ.copy()

    base_url = env.get("CAMPUS_LLM_BASE_URL", "").strip()
    model = env.get("CAMPUS_LLM_MODEL", "").strip()
    key = env.get("CAMPUS_LLM_API_KEY", "").strip()

    non_interactive = not sys.stdin.isatty()
    if not base_url:
        if non_interactive:
            raise ValueError("缺少模型配置：请设置环境变量 CAMPUS_LLM_BASE_URL")
        base_url = input("请输入模型服务的Base URL：").strip()
    if not model:
        if non_interactive:
            raise ValueError("缺少模型配置：请设置环境变量 CAMPUS_LLM_MODEL")
        model = input("请输入模型名称（两个Agent共用）：").strip()
    if not key:
        if non_interactive:
            raise ValueError("缺少模型配置：请设置环境变量 CAMPUS_LLM_API_KEY")
        key = getpass.getpass("请输入API Key（不显示）：").strip()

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

    env["CAMPUS_LLM_BASE_URL"] = base_url
    env["CAMPUS_LLM_MODEL"] = model
    env["CAMPUS_LLM_API_KEY"] = key
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    return env

def main():
    global EVENTS_ENABLED
    parser = argparse.ArgumentParser(
        description="聊大活动策划双Agent主流程"
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--request",
        type=Path,
        help="读取指定需求文件；不指定时逐项填写活动需求"
    )
    source_group.add_argument(
        "--research-input",
        type=Path,
        help="明确指定已有planning_input.json，跳过搜索和研究"
    )
    source_group.add_argument(
        "--show-result",
        type=Path,
        help="直接展示指定运行目录的完整文字结果，不重新搜索或调用模型"
    )
    parser.add_argument("--events", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    EVENTS_ENABLED = args.events

    if args.show_result:
        try:
            print(load_saved_report(args.show_result))
        except (OSError, ValueError, KeyError) as exc:
            print(f"无法展示本次结果：{exc}")
            return 1
        return 0

    required_scripts = [
        EVALUATION / "campus_research_demo.py",
        EVALUATION / "prepare_articles.py",
        EVALUATION / "research_advisor.py",
        EVALUATION / "plan_reviewer.py",
        EVALUATION / "plan_rechecker.py",
        PLANNER / "activity_planner.py",
        PLANNER / "plan_reviser.py"
    ]

    for path in required_scripts:
        if not path.is_file():
            raise ValueError(f"缺少必要文件：{path}")

    supplied_research = None
    requested_requirement = None

    if args.research_input:
        supplied_research = args.research_input.expanduser().resolve()
        if not supplied_research.is_file():
            raise ValueError("指定的研究交接文件不存在")
    elif args.request:
        request_path = args.request.expanduser().resolve()
        if not request_path.is_file():
            raise ValueError("指定的需求文件不存在")
        requested_requirement = validate_requirement(read_json(request_path))

    # 防止同时启动两个本主流程，混淆新生成的目录。
    lock_path = ROOT / ".workflow.lock"

    def _pid_alive(pid):
        if not isinstance(pid, int) or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    current_host = socket.gethostname()

    if lock_path.exists():
        try:
            old_info = json.loads(lock_path.read_text(encoding="utf-8-sig"))
            old_pid = old_info.get("pid")
            old_host = old_info.get("host")
        except (OSError, ValueError, AttributeError):
            old_pid = None
            old_host = None
        lock_age = time.time() - lock_path.stat().st_mtime
        # 主机标识不一致（重启/换容器）、PID 已退出，或锁超时，都视为残留锁回收。
        stale = (
            old_host != current_host
            or not _pid_alive(old_pid)
            or lock_age > 1800
        )
        if stale:
            lock_path.unlink(missing_ok=True)
        else:
            print("检测到另一个主流程正在运行。")
            print(f"锁文件：{lock_path}")
            emit_event("failed", message="已有主流程运行，请稍后再试。")
            return 1

    try:
        lock_handle = lock_path.open("x", encoding="utf-8")
    except FileExistsError:
        print("检测到另一个主流程，或上次异常退出留下了锁文件。")
        print("请先确认没有其他workflow正在运行。")
        print(f"锁文件：{lock_path}")
        emit_event("failed", message="已有主流程运行，或上次退出留下锁文件。请先检查终端。")
        return 1

    output_dir = None
    state = None

    try:
        lock_info = {
            "pid": os.getpid(),
            "host": current_host,
            "started": time.time(),
        }
        lock_handle.write(json.dumps(lock_info, ensure_ascii=False))
        lock_handle.flush()

        if not supplied_research and requested_requirement is None:
            requested_requirement = collect_requirement()

        env = model_environment()

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_dir = ROOT / "workflow_runs" / (
            f"workflow_{stamp}_{uuid4().hex[:6]}"
        )
        output_dir.mkdir(parents=True, exist_ok=False)

        state = {
            "status": "running",
            "research_mode": (
                "explicit_existing_research"
                if supplied_research
                else "fresh_search"
            ),
            "steps": [],
            "current_stage": None,
            "revision_count": 0
        }

        state_path = output_dir / "workflow_result.json"
        save_json(state_path, state)
        emit_event("run_created", run_dir=str(output_dir))

        if not supplied_research:
            requirement_file = output_dir / "requirement_input.json"
            save_json(requirement_file, requested_requirement)
            state["task_id"] = requested_requirement["task_id"]
            state["request_mode"] = ("file" if args.request else "interactive")
            state["requirement_input_file"] = str(requirement_file)
            save_json(state_path, state)
            print(f"本次需求已保存：{requirement_file}")
        else:
            state["request_mode"] = "existing_research"
            save_json(state_path, state)

        def run_step(
            title,
            script,
            arguments,
            output_label,
            expected_parent,
            expected_filename,
            label_is_directory=False
        ):
            """
            调用现有入口，通过其输出的明确路径取得结果。
            不按时间寻找“最新文件”，也不回退到旧结果。
            """
            expected_parent = Path(expected_parent).resolve()

            before = (
                {
                    path.resolve()
                    for path in expected_parent.iterdir()
                    if path.is_dir()
                }
                if expected_parent.is_dir()
                else set()
            )

            state["current_stage"] = title
            save_json(state_path, state)

            number = len(state["steps"]) + 1
            log_path = output_dir / f"step_{number:02d}.log"

            command = [
                str(PYTHON),
                "-X", "utf8",
                "-B", "-u",
                str(script),
                *[str(item) for item in arguments]
            ]

            print(f"\n========== {title} ==========")
            emit_event("stage_started", stage=title)
            returned_paths = []

            with log_path.open("w", encoding="utf-8") as log:
                with subprocess.Popen(
                    command,
                    cwd=str(script.parent),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace"
                ) as process:
                    for line in process.stdout:
                        # 正常程序不会输出Key，再做一次遮蔽。
                        safe_line = line.replace(
                            env["CAMPUS_LLM_API_KEY"],
                            "[REDACTED]"
                        )

                        print(safe_line, end="", flush=True)
                        log.write(safe_line)
                        log.flush()

                        stripped = line.strip()
                        if stripped.startswith(output_label):
                            returned_paths.append(
                                stripped[len(output_label):].strip()
                            )

                    return_code = process.wait()

            if return_code != 0:
                raise RuntimeError(
                    f"{title}执行失败，请查看：{log_path}"
                )

            unique_paths = list(dict.fromkeys(returned_paths))
            if len(unique_paths) != 1:
                raise RuntimeError(
                    f"{title}没有返回唯一的成功结果路径。"
                    f"请查看：{log_path}"
                )

            target = Path(unique_paths[0]).expanduser().resolve()
            if label_is_directory:
                target = target / expected_filename

            if (
                target.name != expected_filename
                or target.parent.parent != expected_parent
            ):
                raise RuntimeError(
                    f"{title}返回了不符合预期的结果位置：{target}"
                )

            if target.parent in before:
                raise RuntimeError(
                    f"{title}返回了运行前已存在的目录，停止使用旧结果"
                )

            if not target.is_file():
                raise RuntimeError(f"{title}结果文件不存在")

            if (target.parent / "failure.json").exists():
                raise RuntimeError(
                    f"{title}目录中存在失败记录，停止流程"
                )

            state["steps"].append({
                "stage": title,
                "result_file": str(target),
                "result_sha256": file_hash(target),
                "log_file": str(log_path)
            })
            save_json(state_path, state)
            emit_event("stage_completed", stage=title)

            return target

        # ---------- 第一部分：取得研究交接材料 ----------

        if supplied_research:
            research_file = supplied_research
            research = read_json(research_file)
            requirement = research["original_requirement"]

            print("本次明确复用已有研究材料，不重新搜索。")
            print(f"研究文件：{research_file}")

        else:
            requirement = requested_requirement

            search_result_file = run_step(
                "搜索官方活动资料",
                EVALUATION / "campus_research_demo.py",
                ["--request", requirement_file],
                "结果目录：",
                EVALUATION / "campus_research_runs",
                "result.json",
                label_is_directory=True
            )

            search_result = read_json(search_result_file)
            search_dir = search_result_file.parent

            saved_requirement = read_json(
                search_dir / "original_requirement.json"
            )

            if saved_requirement != requirement:
                raise ValueError("搜索端读取的需求与本轮需求快照不一致")

            if (
                search_result.get("status") != "sources_collected"
                or search_result.get("readable_page_count", 0) < 1
            ):
                raise ValueError("没有取得可读取资料，停止后续策划")

            prepared_file = run_step(
                "清理文章正文",
                EVALUATION / "prepare_articles.py",
                ["--run-dir", search_dir],
                "输出目录：",
                search_dir,
                "prepared_sources.json",
                label_is_directory=True
            )

            prepared = read_json(prepared_file)
            usable = [
                row for row in prepared
                if row.get("cleaning_status") == "success"
                and row.get("clean_text")
            ]

            if not usable:
                raise ValueError("没有清理成功的正文，停止后续策划")

            research_file = run_step(
                "生成策划参考建议",
                EVALUATION / "research_advisor.py",
                ["--prepared-dir", prepared_file.parent],
                "策划输入：",
                prepared_file.parent,
                "planning_input.json"
            )

            research = read_json(research_file)

        if (
            research.get("task_id") != requirement.get("task_id")
            or research.get("original_requirement") != requirement
            or not research.get("research_advice")
            or not research.get("sources")
        ):
            raise ValueError("研究交接材料不完整或任务不一致")

        # 在本次主流程目录留存输入快照，不改原文件。
        save_json(output_dir / "original_requirement.json", requirement)
        save_json(output_dir / "research_snapshot.json", research)

        state["task_id"] = requirement["task_id"]
        state["research_input_file"] = str(research_file)
        state["research_input_sha256"] = file_hash(research_file)
        save_json(state_path, state)

        # ---------- 第二部分：生成V1并初审 ----------

        plan_file = run_step(
            "策划Agent生成V1",
            PLANNER / "activity_planner.py",
            ["--mode", "generate", "--input", research_file],
            "评估输入：",
            PLANNER / "runs",
            "plan_v1.json"
        )

        plan = read_json(plan_file)

        if (
            plan.get("task_id") != requirement["task_id"]
            or plan.get("original_requirement") != requirement
            or plan.get("version") != 1
            or plan.get("research_input_sha256")
                != file_hash(research_file)
        ):
            raise ValueError("V1与本轮研究输入不对应")

        review_file = run_step(
            "评估Agent初审V1",
            EVALUATION / "plan_reviewer.py",
            ["--mode", "initial", "--input", plan_file],
            "修改输入：",
            EVALUATION / "runs",
            "review_result.json"
        )

        review = read_json(review_file)

        if (
            review.get("plan_id") != plan["plan_id"]
            or review.get("plan_input_sha256") != file_hash(plan_file)
            or review.get("plan_snapshot") != plan
        ):
            raise ValueError("初审报告与本轮V1不对应")

        decision = review.get("decision")
        final_review_file = review_file
        final_report_file = review_file.parent / "review_report.md"

        # ---------- 第三部分：最多修改一次、复查一次 ----------

        if decision == "REVISE":
            plan_file = run_step(
                "策划Agent修改为V2",
                PLANNER / "activity_planner.py",
                ["--mode", "revise", "--input", review_file],
                "复查输入：",
                PLANNER / "runs",
                "plan_v2.json"
            )

            revised = read_json(plan_file)

            if (
                revised.get("plan_id") != plan["plan_id"]
                or revised.get("original_requirement") != requirement
                or revised.get("version") != 2
                or revised.get("revision_count") != 1
                or revised.get("revision_review_sha256")
                    != file_hash(review_file)
            ):
                raise ValueError("V2与本轮V1或初审意见不对应")

            state["revision_count"] = 1
            save_json(state_path, state)

            final_review_file = run_step(
                "评估Agent复查V2",
                EVALUATION / "plan_reviewer.py",
                [
                    "--mode", "recheck",
                    "--input", plan_file,
                    "--review", review_file
                ],
                "结果文件：",
                EVALUATION / "runs",
                "recheck_result.json"
            )

            recheck = read_json(final_review_file)

            if (
                recheck.get("plan_id") != revised["plan_id"]
                or recheck.get("plan_input_sha256")
                    != file_hash(plan_file)
            ):
                raise ValueError("复查结果与本轮V2不对应")

            decision = recheck.get("decision")
            final_report_file = (
                final_review_file.parent / "recheck_report.md"
            )

        elif decision not in {"PASS", "INCOMPLETE"}:
            raise ValueError("初审返回了无法识别的结论")

        if decision not in {"PASS", "REVISE", "INCOMPLETE"}:
            raise ValueError("最终评估结论无法识别")

        # ---------- 第四部分：集中保存最终输出 ----------

        final_plan = read_json(plan_file)

        references = "\n".join(
            f"- [{source['reference']}] "
            f"[{source['title']}]({source['url']})"
            for source in final_plan.get("sources", [])
        )

        final_text = (
            "# 本轮输出的活动策划草案\n\n"
            f"方案版本：V{final_plan['version']}\n\n"
            f"评估结论：{decision}\n\n"
            "本轮结束。通过不代表学校批准或资源已落实。\n\n"
            + final_plan["plan_text"]
            + "\n\n## 研究来源\n\n"
            + references
        )

        (output_dir / "final_plan.md").write_text(
            final_text, encoding="utf-8"
        )

        save_json(output_dir / "final_plan.json", final_plan)

        shutil.copyfile(
            final_report_file,
            output_dir / "final_review.md"
        )

        status_map = {
            "PASS": "completed_pass",
            "REVISE": "completed_with_open_issues",
            "INCOMPLETE": "incomplete"
        }

        state.update({
            "status": status_map[decision],
            "decision": decision,
            "current_stage": "ended",
            "final_plan_file": str(plan_file),
            "final_review_file": str(final_review_file),
            "automatic_revision_allowed": False
        })
        save_json(state_path, state)

        final_review = read_json(final_review_file)
        save_json(output_dir / "final_review.json", final_review)
        report = build_report(state, final_plan, final_review)
        report_path = output_dir / "final_report.txt"
        report_path.write_text(report, encoding="utf-8")
        print("\n" + report, flush=True)
        print(f"完整文字结果已保存：{report_path}")
        emit_event("finished", decision=decision, revision_count=state["revision_count"])

        return 0

    except KeyboardInterrupt:
        if state is not None and output_dir is not None:
            state.update({"status": "cancelled"})
            save_json(output_dir / "workflow_result.json", state)
        print("\n已取消本次流程。")
        emit_event("failed", message="本次流程已取消。")
        return 130

    except Exception as exc:
        message = (
            str(exc)
            if isinstance(exc, (ValueError, RuntimeError))
            else f"发生{type(exc).__name__}，请检查本轮日志"
        )

        if state is not None and output_dir is not None:
            state.update({
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": message
            })
            save_json(output_dir / "workflow_result.json", state)

        print(f"\n流程停止：{message}")
        emit_event("failed", message=message)
        if output_dir:
            print(f"本轮记录目录：{output_dir}")
        return 1

    finally:
        lock_handle.close()
        lock_path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
