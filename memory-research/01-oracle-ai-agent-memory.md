# Oracle AI Agent Memory

[返回产品对照表](README.md) · 数据库与 SDK · 26.11 · 2026-12-18

**用 Oracle 的 SDK 对照图中的数据库层。** 关键在于它把线程消息、可长期引用的事实、事实之间的关系分开存。后来一句话能否让前一句失效，取决于建立了哪种关系。

> 线程消息 → 提炼或直接写入记忆 → 建立有方向的关系 → 组装上下文卡片 → 应用提交新一轮消息

## 1. 聚合与接入

应用以 `user_id` 建立 `OracleThread`，用 `add_messages()` 写入带角色的对话。已确认的业务事实也能直接走 `add_memory()`。两条入口可并用，因此导入一段对话与登记一条偏好有不同含义。见[消息与记忆写入](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/store-search.html)。

## 2. 表征与元数据增强

默认配置要求提供 LLM，SDK 周期性从近期消息提炼长期记录。可以在客户端或线程上定制抽取指令，也可关闭自动抽取。用户、智能体、线程标识供后续限定范围。长文本即使分块建索引，搜索返回的仍是完整逻辑记录。见[消息与记忆写入](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/store-search.html)和[抽取与自动连边](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/int-customize-memory-extraction.html)。

## 3. 存储

Oracle AI Database 持久化消息、记忆、元数据及关联。短期侧用近期对话、摘要和上下文卡片维持任务进度，长期侧用跨会话记录表达偏好、规则和事实。图中的“中期模式”可由摘要或派生事实承载，官方 SDK 主要按长短两层描述。见[产品分层](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/about.html)。

## 4. 组织与索引

自动连边先找有限数量的旧候选，再判断新记录与它们的关系。默认 `POST_EXTRACTION` 在抽取后另做一次判断。`supersedes`、`refines`、`duplicates` 会让目标记录失效并保留历史，`supports`、`contradicts` 让两端继续有效。已知关系可用 `link_records()` 显式连接。见[抽取与自动连边](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/int-customize-memory-extraction.html)和[关系语义与图检索](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/int-graph-memory.html)。

## 5. 检索与上下文注入

可选关键词、向量或混合搜索，混合模式依赖数据库 23.6 及以上的相应能力。`SearchScope` 限定搜索对象。上下文卡片分别检索当前线程消息和记忆，可分别重排、用模型剔除弱相关项，再按条数和 token 预算合并。见[索引与版本要求](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/get-started.html)和[重排和裁剪](https://docs.oracle.com/en/database/oracle/agent-memory/26.11/guide/int-customize-search-results.html)。

## 闭环 · 模型输出、序列化与回写

应用把检索结果或上下文卡片交给模型，再把这轮用户与助手的消息序列写回线程。下一次抽取才能利用它们。若业务要求强制替换某条规则，可保存新旧记录 ID 并显式连边，避免旧记录没进入候选集。

## 同题推演 · 周报从中文改为英文

新记录“以后周报统一用英文”若通过 `supersedes` 指向“周报用中文”，旧记录会失效，查历史关系时仍可能出现。若只建立 `contradicts`，两条都有效，应用还要判断哪条适用于本次写作。

**建议验证**　分别构造两种连边，比较普通搜索和带关联历史的搜索。核对最终提示中有没有把失效记录明确标成历史。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
