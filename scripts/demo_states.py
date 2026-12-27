"""CLI helper to test Gemini Desktop Pet states & multi-session priority.

Examples:
    python scripts/demo_states.py cycle
    python scripts/demo_states.py working "正在重构 server.py…" --title "demo-app"
    python scripts/demo_states.py waiting "允许执行 pytest 吗？" --session s2
    python scripts/demo_states.py clear
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request

DEFAULT_PORT = 47621


def post(port: int, path: str, body: dict) -> dict:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Send test states to Gemini Desktop Pet")
    parser.add_argument("state", help="idle|thinking|working|waiting|completed|error|sleeping|clear|cycle")
    parser.add_argument("message", nargs="?", default="", help="Optional bubble message")
    parser.add_argument("--title", default="Gemini CLI", help="Session title")
    parser.add_argument("--session", default="demo", help="Session ID for multi-task priority testing")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Pet HTTP port")
    args = parser.parse_args()

    if args.state == "clear":
        print(post(args.port, "/clear", {}))
        return 0

    if args.state == "cycle":
        sequence = [
            ("thinking", "正在分析需求与代码结构…", 2.8),
            ("working", "执行工具: 修改 main.py", 3.0),
            ("waiting", "需要确认：是否运行 npm test？", 3.2),
            ("error", "工具执行失败：SyntaxError", 3.0),
            ("completed", "全部测试通过，任务完成！", 3.2),
            ("sleeping", "暂时没有任务，打个小盹…", 2.8),
            ("idle", "", 0.0),
        ]
        for st, msg, wait_s in sequence:
            res = post(args.port, "/state", {"state": st, "message": msg, "title": "演示任务", "session_id": "cycle", "source": "demo"})
            print(f"-> {st}: {res}")
            if wait_s > 0:
                time.sleep(wait_s)
        post(args.port, "/clear", {"session_id": "cycle"})
        return 0

    res = post(
        args.port,
        "/state",
        {
            "state": args.state,
            "message": args.message,
            "title": args.title,
            "session_id": args.session,
        },
    )
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
