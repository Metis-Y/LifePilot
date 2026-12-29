# LifePilot · 多 Agent 生活与工作协调助手

这是一个单人本地项目。用同一套界面查看课程、工作和个人日程，在并行检索后生成改期建议。默认使用模拟数据。模型、PostgreSQL 和 Redis 可分开配置，真实飞书未连接。

## 开始使用

在项目目录的 PowerShell 中运行以下命令。已有虚拟环境和前端产物时可以直接使用。

```powershell
.\.venv\Scripts\python.exe -m pilot.check
.\.venv\Scripts\python.exe -m uvicorn pilot.api:app --host 127.0.0.1 --port 8000
```

打开 [本地页面](http://127.0.0.1:8000)。用 Ctrl+C 结束本地服务。后端启动时会建立项目表并在空库中初始化 30 天样例数据。配置文件变化后需要重启。

新环境使用 Python 3.11 以上、Node.js 和 npm。仓库中的前端产物可以直接使用，修改 Vue 逻辑后再执行构建。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci
npm.cmd run build
```

## 观察动态路由

| 可试的问题 | 参与角色 | 观察点 |
| --- | --- | --- |
| 明天有什么课 | 学习 | 工具只调用 read_courses |
| 列出明天的课程和会议 | 学习、工作 | 两个节点同时读数据，只汇总一次 |
| 帮我协调明天的安排 | 工作、学习、生活、日程 | 前三者并行，最后由日程 Agent 判断，用户确认后才写入 |

用首页「协调日程」可以直接跳到含预设时间冲突的日期。右侧「执行轨迹」展示开始和结束时间、工具及召回记录。换个时间会替换旧建议，确认和取消都只生效一次。查询与确认使用独立的 MCP 工具集。

- [编排源码](pilot/graph.py) 中的 `Route` 决定本轮查询范围，`add_conditional_edges` 把列表中的角色放到同一个执行步。执行步结束后，`merge` 只运行一次。
- 无模型时仅用有限关键词和固定案例回放。启用模型后，路由、领域理解和时间判断走用户指定的聊天接口。在线流程没有确定性排程算法，建议可能有误，确认前请检查。
- 首版支持单天请求，每次至多改一个可编辑会议的时间。定时提醒和后台监听仍在后续计划中。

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

全部聊天请求发送 `{"thinking":{"type":"disabled"}}`，包括数据生成和评审。此格式参照 [DeepSeek 思考模式文档](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)。接入其他兼容网关时需确认网关支持此参数。向量请求走独立的 embeddings 接口。

## 生成数据和评测

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pilot.evaluate
```

离线报告位于 `runtime/eval-demo.json`。100 条固定用例用于程序回归，结果不代表模型效果。只在选定服务并接受用量后运行下面的命令。

```powershell
.\.venv\Scripts\python.exe -m pilot.generate --enrich
.\.venv\Scripts\python.exe -m pilot.evaluate --model --limit 1
```

第一条调用模型分批改写 200 条模拟通知，全部通过结构和会议名称校验后统一写回。第二条在独立临时库中运行一条用例，报告写入 `runtime/eval-model-1.json`。省略 `--limit 1` 将运行全部 100 条，写入 `runtime/eval-model.json`。一次用例可能涉及多个 Agent 调用。

四项指标为任务成功率、记忆 Recall@4、工具调用准确率及平均聊天 Token 消耗。服务未返回用量或测试范围内没有记忆用例时，对应指标记为空。额外指定 `--judge` 会按用例把模拟日程、问题和回答交给独立模型复核，评语与评审用量单独记录。

选装 Playwright 并安装 Chrome 后可以执行 `python tests/browser_smoke.py`，它使用隔离的临时库和本地端口 18763。请确保该端口未占用。

## 项目文档

[需求与验收](docs/01-requirements.md) · [动态路由与并行编排](docs/02-architecture.md) · [数据库设计](docs/03-database.md) · [开发计划与指标口径](docs/04-roadmap.md)
