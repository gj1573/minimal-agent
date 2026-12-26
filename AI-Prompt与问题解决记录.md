# AI Prompt 与问题解决记录

只记录本次开发对话（含后续缺陷修复与复核会话）里**实际发送过的提示词**和
**真实遇到的问题 / 测试输出**；没有记录的内容留空，不补充推测。
提交前已去掉密钥与敏感数据（密钥从未写入文件）。

## 一、实际使用的提示词（按发送顺序）

第 1～6 条逐条取自《第一题-Agent开发提示词模板.md》的第 1～6 节，原文可在该文件核对，
此处不重复粘贴，仅标注发送顺序与对应环节：

| 顺序 | 提示词出处 | 环节 |
| --- | --- | --- |
| 1 | 模板第 1 条（先把题目拆成验收用例） | 只做设计，不改文件 |
| 2 | 模板第 2 条（先跑通模型与工具之间的循环） | 最小路径 + 两个离线测试 |
| 3 | 模板第 3 条（补全三个工具，验证会话隔离） | search/todo + 窗口隔离 |
| 4 | 模板第 4 条（用两类追问检验记忆和压缩） | 集中构造输入 + 压缩 |
| 5 | 模板第 5 条（用故障场景检查异常处理和日志） | 失败测试 → 最小修复 + trace |
| 6 | 模板第 6 条（按原题做提交前检查） | 本轮评审与 README |

模板之外实际发送过的一条提示词原文：

```text
接下来可以进行真实模型联调
```

后续会话（缺陷修复、真实模型联调与整体检查）实际发送过的提示词原文，按发送顺序：

| 顺序 | 提示词原文 | 环节 |
| --- | --- | --- |
| 7 | `根据AI-Prompt与问题解决记录.md的未修缺陷，给出修复方案` | 只出 D1/D2 修复方案，不改代码 |
| 8 | `可以，按这个方案直接改并验证` | 落地修复 + 回归测试 + 文档同步 |
| 9 | `现在真实模型联调` | 真实模型回归 + D1/D2 定向探针 |
| 10 | `整体检查一下` | 提交前全量复核（功能 / 测试 / 密钥 / 提交物） |
| 11 | `补上 .workbuddy/ 并补录本次会话的提示词` | 补齐 `.gitignore` 与本记录 |
| 12 | 见第五节的实际提示词 | 按修复任务书完成 P0、P1、P2，回归并复测真实模型 |

## 二、开发记录表

按模板末尾空表的列填写；空白处表示没有可核查的记录。

| 实际使用的提示词 | 复现输入与现象 | 定位依据 | 我的取舍及修改 | 验证命令与实际结果 | 遗留问题 |
| --- | --- | --- | --- | --- | --- |
| 模板第 1 条 | 环境检查：Python 3.13.14；本机未装 pytest / pydantic / jsonschema / openai / requests；Node 22、JDK 21、Ollama CLI 存在但服务未启动 | `python --version`、`python -m pip list`、`node --version` 等实际输出 | 选 Python 3.13 + 仅标准库（unittest / urllib.request），自写最小 JSON Schema 子集校验、禁 eval、不用 Agent 框架或执行器 | 环境自检后无需安装；第 2 步 `python -m unittest discover -s tests -v` → 7 tests OK | |
| 模板第 2 条 | 要求"第二轮模型输入必须实际包含匹配 ID 的结果 84，不要只断言预设的最终文本" | `ScriptedModelClient.calls` 记录每次实际收到的 `messages` / `tools`；核心循环在 `agent/loop.py` | 客户端只返回 `choices[0].message`，解析与循环统一在 `AgentRuntime`；`assistant(tool_calls)` + `tool(tool_call_id)` 成对写回；ID 缺失补 `tc_s{step}_{idx}`、重复判无效 | `python -m unittest discover -s tests -v` → 7 tests OK；`python cli.py --script examples/script_12x7.json "算一下 12 乘 7"` → 12 × 7 = 84（model_calls=2, tool_executions=1） | 当时真实模型未联调 |
| 模板第 3 条 | 交错 A/1、A/2、B/1；切回 A/1 要保留历史与 240 元待办，A/2 只见"写周报"，各次模型输入不串窗口 | `(userId, sessionId)` 同时作 history 与 todos 的键；Schema 均 `additionalProperties=false` | `ToolContext` 由 `SessionStore.context()` 注入；新增 `RoutingScriptedClient` 按用户消息路由且不读会话标识 | `python -m unittest discover -s tests -v` → 13 tests OK；CLI 管道演示切回 `A/1` 显示 `history=8 todos=1` | |
| 「接下来可以进行真实模型联调」 | 旧教程中的 `deepseek-chat` 已不是当前模型 ID；真实响应有时带 `reasoning_content` | 官方文档检索（`api-docs.deepseek.com`）+ 最小探针请求 | 用 `AGENT_API_BASE=https://api.deepseek.com`、`AGENT_MODEL=deepseek-flash`；命令里只引用 `AGENT_API_KEY="$DEEPSEEK_API_KEY"`，不读值、不打印、不落盘 | 探针接受三个 Schema 并自主选 `calculator{mul,12,7}`；四轮跨窗口对话符合推演（追问 5 件 → 400 元且未重复新增待办）；确认 Chat Completion 下不回传 `reasoning_content` 也不报错 | |
| 模板第 4 条 | 小预算压缩后"代号是什么？"→青柠；"改成 5 件呢？只算价格。"→400 元且待办数不变；另一窗口无"青柠"/P100 | `build_model_input` 唯一入口；摘要把工具调用与结果成对写成一行，保留 `P100` / `unit_price:80` | 两个上限分离；摘要作 `role=user` 历史数据、不升为 system；软预算不切配对；单个超长工具结果只截内容 | `python -m unittest discover -s tests -v` → 19 tests OK；真实模型 `--history-budget 4 --keep-recent-turns 1` 两类追问正确 | 语义级（模型）摘要未做，题目不要求 |
| 模板第 5 条 | 先写失败测试：`Ran 28 tests ... FAILED (errors=10)`；修复后仍有 1 个 FAIL：`'ToolTimeout' not found in 'TimeoutError: calculator exceeded 0.02s; outcome uncertain'` | 10 个错误栈分别指向 `ToolExecution` 缺 `error_kind`、`RunResult` 缺 `user_message`/`trace_id`、`ToolRegistry` 不接受 `timeout_s`、`agent.trace` 不存在 | 共享 `ThreadPoolExecutor` + `future.result(timeout=)`；自定义 `ToolTimeoutError`；`ToolSpec.mutating` → `uncertain` → 停止循环不重试；失败写回 `is_error:true`；`TraceLogger` 只记脱敏元数据 | `python -m unittest discover -s tests -v` → `Ran 30 tests OK`；CLI `--trace` 输出成功/失败日志；达上限 3 次后同会话下一条 `status=ok` | 超时线程无法 kill，写入类超时后台线程可能稍后才完成（已在 README 说明） |
| 模板第 6 条 | 评审复现：同响应多调用中途 `uncertain` 终止时 `check_pairs` 报 `at 1: expected ['c1','c2'], got ['c1']`；`{"content":"答案是 84","tool_calls":[]}` 被 `parse_response` 判为 `InvalidResponse` | 复现探针的 `check_pairs()` 与 `parse_response()` 输出；位置见本文件第三节 | 本轮要求不自行扩展架构，**只报告未修**；另修正 README 中一条会误导的小预算离线命令 | README 内全部离线命令实跑通过；`python -m unittest discover -s tests -v` → `Ran 30 tests OK` | 当时 D1、D2 两个缺陷未修；已按第三节修复结果补齐 |
| 7（修复方案） | D1 复现 `check_pairs` 报 `expected ['c1','c2'], got ['c1']`；D2 复现 `InvalidResponse("tool_calls is empty or not a list")` | `agent/loop.py:102-105`、`253-284`；`agent/context.py::check_pairs` | 给出只改 `agent/loop.py` 的方案：D1 在 `uncertain` 分支为剩余调用补 `tool(is_error:true)` 而不截断 `assistant(tool_calls)`；D2 让 `None`/`[]` 回落到 `content`；附 2 个回归用例与文档更新计划 | 复现探针实测上述输出；本轮只出方案，未改代码 | 待用户确认后落地 |
| 8（直接改并验证） | 新增回归测试首跑 `Ran 32 tests ... FAILED (failures=1)`：`test_uncertain_write_completes_tool_pair_for_remaining_calls` 中 `second.status` 得 `ok` 而非 `client_error` | 断言失败栈 `tests/test_faults.py:219`；脚本里多留了一条 `final("不应到达这里")` | 删除多余的脚本响应，使第二条请求确实走脚本耗尽；两处修复按方案落地，README 第 4 节与本记录第三节同步 | `python -m unittest discover -s tests -v` → `Ran 32 tests OK`；D1 探针 `status=uncertain_write / check_pairs=[]`，D2 探针 `FinalAnswer(text='答案是 84')`；README 三个离线演示实跑一致 | |
| 9（真实模型联调） | 修复后需在真实接口上回归原有功能与 D1/D2 边界 | `bash run.sh` 临时映射 `DEEPSEEK_API_KEY` → `AGENT_API_KEY`，不读值/打印/落盘 | 用客户端包装层注入 `tool_calls: []` 与追加 `calculator` 调用，真实请求与循环不变 | `bash run.sh` 12×7=84；A/1 三级链 240 元、跨窗口隔离、5 件 400 元；`--history-budget 4 --keep-recent-turns 1`「青柠」与 400 元；除零 trace 脱敏；D2 探针 `status=ok / check_pairs=[]`；D1 探针 `status=uncertain_write / model_calls=1 / todos=1 / check_pairs=[]` | 详见第四节 |
| 10（整体检查） | 逐项核对原题、代码、测试、文档与提交卫生 | `2026年后端(Agent方向)开发笔试题.md`、源码与测试、`find` 文件清单、密钥扫描 | 未改生产代码；列出提交前非代码事项（无 `.git` 仓库、架构设计题未作答、`.gitignore` 未忽略 `.workbuddy/`、历史记录未含后续会话提示词） | `Ran 32 tests OK`；`compileall` OK；注入 `check_pairs` 扫描 93 次模型输入 0 错；`sk-` 扫描仅命中 `tests/test_trace.py:16` 假哨兵，真实密钥值未出现在交付文件；`.env` 的 `AGENT_API_KEY=` 为空且已忽略 | `.gitignore` 与本记录的补录见第 11 条；无 `.git` 仓库、架构设计题未作答仍待处理 |
| 11（补录） | 复核发现 `.gitignore` 未忽略 `.workbuddy/`，且记录表未含本次后续会话提示词 | `.gitignore` 实际内容与文件清单；本文件第一节 | `.gitignore` 末尾新增 `.workbuddy/`；第一节按原文补录第 7～11 条提示词，第二节补对应真实执行记录 | `python -m unittest discover -s tests -v` → `Ran 32 tests OK`；`.gitignore` 末尾含 `.workbuddy/` | 无 `.git` 仓库、架构设计题未作答 |

## 三、提交前检查发现的缺陷与后续修复

评审时发现的未修缺陷（评审当轮只报告，未改代码）：

| 编号 | 文件位置 | 复现输入 | 预期 | 实际 |
| --- | --- | --- | --- | --- |
| D1 | `agent/loop.py` 中 `for call in decision.calls` 内 `if execution.uncertain: return`；`assistant(tool_calls)` 在循环外一次性写回 | 一个响应含 `[c1=todo.add(慢/超时, mutating), c2=calculator]`，`ToolRegistry(timeout_s=0.02)` | `status=uncertain_write` 且 `assistant(tool_calls)` 与 `tool` 结果成对（`check_pairs=[]`） | 只写回 `tool(c1)`，缺 `tool(c2)`；`check_pairs` 报 `expected ['c1','c2'], got ['c1']`，下一条请求的模型输入同样带孤立 `tool_calls`，真实接口通常返回 400 |
| D2 | `agent/loop.py::parse_response` 中 `if not isinstance(raw_calls, list) or not raw_calls: return InvalidResponse(...)` | `{"role":"assistant","content":"答案是 84","tool_calls":[]}` | `FinalAnswer("答案是 84")`，正常返回 | `InvalidResponse("tool_calls is empty or not a list")`，`run()` 得 `status=invalid_response`、`answer=None`，正常回答被当作损坏输出终止 |

### 修复结果（后续实际修改与验证）

| 编号 | 修改 | 新增回归测试 | 验证命令与实际结果 |
| --- | --- | --- | --- |
| D1 | `agent/loop.py::run` 的 `uncertain` 分支：为 `decision.calls[idx+1:]` 逐个补写 `tool` 消息（`is_error:true`、`ToolExecutionSkipped`、标明未执行），不执行剩余调用、不再请求模型；`assistant(tool_calls)` 保持原样写回 | `tests/test_faults.py::TestToolTimeout.test_uncertain_write_completes_tool_pair_for_remaining_calls`（含历史持久化后下一条请求的模型输入配对检查） | 复现探针：`status=uncertain_write`、`executions=[('c1','timeout',True)]`、`check_pairs=[]`；`python -m unittest discover -s tests -v` → `Ran 32 tests OK` |
| D2 | `agent/loop.py::parse_response`：`tool_calls` 非列表仍判无效，`None` / `[]` 均回落到 `content` 判定最终回复 | `tests/test_loop.py::TestParsingAndLoopProtocols.test_empty_tool_calls_list_falls_back_to_content`（含空数组无内容、非列表仍无效） | 复现探针：`FinalAnswer(text='答案是 84', thought=None)`；`python -m unittest discover -s tests -v` → `Ran 32 tests OK` |

README 第 4 节「循环与协议」「异常处理与 trace」同步补充了上述两条行为；README 第 2 节离线演示（`script_12x7.json`、`script_conversation.json`）重跑结果与文档一致。

## 四、真实模型联调覆盖与仅脚本模型覆盖

**真实模型联调过**（`deepseek-flash`，密钥仅经环境变量临时传入）：Schema 驱动的工具选择、
工具结果按 ID 交还模型、`search → calculator → todo` 三级依赖链、跨窗口隔离、
带工具的追问与指代消解（5 件 → 400 元且待办不变）、小预算压缩后的两类追问
（`--history-budget 4 --keep-recent-turns 1` →「青柠」与「5 件共 400 元」）、
思考模式 `reasoning_content` 响应、单轮 12×7 冒烟、除零故障与脱敏 trace。

修复 D1/D2 后再次真实模型联调（用客户端包装层注入协议边界，真实请求与循环不变）：
- D2：真实最终回复注入 `tool_calls: []` → `status=ok`、`model_calls=1`、`tool_executions=0`、
  `check_pairs=[]`，正常返回助手介绍；
- D1：真实模型选出 `todo.add` 时补一个 `calculator` 调用并使 `todo` 慢写入超时
  → `status=uncertain_write`、`model_calls=1`、`todos=1`、`check_pairs=[]`，
  补写的 `tool` 消息为 `{"is_error": true, "error": "ToolExecutionSkipped", "detail": "同批前置写入结果不确定，本次请求已停止；该调用未执行。"}`。

**仅由脚本模型 / 离线测试验证**：未知工具 / 参数不合法 / 损坏输出 / 工具超时（只读）/
达上限故障、不确定的写入不重试、脱敏 trace 日志、同一响应多调用的顺序、
参数校验与作用域注入、search miss、无按工具名分发、超长工具结果截断、
压缩前后消息结构与 `check_pairs`、两上限独立性。

## 五、2026-12-26 修复任务书执行记录

### 第 12 条提示词

```text
请完整阅读项目根目录下的《第一题-Agent修复任务书与真实模型验收记录.md》
以及原始笔试题。

严格按照任务书的优先级执行修复，直接修改项目代码。

要求：
1. 先复现问题，再编写回归测试，最后修复。
2. 保留现有架构和功能，避免过度设计。
3. 每完成一个阶段都运行相关测试。
4. 全部修改完成后运行全量测试和真实模型联调。
5. 更新 README 和 AI Prompt 与问题解决记录。
6. 不要泄露 API Key，不要自行提交 Git。
7. 最后按照任务书中的验收表汇报结果。

请持续执行直到所有必修项完成，不要只给我修改方案。
```

### 离线复现、故障注入与回归

基线 `9264e96`，Windows、Python 3.13.13。原有 32 个测试全通过。
以下各阶段先运行复现输入，再让新增测试在修复前失败，最后修改并运行相关测试。

| 阶段 | 实际失败 | 修改与验证结果 |
| --- | --- | --- |
| P0 写入反馈 | 脚本限制一步时已新增却提示重试，同句再输出现两个 ID。单条 add 脚本耗尽后也提示重试。新测试报 4 个断言失败、3 个错误 | 按工具元数据汇总结果，按窗口和请求 ID 保存回执。触顶、脚本耗尽、响应损坏均保留终止状态。成功、失败、超时混合批次重放不再执行。重试、故障、会话共 20 项通过 |
| P1 输入预算 | 10、100、1,000、3,000 轮压缩后历史 content 为 1,740、17,220、172,020、516,020 字符。30,000 字的用户输入仍请求模型 1 次 | 按完整轮次准备历史，摘要上限 3,000，messages 紧凑 JSON 上限 24,000。四档降为 1,128、3,160、3,160、3,160。超长问题请求 0 次。预算、上下文和重试共 17 项通过 |
| P1 读写超时 | 慢处理函数延迟 0.05 秒，超时 0.01 秒。list 和 add 均返回 uncertain_write，成功查询也误报写入 | 校验实参后区分操作。list 报错后模型继续，调用共 2 次。add 调用 1 次并终止。故障、重试和会话共 23 项通过 |
| P2 异常与 CLI | 首次和第二次客户端异常分别少计 1 次。无匹配脚本退出 0，零步数抛出 Traceback，PowerShell 仍退出 0。双工具脚本跳过答案，孤立结果未报错，5,000 位整数触发 ValueError | 按实际尝试计数，启动前验证配置，传递退出码。按调用批数推进脚本，检查孤立结果，参数解析异常返回 invalid_response。异常、循环、故障、预算共 34 项通过 |
| 预算复查 | 旧摘要已满且近期轮次超长时，“松竹”未进入摘要。新增回归断言失败 | 先合并新旧事实再保留问答，较新的“松竹”位于“云杉”之前。相关 18 项通过 |

`python -B -m unittest discover -s tests -v` 运行 55 项全部通过。README 三个离线演示加
`--trace` 均退出 0。乘法为 84，切回 A/1 显示 `history=8 todos=1`，除零工具事件为
`status=error`，模型说明错误后整轮为 `ok`。

### 真实模型联调

PowerShell 使用 `run.ps1` 和项目的 `HttpModelClient` 调用 `deepseek-flash`，未带
`--script`，未注入故障。商品查询沿用本地 mock。A、B 分别以
`.\run.ps1 --trace --history-budget 4 --keep-recent-turns 1 --max-model-calls 6`
运行任务书中对应输入，每组内切换窗口保持同一进程。C 使用 `.\run.ps1 --trace --max-model-calls 1`。

| 场景 | 模型请求 / 工具执行 | trace、回复和实际列表 |
| --- | ---: | --- |
| A | 14 / 7 | A/1 按 search、calculator、todo 顺序新增 3 件 240 元。切回后仅调用 calculator 得 400 元，原待办仍 1 条，召回“青柠”。A/2 仅写周报，B/1 为空 |
| B | 20 / 9 | T/1 自主调用三个工具，插入两轮对话后同批查询、计算得 400 元，仍只有原 240 元待办。C/1 纯对话召回“海棠”。M/1 查 Z999 未命中，列表为空。D/1 实际触发 calculator 除零错误，下一轮得到 12 |
| C | 2 / 2 | “记一条写周报的待办”触顶后显示已写入。`/retry` 为 0 次模型、0 次工具，仍有 1 条。再输入“请再添加一条同名的写周报待办，保留原有的那条。”后出现两个不同 ID |

三组共 36 次模型请求、18 次工具执行，三个 REPL 均正常退出。模型输入长度、配对、
超时后台线程及损坏响应由离线测试验证。此次真实联调没有模拟这些故障。
