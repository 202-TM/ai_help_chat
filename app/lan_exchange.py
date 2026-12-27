"""User-started LAN exchange for selected-session previews and history sync."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from core.session_transfer import normalize_packet


def encode(key, value, direction):
    nonce = secrets.token_bytes(12)
    data = json.dumps(value, ensure_ascii=False).encode('utf-8')
    return json.dumps({'nonce': base64.b64encode(nonce).decode(),
                       'data': base64.b64encode(AESGCM(key).encrypt(nonce, data, direction.encode())).decode()}).encode()


def decode(key, raw, direction):
    if len(raw) > 1024*1024:
        raise ValueError('请求过大')
    value = json.loads(raw)
    nonce = base64.b64decode(value['nonce'], validate=True)
    plain = AESGCM(key).decrypt(nonce, base64.b64decode(value['data'], validate=True), direction.encode())
    return json.loads(plain), nonce


class Exchange:
    def __init__(self, snapshot=None, host='0.0.0.0', port=0, provider=None, catalog=None,
                 pair_ttl=120, session_ttl=3600):
        self.snapshot = normalize_packet(snapshot) if snapshot is not None else None
        self.provider = provider
        self.catalog = catalog
        self.session_ttl = max(60, int(session_ttl))
        self.key = secrets.token_bytes(32)
        self.expires = time.monotonic() + max(30, int(pair_ttl))
        self.connected = False
        self.pending = None
        self.lock = threading.Lock()
        self.nonces = set()
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if self.path != '/exchange' or time.monotonic() > owner.expires:
                        if 0 < size <= 65536:
                            self.connection.settimeout(1)
                            self.rfile.read(size)
                        raise ValueError()
                    if not 0 < size <= 1024*1024:
                        raise ValueError()
                    self.connection.settimeout(5)
                    request, nonce = decode(owner.key, self.rfile.read(size), 'request')
                    with owner.lock:
                        if nonce in owner.nonces or len(owner.nonces) >= 4096:
                            raise ValueError()
                        owner.nonces.add(nonce)
                        if not owner.connected:
                            owner.connected = True
                            owner.expires = time.monotonic() + owner.session_ttl
                        action = request.get('action')
                        if action == 'pull':
                            packet = owner.snapshot
                            if packet is None and owner.provider is not None:
                                packet = normalize_packet(owner.provider(None, None))
                            result = ({'ok': True, 'packet': packet} if packet is not None
                                      else {'ok': False, 'error': '电脑端没有可同步的会话'})
                        elif action == 'history':
                            if owner.provider is None:
                                result = {'ok': False, 'error': '电脑端未开启历史同步'}
                            else:
                                name = str(request.get('name') or '')[:120]
                                platform = str(request.get('platform') or '')[:16]
                                try:
                                    packet = normalize_packet(owner.provider(name, platform))
                                    result = ({'ok': True, 'packet': packet} if packet is not None
                                              else {'ok': False, 'error': '电脑端没有找到这个会话的历史'})
                                except ValueError as error:
                                    result = {'ok': False, 'error': str(error)[:240]}
                        elif action == 'list':
                            result = {'ok': True, 'sessions': owner.catalog() if owner.catalog else []}
                        elif action == 'push':
                            if owner.pending is not None:
                                result = {'ok': False, 'error': '电脑上有一份待确认内容，请先处理'}
                            else:
                                owner.pending = normalize_packet(request.get('packet'))
                                result = {'ok': True, 'pending': True}
                        else:
                            raise ValueError()
                    result['request_nonce'] = base64.b64encode(nonce).decode()
                    response = encode(owner.key, result, 'response')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Content-Length', str(len(response)))
                    self.end_headers()
                    self.wfile.write(response)
                except Exception:
                    self.send_error(403, 'Exchange unavailable')
        class Server(ThreadingHTTPServer):
            daemon_threads = True
        self.server = Server((host, port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def link(self, address):
        secret = base64.urlsafe_b64encode(self.key).decode().rstrip('=')
        return f'http://{address}:{self.server.server_port}/#pair={secret}'

    def close(self):
        self.expires = 0
        self.server.shutdown()
        self.server.server_close()
        self.pending = None
