# Paseo Engineering（多 Agent 根源诊断与隔离工程脚手架）

<div align="center">
  <p><strong>面向 Paseo、Antigravity、Codex 与 `.agents` 生态的通用根源分流、独立 Worktree 隔离开发与独立审查工作流。</strong></p>
  <p>
    <a href="README.md">English</a> · <strong>简体中文</strong>
  </p>
  <p>
    <img src="https://img.shields.io/badge/architecture-Soft%20Skill%20%2B%20Hard%20Gatekeeper-2563EB?style=flat-square" alt="软协议 + 硬守门员">
    <img src="https://img.shields.io/badge/isolation-Paseo%20Managed%20Worktree%20%2B%20Cross--Model-7C3AED?style=flat-square" alt="Paseo 受管 Worktree + 跨模型">
    <img src="https://img.shields.io/badge/runtimes-Paseo%20%7C%20Antigravity%20%7C%20Codex-0F766E?style=flat-square" alt="Supported Runtimes">
    <img src="https://img.shields.io/badge/license-MIT-16A34A?style=flat-square" alt="MIT License">
  </p>
</div>

---

## 为什么需要这套工作流

单 Agent 编码以及同质化多 Agent 协作，在真实工程任务里最容易栽在以下结构性问题上：

1. **既当裁判又当运动员（“小任务”沦为表象贴膏药）**：如果让有写权限的同一个 Agent 自己判定“这是不是小改动”，它天然倾向于在报错行随手加一句 `if (x == null) return;` 交差，掩盖上游被破坏的不变量。
2. **同模型思维盲区与自写自审放水**：同一个模型家族自己提方案、自己写代码、自己做检查时，确认偏误会让它下意识放过隐藏的失效入口、锁序反转或过低的端到端收益上限。
3. **流程轻重失调**：根因唯一的点状修复套五阶段重门禁纯属空转；而路线未定的 `0 → 1` 新方向如果不跑轻量隔离 PoC 探针就直接上生产级门禁，一旦假设不成立则全盘白干。

4. **只写在提示词里的规则，赶进度时必被跳过**：Worker 自己“审”自己、审批通过后偷偷追加提交、带着未清零的 blocker 合入。

**协调官**在当前主会话中持续负责调研和讨论。协调官可按需自行调研或委派 [Explorer] 独立只读取证，无需另行征求同意。主会话负责核验和整合证据、跟进追问并作出最终判断。复用已有证据，避免不必要的切换。尊重用户的模型偏好，说明实际模型和切换限制，保留上下文。

仅需建议时给出建议即止。方案确定且获授权实施后才进入实施流程。新证据推翻结论时，由主会话重新判断。

## 先判断风险，再选受管流程

问答直接回答，只读调研按需取证。实施获授权后先核对在途任务，保留原门禁、作者和退回记录。按影响范围和可逆性分级，单行权限变动也进 L3。产品任务开工前选一项用户可见结果和一个负例，分别报告代码、合成验证、部署和实机验收。

| 级别 | 适用范围 | 实施与验证 |
| --- | --- | --- |
| L1 日常 | 低风险、局部可逆的代码、文档、界面或测试 | 主会话记录起点 HEAD 和用户修改，原地编辑并按仓库要求验证。无需台账、派单、隔离树、选型或查询用量 |
| L2 重要 | 风险明确为普通的跨模块逻辑、核心算法或业务流程 | 用 `triage --level L2 --gear 1 --risk ordinary --risk-reason <basis> --verify-cmd "<full suite>"` 锁定回归。主会话在隔离树实施，一名独立审查者复核每次修订，合入后全量复验 |
| L3 高风险或不明 | 迁移、权限、跨界披露、全局配置、并发、有状态协议、破坏性改动、重大架构或改动校验机制 | `--level L3` 走 Gear 2 独立反证、对齐、双预审、隔离 Worker、双终审、无冲突串行合入和验收。需探索时先走 Gear 3 |

升档先停写，按[升级说明](skills/paseo-engineering/SKILL.md#escalation)保护用户修改，从真实起点送审完整差异。单审已合入时 `DELIVERY_BLOCKED` 阻断原任务交付。无法无损分离或完整重审就保留现场并报告。L1 和跨台账连续性靠会话遵守，没有全局强制检查。


## 六大 Agent 角色职责与权限红线

即使只做调研，也要登记本地 Explorer，记录结果或失败后按台账清理。`record-explore` 只记实际方案作者，单纯查证者不列为作者。默认给红队保留另一个模型家族。所有角色都要遵守[派单规则](skills/paseo-engineering/SKILL.md#dispatch-policy)。子会话中仅 Worker 可写业务代码。

| 角色代号 | 核心功能（干什么） | 工作区与读写红线（严禁干什么） | 输入原件 → 交付产物 | 独立性要求 |
| :--- | :--- | :--- | :--- | :--- |
| **`Coordinator`<br>总诊协调官** *(主会话)* | 识别意图、对主工作区做状态快照（`MAIN_DIFF_HASH`）、驱动守门员 `scripts/flow.py` 并维护其磁盘 `state.json` + `status.md` 账本、切分 Paseo 受管 worktree、派发与回收 Paseo 子会话、执行**无冲突**串行合入并重跑集成验证 | L1 原地编辑，L2 仅写隔离树，L3 只协调实施。不手工解合并冲突 | 用户诉求 → 角色派单指令、合入代码与最终验证报告 | 当前主会话模型 |
| **`[Triage]`<br>本质分流官** | 顺因果链从**症状点 `X`** 逆向追到**不变量首次破坏源头 `Y`**，全仓普查同源漏点，拆分复合问题，定档并指定专项卡 | **只读约束**（提示词+`MAIN_DIFF_HASH` 双重核验；禁改代码、禁在主目录跑产生副产物的构建） | 报错栈/日志/现象 → **《本质诊断与派单卡》**（含禁贴膏药红线） | 主会话 |
| **`[Explorer]`**<br>正交探路与调研员 | 查资料或对照源码。Gear 2 比较局部渐进、结构重构和边界外移三种方案，Gear 3 对照外部路线与内部真实样本。 | **只读约束** | 调研问题 → 证据或候选方案 | 主会话或受委派的 Explorer |
| **`[Red-Team]`<br>独立红队证伪官** | 对照最新源码/字节码专门**证伪候选方案**（查主干重复、搜隐藏绕过入口、算端到端真上限），或对真实硬样本做**事前验尸** | **只读约束** | 候选方案 + 原始代码路径 → 可构造反例清单与淘汰裁决 | **必须独立于所有实际设计作者** |
| **`[Worker]`<br>隔离执行员** | `1 Worker = 1 独立分支 = 1 独立 Worktree`；首步先动态实证根因假设（**推翻假设有权带数据退单重诊**），再完成源头修复 + 反例单测（或轻量 PoC 探针）并在隔离分支完成提交 | **仅限在受管 worktree（`--workspace <id> --cwd <wt>`）与隔离本地包缓存内读写**；禁碰主工作区、禁写全局缓存、禁 `git push` | 派单卡 + 独立 worktree → 干净的隔离分支提交（commits）、反例测试与原始日志 | 按任务复杂度选强编码 / 强推理模型 |
| **`[Reviewer]`<br>双视角独立审查与审计官** | L2 单审，L3 负责方案双预审、对隔离分支已提交 `git diff <SLICE_BASE>...HEAD` 做双后审（*视角 A 审语义/并发/退化守恒 · 视角 B 审反例覆盖/产物纯净度*）及探针/基准原始数据强制终审 | **只读约束**（提示词+主工作区/隔离树双快照核验；直接读取隔离分支原件、diff 与日志，禁听摘要） | 已提交分支 diff + 原始测试/基准日志 → `PASS` 或附反例证据的 `BLOCKING` | **必须独立于所有参与实现的会话** |

### 各角色在三档执行流中的出场配合表

| 档位 | 命中的问题本质 | 出场的 Paseo 角色与协同拓扑 | 人工停顿次数 |
| :--- | :--- | :--- | :---: |
| **Gear 1** | L2 或普通风险兼容入口 | 隔离主会话作者（兼容入口为独立 Worker）→ 一名独立 Reviewer → 无冲突合入 | 0 次，连续两轮未解决则升档 |
| **Gear 2 · 深度攻坚 (`1 → N`)** | 隐蔽性能瓶颈、系统性漏误报、高风险跨模块或上游权衡 | 协调官比较三种方案 → `独立 [Red-Team]` → **[拍板]** → `2 个预审 [Reviewer]` → `1–2 个隔离 [Worker]` → `2 个独立后审 [Reviewer]`（+ 数据审计）→ 无冲突串行合入 | **`1` 次** *(在幸存方案对比表处拍板)* |
| **Gear 3 · 探索立项 (`0 → 1`)** | 现有体系空白、技术路线未定、需验证核心假设 | 协调官对照内外证据 → `独立 [Red-Team]` → **[停顿 1]** → `隔离 [Worker-Spike]` + `独立 [Reviewer-Audit]` → **[停顿 2：Go / Pivot / Kill]** *(Go 后丢弃草稿探针并转入 Gear 2 后半段)* | **`2` 次** *(定 PoC 契约 & Go/Kill 裁决)* |

---

## 软协议 + 硬守门员

仅靠提示词无法阻止疲劳或赶进度的 Agent 跳过关卡，因此本项目采用双层结构：

| 层 | 组件 | 职责 |
| :--- | :--- | :--- |
| **软协议** | Skill（`SKILL.md` + `references/`） | 角色边界、本质分流、三档路由、专项卡，以及**需要判断力**的部分（哪个才是真正的源头、哪条反例成立）。 |
| **硬守门员** | `scripts/flow.py`——仅依赖标准库（Python 3.8+）的状态机 | 在 `$PASEO_HOME/runs/<task-id>/` 下原子维护 `state.json` + `status.md`，并**用确定性代码拒绝非法状态跃迁**。 |
| **原生隔离** | Paseo 受管 Worktree（`paseo workspace create --isolation worktree --mode branch-off --no-background`） | 每个写入切片拥有独立 `workspaceId` **与**物理目录；各角色以 `paseo run --workspace <workspaceId> --cwd <wt>` 启动，元数据与文件系统双重隔离（只传 `--cwd` 可能让会话仍挂在父级 workspace 上）。`--backend auto` 在 Paseo CLI/守护进程不可用时回退原生 `git worktree add`（也可显式使用 `--backend git`）。 |

### 6 道确定性代码门禁

| # | 被硬拦截的违规 | 强制手段 |
| :--- | :--- | :--- |
| 1 | **自审或未经授权的同族互审** | 守门员核实登记的真实会话、作者历史、各视角独立性与审查资格。`--single-family-host` 无法授予资格。 |
| 2 | **未 commit，或审后追加未审 commit** | 要求隔离树干净且相对 `SLICE_BASE` 有提交；`record-review` / `integrate` 复核 `HEAD == wt_head_sha / approved_head_sha`；对刚被驳回的同一 `HEAD` 零修复重提会被拒绝。 |
| 3 | **主目录被篡改**（含未跟踪文件字节篡改） | 每个节点都比对 `HEAD` 与 `main_diff_hash`（status + 二进制 diff + 每个未跟踪文件的 SHA-256）快照。 |
| 4 | **绕过 2 轮封顶** | 轮次计数写入 `state.json`：Gear 1 自动升入 Gear 2；Gear 2/3 进入 `ROUND_CAP_REACHED`，只剩 `resolve-dispute`（重诊 / 丢弃 / 升级用户）可走。 |
| 5 | **带病 / 有冲突合入，或合并 `spike` / `probe` 分支** | `integrate` 要求 `kind == production`、`REVIEW_PASSED`、`0` 个未决 blocker 且有固定 `approved_head_sha`，先试合并，冲突则中止为 `NEEDS_REBASE`。 |
| 6 | **篡改已冻结的压测/规约考卷，或拿脏目录/旧日志充数** | `lock-harness` 锁定隔离树内 `bench/`、`specs/` 与 `autoresearch.json` 的 SHA-256 清单，并将内层 `record-cycle` 多轮试错与外层 2 轮封顶解耦；`enter-review` 与 `integrate` 硬拦截任何考卷字节改动，且强制要求绑定当前 `HEAD` 的干净树（`git_dirty == false`）通过凭据。 |

L2 和 L3 禁用 `--user-override`。仅兼容流程可按授权跳过路由顺序，保留全部身份、审查、测试、合入和验收门禁。

---

## 守门员驱动的生命周期与原生 Worktree 隔离

受管任务按以下五步通过 `scripts/flow.py`。L2 跳过子 Worker 创建与登记，直接用主会话真实 UUID 和模型执行 `assign-worker`，按原有权限写入隔离树。

1. **快照与隔离**：`init` → `triage` →（Gear 2：`record-explore` → `record-redteam` → `align` → `record-prereview`；Gear 3：`record-explore` → `record-redteam` → `align --spike-hypothesis ... --spike-samples ... --go-criteria ...`，通过后直达 `EXECUTION_READY`，**无需** `record-prereview`）→ `isolate` 基于明确的 `BASE_SHA` 创建 Paseo 原生受管 worktree（Gear 3 使用 `isolate --kind spike`）。
2. **子 Worker 派发**：`paseo run --workspace <workspaceId> --cwd <wt> ...` 携带创建标签 → `register-agent` → `assign-worker --slice <id> --model <provider/model> --agent-id <uuid>` → 下发实施任务。
3. **实现与提交**：先实证根因假设 → 在源头 `Y` 修复 → 反例测试 → 干净提交（`record-verify-fail` 记账失败轮次）。
4. **独立审查**：`register-agent` → `enter-review --slice <id> --reviewer-model <provider/model> --reviewer-agent-id <uuid>`（资格及干净提交检查）→ `record-review`（Gear 2：视角 `A` 与 `B` 在同一 `wt_head_sha` 上），上限 2 轮。
5. **合入或丢弃**：`integrate` / `mark-rebased` → `verify-integration`（归档 workspace、删除临时分支）· `decide-spike` · `discard-slice`。

```mermaid
sequenceDiagram
    actor User as 用户
    participant Coord as Coordinator（主会话）
    participant Gate as 守门员（scripts/flow.py）
    participant Explorer as [Explorer]
    participant Red as [Red-Team]
    participant Worker as [Worker]（实施会话<br/>受管 Worktree）
    participant Rev as [Reviewer]（独立会话<br/>只读审查）

    User->>Coord: 提出缺陷 / 性能瓶颈 / 重构 / 新方向诉求
    opt 按需委派 Explorer 独立查证
        Coord->>Gate: 按需 init
        Coord->>Explorer: 只读取证
        Coord->>Gate: register-agent
        Explorer-->>Coord: 结果或失败
        Coord->>Gate: 无需续聊时带证据 finish-agent
    end
    Coord->>Coord: 主会话核验证据并决策
    break 仅需建议
        Coord-->>User: 返回建议
    end
    Note over Coord: 仅在获授权实施后继续
    break L1 日常
        Coord->>Coord: 核对起点，原地修改验证
    end
    Coord->>Gate: 按需 init + triage（症状点 X、源头 Y、档位、风险和依据）
    opt Gear 2 或 Gear 3
        Coord->>Gate: record-explore（实际方案作者）
        Coord->>Gate: 登记并核验独立红队
        Coord->>Red: 独立反证
        Red-->>Coord: 证据
        Coord->>Gate: record-redteam
        Coord->>User: 展示经红队筛过的幸存方案对比表 / PoC 契约
        User->>Coord: 拍板确认实施范围
        Coord->>Gate: align（Gear 2 另加 record-prereview）
    end
    Coord->>Gate: isolate --slice --branch（paseo workspace create，基于 BASE_SHA branch-off）
    Gate-->>Coord: workspaceId + 受管 worktree 的 cwd
    alt L2
        Coord->>Gate: assign-worker 绑定主会话
        Coord->>Coord: 隔离实施，测试并提交
    else 独立 Worker
        Coord->>Worker: 带标签绑定工作区与工作树，仅确认就绪
        Coord->>Gate: register-agent + assign-worker（核验会话和资格）
        Coord->>Worker: 派单卡 + 专项纪律卡
        Worker->>Worker: 1. 先动态实证根因假设（不成立则带数据退单重诊）<br/>2. 在源头 Y 实现 + 反例单测 + 干净 git commit
        Worker-->>Coord: 已提交隔离分支 + 原始测试日志
    end
    Coord->>Gate: 登记独立审查人并 enter-review（资格、干净已提交、主工作区快照未变）
    Gate-->>Coord: 通过，已记录 wt_head_sha
    Coord->>Rev: 审查原始 git diff SLICE_BASE...HEAD + 中立问题
    loop 直至 0 BLOCKING（上限 2 轮；Gear 1 未过一律自动升入 Gear 2）
        Rev-->>Coord: BLOCKING + 具体可构造反例
        Coord->>Gate: record-review BLOCKING（轮次计数 +1）
        alt L2
            Coord->>Coord: 隔离修订提交并复验
        else 独立 Worker
            Coord->>Worker: 在受管 worktree 修复提交并重跑测试
            Worker-->>Coord: 更新后的分支提交与原始日志
        end
        Coord->>Gate: enter-review（必须是新的 HEAD）
    end
    Rev-->>Coord: PASS（Gear 2：视角 A 与 B 在同一 wt_head_sha 上）
    Coord->>Gate: record-review PASS（HEAD == wt_head_sha）→ REVIEW_PASSED
    Coord->>Gate: integrate（干净 + approved_head_sha，无冲突否则 NEEDS_REBASE）
    Coord->>Gate: verify-integration --cmd（归档 workspace、删除临时分支）
    Coord->>User: 交付根因说明、验证证据与参与的 Paseo 各角色会话记录
```

---

## 渐进式模块与专项硬约束卡

默认仅加载精简的 `SKILL.md` 总控入口，复杂模式与领域硬约束卡按需挂载（所有 Skill 统一维护在单一权威英文轨道以消除双写漂移，AI 会自动使用用户的对话语言回复与出报告）：

| 层级 | 文件入口 | 强制执行的核心纪律 |
| :--- | :--- | :--- |
| **总控路由与隔离底座** | [`SKILL.md`](skills/paseo-engineering/SKILL.md) | 六角色权责红线、派单资格规则、Stage 00 只读分流、Gear 1 双人快修、守门员子命令地图及五步受管 worktree 闭环。 |
| **守门员状态机** | `scripts/flow.py` *（位于已安装的技能目录内）* | 原子 `state.json` + `status.md` 账本、6 道确定性代码门禁、Paseo 原生 `isolate`（可回退 `git worktree`）、受边界约束的 `--re-triage` / `--user-override`。 |
| [本地子会话台账](skills/paseo-engineering/SKILL.md#44-local-paseo-child-ledger) | `register-agent` · `finish-agent` · `retry-cleanup` | 登记本地 Paseo 直接派出的子会话。仅有 Git 隔离无法证明会话身份。Worker 和 Reviewer 保留到最终验收或明确终止。用 `status --json` 查看保留原因。 |
| **Gear 2 深度攻坚 (`1 → N`)** | [`mode-deep-solve.md`](skills/paseo-engineering/references/mode-deep-solve.md) | 比较三种方案、`[Red-Team]` 代码证伪、双视角预审/后审闭环与未达标干净丢弃。 |
| **Gear 3 探索立项 (`0 → 1`)** | [`mode-explore-spike.md`](skills/paseo-engineering/references/mode-explore-spike.md) | 对照内外证据、事前验尸、Spike 契约、强制独立探针数据审计及 Go → Gear 2 衔接。 |
| **性能专项硬约束卡** | [`lens-performance.md`](skills/paseo-engineering/references/lens-performance.md) | 端到端真分母与 Amdahl `<5%` 淘汰线、缓存失效完备性证明、运行包条目级 SHA 比对、绑核/互斥锁计时、输出与降级多重集零漂移。 |
| **缺陷与精度专项卡** | [`lens-bug-precision.md`](skills/paseo-engineering/references/lens-bug-precision.md) | 红绿最小复现先行、源头不变量修复（严禁下游判空掩盖）、全仓同源普查、正反双向回归（防修漏报引误报）。 |
| **重构与架构专项卡** | [`lens-refactor-arch.md`](skills/paseo-engineering/references/lens-refactor-arch.md) | 反射/SPI/外部契约全盘点、单轨收敛清理旧轨（防永久双轨泥潭）、可观察行为快照等价。 |

### 配套定量优化循环、形式化验证、仓库加固与发布工程 Skill

`install.py` 会同步安装五套独立、可按场景挂载或单独调用的配套 Skill（同样采用单轨英文规范、自动按用户语言回复），覆盖从高频定量性能冲刺、亚秒级 TLA+ 并发验证到仓库治理、开源门面和标准化发版的完整工程闭环：

| Skill | 入口与配套脚本 | 自动化能力 |
| :--- | :--- | :--- |
| **`autoresearch-loop`** | [`skills/autoresearch-loop/SKILL.md`](skills/autoresearch-loop/SKILL.md) + `scripts/autoresearch_tool.py` | 驱动冻结考卷下的单变量定量优化内循环（`Mock` / `Probe` / `Full` 三级靶场字段硬隔离、宿主机压测互斥锁 `~/.paseo/locks/heavy-bench.lock`、单全局倒计时与进程树孤儿清理、崩溃/超时强制原子覆盖回退收据、`calibrate` 实测底噪与发热降频告警、先归档 `.patch` 与 `Negatives` 失败记录再精确回滚 `editablePaths`、以及 `A1/B1/A2/B2` 交替抗漂移 A/B 复核）。 |
| **`formal-spec-guard`** | [`skills/formal-spec-guard/SKILL.md`](skills/formal-spec-guard/SKILL.md) + `scripts/spec_guard.py` | 基于 `everystate` 执行 `< 1 秒` TLA+ 状态机模型检测（多核安全性 + 单线程时序活性 `~>`）、反向变异三联精确匹配（退出码 + 状态 + 具体违反的不变量名，防 `TypeOK` 假阳性）、最小可达状态数防空跑，以及 PID 隔离的单元测试 JSONL 运行轨迹对齐（强制 `ignored == 0` 与关键动作 100% 覆盖）。 |
| **`repo-hardening`** | [`skills/repo-hardening/SKILL.md`](skills/repo-hardening/SKILL.md) + `scripts/{check_privacy,check_code_health,sync_branch_rules}.py` | 自动探测项目技术栈与托管平台，落盘 `AGENTS.md` / `CONTRIBUTING.md` / `SECURITY.md` / `CODEOWNERS` / Dependabot / `.gitattributes` `export-ignore` / `code-health.json`，通过三引擎执行单向架构分层边界、文件/函数规模与复杂度棘轮（Ratchet）、禁绕过注释锁与自带重构处方的报错提示，配合毫秒级原生 Linter（`tsc --noEmit`、Biome/`oxlint`、Ruff、Clippy、`golangci-lint`）及隐私密钥防泄漏门禁，锁定 GitHub Actions 40 位 Commit SHA 与 `persist-credentials: false`，并在核验云端双平台 CI 实跑全绿后幂等配置防死锁双层分支保护 Rulesets（支持 `solo` 个人直推与 `team` 团队强审两档）。 |
| **`oss-showcase`** | [`skills/oss-showcase/SKILL.md`](skills/oss-showcase/SKILL.md) + `scripts/verify_showcase.py` | 先从源码与真实 UI 提取事实清单（零胡编），按「3 秒人话测试」生成中英双语 `README`，并统一负责发版发布页与最终 Release Notes 强制验收（`verify_showcase.py --release-notes <file>`，发版前与上线回读 `body` 均阻断英文外壳夹中文、混排段落、相对断链与双语失衡）；旗舰档额外构建 1:1 还原真实界面的 `docs/index.html` 在线交互工作台（含沙箱 `localStorage` 容错与 `IBM Plex Sans SC` 中文光学排版）及 Playwright 1080p 演示视频管线，并经确定性校验与小白红队验收。 |
| **`release-engineering`** | [`skills/release-engineering/SKILL.md`](skills/release-engineering/SKILL.md) + `scripts/release_tool.py` | 自动识别项目技术栈、角色与 6 类分发形态（`inspect`），全内存原子暂存并同步多格式版本文件与锁文件（`raw`/`json`/`toml`/`yaml`/`xml`/`properties`/`regex`/`glob`、Flutter `+build`、`Cargo.lock`/`uv.lock`/`package-lock.json`、Go `/v2+` 路径校验、`tag-only` 或 SemVer/PEP 440 `manifest` 下的 `-alpha.N`/`-beta.N`/`-rc.N` 预发布、Monorepo `tagPrefix`），支持旧英文单语、纯中文与规范分区双语（`### 中文` / `### English`）发布说明生成，在 Mode B/C 强制接力 `oss-showcase` 发布页验收（Mode A 同步 vendor 两份独立脚本，CI 先验同文件再允许任何发布写入并在发版后回读线上 `body`），强制 PR 优先、OIDC 免密钥发布、多渠道预发布硬隔离、SLSA 溯源、安全止损/Yank/向前热修流程，以及零限流克制更新提醒规范（`git ls-remote` 或静态 `version.json`，对库/SDK 与 MCP/LSP stdio 服务自动硬阻断）。 |

> 实战拆解与复盘：关于 `autoresearch-loop` 与 `formal-spec-guard` 的提取背景，以及在四核老笔记本上 8 轮跑出 408× 并发提速的完整实验记录，见 [《拆解 Shopify CEO 的开源引擎：72% 失败率下，怎么管住 AI 连续改代码》](https://scrates1.github.io/ai/01-autoresearch-tla-formal-verification.html)。

---

## 快速开始（两种接入方式）

### 方式 A（推荐 · 多机自动同步 + 继承与私有自定义并存）：通过 [Paseo Fleet](https://github.com/Scrates1/paseo-fleet) 接入

适合拥有多台开发机（Linux / Windows / macOS / 内网机），或希望在 Paseo 界面内可视化新增个人角色/技能、按需微调本仓库配置的用户（[在线体验工作台](https://scrates1.github.io/paseo-fleet/)）：

1. **仅在 1 台主控电脑安装插件**（其余电脑零插件、零 Git、零密钥）：
   ```bash
   paseo plugin install git:https://github.com/Scrates1/paseo-fleet.git:plugin
   ```
2. **空私有仓一键继承（或零仓库只读体验）**：打开 Paseo 左下角 **「共享配置」**，粘贴任意**空的私有 Git 仓库**地址并点击 **「一键初始化配置仓库」**——系统默认自动继承本仓库 [`profiles.zh-CN.json`](profiles.zh-CN.json) / [`profiles.json`](profiles.json) 全部角色与技能（想先看看效果也可直接点 **「一键体验 Paseo Engineering（只读）」**）。
3. **本仓库更新与你的个人自定义互不覆盖**：
   - **原样使用（`上游`）**：未改过的角色与技能不占你的私有仓，本仓库升级时自动同步更新；
   - **新增你独有的配置（`私有`）**：随时点 **`+ 添加角色`** / **`+ 添加技能`**，存入你自己的私有 Git 仓，永不被上游覆盖；
   - **微调本仓库某一项（`已覆写`）**：点进任意继承项直接修改保存，仅该 1 项按 Copy-on-Write 存入你的私有仓（随时可点「恢复跟随上游」），其余项照常自动升级；
   - **多机无感同步**：其他电脑只需 `paseo pair --relay` 配对在线，即可经 E2EE 自动同步。

红队和 Gemini 执行员使用 `paseo_eng_redteam_codex` 和 `paseo_eng_worker_gemini`。同步前把私有覆盖从弃用的 `*_claude` ID 迁移至新 ID。覆盖、重试、续派或回退时都核对实际 provider/model，仅用 Gemini 和 Codex/OpenAI 互审。多 Agent 派单禁用 Claude/Anthropic 全家族，含原生、AGY 和转发，手动单机使用不受影响。

---

### 方式 B（单台电脑 · 本地脚本直接安装）

仅在当前单台电脑使用、无需多机同步时，可直接运行无损安装脚本（依赖 Python 3.8+，无第三方依赖，支持 Linux / macOS / Windows）：

```bash
git clone https://github.com/Scrates1/paseo-engineering.git
cd paseo-engineering

# 全局安装（接入 Paseo + Antigravity + Codex + ~/.agents，Paseo 提示词与 Profile 使用简体中文）
python3 scripts/install.py --lang zh-CN

# 或使用英文版 Paseo 提示词与 Profile
python3 scripts/install.py --lang en
```

安装脚本执行的无损合并操作：
- 将技能（含 POSIX 下保持可执行的辅助脚本 `scripts/flow.py`、`scripts/agent_archive.py`、`scripts/autoresearch_tool.py`、`scripts/spec_guard.py`、`scripts/check_privacy.py`、`scripts/check_code_health.py`、`scripts/sync_branch_rules.py`、`scripts/verify_showcase.py` 与 `scripts/release_tool.py`）安装至 `~/.paseo/skills/{paseo-engineering,autoresearch-loop,formal-spec-guard,repo-hardening,oss-showcase,release-engineering}/`（可通过 `--skills` 仅安装子集）；
- 自动软链（Windows 或 `--copy` 时复制）至 `~/.gemini/config/skills/`、`~/.codex/skills/`、`~/.agents/skills/`；
- 原子备份 `~/.paseo/config.json`（保留原权限如 `0600`），**按 `<!-- paseo-engineering:start/end -->` 标记块与 `paseo_eng_*` 角色 ID 增量合并更新**（完整保留已有的其他共享提示块与用户自定义 Profile），并调用 `paseo reload` 无中断热重载。*(若目标主机可用模型列表不同，可通过 `paseo provider models <provider>` 核对并按需调整 `profiles/` 中的模型 ID。)*

仅预览操作不落盘（或按需仅安装配套 Skill）：

```bash
python3 scripts/install.py --lang zh-CN --dry-run
python3 scripts/install.py --lang zh-CN --skills repo-hardening,oss-showcase,release-engineering --no-paseo-config
```

---

## 维护独立审查策略

额度策略统一配置在 [`skills/paseo-engineering/review-policy.json`](skills/paseo-engineering/review-policy.json)。安装器、角色模板和守门员都指向这份文件。v2 的 `quota_fallback` 统一控制普通和高风险任务的额度降级，`max_age_seconds` 限制额度证据的有效时长。按[登记说明](skills/paseo-engineering/references/child-ledger.md#registration)绑定真实会话。

### 按职责设置候选顺序

在 Fleet 的角色页新增或复制一份配置来使用新模型。把配置加入相应职责的候选列表，调整优先级后发布并同步。协调、分诊、探索、反证、开发、审查六类职责可以复用原有的八份配置。[role-routes.json](skills/paseo-engineering/role-routes.json) 按优先级记录配置 ID，界面展示排序不影响选型。各设备使用本机覆盖后的实际 provider/model、模式和推理强度。独立安装可先修改源文件中的候选顺序。`--check` 和 `--prompt-only` 都核验四个入口，保留 Fleet 已安装的候选顺序。

仅在派子会话前，在已安装的技能目录运行[候选选择程序](skills/paseo-engineering/references/child-ledger.md#role-selection)。L2 直接为 reviewer 选型，传主会话实际作者路线。委派实施时先用 `python3 -B scripts/select_roles.py --role worker --json` 选择开发与审查组合。为 `reviewer` 和 `redteam` 选型时加上 `--counterpart provider/model`，分别传入实际开发者和设计者的路线。优先寻找可行的跨族组合，其次按 Worker 和 Reviewer 各自的候选顺序选择。若首选开发者无法匹配跨族审查员，而第二位可以，就选第二位。

返回 `selected` 时自动采用选中的配置创建新会话。若模式尚未核实，先通过 MCP 确认准确的模式 ID。不得提高权限，实质工作前必须登记。返回 `requires_refresh=true` 时无需询问，自动给原命令加 `--refresh` 重跑一次。其余 `wait` 结果需等待，查看 `reason` 和 `skipped` 了解原因。复用 CLI 的批量读数，仅用 `list_profiles` 等 MCP 工具补查缺项，不发推理探针。选型结果不授予派单权限，也不会改变已有会话的身份。

核实各职责的合格额度池。例如，Gemini 开发和审查候选的适用池均已耗尽，Codex 有能力和额度承担两项职责，就可由不同 Codex 会话接手，无需用完候选之外的 Gemini CLI 型号余额。反向同理。合格池额度不明不能作为降级依据。[Gemini CLI 登记](skills/paseo-engineering/references/child-ledger.md#registration)单独核验原生会话，ACP 仅表示传输方式。

### 逐次核验派单资格

默认由 Gemini 或 Codex/OpenAI 任一族实施，另一族审查。缺少额度报告不影响身份和资格可确认的跨族工作。风险与档位分开判断，使用 `triage --risk ordinary --risk-reason "<依据>"` 或将风险标为 `--risk high`。重大架构、安全和并发变更同样适用额度降级。策略开启时，确认 Gemini 所有适用额度池耗尽且 Codex 有余量，可由不同 Codex 会话实施和审查。反之可由不同 Gemini 会话承担。允许同一型号，双审 A/B 必须使用不同独立会话。设计人不得自证，参与过实现的会话不得换人后再审。风险或身份不明、数据缺失、只有一家在线或超时均不能据此降级。两族耗尽或无法确认合格配对时等待。

每次降级派单前向用户披露原因、风险、额度池、来源、证据时间、过期或重置时间以及会话和模型。用 `--disclosure "<披露内容>"` 传入[对应检查点](skills/paseo-engineering/SKILL.md#dispatch-policy)，写进台账和最终报告。重试或条件变化时重新核验，额度恢复后回归跨族。

独立安装用 `python3 -B scripts/install.py --lang zh-CN --dry-run` 预览，去掉 `--dry-run` 应用，再执行 `python3 -B scripts/install.py --lang zh-CN --check` 自检。各步保持相同语言和目录参数。Fleet 用户先在主控机预览并应用经审查的共享包。安装器保留 Fleet 管理的技能和角色。若还使用工程提示块，运行 `python3 -B scripts/install.py --lang zh-CN --prompt-only` 后执行 `--check`。在 Fleet 另行核对共享提示和个人覆盖，确保两处版本兼容。如已延迟重载，执行 `paseo reload` 并新建会话验证。支持恢复的 Codex 会话可在空闲后执行 `paseo agent reload <id>`，下一轮核对新规则。带 v1 派单标记的台账重新核验后可接续，无标记的旧台账不自动取得例外。回滚时通过原渠道应用保存的旧版本，只按备份恢复未被后来改动的受影响配置，重载并复查。不要直接修改版本化发布目录。 安装和自检会拒绝残缺、重叠或过期的共享提示。保留用户内容，先修复受管来源。

---

## 日常控场口令

新建 Paseo 会话会自动分流执行；需要手动指定节奏时，在指令末尾顺手带半句话即可：

| 你的目的 | 附加口令示例 |
| :--- | :--- |
| 只做调研 | *“比较替代方案，说明什么证据能推翻你的建议，先不实施。”* |
| 夜间挂机全自动跑到底 | *“选通过红队反证的最优根源方案，直接全自动推进到底”* |
| 看似小事但怀疑水深，强制深度会诊 | *“按 Gear 2 追查根因并进行独立审查。”* |
| 重启或配额切换后断点续跑 | *“执行 `flow.py status` / 读一下运行账本（`status.md`）继续刚才的任务”* |
| 冻结考卷跑多轮定量性能极限冲刺 | *“先审并 `lock-harness` 锁定 `Probe/Full` 压测靶场，再让单 Worker 用 `autoresearch-loop` 跑 15 轮优化”* |
| 给多线程池/状态机加 1 秒形式化验证 | *“用 `formal-spec-guard` 补齐 `.tla` 安全性/活性检查、反向变异自检与单测 JSON 轨迹核对”* |
| 新建仓库初始化或架构棘轮、企业级 CI/安全加固 | *“用 `repo-hardening` 补齐治理文档、架构分层与复杂度棘轮、隐私扫描和 SHA 锁定 CI”* |
| 打造双语开源 README、交互官网与演示视频 | *“用 `oss-showcase` 给本仓库做人话双语 README、1:1 交互官网和演示视频”* |
| 搭建发布流水线或执行 RC/正式版发版 | *“用 `release-engineering` 切 `release/vX.Y.Z`、校验 `CHANGELOG.md` 并配置 SLSA 发布”* |
| 终端独立运行 `agy` / `codex` CLI | 提及 `paseo-engineering`、`repo-hardening`、`oss-showcase` 或 `release-engineering`（Codex 下可用 `$<skill>`） |

---

## 仓库校验测试

```bash
python3 -B -m unittest discover -s tests -p "test_*.py" -v
```

---

## 许可证

基于 [MIT License](LICENSE) 开源发布。
