# -*- coding: utf-8 -*-
"""Agent Chat Database CLI & stdio MCP Server (`tools/chat_db_mcp.py`).

Usage as CLI:
  python tools/chat_db_mcp.py sync
  python tools/chat_db_mcp.py chats --query "项目" --platform all
  python tools/chat_db_mcp.py messages --peer "10001" --platform qq --limit 100
  python tools/chat_db_mcp.py search --query "答辩" --date-from 2026-11-01
  python tools/chat_db_mcp.py around --conv-id "qq:10001:private:u_1" --ts 1700000500 --window 15
  python tools/chat_db_mcp.py stats

Usage as MCP Server (stdio JSON-RPC 2.0):
  python tools/chat_db_mcp.py mcp
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _has_wechat_deps() -> bool:
    try:
        import cryptography  # noqa: F401
        import zstandard  # noqa: F401
        return True
    except ImportError:
        return False


def _maybe_reexec_for_wechat() -> None:
    if os.environ.get("AI_HELP_CHAT_REEXEC") == "1" or _has_wechat_deps():
        return
    home = Path.home()
    candidates = [
        os.environ.get("AI_HELP_CHAT_PYTHON", ""),
        str(ROOT / ".venv/Scripts/python.exe"),
        str(home / "Apps/AI-Help-Chat/.venv/Scripts/python.exe"),
    ]
    cur = Path(sys.executable).resolve()
    for raw in candidates:
        if not raw:
            continue
        cand = Path(raw)
        if not cand.is_file() or cand.resolve() == cur:
            continue
        env = {**os.environ, "AI_HELP_CHAT_REEXEC": "1"}
        rc = subprocess.run([str(cand), "-B", "-X", "utf8", str(Path(__file__).resolve()), *sys.argv[1:]], env=env).returncode
        raise SystemExit(rc)

from core.chat_db import AgentChatDB  # noqa: E402

MCP_TOOLS = [
    {
        "name": "chat_sync_index",
        "description": "Incrementally sync local QQ Archive and WeChat Moect history into the unified SQLite+FTS5 chat database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["all", "qq", "wechat"], "default": "all"},
                "max_wechat_convs": {"type": "integer", "description": "Max recent WeChat conversations to sync (default 25)."},
                "wechat_peers": {"type": "array", "items": {"type": "string"}, "description": "Optional specific WeChat peers to sync."},
                "qq_peers": {"type": "array", "items": {"type": "string"}, "description": "Optional specific QQ peers or UINs to live-sync."},
            },
        },
    },
    {
        "name": "chat_list_conversations",
        "description": "List or search QQ and WeChat conversations by contact remark, nickname, group title, or ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional name/remark/ID substring filter."},
                "platform": {"type": "string", "enum": ["all", "qq", "wechat"], "default": "all"},
                "kind": {"type": "string", "enum": ["all", "private", "group"], "default": "all"},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "chat_get_messages",
        "description": "Read chronological chat history for a conversation (supports up to 1000 messages and Beijing date ranges).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conv_id": {"type": "string", "description": "Conversation ID from chat_list_conversations."},
                "platform": {"type": "string", "enum": ["qq", "wechat"]},
                "peer": {"type": "string", "description": "Peer ID if conv_id is omitted."},
                "kind": {"type": "string", "enum": ["private", "group"]},
                "query": {"type": "string", "description": "Optional keyword filter inside this conversation."},
                "date_from": {"type": "string", "description": "YYYY-MM-DD or 'today' (Beijing time)."},
                "date_to": {"type": "string", "description": "YYYY-MM-DD or 'today' (Beijing time)."},
                "before_ts": {"type": "integer", "description": "Unix timestamp upper bound for pagination."},
                "limit": {"type": "integer", "default": 100},
            },
        },
    },
    {
        "name": "chat_search_messages",
        "description": "Full-text search (FTS5 trigram + Chinese substring) across all or selected QQ/WeChat conversations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keyword or phrase to search for."},
                "platform": {"type": "string", "enum": ["all", "qq", "wechat"], "default": "all"},
                "conv_id": {"type": "string", "description": "Optional conv_id to restrict search to one chat."},
                "date_from": {"type": "string", "description": "YYYY-MM-DD or 'today'."},
                "date_to": {"type": "string", "description": "YYYY-MM-DD or 'today'."},
                "limit": {"type": "integer", "default": 30},
            },
            "required": ["query"],
        },
    },
    {
        "name": "chat_get_context_around",
        "description": "Read surrounding messages before and after a specific message timestamp in a conversation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conv_id": {"type": "string"},
                "center_ts": {"type": "integer"},
                "window": {"type": "integer", "default": 10},
            },
            "required": ["conv_id", "center_ts"],
        },
    },
]


def dispatch_tool(db: AgentChatDB, name: str, arguments: dict) -> dict:
    args = arguments or {}
    if name == "chat_sync_index":
        return db.sync_all(
            max_wechat_convs=int(args.get("max_wechat_convs", 25)),
            platform=str(args.get("platform", "all")),
            wechat_peers=args.get("wechat_peers"),
            qq_peers=args.get("qq_peers"),
            sync_live=bool(args.get("qq_peers")),
        )
    if name == "chat_list_conversations":
        return {
            "conversations": db.list_conversations(
                args.get("query", ""),
                platform=args.get("platform", "all"),
                kind=args.get("kind", "all"),
                limit=int(args.get("limit", 30)),
            )
        }
    if name == "chat_get_messages":
        return db.get_messages(
            args.get("conv_id"),
            platform=args.get("platform"),
            peer=args.get("peer"),
            kind=args.get("kind"),
            query=args.get("query", ""),
            date_from=args.get("date_from"),
            date_to=args.get("date_to"),
            before_ts=args.get("before_ts"),
            limit=int(args.get("limit", 100)),
        )
    if name == "chat_search_messages":
        return {
            "matches": db.search_messages(
                args["query"],
                platform=args.get("platform", "all"),
                conv_id=args.get("conv_id"),
                date_from=args.get("date_from"),
                date_to=args.get("date_to"),
                limit=int(args.get("limit", 30)),
            )
        }
    if name == "chat_get_context_around":
        return {
            "messages": db.get_context_around(
                args["conv_id"],
                int(args["center_ts"]),
                window=int(args.get("window", 10)),
            )
        }
    raise ValueError(f"Unknown tool: {name}")


def handle_mcp_request(db: AgentChatDB, req: dict) -> dict | None:
    method = req.get("method")
    req_id = req.get("id")
    if method == "notifications/initialized" or req_id is None:
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-help-chat-db", "version": "0.2.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        params = req.get("params") or {}
        try:
            payload = dispatch_tool(db, str(params.get("name") or ""), params.get("arguments") or {})
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_mcp_stdio(db_path: str | None = None) -> None:
    with closing(AgentChatDB(db_path)) as db:
        stdin = sys.stdin.buffer
        stdout = sys.stdout.buffer
        while True:
            line = stdin.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            framed = False
            if stripped.lower().startswith(b"content-length:"):
                framed = True
                length = int(stripped.split(b":", 1)[1].strip())
                while True:
                    hdr_line = stdin.readline()
                    if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                        break
                raw = stdin.read(length)
            else:
                raw = stripped
            try:
                req = json.loads(raw.decode("utf-8"))
            except ValueError:
                continue
            resp = handle_mcp_request(db, req)
            if resp is None:
                continue
            encoded = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            if framed:
                stdout.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
            else:
                stdout.write(encoded + b"\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI-Help-Chat unified SQLite+FTS5 database CLI & MCP server")
    parser.add_argument("--db", help="Optional path to agent_chat_index.sqlite3")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="Sync QQ Archive & WeChat Moect into unified index")
    p_sync.add_argument("--platform", choices=["all", "qq", "wechat"], default="all")
    p_sync.add_argument("--max-wechat-convs", type=int, default=25)
    p_sync.add_argument("--wechat-peer", action="append", dest="wechat_peers", help="Specific WeChat peer(s) to sync")
    p_sync.add_argument("--qq-peer", action="append", dest="qq_peers", help="Specific QQ peer(s) or UIN(s) to live-sync")

    p_chats = sub.add_parser("chats", help="List or search indexed conversations")
    p_chats.add_argument("--query", default="")
    p_chats.add_argument("--platform", choices=["all", "qq", "wechat"], default="all")
    p_chats.add_argument("--kind", choices=["all", "private", "group"], default="all")
    p_chats.add_argument("--limit", type=int, default=30)

    p_msgs = sub.add_parser("messages", help="Read chronological messages for a conversation")
    p_msgs.add_argument("--conv-id")
    p_msgs.add_argument("--platform", choices=["qq", "wechat"])
    p_msgs.add_argument("--peer")
    p_msgs.add_argument("--kind", choices=["private", "group"])
    p_msgs.add_argument("--query", default="")
    p_msgs.add_argument("--date-from")
    p_msgs.add_argument("--date-to")
    p_msgs.add_argument("--before-ts", type=int)
    p_msgs.add_argument("--limit", type=int, default=100)

    p_search = sub.add_parser("search", help="Full-text search across indexed messages")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--platform", choices=["all", "qq", "wechat"], default="all")
    p_search.add_argument("--conv-id")
    p_search.add_argument("--date-from")
    p_search.add_argument("--date-to")
    p_search.add_argument("--limit", type=int, default=30)

    p_around = sub.add_parser("around", help="Get surrounding messages around a timestamp")
    p_around.add_argument("--conv-id", required=True)
    p_around.add_argument("--ts", type=int, required=True)
    p_around.add_argument("--window", type=int, default=10)

    sub.add_parser("stats", help="Show index statistics")
    sub.add_parser("mcp", help="Run stdio MCP server")

    args = parser.parse_args(argv)
    if args.cmd == "mcp":
        _maybe_reexec_for_wechat()
        serve_mcp_stdio(args.db)
        return 0

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.cmd == "sync" and args.platform in ("all", "wechat") and (args.max_wechat_convs > 0 or args.wechat_peers):
        _maybe_reexec_for_wechat()

    with closing(AgentChatDB(args.db)) as db:
        if args.cmd == "sync":
            out = db.sync_all(
                max_wechat_convs=args.max_wechat_convs,
                platform=args.platform,
                wechat_peers=args.wechat_peers,
                qq_peers=args.qq_peers,
                sync_live=bool(args.qq_peers),
            )
        elif args.cmd == "chats":
            out = {"conversations": db.list_conversations(args.query, platform=args.platform, kind=args.kind, limit=args.limit)}
        elif args.cmd == "messages":
            out = db.get_messages(
                args.conv_id, platform=args.platform, peer=args.peer, kind=args.kind,
                query=args.query, date_from=args.date_from, date_to=args.date_to,
                before_ts=args.before_ts, limit=args.limit,
            )
        elif args.cmd == "search":
            out = {"matches": db.search_messages(args.query, platform=args.platform, conv_id=args.conv_id, date_from=args.date_from, date_to=args.date_to, limit=args.limit)}
        elif args.cmd == "around":
            out = {"messages": db.get_context_around(args.conv_id, args.ts, window=args.window)}
        else:
            out = db.stats()
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
