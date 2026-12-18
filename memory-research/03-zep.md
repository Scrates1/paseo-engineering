# Zep

[返回产品对照表](README.md) · 托管上下文图 · API v4 · 2026-12-18

**一条事实有两条时间线。** 一条记录业务上何时成立，另一条记录系统何时得知变化。应用可以据此区分“本月改了规则”和“今天才补录了上月的规则”。

> 会话或业务数据 → 来源片段 → 实体与带时间的关系 → 混合检索 → 上下文块 → 提交新消息

## 1. 聚合与接入

在线对话以 `thread_uuid` 调用 `thread.add_messages`，保存角色、内容和可选的 `reference_time`。历史回灌走批量接口，以免把导入日当成发生日。写入返回消息和处理任务，构图可稍后完成。见[接入消息](https://help.getzep.com/v4/adding-messages)。

## 2. 表征与元数据增强

图中的来源片段称为 episode。Zep 从中识别实体，用边表达关系和可读的事实，保留来源线索。`valid_at / invalid_at` 表示推断的生效和失效时间，`created_at / expired_at` 表示系统建边、标记失效的时刻。时间字段可以说明推断依据，不能证明事实正确。见[图与来源](https://help.getzep.com/v4/graph-overview)及[时间字段与失效](https://help.getzep.com/v4/facts)。

## 3. 存储

线程保留聊天历史。同一用户的多条线程可汇入同一用户图，共享业务资料也能放进单独寻址的图。托管服务通过 Graphiti 从来源推导图数据，官方称图数据库服务为 Konig。只换线程 ID 无法隔离同一用户的两个客户项目。见[图与来源](https://help.getzep.com/v4/graph-overview)及[线程上下文](https://help.getzep.com/v4/retrieving-context)。

## 4. 组织与索引

新证据出现时，系统尝试让冲突的旧边失效，同时新建关系。这种历史保留与撤回来源的效果不同。删线程会异步级联删除相应来源，其他线程仍支持的关系可能保留。见[时间字段与失效](https://help.getzep.com/v4/facts)及[删除与级联](https://help.getzep.com/v4/deleting-data-from-the-graph)。

## 5. 检索与上下文注入

`thread.get_context` 以该线程最近四条消息形成查询，搜索整个用户图。也可以用 `graph.search_edges` 等接口单查某类记录。图搜索融合语义相似度和 BM25 全文结果，默认用倒数排名融合（RRF）。`graph.get_context` 还可在字符预算内组合多类结果。见[图搜索](https://help.getzep.com/v4/searching-the-graph)和[线程上下文](https://help.getzep.com/v4/retrieving-context)。

## 闭环 · 模型输出、序列化与回写

应用把返回的 Context Block 放进模型请求，回答后将新一轮消息提交给 Zep。需要防止助手猜测成为用户事实时，可用 `ignore_roles` 把助手发言排除在构图输入之外。见[模型集成](https://help.getzep.com/v4/agent-memory-solution)和[接入消息](https://help.getzep.com/v4/adding-messages)。

## 同题推演 · 周报从中文改为英文

如果用户周三说“从周一开始，周报统一改为英文”，理想的旧边截止日是周一，系统发现变化的日期是周三。若模型没识别替代关系，两条边可能仍被同时视为有效。

**建议验证**　比较“上周五”和“本周二”两个时间点的有效边，再切到同一用户的另一条线程读取上下文。检查项目名、来源和有效期是否随事实一起到达模型。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
