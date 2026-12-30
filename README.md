# LifePilot · 面向学生的多 Agent 个人事务助手

LifePilot 面向学生的学习、工作与生活，围绕**事务协调、智能提醒和个性化建议**设计。它要帮助用户弄清有哪些事要做、有限的时间先用在哪里，以及哪些事需要及时跟进。详见[业务需求与验收场景](docs/01-业务需求与验收.md)。

**当前原型**支持按天查课表与日历、按日期范围查邮件通知和待办、按编号核实任务详情。可结合偏好协调事务，待办变更和模拟改期均需用户确认。数据在本地模拟，未连接真实飞书或邮箱，主动提醒留在[后续计划](docs/04-开发计划与评测指标.md)中。

## 开始使用

在项目目录的 PowerShell 中运行以下命令。已有虚拟环境和前端产物时可以直接使用。

```powershell
.\.venv\Scripts\python.exe -m pilot.check
.\.venv\Scripts\python.exe -m uvicorn pilot.api:app --host 127.0.0.1 --port 8000
```

打开 [本地页面](http://127.0.0.1:8000)。用 Ctrl+C 结束本地服务。后端启动时会建立项目表并在空库中初始化 30 天样例数据。配置文件变化后需要重启。

新环境使用 Python 3.11 以上。仓库包含已构建的前端，直接运行 FastAPI 即可。开发前端时需安装 Node.js 20.19+（20 系列）或 22.12 以上版本以及 npm。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci
npm.cmd run build
```

## 前端开发

前端使用 Vue 3、Vite 和 JavaScript。保持 FastAPI 运行，在项目根目录另开终端执行 `npm.cmd run dev`，打开 Vite 输出的本地地址。开发服务器将 `/api` 代理到 `http://127.0.0.1:8000`，支持组件热更新。

页面入口是 [App.vue](web/src/App.vue)。聊天、日历和长期记忆页面位于 `web/src/views/`，可复用组件位于 `web/src/components/`。会话状态由 `web/src/composables/useChat.js` 管理，接口和 SSE 解析在 `web/src/api.js`，公共样式在 `web/assets/style.css`。

修改组件后执行 `npm.cmd run build`，将 `web/src/main.js` 打包为 FastAPI 使用的 `web/assets/app.js`。请勿直接编辑打包产物。

## 观察动态路由

| 可试的问题 | 参与角色 | 观察点 |
| --- | --- | --- |
| 明天有什么课 | 学习 | 工具只调用 read_courses |
| 列出明天的课程和会议 | 学习、工作 | 两个节点同时读数据，只汇总一次 |
| 帮我协调明天的安排 | 工作、学习、生活、协调 | 前三者并行，最后由 Coordination Agent 判断，用户确认后才写入 |
| 今天和明天分别上什么课 | 学习 | 同一角色按不同日期执行两次，各自保留结果 |
| 今天通知里的组会和那天的课、实习会议冲突吗 | 工作、学习、工作、协调 | 先读模拟通知卡片，按组会实际日期并行查课和会议，再核对冲突 |
| 导师最近布置的实验什么时候交？如果还没记，帮我加到待办 | 学习 | 查导师通知，按编号核实要求和截止时间，核对待办后展示确认卡片 |
| WK-102 的前置任务是什么 | 工作 | 按编号查项目联调的前置依赖 |
| 本周有哪些待办 | 工作、学习、生活 | 并行按截止日期筛选已加入待办的事项 |

用首页「协调日程」可以直接跳到含预设时间冲突的日期。右侧「执行轨迹」展示开始和结束时间、工具及召回记录。换个时间会替换旧建议，确认和取消都只生效一次。查询与确认使用独立的 MCP 工具集。

- [调度器](pilot/dag.py) 校验任务图，[执行图](pilot/graph.py) 分批派发就绪任务。执行轨迹显示依赖、状态和尝试次数。日期不明确时可从模拟组会中选择，再按原计划继续。
- 演示暂停与恢复时，选择样例库第二天作为通知发布日。输入「YYYY-MM-DD 通知里的组会和那天的课、实习会议冲突吗」，把日期换成实际值。刷新后仍能选择组会。中断的请求可从首页继续或结束。
- 无模型时仅用有限关键词和固定案例回放。启用模型后，路由、领域理解和时间判断走用户指定的聊天接口。在线流程没有确定性排程算法，建议可能有误，确认前请检查。
- 一次请求最多 8 个任务。每个查询子任务最多调用 3 次 MCP 工具，包含超时重试。每次至多展示一个变更方案。MQ 定时提醒与 MCP 新消息提醒见[提醒功能备忘](docs/04-开发计划与评测指标.md#提醒功能备忘)，两项均未启用。

## 配置

首次使用时将 [.env.example](.env.example) 复制到本机 `.env`，已有配置请保留。请勿提交密钥。使用 `python -m pilot.check` 只读检查数据库和缓存，它不会调用模型、创建表或修改数据。

| 配置 | 行为 |
| --- | --- |
| PILOT_MODEL、PILOT_BASE_URL、PILOT_API_KEY | Supervisor 和四个专家共用一个聊天模型，摘要与消息改写也复用这套配置。服务地址留空时保持离线演示。启用后会发送请求所需的模拟数据、对话与记忆 |
| PILOT_EVAL_MODEL、PILOT_EVAL_BASE_URL、PILOT_EVAL_API_KEY | 可选的独立评审模型。只在使用 `--model --judge` 时调用，不影响四项规则指标 |
| PILOT_EMBED_MODEL | 可选。留空使用中文双字片段检索，启用后结合向量相似度。PILOT_EMBED_BASE_URL 与聊天服务不同则需独立的 PILOT_EMBED_API_KEY |
| PILOT_CONTEXT_TOKENS | 会话压缩预算。达到 75% 时合并旧摘要和新增对话，原始历史仍可查看。不同模型的本地分词计数可能有差异 |
| PILOT_PG_HOST、PILOT_PG_PORT、PILOT_PG_USER、PILOT_PG_DATABASE、PILOT_PG_PASSWORD | 可用 PILOT_DSN 替代。启动时使用 lifepilot schema。配置了 PostgreSQL 但连接失败时会报错，防止误写另一份库 |
| PILOT_REDIS_HOST、PILOT_REDIS_PORT、PILOT_REDIS_DB、PILOT_REDIS_PASSWORD | 可选。统一使用 0 号库和 `lifepilot:` 键前缀。课程和个人日历缓存 5 分钟，活跃会话上下文在最后一次读写 30 分钟后过期。未命中或连接异常时读取数据库 |

评审和向量服务留空地址时沿用聊天服务地址。只有地址相同才会复用主密钥。切换到其他地址时请分别设置密钥。

聊天、摘要、数据生成和评审都按各自网关请求关闭思考。[DeepSeek](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/) 使用 `{"thinking":{"type":"disabled"}}`，[硅基流动](https://docs.siliconflow.cn/docs/api/chat-completions-post) 使用 `{"enable_thinking":false}`。其他网关沿用 DeepSeek 格式，需确认兼容性。向量请求走独立的 embeddings 接口。

## 生成数据和评测

运行 `python -m pilot.generate` 会初始化样例并显示当前数量，无需调用模型。已有样例库沿用日历起始日期，一次性补入[计算机专业学生的四周数据](pilot/student.py)。初始共 140 条日程，另有 200 条日常工作通知、32 条关联任务的收件箱消息和 42 项任务，其中 34 项已加入待办。重复运行保留用户修改。

第一周可从首页「导师通知」追查实验报告，也可以按编号查 `ST-103` 的竞赛报名要求、`ST-104` 的考前复习任务和 `LF-101` 的聚餐准备。考试当天的时间地点见教务通知和日历，复习任务有单独的截止时间。

以下测试与评测命令独立于数据初始化。

如需单独运行 [24 条分层基线](docs/04-开发计划与评测指标.md#24-条真实模型基线)，使用 `python -m pilot.baseline --model --judge`。它会产生真实 API 用量，省略 `--judge` 可关闭独立评审。每次在 `runtime/baseline-<UTC时间>/` 新建样本清单、逐题记录和汇总报告，使用独立 SQLite 临时库。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pilot.evaluate
```

离线报告位于 `runtime/eval-demo.json`。112 条固定用例用于程序回归，结果不代表模型效果。只在选定服务并接受用量后运行下面的命令。

```powershell
.\.venv\Scripts\python.exe -m pilot.generate --enrich
.\.venv\Scripts\python.exe -m pilot.evaluate --model --limit 1
```

第一条调用模型分批改写 200 条模拟通知，全部通过结构和会议名称校验后统一写回。第二条在独立临时库中运行一条用例，报告写入 `runtime/eval-model-1.json`。省略 `--limit 1` 将运行全部 112 条，写入 `runtime/eval-model.json`。一次用例可能涉及多个 Agent 调用。

四项指标为任务成功率、记忆 Recall@4、工具调用准确率及平均聊天 Token 消耗。服务未返回用量或测试范围内没有记忆用例时，对应指标记为空。额外指定 `--judge` 会按用例把模拟日程、问题和回答交给独立模型复核，评语与评审用量单独记录。

选装 Playwright 并安装 Chrome 后可以执行 `python tests/browser_smoke.py`，它使用隔离的临时库和本地端口 18763。请确保该端口未占用。

## 项目文档

[需求与验收](docs/01-业务需求与验收.md) · [动态路由与并行编排](docs/02-系统架构与智能体协作.md) · [数据库设计](docs/03-数据库设计.md) · [开发计划与指标口径](docs/04-开发计划与评测指标.md) · [DAG 调度器](docs/05-任务依赖与调度.md) · [简历与面试](docs/06-简历与面试.md) · [MCP 工具设计](docs/07-MCP工具设计.md)
