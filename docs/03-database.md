# 03　数据设计

本地默认 SQLite，便于零配置回放。可通过 PILOT_DSN 指向用户已有的 PostgreSQL 数据库。单用户数据按会话隔离，日历和长期记忆跨会话共享。

| 表 | 关键字段和用途 |
| --- | --- |
| instance | 数据库实例标识，用于隔离不同数据库在 Redis 中的缓存 |
| events | id、day、domain、title、start_at、end_at、place、editable、version，保存日历和课表，按日期与领域检索 |
| notices | id、day、body，按日读取模拟飞书消息 |
| memories | id、kind、body、embedding，语义偏好和情景记录，向量由所选模型产生 |
| threads | id、title、summary、cursor，记录对话与已压缩消息边界 |
| messages | id、thread_id、role、body、meta，保存原文、轨迹、用量与方案引用 |
| proposals | id、thread_id、payload、status，保存方案快照及版本，状态为 pending、accepted、cancelled 或 stale |

每次确认在一个事务里消费 pending 状态、检查事件快照、更新版本、写入情景记忆。改动失效要重新获取日程并生成新方案。评测数据与用户的日历、会话分开保存。

生成器固定日期与种子。Python 控制事件结构和时间，模型可批量改写消息文本。评测预期由独立规则和人工标注产生，不作为模型输入。

## 运行细节

首次在 PostgreSQL 上启动时使用 lifepilot schema。向量模型可选，启用后将模型标识和浮点向量保存在 memories.embedding 中，查询时由 pgvector 计算余弦相似度。没有配置向量模型时使用中文双字片段检索。SQLite 演示模式在进程内计算向量相似度。

Redis 统一使用 0 号库，键名为 `lifepilot:<实例标识>:v1:<领域>:<日期>`。只缓存课程和个人日历，五分钟失效。工作日历、全部日程、确认状态以及会话摘要直接访问关系数据库。管理缓存时按 `lifepilot:*` 筛选，避免清空共享库。
