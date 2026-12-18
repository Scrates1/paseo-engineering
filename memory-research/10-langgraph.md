# LangGraph

[返回产品对照表](README.md) · 开发框架 · Python 持久化接口 · 2026-12-18

**保存任务进度和提炼长期偏好是两项独立工作。** 框架提供检查点与跨线程存储，应用决定哪些输入要转化为长期事实，以及如何处理冲突。

> 图状态 → 按线程保存检查点 → 节点选择长期内容 → Store 写入与查找 → 节点组装模型输入

## 1. 聚合与接入

应用把用户消息、模型回复、工具输出等放进自定义状态。编译图时可同时接入 `checkpointer` 与 `store`。运行时用 `thread_id` 标识一段可续接的执行。跨线程要用哪一个用户或项目身份另由应用决定。见[持久化总览](https://docs.langchain.com/oss/python/langgraph/persistence)。

## 2. 表征与元数据增强

检查点保存某个执行步的状态快照，支持中断、继续和回放。长期记录以 `namespace + key + value` 表示。`namespace` 是字符串元组，`value` 是应用定义的字典，读取项还带创建与更新时间。记录中的来源或有效期需应用自行设计。见[检查点与恢复](https://docs.langchain.com/oss/python/langgraph/checkpointers)和[Store 读写和索引](https://docs.langchain.com/oss/python/langgraph/stores)。

## 3. 存储

`InMemorySaver` 和 `InMemoryStore` 适合进程内演示。实际部署可分别采用持久化后端，例如 PostgreSQL。如果只保存图的执行进度，新线程还无法通过 Store 读取用户偏好。见[持久化总览](https://docs.langchain.com/oss/python/langgraph/persistence)和[接入示例](https://docs.langchain.com/oss/python/langgraph/add-memory)。

## 4. 组织与索引

建议将偏好放在 `(用户, 项目, "preferences")`，用 `weekly_language` 作固定键。同键写入更新当前值，不同键可保留多条历史。`store.search` 的命名空间按前缀匹配，只给用户层可能把多个项目一起取回。此处键名是示例设计。见[Store 读写和索引](https://docs.langchain.com/oss/python/langgraph/stores)。

## 5. 检索与上下文注入

确定键名时直接 `get`。查找以往相关经验时可用 `search` 并配置过滤与条数。语义检索需要支持该能力的后端、嵌入模型和索引字段，单条写入还可用 `index=False` 跳过嵌入。节点把选中的内容加到模型消息中。见[Store 读写和索引](https://docs.langchain.com/oss/python/langgraph/stores)。

## 闭环 · 模型输出、序列化与回写

图执行会按 super-step 保存状态。长期记忆可以在返回前由节点 `put`，也可以由后台任务分析多轮后再写入。前者让下一轮较快读到新值，后者需要处理延迟。重放节点时应防止同一事件重复追加。见[检查点与恢复](https://docs.langchain.com/oss/python/langgraph/checkpointers)和[记忆设计](https://docs.langchain.com/oss/python/concepts/memory)。

## 同题推演 · 周报从中文改为英文

按上文示例，把 `weekly_language` 从 `zh` 覆盖为 `en`，新线程以相同用户与项目读取该键就能得到英文。若每次都生成新键，系统会留下两条候选，采用哪条由读取逻辑决定。

**建议验证**　同时开启两条线程和两个项目。分别检查恢复原线程、跨线程读取当前偏好、回放旧检查点三个结果，核对旧事件重放有没有反向覆盖新值。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
