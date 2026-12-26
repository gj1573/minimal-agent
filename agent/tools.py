"""工具注册机制 + 最小 JSON Schema 校验 + 执行记录。

注册项 = 名称 + 描述 + 参数 Schema + 执行函数；发给模型的 tools 参数由
to_model_schema() 统一生成。循环里不存在"按工具名分发"的分支。
参数校验是自己写的 Schema 子集（type / required / enum / additionalProperties），
不依赖参数校验库，也不使用 eval。

会话上下文（userId / sessionId / todos）由程序在执行前注入 ToolContext，
不出现在任何工具的 Schema 里；additionalProperties=false 会拒绝模型
试图自带作用域参数的调用。
"""
from __future__ import annotations

import concurrent.futures
import time
from dataclasses import dataclass
from typing import Any, Callable

Schema = dict[str, Any]


class ToolValidationError(ValueError):
    """参数不符合注册项声明的 JSON Schema。"""


class ToolTimeoutError(TimeoutError):
    """工具执行超出配置的时限；写入类工具此时结果不确定。"""


@dataclass(frozen=True)
class ToolContext:
    """程序注入的会话上下文；模型无法在工具参数里指定其中任何字段。"""

    user_id: str
    session_id: str
    todos: list[dict]  # 当前 (userId, sessionId) 的待办列表引用，由 SessionStore 提供


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Schema
    handler: Callable[[dict, ToolContext], Any]
    # 单一用途工具可静态设置，混合工具按已校验的实参判定。
    mutating: bool | Callable[[dict], bool] = False
    write_hint: str = "请先核查结果，避免重复写入。"

    def to_model_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class ToolExecution:
    """一次工具执行的真实记录，可用于 trace / 测试断言。"""

    call_id: str
    tool_name: str
    arguments: dict
    ok: bool
    result: Any
    elapsed_ms: float
    # uncertain=True：副作用可能已发生（写入类工具超时），禁止自动重试
    uncertain: bool = False
    # unknown_tool / validation / handler / timeout，成功时为 None
    error_kind: str | None = None
    mutating: bool = False
    write_hint: str = ""


def _check_value(key: str, value: Any, sub: Schema) -> None:
    t = sub.get("type")
    if t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolValidationError(f"{key} must be a number")
    elif t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolValidationError(f"{key} must be an integer")
    elif t == "string":
        if not isinstance(value, str):
            raise ToolValidationError(f"{key} must be a string")
    if "enum" in sub and value not in sub["enum"]:
        raise ToolValidationError(f"{key} must be one of {sub['enum']}")


def validate_args(schema: Schema, args: Any) -> dict:
    if schema.get("type") != "object" or not isinstance(args, dict):
        raise ToolValidationError("arguments must be an object")
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            raise ToolValidationError(f"missing required argument: {key}")
    if schema.get("additionalProperties") is False:
        extra = set(args) - set(props)
        if extra:
            raise ToolValidationError(f"unexpected arguments: {sorted(extra)}")
    for key, value in args.items():
        if key in props:
            _check_value(key, value, props[key])
    return args


# 延迟创建的共享线程池：只在配置了超时时用于执行 handler。
# 超时后无法终止已运行的线程，因此写入类工具的"结果不确定"必须由循环层兜底。
_POOL: concurrent.futures.ThreadPoolExecutor | None = None


def _executor() -> concurrent.futures.ThreadPoolExecutor:
    global _POOL
    if _POOL is None:
        _POOL = concurrent.futures.ThreadPoolExecutor(
            max_workers=8, thread_name_prefix="tool"
        )
    return _POOL


class ToolRegistry:
    def __init__(self, *, timeout_s: float | None = None) -> None:
        self._specs: dict[str, ToolSpec] = {}
        # None = 不启用超时（同步执行）；生产路径由 build_registry 默认开启
        self._timeout_s = timeout_s

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"tool already registered: {spec.name}")
        self._specs[spec.name] = spec

    def schemas(self) -> list[dict]:
        """每次请求都把完整 Schema 交给模型，由模型自主决策调用。"""
        return [spec.to_model_schema() for spec in self._specs.values()]

    def _invoke(self, spec: ToolSpec, arguments: dict, ctx: ToolContext):
        if self._timeout_s is None:
            return spec.handler(arguments, ctx)
        future = _executor().submit(spec.handler, arguments, ctx)
        try:
            return future.result(timeout=self._timeout_s)
        except concurrent.futures.TimeoutError as exc:
            raise ToolTimeoutError(
                f"{spec.name} exceeded {self._timeout_s}s"
            ) from exc

    def execute(self, name: str, arguments: dict, call_id: str,
                ctx: ToolContext) -> ToolExecution:
        """统一分发：按注册表查名字，无按工具名书写的分支。"""
        started = time.perf_counter()
        spec = self._specs.get(name)
        error_kind: str | None = None
        uncertain = False
        mutating = False
        if spec is None:
            outcome, ok = {"error": f"unknown tool: {name}"}, False
            error_kind = "unknown_tool"
        else:
            try:
                validate_args(spec.parameters, arguments)  # 执行前按 Schema 校验
            except ToolValidationError as exc:
                outcome, ok = {"error": f"ToolValidationError: {exc}"}, False
                error_kind = "validation"
            else:
                try:
                    mutating = spec.mutating(arguments) if callable(spec.mutating) else spec.mutating
                    outcome, ok = self._invoke(spec, arguments, ctx), True
                except ToolTimeoutError as exc:
                    # 工具失败不伪装成成功；写入类工具超时 => 副作用不确定
                    outcome, ok = {"error": f"{type(exc).__name__}: {exc}"}, False
                    error_kind = "timeout"
                    uncertain = mutating
                except Exception as exc:
                    outcome, ok = {"error": f"{type(exc).__name__}: {exc}"}, False
                    error_kind = "handler"
        elapsed = (time.perf_counter() - started) * 1000
        return ToolExecution(call_id, name, arguments, ok, outcome, elapsed,
                             uncertain=uncertain, error_kind=error_kind,
                             mutating=mutating,
                             write_hint=spec.write_hint if mutating else "")


# ---- calculator ----

CALCULATOR_SCHEMA: Schema = {
    "type": "object",
    "properties": {
        "op": {
            "type": "string",
            "enum": ["add", "sub", "mul", "div"],
            "description": "一次算术操作",
        },
        "a": {"type": "number", "description": "左操作数"},
        "b": {"type": "number", "description": "右操作数"},
    },
    "required": ["op", "a", "b"],
    "additionalProperties": False,
}


def calculator_handler(args: dict, ctx: ToolContext) -> dict:
    op, a, b = args["op"], args["a"], args["b"]
    if op == "add":
        result = a + b
    elif op == "sub":
        result = a - b
    elif op == "mul":
        result = a * b
    elif op == "div":
        if b == 0:
            raise ZeroDivisionError("division by zero")
        result = a / b
    else:  # validate_args 的 enum 已挡住，这里兜底
        raise ValueError(f"unsupported op: {op}")
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return {"result": result}


def calculator_spec() -> ToolSpec:
    return ToolSpec(
        name="calculator",
        description="对两个数值做一次有限算术运算（add/sub/mul/div），返回 result。需要计算时调用。",
        parameters=CALCULATOR_SCHEMA,
        handler=calculator_handler,
    )


# ---- search（固定 mock 数据）----

SEARCH_DATA: dict[str, dict] = {
    "P100": {"sku": "P100", "unit_price": 80, "currency": "CNY"},
}

SEARCH_SCHEMA: Schema = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "商品编号，例如 P100"},
    },
    "required": ["query"],
    "additionalProperties": False,
}


def search_handler(args: dict, ctx: ToolContext) -> dict:
    query = args["query"]
    hit = SEARCH_DATA.get(query.strip().upper())
    if hit is None:
        # 明确的空结果：found=false + result=null，不是异常、不是错误
        return {"found": False, "result": None, "message": f"未找到商品 {query}（空结果）"}
    return {"found": True, "result": dict(hit)}


def search_spec() -> ToolSpec:
    return ToolSpec(
        name="search",
        description="按商品编号查询商品资料，返回 found、result（含 unit_price 单价，单位元）。查不到返回空结果。",
        parameters=SEARCH_SCHEMA,
        handler=search_handler,
    )


# ---- todo（会话内待办）----

TODO_SCHEMA: Schema = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": ["add", "list"],
               "description": "add 新增待办；list 列出当前会话的待办"},
        "item": {"type": "string", "description": "add 时的待办内容"},
    },
    "required": ["op"],
    "additionalProperties": False,
}


def todo_handler(args: dict, ctx: ToolContext) -> dict:
    op = args["op"]
    if op == "add":
        item = args.get("item")
        if not isinstance(item, str) or not item.strip():
            raise ToolValidationError("add requires a non-empty item")
        # id 与归属完全由程序控制：来自注入的 (userId, sessionId)
        todo_id = f"todo_{ctx.user_id}_{ctx.session_id}_{len(ctx.todos) + 1}"
        ctx.todos.append({"id": todo_id, "text": item.strip()})
        return {"ok": True, "id": todo_id, "count": len(ctx.todos)}
    if op == "list":
        return {"count": len(ctx.todos), "items": [dict(t) for t in ctx.todos]}
    raise ValueError(f"unsupported op: {op}")


def todo_spec() -> ToolSpec:
    return ToolSpec(
        name="todo",
        description="管理当前会话的待办：add 新增一条（需 item），list 列出全部。不需要也不能指定用户或窗口。",
        parameters=TODO_SCHEMA,
        handler=todo_handler,
        mutating=lambda args: args["op"] == "add",
        write_hint="请先查看 /todos，避免重复添加。",
    )


def build_registry(*, timeout_s: float = 5.0) -> ToolRegistry:
    """统一注册三个工具；循环代码不感知具体工具名。默认开启工具执行超时。"""
    registry = ToolRegistry(timeout_s=timeout_s)
    registry.register(calculator_spec())
    registry.register(search_spec())
    registry.register(todo_spec())
    return registry
