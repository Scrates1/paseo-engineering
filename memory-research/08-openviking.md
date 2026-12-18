# OpenViking

[返回产品对照表](README.md) · 火山引擎开源上下文数据库 · 主线文档 · 2026-12-18

**把可读内容、向量索引和记忆变更日志分开。** 一次会话提交会留下审计线索，能分辨抽取提出了哪些修改、哪些实际写进了文件。

> 会话消息 → 同步归档 → 后台提炼与校验 → 内容文件和向量索引 → 按预算生成上下文

## 1. 聚合与接入

会话接收文本、上下文引用、工具相关信息等，`commit()` 将当次归档的消息保存为 `messages.jsonl`，可以留下最近若干轮。实际产生归档时返回 `task_id`，随后才执行摘要生成和长期记忆提取。见[会话提交与审计](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/concepts/08-session.md)。

## 2. 表征与元数据增强

记忆提取按已启用的类型定义运行。个人档案、偏好、实体和事件有不同路径，如 `viking://user/{user_id}/memories/preferences/`。已有记忆会参与合并、修改或删除决策。模型提出的变更还要通过权限与格式校验。见[会话提交与审计](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/concepts/08-session.md)和[记忆类型与接口](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/api/16-memory.md)。

## 3. 存储

VikingFS 以 URI 统一寻址。所查架构中 RAGFS 保存正文、多媒体和关联，向量库保存 URI、向量、元数据及检索用文本。归档中的 `memory_diff.json` 记录实际增删改，`skipped_operations` 能帮助查找被校验拒绝的操作。见[存储架构](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/concepts/01-architecture.md)及[会话提交与审计](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/concepts/08-session.md)。

## 4. 组织与索引

L0 是目录摘要，L1 是目录概览，L2 是按需读取的正文。前两者通常由 `.abstract.md`、`.overview.md` 承载。它们表达信息详略，和记忆保留时间无关。普通文件也不一定各有两份摘要。见[三层内容模型](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/en/concepts/03-context-layers.md)。

## 5. 检索与上下文注入

当前主线按每条规划查询做全局向量搜索，受目标目录、类型、权限、层级和元数据限制。未指定层级的文本查询可直接命中 L0、L1、L2。`search(mode="context")` 可按预算给出可注入块，默认使用向量分数，服务端可启用重排。见[主线检索算法](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/concepts/07-retrieval.md)及[记忆类型与接口](https://github.com/volcengine/OpenViking/blob/09c73685210f64aeb19e877bee6e421a72d3b32b/docs/zh/api/16-memory.md)。

## 闭环 · 模型输出、序列化与回写

调用方将返回的上下文送给模型，将本轮用户输入、回复或工具结果留在会话中，再在合适时点提交。判断长期写入是否成功，可以先等后台任务完成，再核对变更日志和实际文件，最后做一次独立检索。

## 同题推演 · 周报从中文改为英文

第二次提交后可能修改已有偏好文件，也可能新建记录或因策略而跳过。若周报仍用中文，先检查偏好文件，再看命中的摘要和注入块。这样能区分抽取没生效、索引没刷新和相关内容在预算裁剪时被移除。

**建议验证**　用同一查询对比提交前、归档完成和后台完成三个时点。保留每次命中的 URI、层级、正文和 `memory_diff.json`，确认真实更新在哪一步出现。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
