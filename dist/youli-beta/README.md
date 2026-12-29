# 有理 · 轻量级消费维权 Agent

## 工作台与案件导航

- 在 `/#home` 发起维权。填写模板和参考示例都在输入区内。侧栏收起时，从左上角展开、搜索案件或新建案件。
- `/#cases` 可按状态和关键词查找案件。案件内从右上角切换对话、材料、依据和记录。当前授权在对话中核对，历史授权与执行时间在记录中查看。
- `/#laws` 查阅本地法条，支持法律名称、中文或数字条号、正文。`/#library` 按记录性质、消费对象、纠纷类型和来源查找案例。独立目录 `/cases` 仅含增补资料。
- 左侧栏底部的运行设置可检查配置、进入开发联调。手机使用左上角按钮打开导航。草稿仅保留在当前页面内存中，刷新前请保存重要内容。
- 设计规范见 `app/static/DESIGN.md`。调整共享样式后运行 `python scripts/build_case_catalog.py` 同步离线目录。使用 `python -m scripts.verify_workspace` 验收布局和主要交互，在 `data/workspace-check` 查看截图。脚本使用临时数据库和测试模型。

以维权工作台为入口，由模型根据案件、知识检索和浏览器反馈选择下一步工具。当前已接入 M2 本地知识检索和 M3 受限页面操作。真实模型已验证至京东登录接管，登录后订单详情、取证和客服操作仍待实账验收。M0 回归联调台位于 /debug。

**当前没有预置模型密钥。** 未配置时会保存你的问题并明确提示配置，不会用固定文案冒充智能回复。生产入口只调用你配置的真实模型；测试模型仅位于 tests/ 中。

## 启动

需要 Python 3.11–3.13、uv，以及已有 Chromium / Chrome / Edge。

~~~powershell
uv sync --locked --extra browser
~~~

首次在项目根目录创建 .env，填写模型服务提供的参数。查单和分析均调用配置的模型。

~~~dotenv
YOULI_MODEL_NAME=你的模型名称
YOULI_MODEL_API_KEY=你的密钥
YOULI_MODEL_BASE_URL=https://api.openai.com/v1
~~~

支持 OpenAI 兼容的 Chat Completions 接口。使用其他服务商时，填写其兼容接口地址和模型名。使用本地模型服务时可设置本机接口，例如 http://127.0.0.1:11434/v1；本机服务允许不填密钥，但仍需要模型名。

启动应用。默认本机 9222 端口没有专用浏览器时，授权查单后会自动启动可见窗口。

~~~powershell
uv run --frozen --extra browser uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
~~~

打开 http://127.0.0.1:8000 。如需提前登录，可运行 `uv run --frozen --extra browser python -m scripts.start_browser --visible`。脚本使用独立的 data/browser-profile，不复用个人默认浏览器配置。

原端口已有无界面浏览器时，系统会另启可见窗口，无需关闭原浏览器。

模型接口可以单独检查，下面的命令只请求一次决策，不执行浏览器动作：

~~~powershell
uv run --frozen --extra browser python -m scripts.verify_live_model
~~~

修改 .env 后，在界面“运行配置”中重新检查；存在待审批任务时先停止该任务。无需把密钥发到对话中。

## 使用方式

1. 直接描述消费问题、你的目标，或粘贴订单信息和聊天记录。
2. Agent 可以追问信息、整理案件、检索资料，再提出本轮方案。
3. 审核方案中的目标页面、共享信息、执行次数与有效期。
4. 批准后，Agent 读取实际页面，根据反馈决定下一步。
5. 在方案中核对是否授权对外沟通，以及允许共享的信息和消息次数。
6. Agent 继续读取结果、追问或报告进展；你可以随时停止后续动作。

## 真实平台与模型决策

用户描述平台、商品和目标后，案件模型可以追问、查阅知识库并提出整体方案。自动模式支持京东、淘宝及天猫订单，自定义入口使用 `YOULI_PLATFORM_MODE=fixed` 和 `YOULI_TARGET_URL`。

批准后，三个入口都使用同一个 `browser_use.Agent.run()`。SDK 连接专用浏览器，将当前页面和执行反馈交给配置的模型，由模型选择搜索、点击、输入、滚动、切换标签或结束任务。固定站点也通过页面观察定位控件，无需配置 CSS 选择器。执行记录显示 SDK 调用的动作名称、工具异常和最终汇报。

需要本人登录时，在专用窗口登录。原标签回到已知订单入口时，有理会尝试自动续跑；也可以从案件中手动继续。补充信息后，有效授权内沿用原任务，向 SDK 提供上一次进展与最新补充，优先重用原标签。原标签关闭时，从批准的入口重新开始观察。

浏览器 Agent 与案件模型使用相同的模型名、接口地址和凭据。服务需要支持 browser-use 的结构化输出。模型会收到案件信息和页面内容，可能包含无关订单或个人信息。只有视觉配置开启、方案同时允许截图时才启用模型视觉。每个执行段最多使用 `YOULI_MAX_STEPS` 的四倍步数。

## 执行与授权

有理负责方案审批、有效期、平台入口、任务停止和回执。browser-use 负责逐步观察并操作真实页面。批准的目标、可披露字段及沟通次数作为任务指令交给 SDK。系统会检查授权有效性和站点范围，消息语义和实际发送次数由执行模型遵循方案，当前没有逐条发送的独立校验。

`YOULI_AUTONOMOUS_CONTACT=true` 时可在整体方案中申请对外沟通，批准后包括首条消息在内都由 SDK 执行。关闭时，方案只允许查看与整理。中止时应核实已经产生的外部效果。中断后系统不会自动重放结果不确定的整段操作。

## 本地知识检索

对话中展开“检索法律与案例”，可以查看条文原文或要点、适用条件、案例结果和来源链接。

- **事实检索**覆盖 94 条依据（19 条规范要点和 75 条新增原文）及 14 个公开案例。按用户实际描述检索，例如“网购商品商家拒绝开发票”。
- **条号检索**支持[本地原文](laws/laws.jsonl)中的《民法典》《消费者权益保护法》《电子商务法》共 1,412 条。输入“民法典第587条”或“消保法第五十五条”可调取整条原文。两种检索的覆盖范围有重合，数量不可相加。

检索先校验来源、状态、日期和主题，再结合消费对象与纠纷类型筛选案例。对同一层的候选项，使用本地领域概念向量和字符二元组向量按余弦相似度排序。没有外部嵌入服务或单独的向量数据库。单独检索不需要模型密钥，完整对话仍需配置模型。

在项目根目录执行以下命令可离线评测，或查看单条查询的结果。

~~~powershell
uv run --frozen python -m scripts.verify_m2
uv run --frozen python -c "from app.agent.knowledge import Knowledge; print(Knowledge().search('手机触屏失灵，商家拒退'))"
~~~

也可直接用项目虚拟环境中的 Python 执行，例如 `.\.venv\Scripts\python.exe -m scripts.verify_m2`。更新知识文件后重新运行验收并重启服务。本地快照不会自动跟踪法规变化。日期校验以登记信息和检索当天为准，引用时需另行核对交易发生时间和适用条件。案例只供比较。

## 配置与轻量化

浏览器依赖放在 browser 可选依赖中；只开发对话和状态逻辑时可以不安装它。UI 测试工具位于 ui 依赖组，生产运行不需要。

| 配置 | 用途 |
| --- | --- |
| YOULI_MODEL_NAME / YOULI_MODEL_API_KEY | 模型名和密钥 |
| YOULI_MODEL_BASE_URL | OpenAI 兼容接口根地址，通常以 /v1 结尾 |
| YOULI_MODEL_TIMEOUT | 单次模型请求超时，默认 60 秒 |
| YOULI_MODEL_JSON_MODE | 是否请求 JSON 模式，默认 true |
| YOULI_MAX_STEPS | 基础步数，默认 16，最多 32。每个浏览器执行段默认最多 64 步 |
| YOULI_CDP_URL | 仅支持本机的 CDP 连接，默认 127.0.0.1:9222 |
| YOULI_PLATFORM_MODE | auto 按案查单，fixed 使用显式指定的单一目标 |
| YOULI_TARGET_URL | fixed 模式下允许操作的具体页面 |
| YOULI_CHAT_INPUT_SELECTOR / YOULI_CHAT_SEND_SELECTOR | 仅供旧版协议演练使用 |
| YOULI_DATA_DIR | 运行数据目录，默认 data/ |

本地单用户、单进程运行；未实现登录和多租户。请保留回环地址与单 worker。无需 Redis、独立任务队列或前端构建服务。

## 代码与数据

| 路径 | 职责 |
| --- | --- |
| app/agent/runtime.py | 模型驱动的 LangGraph 工具循环、后台任务与中断 |
| app/agent/context.py | 选取近期记录并压缩重复的工具数据 |
| app/agent/provider.py | 真实模型接口与结构化决策校验 |
| app/agent/repository.py | 对话、授权、字段约束、执行回执与恢复 |
| app/agent/sdk_browser.py | browser-use 原生 Agent、浏览器会话和回执 |
| app/agent/knowledge.py | 来源、状态、时效校验及双维度筛选 |
| app/agent/statutes.py | 三部法律原文索引、快照校验与条号查询 |
| app/data/law_topics.json | 75 条新增场景规则与适用条件 |
| app/agent/semantics.py | 领域概念、标签推断和本地向量排序 |
| scripts/verify_m2.py | 离线资料检查与检索评测 |
| app/agent/settings.py | .env 配置与公开状态，密钥不返回前端 |
| app/static/chat.html | 对话主界面 |
| app/static/index.html | M0 联调台，路径 /debug |
| app/static/merchant.html | 受控商家演示页面 |
| tests/test_m0.py / tests/test_m1.py | 业务与权限回归 |
| scripts/start_browser.py | 独立浏览器启动；无需修改 PowerShell 执行策略 |
| scripts/verify_m1_browser.py | 真实浏览器协议与界面验收 |

数据位于 data/。正常停止服务后共同备份 business.sqlite3、agent_checkpoints.sqlite3 以及使用 M0 模拟任务后才创建的 checkpoints.sqlite3。新增 Agent 表使用 agent_ 前缀，保留 M0 原有数据。后续修改已有表结构需引入迁移。

browser-use 配置保存在项目数据目录中，遥测与云同步默认关闭。浏览器登录状态在独立配置文件目录中，不能当作普通测试数据公开。

