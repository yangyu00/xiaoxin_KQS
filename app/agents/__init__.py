"""多接口分支的 Agent 能力域。

分层：prompts / middleware / state 为 agent 定义，tools 与 dispatch 为执行，
gateway 复用 KQS 取数客户端，runner 负责节点内流式编排，
governance 把治理回调接入 LangChain callback 生命周期，
event_adapter 是 /ask SSE 契约的唯一翻译点。
"""
