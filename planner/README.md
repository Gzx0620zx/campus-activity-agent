# 策划 Agent

策划端读取评估端生成的 `planning_input.json`，结合用户需求和研究建议生成活动方案 V1，并在初审提出意见后最多修改一轮。

- `activity_planner.py`：方案 V1 生成与流程时长定稿。
- `plan_reviser.py`：按初审意见修改为 V2。
- `program_timing.py`：活动环节时长核算。
- `tests/timeout_case/`：人为超时场景的测试夹具，用于验证初审与修改分支，不是实际生成结果。

策划不预测费用；物资只写需求、建议获取方式及待确认条件。运行环境由项目根目录的 `requirements.txt` 统一声明。
