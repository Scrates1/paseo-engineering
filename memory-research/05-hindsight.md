# Hindsight

[返回产品对照表](README.md) · 开源记忆引擎 · OSS · 2026-12-18

**把单次事实与多次证据形成的结论分开。** 直接召回能拿到原始事实和归纳结果，研究某条结论时还可以追到支持它的记忆。

> retain 写入 → 抽取事实 → 后台归纳 observation → recall 取记录或 reflect 生成答案 → 按需保存新证据

## 1. 聚合与接入

以 `bank_id` 选择记忆库，用 `retain` 提交对话或资料，可附 `document_id`、标签和元数据。对不断增长的同一份聊天记录，重复使用文档 ID 会替换旧文档及其关联记忆。重新提交时要区分全量快照和单轮增量。见[写入及文档替换](https://hindsight.ai/oss/developer/api/retain)。

## 2. 表征与元数据增强

系统抽取外部事实 `world` 和经历 `experience`，并在后台形成有多条依据的 `observation`。后者能带支持它的记忆、引文和证据计数。新材料可补强、修正原有归纳，计数只表示证据数量。见[证据与归纳](https://hindsight.ai/oss/developer/observations)和[召回参数](https://hindsight.ai/oss/developer/api/recall)。

## 3. 存储

主要存储后端是 PostgreSQL。向量检索使用 pgvector 和 HNSW，全文查找可用 `tsvector` 与 GIN 索引。业务上按记忆库组织数据，还能将文件资料库单独关联。本文以 PostgreSQL 部署为例。见[存储后端](https://hindsight.ai/oss/developer/storage)。

## 4. 组织与索引

实体、时间和标签提供不同的组织维度。默认归纳会考虑一条记忆上标签的组合，也可以用 `observation_scopes` 指定如何分组。普通 `metadata` 与检索用的 `tags` 用法不同，项目区分要落实到实际查询条件。见[证据与归纳](https://hindsight.ai/oss/developer/observations)和[文档与标签规则](https://hindsight.ai/oss/faq)。

## 5. 检索与上下文注入

`recall` 可按类型过滤。语义、BM25、图与时间四路候选通过倒数排名融合，再重排和裁剪。`prefer_observations` 可减少归纳与支撑事实重复占用上下文。若要直接得到综合回答，`reflect` 会让模型多次查找证据后生成结果。见[多路检索配置](https://hindsight.ai/oss/developer/configuration)、[召回参数](https://hindsight.ai/oss/developer/api/recall)和[反思接口](https://hindsight.ai/oss/developer/api/reflect)。

## 闭环 · 模型输出、序列化与回写

调用方可将 `recall` 结果送进自己的模型，也能直接使用 `reflect` 的答案。新一轮出现用户确认、真实执行结果时，再用 `retain` 提交。建议保留证据身份，避免将同一推断反复回灌成多份独立证据。

## 同题推演 · 周报从中文改为英文

用不同来源 ID 分别写入两次偏好，旧事实仍有历史意义。后台归纳可能晚于新事实，`reflect` 对有未归并新材料的观察会回查事实。若用同一文档 ID 只上传第二句话，则旧文档相关记忆可能被替换。

**建议验证**　对比两种文档 ID 策略，分别检查原始事实、归纳的证据引用和最终回答。尤其检查只替换一条偏好是否连带移除了同一文档里其他约定。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
