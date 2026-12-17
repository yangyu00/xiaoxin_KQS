#!/usr/bin/env python3
"""手工 SSE 连通性冒烟（由 xiaoxin_KAS/scripts/sse_smoke_test.py 迁入并改指向 /ask）。

用法：
    python tests/manual/ask_agent_smoke.py --url http://127.0.0.1:23333/ask

要命中 multi_api 分支，question 需匹配一条 metadata 含「多接口」键的 QA。
由 pyproject.toml 的 norecursedirs 排除，不会被 pytest 误收集。
"""
import argparse
import json
import sys

import requests

DEFAULT_URL = "http://127.0.0.1:23333/ask"

TEST_DATA = {
    "question": "15000000000 撤单问题",
    "session_id": "smoke-001",
    "region_num": "999",
    "include_999": True,
}


def parse_sse_line(line: str) -> dict:
    if not line.startswith("data:"):
        return {"type": "UNKNOWN"}
    raw = line[len("data:"):].strip()
    if raw == "[DONE]":
        return {"type": "DONE"}
    try:
        return {"type": "DATA", "content": json.loads(raw)}
    except json.JSONDecodeError:
        return {"type": "RAW", "content": raw}


ALLOWED_TYPES = {
    "messages", "logs", "answer_chunk", "attachment_judge", "redirection", "formTable",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="融合后 /ask SSE 冒烟测试")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()

    print(f"📤 POST {args.url}")
    print(json.dumps(TEST_DATA, ensure_ascii=False, indent=2))
    print("-" * 50)

    try:
        response = requests.post(args.url, json=TEST_DATA, timeout=args.timeout, stream=True)
        if response.status_code != 200:
            print(f"❌ HTTP {response.status_code}: {response.text}")
            return 1

        collected = []
        seen_types = set()
        for line in response.iter_lines(decode_unicode=True):
            if not line:
                continue
            parsed = parse_sse_line(line)
            if parsed["type"] == "DONE":
                print("\n✅ 收到 [DONE]")
                break
            if parsed["type"] == "DATA":
                event = parsed["content"]
                etype = event.get("type")
                if etype:
                    seen_types.add(etype)
                    if etype not in ALLOWED_TYPES:
                        print(f"\n⚠️ 出现契约外事件类型: {etype}")
                content = event.get("content")
                if content:
                    print(str(content), end="", flush=True)
                    collected.append(str(content))
                else:
                    print(f"\n[{etype}] {json.dumps(event, ensure_ascii=False)}")
        print(f"\n✅ 流式结束，累计文本 {len(''.join(collected))} 字符")
        print(f"事件类型集合: {sorted(seen_types)} / 契约允许: {sorted(ALLOWED_TYPES)}")
        return 0
    except requests.exceptions.ConnectionError:
        print(f"❌ 无法连接 {args.url}，请先启动服务")
    except requests.exceptions.Timeout:
        print("⏰ 请求超时")
    except KeyboardInterrupt:
        print("\n👋 用户中断")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"🚨 未知错误: {exc}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
