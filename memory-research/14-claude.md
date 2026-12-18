# Claude

[返回产品对照表](README.md) · 对话助手 · 新版主题记忆与旧版摘要 · 2026-12-18

**要区分记住一个主题和找回一段原话。** Claude 的主题记忆可以被整理、修改，历史聊天搜索则在需要时回到原始对话。两者的控制和删除效果各自独立。

> 普通聊天 → 保存主题笔记 → 后台整理 → 自动参考或主动搜索旧对话 → 用户纠正或编辑主题

## 1. 聚合与接入

普通聊天可自动沉淀细节，用户也可明确要求记住。新版在支持的情况下可与云端 Cowork 共享记忆。隐身聊天不向记忆贡献内容，也不会出现在以往聊天搜索中。组织的保留设置是另一个层面。见[主题功能发布说明](https://claude.com/changelog/memory-across-chat-and-cowork)和[隐身聊天](https://support.claude.com/en/articles/12260368-use-incognito-chats)。

## 2. 表征与元数据增强

新版以一个个可阅读的主题 `Topics` 保存信息，边聊边更新。部分付费版本还会在后台建立笔记间联系、合并重复项，把过期内容移到同一笔记的 `History` 部分。官方把这一整理过程限定在已有信息内。见[官方帮助与旧版对照](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context)。

## 3. 存储

新版的主题记录与原聊天可独立保留。删除来源对话后，已生成的条目仍可能存在，需要单独编辑或删除。旧版综合摘要按约 24 小时周期更新，并在更新时去除被删除对话的贡献。存储引擎和内部字段未公开。见[官方帮助与旧版对照](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context)中的新版数据保留和旧版章节。

## 4. 组织与索引

新版每个项目有自己的记忆。在项目中可同时参考项目外的账户记忆，项目内容也可能在项目外复用。若要完全区分，核对项目页的 `Use account memory`。旧版则强调独立项目摘要。见[官方帮助与旧版对照](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context)及[项目管理](https://support.claude.com/en/articles/9519177-how-can-i-create-and-manage-projects)。

## 5. 检索与上下文注入

稳定信息可作为回答的背景。如果要找当时的具体表述，可以要求 Claude 搜索历史聊天。官方称其采用检索增强生成（RAG），搜索表现为工具调用，可显示回到原聊天的引用。公开信息不足以确认底层向量库、分块方式或检索权重。见[官方帮助与旧版对照](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context)。

## 闭环 · 模型输出、序列化与回写

新版可以在对话中纠正，或在设置中打开主题逐条编辑。暂停时保留既有条目，但暂停期间不使用也不新增。已经出现在另一条回复中的文字，不能靠编辑记忆从那段聊天里抹去。见[官方帮助与旧版对照](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context)。

## 同题推演 · 周报从中文改为英文

若客户端显示 Topics，查看周报主题是否已经改成英文、中文是否仅留作历史。若只有旧版摘要，自动归纳可能尚未刷新。搜索“第一次决定周报语言时说了什么”仍可能找到旧聊天中的中文要求。

**建议验证**　分别测试“写本周周报”和“找出最初的语言约定”，观察是否触发搜索及其引用。用测试聊天检查删除来源后主题是否仍在，并记录所用体验版本。

---

依据上文所链的一手资料整理。案例为机制推演，未实际调用该产品。
