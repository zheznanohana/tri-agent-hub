# tri-agent-hub · AI Hub 协同台

> 把 **Claude Code / Codex CLI / Antigravity CLI** 三个本地 coding agent 并联起来的编排原型：
> 一个单一所有权的本地 Daemon 负责调度、隔离、留痕；一块 React Flow 画布把整个协作过程实时画出来。

![多模型横向对比流：三端并行 + 综合评判](docs/screenshots/template-model-compare.png)

这是一个**个人原型**，不是成品框架。它解决的问题是：我手上同时有好几个 coding CLI，各有所长（Codex 擅长死磕逻辑和测试、Claude 擅长架构与多文件重构、AGY 擅长 UI/多模态/端到端验证），但它们彼此不认识。tri-agent-hub 给它们套上一层统一的 **harness**，让它们可以：

- 被同一个任务**并行**派发，各自出方案再汇总评判；
- 按 DAG 串成流水线：规划 → 隔离改码 → 独立审查 → 打回循环 → 人工门禁 → 合入；
- 每一步的输出都成为可回滚的 **Artifact**（Markdown 或 git 快照），随时比对、应用、撤销；
- 额度耗尽/限流时自动沿降级链切换到下一个 agent；
- 在桌面画布上实时看到每个节点的状态、耗时、日志与产物。

---

## 目录

- [架构总览](#架构总览)
- [Harness：怎么把 CLI 关进笼子里](#harness怎么把-cli-关进笼子里)
- [Agent 实现](#agent-实现)
- [编排引擎](#编排引擎)
- [可视化](#可视化)
- [内置工作流](#内置工作流)
- [快速开始](#快速开始)
- [目录结构](#目录结构)
- [已知限制](#已知限制)

---

## 架构总览

```mermaid
flowchart LR
  subgraph Callers["调用方"]
    CC["Claude Code<br/>(MCP client)"]
    CX["Codex CLI<br/>(MCP client)"]
    AG["AGY CLI<br/>(MCP client)"]
    UI["桌面画布<br/>WKWebView / 浏览器"]
  end

  subgraph Bridge["server.py · 薄壳 MCP 网关"]
    T["auto_dispatch / ask_* / run_workflow<br/>resolve_gate / extend_run ..."]
    G["递归墙<br/>TRI_AGENT_CHILD=1 → 拒绝"]
  end

  subgraph Daemon["daemon.py · 单一所有权 Daemon (127.0.0.1 + token)"]
    API["REST + SSE /api/events"]
    ORCH["Orchestrator<br/>DAG 调度 · 循环回边 · ScopeBand"]
    JEV["JevRouter<br/>委托概率 / 目标 agent / 三端分工"]
    RUN["Runners<br/>流式子进程 · 取消 · 降级链"]
    GIT["GitSnapshotManager<br/>worktree · 隐藏 ref"]
    RAG["RagMemoryService<br/>basic-memory + repo 检索"]
    DB[("SQLite WAL<br/>runs / attempts / artifacts / events")]
  end

  subgraph Workers["子 agent 进程（独立进程组）"]
    W1["claude -p --strict-mcp-config"]
    W2["codex exec --sandbox ..."]
    W3["agy -p --mode plan|accept-edits"]
  end

  CC & CX & AG -->|stdio MCP| T
  T --> G -->|HTTP + X-AI-Hub-Token| API
  UI -->|HTTP / SSE| API
  API --> ORCH
  ORCH --> JEV & RUN & GIT & RAG
  ORCH <--> DB
  RUN --> W1 & W2 & W3
  W1 & W2 & W3 -. 在 worktree 或只读 cwd 中工作 .-> GIT
```

两层结构是刻意的：

| 层 | 文件 | 职责 |
|---|---|---|
| **MCP 网关** | `server.py` | 每个 CLI 各自起一份，只做三件事：确保 Daemon 在跑（没跑就拉起）、递归防护、把工具调用转成 HTTP。无状态。 |
| **Daemon** | `daemon.py` + `core/` | 全机唯一的执行者。持有 SQLite、进程表、worktree、SSE 订阅者。三个 CLI 和画布看到的是**同一份**运行状态。 |

这样无论任务是从 Claude Code 里 `auto_dispatch` 发起的、从 Codex 里 `run_workflow` 发起的，还是在画布上 ⌘K 发起的，都落进同一个 run 表，画布上都能看到。

---

## Harness：怎么把 CLI 关进笼子里

“harness”在这里指**包在每个 CLI 子进程外面的那一层**：它决定 agent 能看到什么、能写到哪、跑多久、出错怎么办、输出怎么被收集。核心在 `core/runners.py`、`core/git_snapshot.py` 和 `core/orchestrator.py`。

### 1. 统一的调用契约

三个 CLI 的参数风格完全不同，`build_cli_command()` 把它们抹平为同一组语义参数：`agent / prompt / isolation / model / effort`。

| 语义 | Claude Code | Codex CLI | AGY |
|---|---|---|---|
| 非交互 + 结构化流 | `-p … --output-format stream-json --include-partial-messages` | `exec --json` | `-p … --output-format stream-json` |
| 只读 | `--permission-mode plan` | `--sandbox read-only` | `--mode plan --sandbox` |
| 可写（仅限 worktree） | `--permission-mode acceptEdits` | `--sandbox workspace-write` | `--mode accept-edits` |
| 子进程 MCP 白名单 | `--strict-mcp-config --mcp-config child-mcp.json` | `-c mcp_servers.tri-agent-bridge.enabled=false` | — |
| 推理强度 | `--effort` | `-c model_reasoning_effort=…` | `--effort`（仅显式指定模型时） |

独立审查（`codex_review`）是 Codex 的一个“人格”：只读沙箱 + 固定的 QA 前缀提示词，要求输出明确的 `PASS` / `REJECT`，下游循环回边就靠这两个词判定。

### 2. 流式输出归一化

每个 CLI 吐出的 JSONL 事件格式都不一样（Claude 的 `stream_event/content_block_delta`、Codex 的 `item.completed`、AGY 的 `result`）。`_extract_text_from_line()` 把它们统一抽成两路：

- **display**：原样推给日志抽屉（stdout / stderr / system 三色），画布上能看到 agent 正在执行的每条命令；
- **assistant text**：只累加真正的助手正文，并处理“增量 delta + 最终完整快照”重复出现的问题（前缀判断去重），作为节点产出交给下游。

stdout/stderr 各一个读线程汇入同一个队列，主循环 50 ms 一拍检查取消和超时。

### 3. 进程生命周期：取消与超时

- 每个子 agent 用 `start_new_session=True` 启动，**独占一个进程组**；
- `CancelController` 持有当前进程，取消时对整个进程组 `SIGTERM`，2 秒不退再 `SIGKILL`，所以 agent 自己 fork 出来的 shell / 测试进程也会一起收掉；
- 统一的 deadline 横跨主 agent 和所有降级尝试，退出码约定 `130 = cancelled`、`124 = timed out`；
- Daemon 重启时会把残留的 `running` 状态标记为 `interrupted`，之后可以 `resume`。

### 4. 隔离：worktree + 隐藏 ref

```mermaid
sequenceDiagram
  participant O as Orchestrator
  participant G as GitSnapshotManager
  participant W as worktree (~/.ai-hub/worktrees/run/att)
  participant R as 主仓库

  O->>G: create_worktree(run, attempt)
  G->>W: git worktree add (detached @ HEAD)
  O->>W: 子 agent 在这里随便改
  O->>G: capture_artifact_snapshot()
  G->>W: 临时 GIT_INDEX_FILE 收集所有改动（含 untracked）
  G->>R: commit-tree → update-ref refs/ai-hub/snapshots/<run>/<seq>
  Note over G,R: 不动工作区、不动 HEAD、不建分支
  O->>G: ScopeBand 通过 → promote_milestone
  G->>R: refs/ai-hub/milestones/<run>/<scope>
  O->>G: 用户点「应用」
  G->>R: 要求主仓干净 → 记 refs/ai-hub/pre-apply/<run> → cherry-pick
```

要点：

- 写操作**只**允许在 worktree 模式下发生；只读节点直接在 cwd 跑，且 CLI 本身被切到只读沙箱；
- 快照用**临时 index** 构造 tree，再 `commit-tree` 挂到 `refs/ai-hub/*`，既能完整记录 staged / unstaged / 新文件，又不污染主仓的分支列表和工作区；
- 合入主仓前必须工作区干净，**绝不自动 stash / reset**；合入前的位置记在 `pre-apply` ref 上，一键撤销；
- 非 git 目录下，产出退化为 Markdown 文件 artifact。

### 5. 递归墙

子 agent 进程的环境里固定带 `TRI_AGENT_CHILD=1`，`server.py` 看到它就拒绝所有派发类工具；同时 Claude 子进程用 `--strict-mcp-config` 只挂 `child-mcp.json` 里的白名单 MCP，Codex 子进程显式关掉 `tri-agent-bridge`。这样被派出去的 agent 不能再把活转包出去，不会出现 agent 套娃。

### 6. 降级链

`FALLBACK_CHAINS`（`core/config.py`）为每个 agent 定义了后备序列。只有当失败原因是“CLI 不存在”或命中额度/限流特征（`429`、`rate limit`、`quota exceeded`、`usage limit`、`额度不足`……）时才触发，普通报错不会被掩盖：

```
codex        → TokenPlan(DeepSeek) → Claude
codex_review → Claude 只读审查     → TokenPlan(Qwen)
claude       → AGY                 → TokenPlan(Qwen)
agy          → TokenPlan(Qwen)     → Claude
jev          → TokenPlan 决策      → 本地关键词规则
```

降级到纯文本模型（TokenPlan）时，会在提示词前注入声明：“不能访问本地仓库，不要声称已读取文件或运行验证”，避免它编造执行结果。每次降级都记在 attempt 上（`fallback_used / fallback_from`），画布节点上会显示。

---

## Agent 实现

系统里一共有三类“agent”。

### CLI Worker（干活的）

`claude` / `codex` / `codex_review` / `agy` / `tokenplan`，都通过上面的 harness 以子进程运行。节点的 `model_spec` 指定 agent、模型和强度；`isolation` 指定只读或 worktree；`timeout_sec` 指定预算。

提示词是模板，运行时注入：

| 占位符 | 内容 |
|---|---|
| `{{task}}` | 本次 run 的原始任务 |
| `{{prev_output}}` | 所有上游节点的产出（按节点 ID 分段） |
| `{{context}}` | `memory_read` 检索到的上下文 + 循环打回时的 QA 反馈 |
| `{{my_brief}}` | JEV 三端分工时，**发给这个 CLI 的专属任务书** |

模板里没写 `{{task}}` 的话，任务和上游产出会自动追加在末尾，保证 agent 不会“失忆”。

节点可以设置 `follow_jev: true`：运行时不用写死的 agent，而是读取最近一次 JEV 决策的 `target_agent` 来执行——这是“让路由器选人”的关键。

### JEV Router（分活的）

`core/jev_router.py` 调用 TypeSafe JEV（一个结构化判定 API），一次请求回答三个问题：

1. `should_delegate` — 这活值不值得派给专门的 CLI？给出概率，和阈值（默认 0.45）比较；
2. `target_agent` — 派给谁：`codex_review` / `codex` / `claude` / `agy`；
3. `recommended_mode` — 只读还是 worktree。

结果按 `(task, context, caller, threshold)` 哈希缓存到 SQLite，并生成一段中文理由显示在画布上。

**三端分工模式（`dispatch_mode: tri_split`）**：在单次判定基础上，把同一个任务拆成三份互不重叠的视角任务书——

- Codex · 工程实现与测试边界
- Claude · 架构分层与语义一致
- AGY · 端到端链路与交互风控

JEV 选出的目标 agent 成为“主攻领衔”，权重更高，其余两个为“专攻互补”。每个 CLI 节点通过 `{{my_brief}}` 只拿到自己那一份，从而避免三个模型给出三份雷同答案。

没配置 JEV key 或 JEV 不可用时，按降级链退到 TokenPlan 决策，再退到本地关键词规则（看到 review/diff → codex_review，UI/截图/逆向 → agy，架构/重构 → claude，debug/测试 → codex）。

### 系统节点（不调模型的）

| kind | 作用 |
|---|---|
| `memory_read` | 从 basic-memory 笔记库 + 当前仓库（ripgrep）做混合检索，结果作为 `{{context}}`，并记录上下文来源（provenance）与字节数 |
| `memory_write` | 把任务与阶段产出摘要写回 basic-memory，下次相关任务能检索到 |
| `human_gate` | 挂起整个 run，状态变 `waiting_gate`，等待画布或 MCP `resolve_gate` 批准/驳回 |

---

## 编排引擎

`core/orchestrator.py` 里的 `Orchestrator` 是唯一的执行引擎，MCP 调用和画布都走它。

```mermaid
flowchart TD
  A[start_run] --> B{有 graph_id?}
  B -- 否 --> C[JEV 判定 → 动态生成 1~2 节点的临时图]
  B -- 是 --> D[加载模板 + 校验]
  C & D --> E[快照 spec 到 Run]
  E --> F[找出所有前驱已完成的 ready 节点]
  F --> G[ThreadPool 并行执行这一批（≤4）]
  G --> H{有循环回边被触发?}
  H -- 是 --> I[重置 target→source 之间的节点<br/>QA 反馈注入共享上下文] --> F
  H -- 否 --> J{有 ScopeBand 走完?}
  J -- 是 --> K[跑验收检查]
  K -- 通过 --> L[升级为 milestone ref]
  K -- 不通过 --> M[≤max_rejections 则重置区间重跑<br/>否则标记失败]
  L & M --> F
  J -- 否 --> F
  F -- 无 ready 节点 --> Z[结束：succeeded / failed]
```

几个设计点：

- **按层并行**：每一轮把所有依赖已满足的节点同时丢进线程池，所以“一个任务三个 CLI 同时做”是 DAG 的自然结果，不需要特殊语法。
- **有界循环回边**：边的 `condition` 写成 `loop_back:3` 或 `on_reject:2` 即为回边，不参与拓扑排序。源节点产出包含 `REJECT / CHANGES_REQUESTED / FAIL / 驳回 / 不通过` 时触发，把目标到源之间的节点全部重置重跑，并把这轮 QA 意见作为上下文喂给下一轮。次数上限 1–10。
- **ScopeBand（治理区间）**：在图上框出一段节点，给它挂验收检查：
  - `non_empty_diff` — 必须真有代码改动；
  - `path_guard` — 改动文件必须落在允许的 glob 内；
  - `command` — 在 worktree 里跑一条命令（比如测试），退出码 0 才算过；
  - `agent_review` — 关联的审查节点已完成。

  通过后最后一个产物被升级为 milestone；不通过就整段打回，超过 `max_rejections` 次则失败。
- **断点续跑**：`resume_run` 保留所有已成功节点的产出，只重跑未完成的节点，并自动放宽它们的超时；`rerun_node` 可以单独重跑一个节点（可改提示词、换 agent）。
- **追加阶段**：`extend_run` 在一个已结束的 run 后面接一个新节点，继承全部上游产出，适合“再让 Codex 审一遍”。
- **事件溯源**：所有状态变化都是 `store.append_event()` 写入 SQLite 的有序事件，再经 SSE 推给前端；前端断线重连时带 `last_seq` 补齐，不丢事件。

---

## 可视化

前端在 `frontend/`：Vite + React 19 + TypeScript + `@xyflow/react`（React Flow）+ `elkjs` + zustand。由 Daemon 直接托管 `web/dist`，再由 `macos/` 里一个 ~200 行的 Swift/AppKit `WKWebView` 壳包成原生 App。

### 画布

![工作流模板：JEV 众议排优与 QA 循环流](docs/screenshots/template-consensus-loop.png)

- **自动布局**：用 Eclipse Layout Kernel 的 `layered` 算法（`NETWORK_SIMPLEX` 节点放置）只对**正向边**排版，回边单独画成绕行曲线，所以带循环的图依然是从左到右（或从上到下）清晰展开。支持 LR / TB 切换，手动拖动的位置会持久化到模板的 `GraphView`。
- **阶段节点**：颜色按 agent 区分（Claude / Codex / AGY / TokenPlan / JEV / 系统），显示模型、强度、隔离模式，运行时实时显示状态图标与计时器；发生降级时显示 `A → B`。
- **产物节点**：每个 attempt 产生的 Artifact 挂在对应节点旁边，标出类型（Markdown / diff / JSON 报告）、改动文件数、是否 milestone。
- **ScopeBand 框**：治理区间画成背景框，显示验收检查的实时结果。
- **回边**：以虚线绕行曲线画出，标注 `循环 ×上限`；编辑模式下点一下即可在 1/2/3/5 轮之间切换。每轮触发都会在日志里记一行 `↻ 触发循环回边 … （第 n/上限 轮）`。

### 检查器（Inspector）

点任意节点打开右侧检查器：

- 解析后的**完整提示词**（占位符已替换）和上下文来源列表（来源、标题、字节数）；
- 产出全文 / diff 预览，一键**应用到主仓**、**撤销应用**、**从此快照回滚重做**；
- 重跑该节点（可改 agent、模型、提示词）；
- 人工门禁的批准 / 驳回与批注；
- 编辑模式下改节点类型、agent、模型、强度、隔离、超时、模板。

### 日志抽屉与实时性

底部日志抽屉按节点过滤，stdout / stderr / system 分色。由于 harness 把每个 CLI 的 JSONL 事件都转成了可读行，能直接看到 Codex 正在执行哪条 shell 命令、Claude 正在读哪个文件。

### 快速派发与模板编辑

- **⌘K 快速派发**：输入任务 + 选工作目录，先预览 JEV 的判定（目标 agent、概率、理由），再决定照做还是手动改派。
- **制作模板**：画布切到编辑模式，从节点库拖出节点、连线（如果新连线会形成环，自动把它变成 `loop_back:2` 回边，而不是破坏 DAG）、框选 ScopeBand、配置验收检查，保存为新模板。也可以把任意一次 run **另存为模板**。
- **导出**：任意 run 可导出为 Markdown 报告（任务、每个节点的提示词与产出、产物清单）。

界面遵循 Apple HIG，默认暖白浅色主题，可切深色；工具栏是 macOS 26 Liquid Glass 风格的胶囊按钮。界面文案目前只有简体中文。

---

## 内置工作流

| 模板 | 结构 | 适用 |
|---|---|---|
| **双保险改码门禁流** | 检索记忆 → Claude 规划 → Codex 在 worktree 改码 → Codex Review → 人工门禁 → 写回记忆；改码到门禁之间是一个 ScopeBand | 需要真改代码、又要人兜底 |
| **多模型横向对比流** | 装载上下文 → Codex / Claude / AGY **并行**出方案 → Claude 综合评判 | 方案选型、代码审阅、对比模型 |
| **JEV 众议排优与 QA 循环流** | JEV 三端分工 → 三个 CLI 并行讨论 → 综合排序 → JEV 选计划模型 → 定稿计划 → JEV 选执行模型 → worktree 执行 → QA 审查（`REJECT` 则回边重做）→ 人工终审 → 写回记忆 | 完整的“讨论-计划-执行-验收”闭环 |

如果 `$AI_HUB_HOME/workflows/tri-agent-collab.json`（旧版 cc-wf-studio 画布导出的工作流）存在，启动时还会把它迁移成一个额外的模板。


---

## 快速开始

### 依赖

- macOS（只在 macOS 上测过；Daemon 和画布本身不依赖 macOS，原生壳依赖）
- Python ≥ 3.11、[uv](https://github.com/astral-sh/uv)
- Node ≥ 20（构建前端）
- 至少装好一个：`claude`、`codex`、`agy`，并各自登录
- 可选：[basic-memory](https://github.com/basicmachines-co/basic-memory)（共享记忆）、TypeSafe JEV key（智能路由）

### 安装

```bash
git clone https://github.com/zheznanohana/tri-agent-hub ~/.ai-hub/tri-agent-bridge
cd ~/.ai-hub/tri-agent-bridge
uv sync
npm --prefix frontend ci && npm --prefix frontend run build   # 产出 web/dist

# 可选：智能路由
echo 'JEV_API_KEY=...' >> ~/.ai-hub/.env && chmod 600 ~/.ai-hub/.env
```

> 原生 App 壳默认在 `~/.ai-hub/tri-agent-bridge` 找 Daemon，所以建议 clone 到这个位置。

### 注册为 MCP（三个 CLI 都注册一次）

```bash
claude mcp add tri-agent-bridge -- ~/.ai-hub/tri-agent-bridge/.venv/bin/python ~/.ai-hub/tri-agent-bridge/server.py
codex  mcp add tri-agent-bridge -- ~/.ai-hub/tri-agent-bridge/.venv/bin/python ~/.ai-hub/tri-agent-bridge/server.py
# AGY 同理，写进它的 MCP 配置
```

第一次调用任何工具时，网关会自动拉起 Daemon（`127.0.0.1:8765`），端口和随机 token 写在 `~/.ai-hub/run/daemon.json`（权限 600）。

### 打开画布

```bash
# 浏览器
open "http://127.0.0.1:8765/?token=$(python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.ai-hub/run/daemon.json")))["token"])')"

# 或者打成原生 App + dmg
bash macos/build_app_dmg.sh            # 安装到 ~/Applications，dmg 输出到 ./dist
```

### MCP 工具一览

| 工具 | 说明 |
|---|---|
| `jev_decide` | 只看 JEV 判定，不执行 |
| `auto_dispatch` | JEV 选 agent 和模式后直接执行，同步返回结果 |
| `ask_claude` / `ask_codex` / `ask_agy` / `codex_review` | 指定 agent 执行 |
| `list_workflows` / `validate_workflow` / `run_workflow` | 运行 DAG 模板 |
| `get_run_status` / `resolve_gate` / `extend_run` | 查询、审批、追加阶段 |
| `list_agents` | 各 CLI 是否可用、JEV 是否配置 |

### 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `AI_HUB_HOME` | `~/.ai-hub` | 数据库、worktree、日志、artifact 的根目录 |
| `AI_HUB_DAEMON_PORT` | `8765` | Daemon 端口 |
| `AI_HUB_MEMORY_ROOT` | `~/basic-memory` | basic-memory 笔记目录 |
| `AI_HUB_CHILD_MCP_CONFIG` | `./child-mcp.json` | 子 Claude 进程允许挂载的 MCP 白名单 |
| `JEV_API_KEY` / `JEV_BASE_URL` / `JEV_MODEL` | — | TypeSafe JEV；也可写在 `$AI_HUB_HOME/.env` |
| `AI_HUB_TOKENPLAN_PYTHON` / `AI_HUB_TOKENPLAN_CLI` | — | 可选的文本模型降级 CLI（OpenAI 兼容的 DeepSeek / Qwen 包装脚本），接口：`<cli> chat\|decision <prompt> --model <id>` |

### 测试

```bash
uv run python -m unittest discover -s tests
```

---

## 目录结构

```
server.py              薄壳 MCP 网关（拉起 Daemon、递归墙、HTTP 转发）
daemon.py              Starlette REST + SSE，托管前端
core/
  orchestrator.py      DAG 调度、循环回边、ScopeBand、resume / rerun / extend
  runners.py           CLI 命令构造、流式解析、进程组取消、降级链
  jev_router.py        JEV 判定、缓存、三端分工、本地规则兜底
  git_snapshot.py      worktree、隐藏 ref 快照、milestone、apply / revert
  rag_memory.py        basic-memory + ripgrep 混合检索，记忆写回
  schema.py            GraphSpec / NodeInstance / ScopeBand / Run / Artifact（pydantic）
  store.py             SQLite WAL 持久化与事件流
  migration.py         内置工作流模板
  config.py            路径、模型目录、降级链
frontend/src/
  components/TopologyCanvas.tsx   React Flow 画布（节点、产物、ScopeBand、回边）
  components/Inspector.tsx        节点检查器
  components/CommandPalette.tsx   ⌘K 快速派发
  components/LogDrawer.tsx        实时日志
  utils/graphLayout.ts            ELK 分层布局、回边识别、成环检测
  store/useHubStore.ts            zustand 状态 + SSE 事件归并
macos/                 Swift WKWebView 原生壳与 dmg 打包脚本
tests/                 core 层与 Daemon/Orchestrator 集成测试
```

---

## 已知限制

- 原型阶段：没有权限体系，Daemon 只监听 `127.0.0.1`，靠本地 token 防止其他网页调用。
- 循环回边和 `codex_review` 的通过/打回靠产出里的关键词判定，比较粗糙。
- 各 CLI 的参数和事件格式会随版本变化，`runners.py` 需要跟着调整（比如 AGY 的默认模型不接受 `--effort`，现在只有显式指定模型时才传）。
- 模型目录里的型号名是我本机的配置，换环境需改 `core/config.py` 的 `MODEL_CATALOG`。
- 界面文案只有简体中文。
