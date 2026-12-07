"""Read local AI-Help-Chat conversations; stdout is JSON."""
import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

PROJECT = Path(__file__).resolve().parents[4]
CN = timezone(timedelta(hours=8))


def iso(ts):
    return datetime.fromtimestamp(ts, CN).isoformat() if ts else None


def day_bounds(value):
    if value is None:
        return None
    day = datetime.now(CN).date() if value == "today" else date.fromisoformat(value)
    start = datetime.combine(day, time.min, CN)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def chat_rows(rows, name, limit):
    matches = []
    for row in rows:
        if name.casefold() in " ".join(str(row.get(k) or "") for k in
                                       ("display_name", "remark", "nickname", "peer", "peer_uin")).casefold():
            matches.append(dict(peer=row["peer"], kind=row["kind"], name=row["display_name"],
                                last_message=iso(row["last_ts"])))
            if len(matches) >= limit:
                break
    return matches


def qq(args, bounds):
    bundled = PROJECT / "services/qq_chat_archive/config.json"
    default = bundled if bundled.is_file() else Path.home() / "Apps/QQ-Chat-Archive/config.json"
    cfg = Path(os.environ.get("AI_HELP_CHAT_QQ_ARCHIVE_CONFIG") or default)
    account = str(json.loads(cfg.read_text("utf-8-sig")).get("account") or "").strip()
    if not account.isascii() or not account.isdecimal():
        raise ValueError("请先配置本机归档主号")
    uri = (cfg.parent / "data/archive.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        result = {"source": "QQ 本机归档"}
        if args.action == "chats":
            rows = db.execute("""SELECT c.peer,c.peer_uin,c.kind,c.last_ts,p.remark,p.nickname,
                coalesce(nullif(c.title,''),nullif(p.remark,''),nullif(p.nickname,''),c.peer_uin) display_name
                FROM conversations c LEFT JOIN contacts p ON p.uid=c.peer
                WHERE c.account=? ORDER BY c.last_ts DESC""", (account,))
            result["chats"] = chat_rows(map(dict, rows), args.name, args.limit)
        else:
            sql = """SELECT m.ts,m.id,coalesce(nullif(m.sender_name,''),nullif(p.remark,''),
                nullif(p.nickname,''),m.sender_uin) sender,
                CASE WHEN m.revoked THEN '[已撤回]' ELSE m.text END body
                FROM messages m LEFT JOIN contacts p ON p.uid=m.sender
                WHERE m.account=? AND m.kind=? AND m.peer=?"""
            params = [account, args.kind, args.peer]
            if bounds:
                sql += " AND m.ts>=? AND m.ts<?"
                params.extend(bounds)
            if args.contains:
                sql += " AND m.revoked=0 AND instr(lower(m.text),lower(?))>0"
                params.append(args.contains)
            rows = db.execute(sql + " ORDER BY m.ts DESC,m.id DESC LIMIT ?", [*params,args.limit+1]).fetchall()
            result["more_matches"] = len(rows) > args.limit
            result["messages"] = [dict(time=iso(r["ts"]), sender=r["sender"], text=r["body"])
                                  for r in reversed(rows[:args.limit])]
        return result


def wechat(args, bounds):
    sys.path.insert(0, str(PROJECT))
    from app.wechat_moect import MoectReader

    with closing(MoectReader()) as reader:
        if not reader.configured:
            raise ValueError("Moect 本地数据尚未配置")
        result = {"source": "微信 Moect 本地记录"}
        if args.action == "chats":
            rows = reader.list_conversations(2000, include_snapshot_tables=True)
            result.update(chats=chat_rows(rows, args.name, args.limit), catalog_limit=2000)
        else:
            if (args.kind == "group") != args.peer.endswith("@chatroom"):
                raise ValueError("会话类型与微信 peer 不匹配")
            rows = reader.read_messages(args.peer, args.scan, raise_on_error=True)
            oldest = rows[0]["ts"] if rows else None
            matches = [dict(time=iso(r["ts"]), sender=r["sender"], text=r["text"]) for r in rows
                       if (not bounds or bounds[0] <= r["ts"] < bounds[1])
                       and args.contains.casefold() in r["text"].casefold()]
            result.update(messages=matches[-args.limit:], more_matches=len(matches)>args.limit,
                          scanned=len(rows), oldest_scanned=iso(oldest),
                          newest_scanned=iso(rows[-1]["ts"]) if rows else None,
                          scan_may_be_incomplete=len(rows)==args.scan and (not bounds or oldest>=bounds[0]))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=["qq","wechat"])
    commands = parser.add_subparsers(dest="action", required=True)
    chats = commands.add_parser("chats")
    chats.add_argument("--name", default="")
    messages = commands.add_parser("messages")
    messages.add_argument("--peer", required=True)
    messages.add_argument("--kind", required=True, choices=["group","private"])
    messages.add_argument("--date")
    messages.add_argument("--contains", default="")
    messages.add_argument("--scan", type=int, default=500)
    for command in (chats,messages):
        command.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.limit <= 200 or not 1 <= getattr(args,"scan",1) <= 10000:
        parser.error("--limit 范围 1–200，--scan 范围 1–10000")
    if args.platform == "wechat" and args.action == "messages" and args.scan < args.limit:
        parser.error("--scan 不能小于 --limit")
    try:
        bounds = day_bounds(getattr(args,"date",None))
        result = (qq if args.platform=="qq" else wechat)(args,bounds)
    except (OSError, sqlite3.Error, ValueError, RuntimeError, KeyError, ImportError) as exc:
        parser.exit(1, f"查询失败：{exc}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
