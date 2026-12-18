# Amazon Bedrock AgentCore Memory

[返回产品对照表](README.md) · AWS 托管服务 · Memory 与 Harness · 2026-12-18

**原始事件、长期提炼策略和注入模型是三个独立配置点。** 只给 Memory 资源写事件时，能否得到长期记录取决于策略。使用托管 Harness 时，还要检查它如何自动取回这些记录。

> CreateEvent → 事件历史 → 策略抽取与合并 → 命名空间内语义检索 → Harness 或应用组装上下文

## 1. 聚合与接入

短期路径用 `CreateEvent` 提交带 `actorId`、`sessionId` 的消息或事件。若只想向长期处理链提交资料，也可用 `IngestData`。长期提炼在后台运行，未配置记忆策略的资源不会从聊天事件自动抽取长期记录。见[两类记忆](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-types.html)和[策略配置](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-strategies.html)。

## 2. 表征与元数据增强

内置策略可分别处理语义事实、用户偏好、摘要、情节。以用户偏好为例，产物含上下文、偏好和类别。默认提示词对对话提取要求以用户发言为依据，助手内容只供理解情境。合并时在新增、更新、跳过间选择，冲突时考虑证据可信度。见[用户偏好输出](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/user-preference-memory-strategy.html)和[默认偏好提示词](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-user-prompt.html)。

## 3. 存储

短期对象是事件，长期对象是独立的结构化记录。删除事件或等事件到期，不能据此认定派生的长期事实也消失了。撤回时要另查长期记录，必要时调用 `DeleteMemoryRecord`。见[删除事件的边界](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/short-term-delete-event.html)。

## 4. 组织与索引

策略将长期条目写入路径式命名空间，如 `/strategy/{memoryStrategyId}/actors/{actorId}/`。若要跨会话复用偏好，应避免将所有偏好按会话分割。要进一步按项目筛选，可预先声明可索引的元数据键并写入对应属性。见[命名空间](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-organization.html)和[索引字段与过滤](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/long-term-memory-metadata.html)。

## 5. 检索与上下文注入

应用可调用 `RetrieveMemoryRecords`，传入命名空间、自然语言查询、`topK` 及元数据条件。启用策略的 Harness 能从策略派生检索配置，推理前自动把结果加入上下文。显式提供检索配置会影响这一默认行为。见[检索 API](https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_RetrieveMemoryRecords.html)和[Harness 自动读写](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-memory.html)。

## 闭环 · 模型输出、序列化与回写

Harness 启用记忆后会持久化会话状态。直接使用 Memory API 时，应用要把本轮消息组织成事件并提交，再由策略异步处理。当前会话刚刚发生的更正，可先保留在近期上下文中，等长期记录可读再跨会话复用。见[Harness 自动读写](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-memory.html)和[两类记忆](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-types.html)。

## 同题推演 · 周报从中文改为英文

“以后统一改用英文”给出了明确的长期偏好，可能导致原记录更新。“本周临时用英文”可能被跳过。即使助手主动写了一份英文周报，仅凭这次输出也很难证明用户改变了长期偏好。

**建议验证**　向用户偏好策略分别提交长期变更、单次例外和助手自行提议。等待处理后跨会话查询，再删除一条源事件，检查原始事件和长期偏好是否各自符合预期。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
