# EverOS（EverMind）

[返回产品对照表](README.md) · 开源记忆框架 · 当前主线 API v2 · 2026-12-18

**先记下发生过的事情，再分别归纳用户信息与智能体经验。** 这里沿用 EverMind 官方仓库当前名称 EverOS，讨论以 Markdown 为主存的实现。查找 EverMemOS 旧版资料时需留意架构差异。

> 会话缓冲 → 识别边界并提炼 MemCell → 写入情节文件 → 派生画像、案例和技能 → 按记忆归属检索

## 1. 聚合与接入

`POST /api/v2/memory/add` 将消息累积到由 `session_id`、`app_id`、`project_id` 共同确定的缓冲区。通常由边界检测触发抽取，也可设置 `defer_extraction` 延后，再调 `/flush`。收到 `accumulated` 时还没有形成长期记录。见[API 约定](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/docs/api.md)。

## 2. 表征与元数据增强

形成记忆单元 MemCell 后，先提取一段有上下文的经历 `episode`。后台引擎再生成原子事实、用户画像等。智能体一侧可把有复用价值的执行过程提炼成 `agent_case`，相关案例可以进一步聚为 `agent_skill`。简单应答可能不会生成案例。见[从消息到记忆](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/docs/how-memory-works.md)。

## 3. 存储

长期内容以可编辑的 Markdown 文件为准。SQLite 持久化尚未处理的消息、任务及变更队列等运行状态，文档所示配置用 LanceDB 支撑检索。当同步调用 `/flush` 返回 `extracted` 时，情节已经落盘，其他派生内容与索引仍可能滞后。见[从消息到记忆](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/docs/how-memory-works.md)及[落盘与集成](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/QUICKSTART.md)。

## 4. 组织与索引

用户轨归属 `user_id`，对应经历和画像。智能体轨归属 `agent_id`，对应案例和技能。修改文件后，索引任务比较条目的内容哈希，仅重新计算有变动条目的向量。文件、派生画像、索引三者有不同的更新时间。见[API 约定](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/docs/api.md)及[从消息到记忆](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/docs/how-memory-works.md)。

## 5. 检索与上下文注入

调用 `/api/v2/memory/search` 时在用户与智能体身份中选一个，并带上应用和项目范围。默认 `hybrid` 融合 BM25 和向量排名，情节可额外利用原子事实。也可只走关键词或使用多轮 `agentic` 搜索。结果按类型返回。见[API 约定](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/docs/api.md)。

## 闭环 · 模型输出、序列化与回写

应用按需分开读取“用户想要什么”和“以前怎样完成”，然后把适用片段送给模型。新消息再追加到会话。若要沉淀可复用方法，应连同实际动作和结果一起提交，供后台判断是否形成案例。见[落盘与集成](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/QUICKSTART.md)及[版本变更](https://github.com/EverMind-AI/EverOS/blob/4a023623d8b4dc6c239b722b0010d5af05d433e7/CHANGELOG.md)。

## 同题推演 · 周报从中文改为英文

用户第二次修改语言后，最新情节可能已写明英文，聚合画像 `user.md` 还未更新。智能体曾经成功撰写中文周报的案例，也可能在另一条检索路径出现。案例描述过去的做法，使用时应服从当前偏好。

**建议验证**　在提交后依次检查磁盘上的情节、用户画像和两条搜索路径。另换一个 `project_id` 做对照，检查项目偏好有没有被错误地当作通用技能。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
