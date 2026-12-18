# Nowledge Mem

[返回产品对照表](README.md) · 本地优先的跨工具记忆库 · 2026-12-18

**在 Claude Code 里做的决定，怎样让 Codex 下一次开工时也知道？** 两个工具可以连接同一份 Nowledge Mem，先读当前工作的简报，需要细节时再检索记忆并追溯原始对话。这里关注个人使用场景。

> 捕获对话 → 提炼独立记忆 → 关联新旧知识 → 更新分区简报 → 其他工具读取、检索与回写

## 1. 聚合与接入

用户可以在时间线输入想法、链接和文件，也可以导入聊天记录或通过插件保存会话。Thread 保留谁说了什么和任务经过，Memory 保存可脱离原文理解的结论。捕获了整段对话之后，仍要确认其中的决定是否已提炼成记忆。见[对话与提炼](https://mem.nowledge.co/zh/docs/threads)和[记忆入口](https://mem.nowledge.co/zh/docs/memories)。

## 2. 表征与元数据增强

一条记忆包含标题、Markdown 正文、主类型、标签、重要性及创建时间等。主类型区分偏好、决策、流程、事件等八类。重要性会影响排序和简报选材。多条相关记忆还可合成带来源的知识结晶（Crystal）。结晶初始为未审核，用户确认后才获得额外的排名权重。见[记忆结构](https://mem.nowledge.co/zh/docs/memories)和[结晶与审核](https://mem.nowledge.co/zh/docs/concepts/crystals)。

## 3. 存储

个人本地模式下，对话、文件、记忆、图谱和搜索索引存放在设备上。官方自托管部署文档列出 KuzuDB 保存图数据，LanceDB 维护向量与 BM25 索引。显式使用 Nowledge Cloud 工作区时，放入其中的内容在云端存储和处理。选用外部模型时还需单独考虑推理请求发送的数据。见[部署目录](https://mem.nowledge.co/zh/docs/server-deployment)和[数据处理说明](https://mem.nowledge.co/zh/privacy)。

## 4. 组织与索引

启用相关后台任务后，系统检测新旧记忆间的 `EVOLVES` 关系。替代（Replaces）和丰富（Enriches）形成版本链，旧版转入历史。印证（Confirms）和质疑（Challenges）提供证据，双方仍活跃，冲突可交给用户裁决。见[知识演化](https://mem.nowledge.co/zh/docs/concepts/evolves)和[归档规则](https://mem.nowledge.co/zh/docs/concepts/memory-lifecycle)。

可选的 Spaces 控制默认读写范围，自动召回可以只查当前分区、同时查共享分区或扩大到所有分区。个人库中的实体图谱仍是全局的，因此项目分区不能直接当作权限隔离。见[分区与召回范围](https://mem.nowledge.co/zh/docs/spaces)。

## 5. 检索与上下文注入

接入工具可先读取分区的 Working Memory 简报。默认快速搜索并行使用语义、全文和实体匹配，其他可用策略包括社区、标签和图遍历。深度模式可根据意图调整权重或重排。查“当前用什么语言”时重点看最新版本，查“为什么改过”时则沿版本链回看证据。见[搜索架构](https://mem.nowledge.co/zh/docs/concepts/search-architecture)和[简报刷新](https://mem.nowledge.co/zh/docs/concepts/background-intelligence)。

## 闭环 · 模型输出、序列化与回写

接入方式决定自动化程度。按官方方案配置 Codex 插件和钩子后，`SessionStart` 注入上下文，`Stop` 捕获对话线程。直接使用 MCP 时，智能体可调用 `memory_add` 创建条目或用 `memory_update` 更新已有条目。后台简报刷新可能晚于写入。见[Codex 接入](https://mem.nowledge.co/zh/docs/integrations/codex-cli)、[Claude Code 接入](https://mem.nowledge.co/zh/docs/integrations/claude-code)和[MCP 读写](https://mem.nowledge.co/zh/docs/memories)。

## 同题推演 · 周报从中文改为英文

在项目 A 先记录“周报用中文”，后来明确改为“从本周起统一用英文”。若新旧条目被识别为替代关系，英文成为现行版本，中文可从历史查到。若只是同事问“要不要试试英文”，即使这句话被提炼并关联为质疑，也不会自动废止中文要求。

**建议验证**　在 Claude Code 写入变更，用指向同一工作区和分区的 Codex 新会话分别检查开场简报、主动搜索结果和版本链。若搜索已命中英文而简报仍显示中文，先核对简报刷新时间。再切到项目 B，检查共享分区配置是否影响结果。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
