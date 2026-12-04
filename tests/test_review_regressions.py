import ctypes
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import overlay, wechat_key_extract
from app.qq_group import QQGroupPane


def test_archived_fill_never_pastes_into_an_unverified_main_window(monkeypatch):
    pasted = []
    clipboard = []
    statuses = []
    monkeypatch.setattr(overlay, "find_conversation_hwnd", lambda name: 123, raising=False)
    monkeypatch.setattr(overlay, "fill_window", lambda *args: pasted.append(args), raising=False)
    owner = SimpleNamespace(
        _busy=False, _current=True, cands=["test reply"],
        _shown="Friend · QQ 私聊",
        app=SimpleNamespace(clipboard=lambda: SimpleNamespace(setText=clipboard.append)),
        qqGroup=SimpleNamespace(display_name_for=lambda title: "Friend",
                                match_window_title=lambda title: None),
        set_status=lambda *args: statuses.append(args),
    )

    overlay.Overlay._fill(owner, 0)

    assert pasted == []
    assert clipboard == ["test reply"]
    assert "复制" in statuses[-1][0]


def test_native_cipher_scan_can_follow_a_readable_config_window():
    name_address = 0x10000
    node_address = name_address + 0x100 - 0x10
    raw_key = bytes(range(32))
    window = bytearray(0x4000)
    window[0x100:0x108] = name_address.to_bytes(8, "little")
    node = bytearray(0xA0)
    node[0x28:0x30] = (0x20000).to_bytes(8, "little")
    config = bytearray(0x100)
    config[0x88:0x90] = (0x30000).to_bytes(8, "little")
    config[0x90:0x98] = (32).to_bytes(8, "little")
    memory = {name_address: bytes(window), node_address: bytes(node),
              0x20000: bytes(config), 0x30000: raw_key}

    def read_memory(handle, address, buffer, size, count):
        payload = memory.get(address.value)
        if payload is None or len(payload) < size:
            return 0
        ctypes.memmove(buffer, payload, size)
        count._obj.value = size
        return 1

    kernel = SimpleNamespace(ReadProcessMemory=read_memory)
    assert raw_key in wechat_key_extract._follow_cipher_config(kernel, 1, name_address, [])


def test_discovery_reads_only_database_salt(monkeypatch, tmp_path):
    storage = tmp_path / "acct" / "db_storage"
    storage.mkdir(parents=True)
    database = storage / "message.db"
    database.write_bytes(b"s" * 16 + b"unused" * 100)
    monkeypatch.setattr(wechat_key_extract, "find_storage_root", lambda hint="": storage.parent)
    monkeypatch.setattr(wechat_key_extract, "_weixin_pids", lambda: [1])
    monkeypatch.setattr(wechat_key_extract, "_scan_memory", lambda *args, **kwargs: [b"k" * 32])
    monkeypatch.setattr(wechat_key_extract, "_verify_raw_key", lambda *args: True)
    monkeypatch.setattr(type(database), "read_bytes", lambda path: (_ for _ in ()).throw(
        AssertionError("Discovery must not load an entire message database")))

    result = wechat_key_extract.discover_wechat_keys()

    assert result.ok
    assert result.keys["message.db"]["salt"] == (b"s" * 16).hex()


def test_cached_message_fetch_does_not_hide_an_active_import():
    actions = []
    owner = SimpleNamespace(
        _scope_revision=4, _import_revision=4,
        importProgressNote=SimpleNamespace(setText=actions.append, hide=lambda: actions.append("note hidden")),
        importProgressBar=SimpleNamespace(hide=lambda: actions.append("bar hidden")),
    )

    QQGroupPane._finish_import_ui(owner)
    assert actions == []
    owner._import_revision = None
    QQGroupPane._finish_import_ui(owner)
    assert "bar hidden" in actions


def test_import_status_bad_json_does_not_crash():
    completed = []
    owner = SimpleNamespace(
        _scope_revision=4, _import_revision=4, _stopping=False, archive_base="http://localhost",
        archive_token="test", _finish_import_ui=lambda: completed.append(True),
        _http=lambda url, token, callback: callback(200, b"not json"),
    )

    QQGroupPane._poll_scoped_import(owner, "Friend", 4)

    assert completed == [True]
    assert owner._import_revision is None
