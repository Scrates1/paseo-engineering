# Google Cloud Memory Bank

[返回产品对照表](README.md) · Gemini platform · 托管长期记忆服务 · 2026-12-18

**先精确匹配归属范围，再做相似度检索。** 一条记忆还可以保留抽取候选和合并后结果，便于定位偏好究竟是在哪一步发生了变化。

> Session 或外部事件 → 触发生成 → 按 scope 抽取和合并 → 保存事实与修订 → 检索注入 → 再接收事件

## 1. 聚合与接入

`GenerateMemories` 可指定已保存的会话，也能直接传入外部事件或已提炼事实。若想随对话不断写入，`IngestEvents` 支持先缓冲，再按数据量或时间等条件触发后台生成。由谁保存完整会话与何时生成记忆可以分开决定。见[生成与合并](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/generate-memories)及[持续接入事件](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/ingest-events)。

## 2. 表征与元数据增强

自然语言记忆的主体是能独立理解的 `fact`，附带 `scope` 等信息。抽取筛选值得长期保存的内容，合并再与同范围旧记录比较，决定新增、更新或移除。应用提交预提炼事实可以省去自动抽取，仍让服务完成合并。见[生成与合并](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/generate-memories)。

## 3. 存储

Sessions 管理按时间排列的会话事件，Memory Bank 管理跨会话事实。可配置 TTL 控制有效期。默认开启的修订记录保存变更快照，生成操作还可查看 `extracted_memories` 与最后的 `fact`。删除当前对象也可能留下表示删除的修订。见[Memory Bank 总览](https://docs.cloud.google.com/gemini/platform/scale/memory-bank?hl=en)和[修订历史](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/revisions)。

## 4. 组织与索引

`scope` 是创建后不可变的键值集合。`{"user":"u","project":"p"}` 与 `{"user":"u"}` 是两个范围，字段顺序不影响匹配。稳定字段也可用预定义 schema 组织成画像，同一 schema 与范围维护一份画像，每个字段对应一条记忆。见[结构化画像](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/profiles)和[范围检索](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/fetch-memories?hl=en)。

## 5. 检索与上下文注入

`RetrieveMemories` 先限定精确相同的范围，再取该范围内全部记录，或比较查询向量与事实向量，按欧氏距离从小到大返回。需要账户偏好叠加项目规则时，应用可分别请求两个范围并决定优先级。见[范围检索](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/fetch-memories?hl=en)。

## 闭环 · 模型输出、序列化与回写

应用或框架回调将检索结果拼入模型输入，保存新的对话事件，再按前述触发方式生成。会话里能看到的内容未必都参与抽取，例如文档明确说明以多模态内容生成记忆时忽略函数调用及其响应。见[Memory Bank 总览](https://docs.cloud.google.com/gemini/platform/scale/memory-bank?hl=en)和[生成与合并](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/generate-memories)。

## 同题推演 · 周报从中文改为英文

如果两次要求都写入同一项目范围，合并阶段可以把当前事实改成英文，并在修订中保留变化。若新要求误写进仅含用户 ID 的范围，项目查询无法自动获得这次更正。

**建议验证**　先比较两个 scope 下的当前记录，再逐条查看抽取候选和合并结果。若候选已经是英文而当前事实仍是中文，就能把排查重点缩小到范围、合并或后续写入。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
