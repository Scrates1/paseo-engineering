# OpenAI Codex

[返回产品对照表](README.md) · 编程助手 · 本地记忆与开源实现 · 2026-12-18

**后台先提炼单次任务，再跨任务整理。** 读取旧记忆与允许当前会话贡献新记忆可以分别设置。本篇限定在本地客户端与官方开源仓库展示的流程。

> 符合条件的历史任务 → 逐条提炼 → 状态库筛选 → 汇总文件和证据 → 新会话按需查阅原始依据

## 1. 聚合与接入

启用后，主会话启动时可以安排后台处理，对象是符合来源、年龄、空闲时间等限制的既有任务记录。临时会话和子智能体会话不触发此处描述的启动流程。`/memories` 可控制本次会话使用旧记忆或贡献新记忆。见[本地记忆说明](https://learn.chatgpt.com/docs/customization/memories?surface=app)及[两阶段实现说明](https://github.com/openai/codex/blob/a67574a9447e0b3aef3b2e3d4e476c3727f64faf/codex-rs/memories/README.md)。

## 2. 表征与元数据增强

第一阶段过滤任务轨迹，保留与未来工作相关的响应内容，再生成详细的 `raw_memory` 和精简的 `rollout_summary`。保留任务标识、来源时间等线索，便于后续筛选及追溯。一次任务可能没有足够的可复用内容。见[两阶段实现说明](https://github.com/openai/codex/blob/a67574a9447e0b3aef3b2e3d4e476c3727f64faf/codex-rs/memories/README.md)。

## 3. 存储

第一阶段结果进入本地状态库，后续整理成文件。CLI 启用记忆时，全新目录通常选择 `$CODEX_HOME/memories_v2/`，已有旧目录则可能沿用 `memories/`。`memories.version` 和 `dual_write` 会影响读写路径。桌面端迁移期还可能双写。见[本地记忆说明](https://learn.chatgpt.com/docs/customization/memories?surface=app)、[版本与开关](https://learn.chatgpt.com/docs/config-file/config-reference)及[工作区实现](https://github.com/openai/codex/blob/a67574a9447e0b3aef3b2e3d4e476c3727f64faf/codex-rs/memories/write/src/workspace.rs)。

## 4. 组织与索引

第二阶段按上次使用时间或生成时间淘汰过久未用的候选，再结合使用次数、最近时间选取有限输入。选中的单次摘要进入 `rollout_summaries/`，详细材料汇成 `raw_memories.md`，整理步骤继续维护入口摘要、主题和可复用方法。见[两阶段实现说明](https://github.com/openai/codex/blob/a67574a9447e0b3aef3b2e3d4e476c3727f64faf/codex-rs/memories/README.md)和[整理模板](https://github.com/openai/codex/blob/a67574a9447e0b3aef3b2e3d4e476c3727f64faf/codex-rs/memories/write/templates/memories/consolidation.md)。

## 5. 检索与上下文注入

官方读取模板先提供 `memory_summary.md` 的摘要内容。需要更多背景时，按任务关键词在 `MEMORY.md` 查入口，再按引用打开少量任务摘要或技能文件。这里按文件逐层寻找证据，当前仓库仍要现场核对。见[读取模板](https://github.com/openai/codex/blob/a67574a9447e0b3aef3b2e3d4e476c3727f64faf/codex-rs/ext/memories/templates/memories/read_path.md)。

## 闭环 · 模型输出、序列化与回写

对话与执行结果进入任务记录，等满足条件后再参加下一次后台处理。`memories.generate_memories` 管输入资格，`memories.use_memories` 管读取。额度和会话空闲时间也会影响更新时间。手工改生成文件可能被后续整理覆盖。见[本地记忆说明](https://learn.chatgpt.com/docs/customization/memories?surface=app)和[版本与开关](https://learn.chatgpt.com/docs/config-file/config-reference)。

## 同题推演 · 周报从中文改为英文

先让 Codex 在项目中写中文周报，再明确要求今后改为英文。马上开启新任务时，旧摘要仍可能存在，因为第二次会话还没有进入提炼流程。需要全队稳定执行的规则应同时记录到受版本控制的项目说明。

**建议验证**　检查本次会话读写开关、当前读取的版本目录及摘要引用的任务。对比刚结束会话与后台整理后的结果，区分未生成、未选中和已生成但未读取三种情况。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
