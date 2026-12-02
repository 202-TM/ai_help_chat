"""Read one archived group and forward its explicitly requested text messages."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
import contextlib
import hmac
import json
import logging
import secrets
import threading
from pathlib import Path

import aiohttp
from aiohttp import web

from store import Store


def _is_placeholder(value: str) -> bool:
    s = str(value or "").strip()
    if not s or len(s) < 4:
        return True
    upper = s.upper()
    return upper.startswith("CHANGE_ME") or upper.startswith("YOUR_") or "<" in s or ">" in s


def validate_bridge_config(config: dict):
    if not isinstance(config, dict):
        raise ValueError("Bridge config must be a JSON object")
    account = str(config.get("account") or "").strip()
    group = config.get("jev_group")
    if not account or account.upper().startswith(("CHANGE_ME", "YOUR_")) or not isinstance(group, dict):
        raise ValueError("Bridge config requires valid account and jev_group object")
    gid = str(group.get("id") or "").strip()
    if not gid or gid.upper().startswith(("CHANGE_ME", "YOUR_")):
        raise ValueError("Bridge config requires a valid jev_group.id")
    port = int(group.get("port") or 0)
    if not (1 <= port <= 65535):
        raise ValueError("Bridge config requires a valid jev_group.port")
    tok = str(group.get("token") or "").strip()
    src_tok = str(group.get("source_token") or "").strip()
    if _is_placeholder(tok) or _is_placeholder(src_tok):
        raise ValueError("Bridge config requires non-placeholder jev_group.token and jev_group.source_token")
    if hmac.compare_digest(tok, src_tok):
        raise ValueError("jev_group.token and jev_group.source_token must be distinct")
    ui_tok = str(config.get("ui_token") or "").strip()
    if ui_tok and hmac.compare_digest(tok, ui_tok):
        raise ValueError("jev_group.token must be distinct from ui_token")


class GroupBridge:
    def __init__(self, root, config):
        validate_bridge_config(config)
        self.root = Path(root).resolve()
        self.db_path = self.root / "data" / "archive.sqlite3"
        self.account = str(config["account"])
        self.selected_only = config.get('capture_mode', 'selected') != 'all'
        self.group = config["jev_group"]
        self.group_id = str(self.group["id"])
        self.socket = None
        self._connecting = False
        self._conn_pending = {}
        self._read_local = threading.local()
        self._read_stores = []
        self._read_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="group-bridge-ro")

    @property
    def pending(self):
        return self._conn_pending

    def _ro_store(self):
        store = getattr(self._read_local, "store", None)
        if store is None:
            store = Store(self.db_path, read_only=True)
            self._read_local.store = store
            self._read_stores.append(store)
        return store

    async def cleanup(self, app):
        if self.socket is not None:
            with contextlib.suppress(Exception):
                await self.socket.close()
        self._read_pool.shutdown(wait=True)
        for s in self._read_stores:
            with contextlib.suppress(Exception):
                s.close()

    @property
    def online(self):
        return self.socket is not None and not self.socket.closed

    async def health(self, request):
        return web.json_response({"service": "Jev QQ Group", "source_connected": self.online})

    async def source(self, request):
        if request.headers.get("X-Self-ID") != self.account:
            raise web.HTTPForbidden()
        if self._connecting or self.online:
            raise web.HTTPConflict()
        self._connecting = True
        conn_pending = {}
        socket = web.WebSocketResponse(heartbeat=30, max_msg_size=256 * 1024)
        try:
            await socket.prepare(request)
            self.socket = socket
            self._conn_pending = conn_pending
        finally:
            self._connecting = False
        logging.info("QQ group send channel connected")
        try:
            async for packet in socket:
                if packet.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    result = json.loads(packet.data)
                except ValueError:
                    continue
                if isinstance(result, dict):
                    future = conn_pending.get(str(result.get("echo", "")))
                    if future is not None and not future.done():
                        future.set_result(result)
        finally:
            if self.socket is socket:
                self.socket = None
                self._conn_pending = {}
            for future in list(conn_pending.values()):
                if not future.done():
                    future.set_exception(ConnectionError("QQ disconnected"))
            logging.info("QQ group send channel disconnected")
        return socket

    def read_messages(self):
        store = self._ro_store()
        scope = store.get_state('selected_scope') if self.selected_only else None
        if self.selected_only and (not scope or scope['kind'] != 'group' or scope['peer'] != self.group_id):
            return []
        return store.messages(kind="group", peer=self.group_id, account=self.account, limit=60,
                              after_ts=scope['start_ts'] if scope else None,
                              end_ts=scope['end_ts'] if scope else None)

    async def messages(self, request):
        loop = asyncio.get_running_loop()
        rows = await loop.run_in_executor(self._read_pool, self.read_messages)
        messages = []
        for row in reversed(rows):
            revoked = bool(row["revoked"])
            images = [] if revoked else [
                {key: image.get(key) for key in ("id", "state", "variant", "is_sticker", "relative_path")}
                for image in row["images"]
            ]
            messages.append({
                "id": row["id"],
                "ts": row["ts"],
                "mine": row["sender_uin"] == self.account,
                "sender": row["display_sender"],
                "text": "[已撤回]" if revoked else row["text"],
                "rich_text": "[已撤回]" if revoked else row.get("rich_text", row["text"]),
                "known_names": row.get("known_names", []),
                "images": images,
            })
        return web.json_response({
            "name": self.group["name"],
            "id": self.group_id,
            "messages": messages,
            "source_connected": self.online,
        })

    def image_path(self, image_id):
        store = self._ro_store()
        scope = store.get_state('selected_scope') if self.selected_only else None
        if self.selected_only and (not scope or scope['kind'] != 'group' or scope['peer'] != self.group_id):
            return None
        sql = """SELECT a.relative_path FROM attachments a JOIN messages m ON m.id=a.message_id
            WHERE a.id=? AND a.state='saved' AND m.kind='group' AND m.peer=? AND m.account=? AND m.revoked=0"""
        params = [image_id, self.group_id, self.account]
        if scope:
            sql += ' AND m.ts>=? AND m.ts<?'
            params.extend([scope['start_ts'], scope['end_ts']])
        return store.db.execute(sql, params).fetchone()

    async def image(self, request):
        loop = asyncio.get_running_loop()
        row = await loop.run_in_executor(self._read_pool, self.image_path, int(request.match_info["id"]))
        if not row or not row[0]:
            raise web.HTTPNotFound()
        path = (self.root / row[0]).resolve()
        base = self.root / "data" / "images"
        if base not in path.parents or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private"})

    async def send(self, request):
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="invalid message")
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip() or len(text) > 2000 or body.get("group_id") != self.group_id:
            raise web.HTTPBadRequest(text="invalid message or group")
        sock = self.socket
        pending_map = self._conn_pending
        if sock is None or sock.closed:
            raise web.HTTPServiceUnavailable(text="QQ disconnected before send")
        echo = secrets.token_hex(16)
        future = pending_map[echo] = asyncio.get_running_loop().create_future()
        command = {
            "action": "send_group_msg",
            "echo": echo,
            "params": {
                "group_id": int(self.group_id),
                "message": [{"type": "text", "data": {"text": text}}],
            },
        }
        try:
            await sock.send_json(command)
            result = await asyncio.wait_for(future, 35)
        except (RuntimeError, OSError, TimeoutError, asyncio.TimeoutError, aiohttp.ClientError, ConnectionError):
            raise web.HTTPBadGateway(text="send outcome unconfirmed")
        finally:
            pending_map.pop(echo, None)
        data = result.get("data")
        if result.get("status") != "ok" or result.get("retcode") != 0 or not isinstance(data, dict) or data.get("message_id") is None:
            raise web.HTTPBadGateway(text="send outcome unconfirmed")
        return web.json_response({"message_id": str(data["message_id"])})


def make_bridge(root, config):
    bridge = GroupBridge(root, config)
    hosts = {f"{host}:{bridge.group['port']}" for host in ("127.0.0.1", "localhost")}

    @web.middleware
    async def authenticate(request, handler):
        if request.host not in hosts or request.headers.get("Origin"):
            raise web.HTTPForbidden()
        if request.path != "/health":
            key = "source_token" if request.path == "/source" else "token"
            token = request.headers.get("Authorization", "").removeprefix("Bearer ")
            if not token or not hmac.compare_digest(token, bridge.group[key]):
                raise web.HTTPUnauthorized()
        return await handler(request)

    app = web.Application(middlewares=[authenticate], client_max_size=32 * 1024)
    app.router.add_get("/health", bridge.health)
    app.router.add_get("/source", bridge.source)
    app.router.add_get("/api/jev-group", bridge.messages)
    app.router.add_get(r"/api/jev-group/images/{id:\d+}", bridge.image)
    app.router.add_post("/api/jev-group/send", bridge.send)
    app.on_cleanup.append(bridge.cleanup)
    return app


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    config = json.loads((root / "config.json").read_text(encoding="utf-8-sig"))
    logging.basicConfig(level=logging.INFO)
    web.run_app(make_bridge(root, config), host="127.0.0.1", port=config["jev_group"]["port"], access_log=None)
