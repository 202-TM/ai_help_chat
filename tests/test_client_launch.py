import os
import pytest

from app.client_launch import launch_client


def test_launch_rejects_unknown_app():
    assert launch_client('other')[0] is False


@pytest.mark.skipif(os.name != 'nt', reason='Windows app paths')
def test_open_installed_client_does_not_claim_message_connection(monkeypatch, tmp_path):
    import winreg
    def missing(*args, **kwargs):
        raise OSError('not registered')
    monkeypatch.setattr(winreg, 'OpenKey', missing)
    for name in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('ProgramFiles', str(tmp_path))
    target = tmp_path / 'Tencent/QQNT/QQ.exe'
    target.parent.mkdir(parents=True)
    target.write_bytes(b'synthetic exe; never executed')
    opened = []
    monkeypatch.setattr(os, 'startfile', opened.append)
    ok, message = launch_client('qq')
    assert ok and opened == [str(target)]
    assert '双击目标联系人或群' in message
    assert '已连接' not in message
    ok, message = launch_client('wechat')
    assert not ok and '官网下载' in message
    assert len(opened) == 1
