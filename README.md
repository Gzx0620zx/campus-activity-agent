# 聊大灵策 · 校园活动策划智能体

面向聊城大学校园活动场景的双 Agent 策划智能体：研究评估 Agent 负责官方资料检索、借鉴建议、初审与复查，策划 Agent 负责方案 V1 生成与一轮修改；固定流程主程序串联各阶段并留档运行记录。课程作业项目，智能体（中级）档位。

## 架构概览

- **网页/入口层**：`web/`（原生 HTML/CSS/JS 静态页，原样保留）、`web_app.py`（本机原生网页服务与调度）、`streamlit_app.py`（云端入口，通过路由托管原版静态页并复用 web_app 后端逻辑）、`cloud_ui.py`（st.App 运行时占位页）。
- **流程主程序**：`workflow.py`，串联检索、清理、建议、生成、初审、修改、复查，控制最多一轮修改、一次复查。
- **双 Agent 层**：`evaluation/`（研究评估侧）、`planner/`（策划侧）。
- **工具与校验层**：`evaluation/campus_tools/`（HTTP 客户端、网页读取、检索通道）、程序时长核算、人数口径与引文一致性检查。

## 本地运行

### 1. 安装依赖与配置

要求 Python 3.10+。在项目根目录执行：

```powershell
pip install -r requirements.txt
```

模型参数通过环境变量提供，不要写入代码或仓库：

```powershell
$env:CAMPUS_LLM_BASE_URL = "https://你的模型服务地址/v1"
$env:CAMPUS_LLM_MODEL = "模型名称"
$env:CAMPUS_LLM_API_KEY = "你的接口密钥"
```

### 2. 启动方式（三选一）

**方式一：云端同款入口（托管原版网页，与 Streamlit Cloud 部署一致）**

```powershell
streamlit run streamlit_app.py
```

该入口通过 Starlette 路由直接托管 `web/` 原版页面，接口复用 `web_app.py` 的需求组装与任务执行逻辑。

**方式二：本机原生网页**

```powershell
python web_app.py --port 8766 --open
```

浏览器访问 http://127.0.0.1:8766/ ，无登录账号，仅本机可访问。

**方式三：终端交互**

```powershell
python workflow.py
```

按提示填写学院、主题、目标、人数、时长、场地与限制；也可用 `--request 需求文件.json` 指定已有需求。

## 部署到 Streamlit Community Cloud

1. 将本仓库推送到 GitHub（不要提交 `.venv/`、`workflow_runs/`、`web_runs/`、备份目录与 `.env`，已在 `.gitignore` 中排除）。
2. 打开 [share.streamlit.io](https://share.streamlit.io)，绑定 GitHub 账号，选择本仓库。
3. **Main file path** 填写 `streamlit_app.py`（入口内导出 `st.App` 实例，`streamlit run` 会自动识别并带上原版前端路由）。
4. 在应用的 **Secrets** 面板中配置（不进仓库）：

```toml
CAMPUS_LLM_BASE_URL = "https://你的模型服务地址/v1"
CAMPUS_LLM_MODEL = "模型名称"
CAMPUS_LLM_API_KEY = "你的接口密钥"
```

可选：使用 Tavily 检索时再补充 `CAMPUS_TAVILY_API_KEY` 与 `CAMPUS_SEARCH_PROVIDER = "tavily"`；不配则默认走 Bing RSS 检索。字段示例见 `.streamlit/secrets.toml.example`。

5. 点击 Deploy，等待构建完成后访问生成的应用地址。

### 部署注意事项

- **模型端点必须公网 HTTPS 可达**；内网或校内地址在云端无法连接。
- 检索限定聊城大学官网、青春聊大与本学院官方域；云服务器出口可能被目标站点 robots 或访问策略限制，检索结果可能少于本机，失败时系统会如实中止并说明缺口。
- 云端容器文件系统为临时存储，重启后历史运行记录清空，不影响单次演示；容器休眠后首次打开需要等待唤醒。
- `requirements.txt` 仅声明 `streamlit` 与 `openai`，其余为 Python 标准库。

## 目录结构

- `workflow.py`：主流程入口，串联两个 Agent 与程序校验。
- `web_app.py`：本机原生网页服务与后台子进程调度。
- `streamlit_app.py`：云端部署入口（st.App + Starlette 路由），托管原版 `web/` 页面并复用 `web_app.py` 后端逻辑。
- `cloud_ui.py`：st.App 运行时占位页面，正常访问不进入。
- `request_input.py`：需求字段收集、人数拆分与基础校验。
- `terminal_report.py`：方案与评估结果的中文报告装配。
- `evaluation/`：范围定位、检索、正文清理、研究建议、初审、复查与 grounding 检查。
- `planner/`：方案生成与按初审意见修改。
- `web/`：本机原生网页静态资源。
- `evaluation/campus_tools/`：网页请求、读取与检索工具。

## 系统边界（本系统不做什么）

- 不预测活动费用，物资只说明需求、建议获取方式与待确认条件。
- 不核验场地、设备、人才与审批是否已落实；历史报道不能作为当前条件已具备的证明。
- 活动日期、人员姓名未提供时保留待确认，不编造。
- 技术失败、资料不足不包装成通过；结论只如实区分 PASS / REVISE / INCOMPLETE。
- 只生成一份草案，最多一轮修改、一次复查，不做多方案排名。
