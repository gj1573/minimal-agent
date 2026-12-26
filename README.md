# 从零实现一个最小可用 Agent（Vibe coding 题）

自写 Agent Runtime 的最小可用实现：**Python 3.13 + 仅标准库**，走 OpenAI-compatible
`/chat/completions` 的 `tools` / `tool_calls` 协议。不使用任何 Agent 框架或封装好的
执行器；核心循环、响应解析、工具注册与参数校验、会话隔离、上下文构造与压缩、
trace 日志全部自行实现。

架构设计题答案见[第5题 Agent 与后端数据的一致性设计](第五题-Agent与后端数据的一致性设计.md)。

## 1. 环境准备（无需安装依赖）

```bash
python --version      # 需要 Python 3.13（本机验证过 3.13.14 / 3.13.13 / 3.13.12）
```

- **不需要 `pip install`**：只用 Python 标准库（`unittest`、`urllib.request`、`dataclasses`、
  `concurrent.futures`、`hashlib`、`uuid`、`json`）。
- 在**项目根目录**执行下面所有命令（能看到 `cli.py`、`agent/`、`examples/` 即可）。
- **密钥不写进代码和仓库**：`.gitignore` 已忽略 `.env`、`*.key`、`*.pem`、`secrets.*`、
  `.workbuddy/`。本项目**不会自动读取 `.env` 文件**，密钥只从环境变量读取。

真实模型需要的 4 个环境变量（离线演示和测试都不需要）：

| 变量名 | 用途 | 本项目的取值 |
| --- | --- | --- |
| `AGENT_API_BASE` | OpenAI-compatible 接口基址（内部补 `/chat/completions`） | `https://api.deepseek.com` |
| `AGENT_API_KEY` | `Authorization: Bearer <值>`，不打印、不入日志 | 由 `DEEPSEEK_API_KEY` 临时映射 |
| `AGENT_MODEL` | 模型 ID | `deepseek-flash` |
| `AGENT_TIMEOUT` | HTTP 超时（秒） | `60` |

`client_from_env()` 读取以上变量；缺失时 CLI 打印 `[配置错误] missing model config` 并以退出码 2 结束，
不显示密钥值。`.env.example` 只给空值示例，不含任何真实密钥。

## 2. 启动与测试（按场景选一条）

### 路线 A：离线体验（不需要 Key，不需要联网）

第一次运行建议先走这条，确认本机环境可用：

```bash
# 1) 跑全部 55 个离线测试（无 Windows PowerShell 时跳过启动器测试）
python -B -m unittest discover -s tests -v

# 2) 单次提问：脚本替身代替模型，输出 12 × 7 = 84
python cli.py --script examples/script_12x7.json "算一下 12 乘 7"

# 3) 进入交互式多窗口演示（输入 /quit 退出）
python cli.py --script examples/script_conversation.json

# 4) 故障与脱敏 trace 日志演示
python cli.py --trace --script examples/script_faults.json
```

带 `--script` 时客户端是**脚本替身**（`ScriptedModelClient` / `RoutingScriptedClient`），
不请求真实模型；输出开头会打印 `[client] ScriptedModelClient` 或 `RoutingScriptedClient`。
不带 `--script` 才走真实模型 `HttpModelClient`。

### 路线 B：连接真实模型（需要你自己的 Key）

**前置条件**：系统环境变量里已配置 `DEEPSEEK_API_KEY`（只引用变量名，不打印、不落盘）。
下面三种启动方式任选一种：

#### ① Windows PowerShell（最简，推荐）

```powershell
$env:AGENT_API_BASE="https://api.deepseek.com"
$env:AGENT_API_KEY=$env:DEEPSEEK_API_KEY
$env:AGENT_MODEL="deepseek-flash"
$env:AGENT_TIMEOUT="60"

python cli.py                       # 进入交互式 REPL
python cli.py "算一下 12 乘 7"       # 或单次提问后退出
```

这 4 个变量只在**当前 PowerShell 窗口**生效，关掉窗口即失效。

#### ② Windows PowerShell 一键脚本（不想每次敲 4 行）

```powershell
powershell -ExecutionPolicy Bypass -NoProfile -File .\run.ps1 "算一下 12 乘 7"
# 省略最后的提问则进入交互式 REPL
```

`run.ps1` 临时设置上述 4 个变量，并在 `finally` 中恢复原环境变量，密钥不会残留在会话中。

#### ③ Git Bash / macOS / Linux 一键脚本

```bash
bash run.sh                      # 进入交互式 REPL
bash run.sh "算一下 12 乘 7"      # 单次提问
bash run.sh --trace "1 除以 0"   # 透传任意 CLI 参数
```

`run.sh` 把系统环境变量 `DEEPSEEK_API_KEY` 临时映射给 `AGENT_API_KEY`，不读取、不打印密钥值。
若系统未设置 `DEEPSEEK_API_KEY`，脚本会直接报错退出。

> **PowerShell 里直接敲 `bash run.sh` 报错？** Windows 上 `bash` 可能解析到
> `C:\WINDOWS\system32\bash.exe`（WSL relay），未装 WSL 发行版时报
> `execvpe(/bin/bash) failed: No such file or directory`。改用方式 ① / ②，
> 或用 Git Bash 完整路径：
> `& "C:\Program Files\Git\bin\bash.exe" run.sh "算一下 12 乘 7"`。

#### 任何 shell 都可用的通用写法

```bash
AGENT_API_BASE=https://api.deepseek.com AGENT_API_KEY="$DEEPSEEK_API_KEY" \
  AGENT_MODEL=deepseek-flash AGENT_TIMEOUT=60 python cli.py
```

换其他兼容接口时，只需改 `AGENT_API_BASE`、`AGENT_MODEL` 和对应的 Key 环境变量。

### 启动报错速查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `[配置错误] missing model config`，退出码 2 | 四个 `AGENT_*` 变量不全；`.env` 不会被自动加载 | 按路线 B 设置环境变量 |
| 已填 `.env` 仍报 `[配置错误]` | 代码不读取 `.env`；且 `.env` 中的 `AGENT_API_KEY="$DEEPSEEK_API_KEY"` 是字面字符串，不会展开成密钥 | 按路线 B ① / ② / ③ 在进程里临时映射，不要把真实密钥写入 `.env` |
| `DEEPSEEK_API_KEY is not set` | 系统环境变量没有该 Key | 先在 Windows 用户/系统环境变量中配置 |
| `execvpe(/bin/bash) failed` | PowerShell 命中 WSL relay | 改用 PowerShell 方式 ① / ② 或 Git Bash 完整路径 |
| 打印 `[client] ScriptedModelClient`，发了真实提问却没反应 | 命令里带了 `--script`，脚本表没有该输入 | 真实模型请去掉 `--script` |

### 交互式 REPL 怎么用

启动后输入自然语言即可对话。`/` 开头的是程序命令，只有 `/retry` 可能再次请求模型。

| 命令 | 作用 |
| --- | --- |
| `/switch A 1` | 同时切换用户与窗口（切回时保留该窗口的历史与待办） |
| `/user A`、`/win 2` | 单独切换用户 / 窗口 |
| `/todos` | 查看当前窗口待办（程序状态，不经过模型） |
| `/retry` | 复用本窗口上一条自然语言请求的 ID，已有成功或不确定写入时只显示记录 |
| `/history` | 查看当前窗口历史的角色序列 |
| `/quit` | 退出 |

一次典型会话：

```text
A/1> 查一下商品 P100 的单价，算 3 件总价，记成采购待办
A/1> /todos
A/1> 改成 5 件呢？只算价格。
A/1> /switch A 2
A/2> 记一条写周报的待办
A/2> /quit
```

### 可调参数与 trace

| 参数 | 默认值 | 作用 |
| --- | --- | --- |
| `--max-model-calls` | 8 | 上限 A：本次请求内最多请求模型几次 |
| `--history-budget` | 20 | 上限 B：跨请求历史放进模型输入的消息条数预算 |
| `--keep-recent-turns` | 2 | 条数压缩时优先保留的近期完整轮数，受总字符预算限制 |
| `--summary-max-chars` | 3000 | 整条摘要的 content 字符上限，含标题与换行 |
| `--context-max-chars` | 24000 | 每次发送的 messages 紧凑 JSON 字符硬上限 |
| `--max-tool-content-chars` | 2000 | 单个工具结果的截断目标，极小时仍保留状态和截断说明 |
| `--tool-timeout` | 5.0 | 单次工具执行超时（秒）；写入类超时停止循环避免重复写入 |
| `--trace` | 关 | 打印本轮脱敏 trace 日志 |
| `--user` / `--win` | `A` / `1` | 启动时所在的用户与窗口 |

次数、轮数、条数和字符数均须为正整数。工具超时和环境变量 `AGENT_TIMEOUT` 均须为有限正数。
单次运行成功退出 0，请求终止退出 1，配置或脚本格式错误退出 2。`run.ps1` 传递 Python 退出码。
REPL 在单次请求失败后仍可提问，正常退出返回 0。模型若已解释除零等可恢复错误，整轮仍可为 `ok`。

真实联调用下面的命令启动。第一条用于窗口切换和压缩追问，第二条用于强制触顶。

```powershell
.\run.ps1 --trace --history-budget 4 --keep-recent-turns 1 --max-model-calls 6
.\run.ps1 --trace --max-model-calls 1
```

## 3. 演示对话（可手动复现）

```text
python cli.py --script examples/script_conversation.json
/switch A 1
查一下商品 P100 的单价，算 3 件总价，记成采购待办
/todos
/switch A 2
记一条写周报的待办
/todos
/switch B 1
列出我的待办
/todos
/switch A 1
/todos
/history
/switch A 2
列出我的待办
/todos
/quit
```

预期：`A/1` 回答"P100 单价 80 元，3 件共 240 元，已记为采购待办"，工具链
`search{query:P100} → calculator{mul,80,3} → todo{add,...}`；`A/2` 只有"写周报"；
`B/1` 待办为 `(空)`；切回 `A/1` 显示 `history=8 todos=1`。

小预算压缩 + 两类追问（"代号是什么？"、"改成 5 件呢？只算价格。"）由
`tests/test_context.py` 用刻意调小的预算离线验证，检查的是**实际构造的消息**与工具状态：

```bash
python -m unittest tests.test_context -v
```

`examples/script_conversation.json` 是按用户消息路由的脚本表，只包含上面演示对话里的
三条固定用户文本，不能用来复现任意追问；小预算下跑真实模型时不带 `--script`，
另加 `--history-budget 4 --keep-recent-turns 1` 即可。

故障与 trace 日志：

```text
python cli.py --trace --script examples/script_faults.json
算一下 12 乘 7
1 除以 0
/quit
```

第一条的 `tool` 事件 `status=ok`，第二条的 `status=error`（除零，写回模型时带 `is_error:true`）。

### 写入后触顶与显式重试

```text
python -B cli.py --script examples/script_conversation.json --max-model-calls 1 --trace
记一条写周报的待办
/todos
/retry
/todos
记一条写周报的待办
/todos
/quit
```

第一次新增后，CLI 显示“模型未完成后续回复。第1项（todo）已写入。请先查看 /todos，避免重复添加。”
状态保留 `max_model_calls`。`/retry` 只显示写入记录，模型和工具调用次数均为 0，历史不追加。
再次手输同一句话会生成新 ID，允许再次添加。三次查看列表应依次有 1、1、2 条。

程序调用可用 `runtime.run(text, history, ctx, request_id="req-1")`。同一 Runtime 按用户和窗口
分别保留最近 64 个已执行请求 ID 的输入与回执。同一 ID 绑定不同正文返回 `request_conflict`。
有成功或不确定写入时，整个请求都不会重放，包括尚未完成的后续步骤。只有只读操作或明确失败时，
`/retry` 会重新请求模型。省略 ID、旧 ID 被淘汰、重建 Runtime 或重启进程后均无重放保护。
这里按 CLI 串行处理，未实现并发互斥或跨进程幂等。

## 4. 系统设计

### 模块

| 文件 | 职责 |
| --- | --- |
| `agent/loop.py` | **核心循环**：`parse_response` 自写解析 + `AgentRuntime.run` 四步循环 |
| `agent/client.py` | `ModelClient` ABC → `HttpModelClient`（真实）/ `ScriptedModelClient`、`RoutingScriptedClient`（测试替身）/ `client_from_env` |
| `agent/tools.py` | `ToolSpec` + `ToolRegistry` + 自写 `validate_args`（type/required/enum/additionalProperties，无 eval）+ 三个工具 + 超时 |
| `agent/context.py` | 唯一入口 `build_model_input`，负责历史压缩、超长结果截断、`check_pairs` |
| `agent/session.py` | 按用户和窗口保存历史、待办及最近请求标识与正文 |
| `agent/trace.py` | `TraceLogger`：traceId、会话脱敏值、事件记录 |
| `cli.py` | REPL、窗口切换、参数与展示 |
| `tests/`、`examples/` | 离线测试与脚本替身输入 |

### 循环与协议

四步：接收用户输入 → 请求模型并解析 → 按注册表执行工具 → 把调用与结果按协议写回消息并继续，
直到模型给出最终回复、达到上限或触发终止类状态。

- 客户端只返回 `choices[0].message` 一个 dict，解析与循环统一在 `AgentRuntime`，
  所以脚本替身与真实适配器走同一条链路。
- 每次请求都带完整的三个工具 Schema（`calculator` / `search` / `todo`），
  由模型基于 Schema 自主决策；循环里**没有按工具名分发的分支**（`test_loop_has_no_tool_name_dispatch` 可验证）。
- `parse_response` 区分 `FinalAnswer` / `ToolCalls` / `InvalidResponse`；模型公开提供的
  `reasoning_content` / `reasoning` 只解析为可选 `thought`，不索取私有思维链，也不回传给模型。
- 写回：`assistant(tool_calls)` 原样保留 `id` / `function`，再按数组顺序**串行**
  执行并逐个写 `tool(tool_call_id, content)`；ID 缺失补 `tc_s{step}_{idx}`，重复判为无效响应。
  若中途触发不确定写入而停止，为同批尚未执行的调用补写 `tool` 消息（`is_error:true`、
  `ToolExecutionSkipped`、标明未执行），保证 `assistant.tool_calls` 与 `tool` 成对；
  模型响应中 `tool_calls: []` 按无调用处理，回落到 `content` 判定最终回复。
- `model_calls` 统计实际发起的尝试，客户端抛错也计一次。循环次数与历史、上下文预算独立。
  路由脚本按当前问题之后的 `assistant(tool_calls)` 批数推进，一批调用多个工具只前进一次。
- `userId` / `sessionId` / `todos` 由 `SessionStore.context()` 注入 `ToolContext`，
  三个工具的 Schema 都不含作用域参数且 `additionalProperties=false`。

### 异常处理与 trace

| 情况 | 返回给用户 | 是否继续循环 |
| --- | --- | --- |
| 未知工具 / 参数不合法 / 除零 / 只读工具超时 | `tool` 消息带 `is_error:true` 如实写回，由模型纠正后给最终答复 | 继续 |
| 模型输出损坏 | `status=invalid_response`，`answer=None` + 明确 `user_message` | 终止 |
| 模型服务 / 适配器错误 | `status=client_error` + 明确 `user_message` | 终止 |
| 达到最大模型调用次数 | `status=max_model_calls` + 明确 `user_message` | 终止 |
| 本轮必需消息超预算 | `context_limit`，提示缩短输入或拆分任务 | 终止，不发超限请求 |
| 同一请求 ID 绑定不同输入 | `request_conflict`，保留原记录 | 不执行 |
| 写入类工具超时（结果不确定） | `status=uncertain_write` + 明确 `user_message`；同批未执行调用补 `tool(is_error:true)` 保证配对 | **终止，不再请求模型**，避免自动重试重复写入 |

`answer` 只放模型最终回复，程序兜底文案放在 `RunResult.user_message`，工具失败不伪装成成功。
写入后如遇模型异常、无效响应、预算不足或触顶，保留原始状态，逐项说明已写入、失败和结果不确定。
`ToolSpec.mutating` 支持布尔值及校验参数后的判定函数。`todo.list` 超时可恢复，`todo.add` 超时
会标记 `uncertain=True` 并停止。超时线程仍可能在后台完成，请先核查列表。
每次 `run()` 生成一个 `tr_xxxxxxxx` traceId；`session` 是
`sha256(userId|sessionId)[:12]` 的 `sess:` 脱敏值。`model` / `tool` / `end` 事件记录
`step`、`call_id`、`tool_name`、`elapsed_ms`、`status`、`uncertain`；
**不记录**密钥、完整用户消息、私有推理、工具参数与结果内容、会话标识明文。

## 5. memory 的召回时机与消息放置顺序

每次 `AgentRuntime.run` 用 `prepare_history` 处理一次当前窗口的历史。循环内每次请求模型前，
`build_model_input` 按本轮剩余空间组装消息。会话保留未压缩的历史，压缩只影响模型输入。

1. 第 1 条 `system` 放程序规则。
2. 放可选的 `user` 角色 `[历史摘要]`，随后是近期完整轮次。摘要只作参考，不能改变系统规则。
3. 放当前 `user` 问题的原文。
4. 放本轮所有 `assistant(tool_calls)` 与对应的 `tool` 消息，保留调用参数、ID 与顺序。

待办以当前窗口的 `ToolContext.todos` 为准。模型需要时可调用工具查询，程序不会主动拼接整份待办。
商品查询使用本地固定数据，P100 单价 80 元。

## 6. 压缩方式

按 `len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))` 计算字符数。
消息角色、调用参数、结果、转义、截断标记和 JSON 标点均计入。工具 Schema 和请求外围字段另计。
字符数与模型 Token 数没有固定换算关系。

1. 以用户消息为轮次起点，累计扣除旧轮次的消息条数，给摘要预留一条。
   条数是软限制，优先保留近期指定轮数。规则从用户原文提取代号，从工具结果提取商品编号及单价，
   先放事实，再放较短的问答和工具摘要，同类记录从新到旧。
2. 先为系统规则、当前问题和本轮调用配对分配字符。长工具结果只缩短内容，保留状态字段、
   原长和截断提示。空间不足时继续缩减预览。若仍超限，返回 `context_limit`，不发送该步。
   首次就超限时 `model_calls=0`，已有写入仍会显示确认信息。
3. 用剩余字符从新到旧装入近期完整轮次。放不下的整轮并入摘要，按摘要和总预算双重限制截取。
   如果连摘要标题和正文都放不下，省略摘要。不会拆散调用与结果。
4. 规则摘要可能丢失措辞、次要字段和无法识别的事实。总预算越小，可供追问的历史越少。

以下对照使用 4 条历史预算、保留最近 1 轮，每轮用户和助手各 80 字。表中仅统计历史
`content`，与上面的完整 JSON 预算口径不同。

| 轮数 | 原始字符 | 修复前 | 修复后 |
| ---: | ---: | ---: | ---: |
| 10 | 1,600 | 1,740 | 1,128 |
| 100 | 16,000 | 17,220 | 3,160 |
| 1,000 | 160,000 | 172,020 | 3,160 |
| 3,000 | 480,000 | 516,020 | 3,160 |

## 7. 重启后哪些数据会丢失

会话与日志**全部在进程内存中，没有任何持久化**（无数据库、无文件落盘、无 KV 缓存）：

- 丢失：`SessionStore` 的 `dict[(userId, sessionId)] → SessionState`——所有窗口的
  **对话历史**与**待办列表**；`TraceLogger.records` / `log_lines` 的 **trace 日志**；
  重试回执、共享线程池与每次随机生成的 traceId。重启后 `/switch` 回原窗口会得到空历史、空待办。
- 不丢失（代码常量 / 文件）：`SYSTEM_PROMPT`、三个工具的 Schema 与 handler、
  `SEARCH_DATA`（P100 单价 80 元）、`ContextConfig` 默认值、`.env.example`、脚本示例与测试。
- 模型侧无状态：每次请求都全量发送 `build_model_input` 构造好的消息数组。

## 8. 已知限制与未验证项

完整历史、会话数量与 trace 仍会随使用增长。模型输入的字符上限只控制单次请求大小。
真实模型 `deepseek-flash` 的工具选择和措辞会变化。脚本故障注入与真实联调结果分别记录在
[AI Prompt 与问题解决记录](AI-Prompt与问题解决记录.md) 第五节。
