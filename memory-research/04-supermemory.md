# Supermemory

[返回产品对照表](README.md) · 记忆服务 · v5 与 AI SDK 集成 · 2026-12-18

**同一份输入可以用于三类查询。** 文档块能还原原话，记忆图描述更新与推断，用户画像适合放进开场上下文。三者的可用时间可能不同。

> 文档或会话 → 切块编索引 → 异步提炼事实与画像 → 选择检索模式 → 中间件或应用回写

## 1. 聚合与接入

对话、文件或网页内容可以进入同一个 `namespace`。接入 AI SDK 时，`namespace` 表示记忆归属，`id` 标识当前对话。只改变对话 ID 仍能共享该范围内的记忆。归属边界由应用选择。见[接入示例](https://supermemory.ai/docs/quickstart)和[AI SDK 中间件](https://supermemory.ai/docs/integrations/ai-sdk)。

## 2. 表征与元数据增强

摄取链先按内容类型解析，例如文字识别、转写或网页抓取，再分块、生成向量并建索引。第二阶段 dreaming 从相关内容提炼独立事实。默认 `dynamic` 可成组处理相关文档，`instant` 可单独处理当前文档。见[内容处理与 dreaming](https://supermemory.ai/docs/concepts/how-it-works)。

## 3. 存储

文档块保留可引用的内容，时间图保存派生事实，画像提供相对稳定和近期动态的信息。默认处理模式下，文档状态 `done` 表示块已可检索，事实生成可能还在继续。底层物理存储拓扑未在所引文档中说明。见[内容处理与 dreaming](https://supermemory.ai/docs/concepts/how-it-works)。

## 4. 组织与索引

`updates` 表达替换，`extends` 保留原事实并补充细节，`derives` 记录由其他信息推导出的结论。`isLatest` 等字段帮助选择现行事实。应用若要求用户亲口确认，可回到源文档检查推断依据。见[图关系](https://supermemory.ai/docs/concepts/graph-memory)。

## 5. 检索与上下文注入

搜索接口的 `memories` 返回记忆，`chunks` 返回文档块，默认 `hybrid` 合并这两类对象。另一个独立配置是 SDK 的 `profile / query / full`。前者决定搜索什么，后者决定何时取画像或按轮查询。见[搜索接口](https://supermemory.ai/docs/recall/search)和[AI SDK 中间件](https://supermemory.ai/docs/integrations/ai-sdk)。

## 闭环 · 模型输出、序列化与回写

直接使用 API 时由应用写入。`withSupermemory` 包装器默认自动保存对话，`addMemory: "never"` 可以关闭。默认 `profile` 在首个用户轮次获取画像并复用，`query` 和 `full` 会逐轮附上本轮搜索结果。新会话应使用新的包装器实例。见[AI SDK 中间件](https://supermemory.ai/docs/integrations/ai-sdk)。

## 同题推演 · 周报从中文改为英文

新事实若成功关联为 `updates`，英文成为现值，中文被保留为历史。但即便图已更新，本次会话起始时缓存的画像仍可能写着中文。原文搜索也可能找到旧版约定。

**建议验证**　分别在文档完成、事实可查和新会话建立时读取文档块、图记忆和画像。比较三者各自在什么时候出现英文，以及旧画像是否还占据提示词。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
