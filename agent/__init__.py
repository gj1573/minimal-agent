"""最小可用 Agent：核心 Runtime 自行实现，不依赖任何 Agent 执行器/框架。

模块分层：
    client.py  模型客户端（可替换）：只负责按接口协议取回一条 assistant message
    tools.py   工具注册机制、最小 Schema 校验、工具执行
    loop.py    自写的四步核心循环 + 模型响应解析（Runtime 本体）
"""
