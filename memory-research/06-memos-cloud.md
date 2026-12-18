# MemOS Cloud

[返回产品对照表](README.md) · 托管记忆服务 · MemTensor · 2026-12-18

**自然语言纠错与按 ID 编辑是两条独立路径。** 前者适合用户指出回答有误，后者适合应用已经定位到具体记录的情况。以下以云端接口为准。

> 多模态消息 → 异步抽取多类记忆 → 检查冲突 → 混合检索 → 应用注入 → 消息、反馈或指定记录更新

## 1. 聚合与接入

`add/message` 接受有序的用户和助手消息，也能处理图片、文件。`user_id` 标识归属，`conversation_id` 串起多轮上下文。批量补录旧对话时应传 `chat_time`，避免默认提交时间改变事件顺序。见[添加消息](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/add_message/)。

## 2. 表征与元数据增强

系统可抽取事实、偏好、画像、事件或工具经验。显式偏好来自直接要求，隐式偏好来自行为推断。`allow_memory_view` 可限制允许生成的类别，`info` 能携带项目、来源等业务字段。见[添加消息](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/add_message/)和[记忆分类](https://memos.memtensor.com/docs/en/memos_cloud/introduction/memory_types/)。

## 3. 存储

云服务提供原始消息与多类派生记忆的逻辑接口。默认 `async_mode=true` 返回 `task_id`。可通过 `get/status` 跟踪，细化处理结束后读 `memory_views` 中新增、更新、删除的数量和关联 ID。云端实际数据库选型未在这些接口中披露。见[异步任务与处理阶段](https://memos.memtensor.com/docs/en/memos_cloud/features/async_mode/)。

## 4. 组织与索引

抽取环节会检查重复和冲突。读侧可按用户或智能体记忆、公共记忆、知识库分别设置过滤条件。`allow_memory_view` 控制写入类别，`include_memory_view` 控制查询返回类别。需要项目区分时应确保 `info` 的标记在查询端也被使用。见[添加消息](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/add_message/)和[检索处理链](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/search_memory/)。

## 5. 检索与上下文注入

`search/memory` 先对 `query` 做清理和改写，结合关键词与向量召回，再按相关度排序、应用结构化条件和阈值、去重和聚合。应用可将事实与偏好分段注入，优先采用主体匹配的直接陈述。见[检索处理链](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/search_memory/)。

## 闭环 · 模型输出、序列化与回写

新对话继续写入消息。用户说“刚才理解错了”时，`add/feedback` 可带会话和纠正内容自动定位并调整记忆。若已持有 `memory_id`，可直接提交 `content` 或 `status`，再回读验证。见[自然语言反馈](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/add_feedback/)和[按 ID 编辑](https://memos.memtensor.com/docs/en/memos_cloud/mem_operations/update_memory/)。

## 同题推演 · 周报从中文改为英文

“以后改用英文”适合作为新的明确偏好。“我从未要求中文”更像对错误记录的纠正。两者都可能改变当前输出，前者仍有历史价值，后者更需要追查错误来源。服务是否恰好改到期望条目，要看处理结果。

**建议验证**　等任务完成后查变更 ID，用同一问题分别检索当前项目和另一项目。若由反馈触发，确认调整仅落在授权的数据范围。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
