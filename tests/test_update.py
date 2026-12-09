import hashlib
import json
from io import BytesIO

import pytest

from app import update


def test_update_check_uses_default_github_api_and_can_be_disabled(monkeypatch):
    monkeypatch.setenv(update.UPDATE_ENV, "off")
    calls = []
    monkeypatch.setattr(update.urllib.request, "urlopen", lambda *args, **kwargs: calls.append(1))
    assert update.check_latest("0.1.0") is None
    assert calls == []

    monkeypatch.delenv(update.UPDATE_ENV, raising=False)
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            return json.dumps({
                "tag_name": "v0.2.0",
                "html_url": "https://github.com/202-TM/ai_help_chat/releases/tag/v0.2.0",
                "assets": [
                    {
                        "name": "ai_help_chat-0.2.0-setup.exe",
                        "browser_download_url": "https://github.com/202-TM/ai_help_chat/releases/download/v0.2.0/ai_help_chat-0.2.0-setup.exe",
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/202-TM/ai_help_chat/releases/download/v0.2.0/SHA256SUMS.txt",
                    },
                ],
            }).encode("utf-8")

    def fake_urlopen(request, timeout=0):
        seen.append(request.full_url)
        return Response()

    monkeypatch.setattr(update.urllib.request, "urlopen", fake_urlopen)
    info = update.check_release("0.1.0")
    assert seen == [update.DEFAULT_UPDATE_API]
    assert info["version"] == "0.2.0"
    assert info["setup_name"] == "ai_help_chat-0.2.0-setup.exe"
    assert info["sha256_url"].endswith("SHA256SUMS.txt")
    assert update.check_latest("0.1.0") == ("0.2.0", "https://github.com/202-TM/ai_help_chat/releases/tag/v0.2.0")
    assert update.check_latest("0.2.0") is None


def test_update_check_uses_explicit_local_api(monkeypatch):
    monkeypatch.setenv(update.UPDATE_ENV, "https://example.test/releases/latest")
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            return b'{"tag_name":"v9.9.9","html_url":"https://example.test/release"}'

    def fake_urlopen(request, timeout=0):
        seen.append(request.full_url)
        return Response()

    monkeypatch.setattr(update.urllib.request, "urlopen", fake_urlopen)

    assert update.check_latest("1.0.0") == ("9.9.9", "https://example.test/release")
    assert seen == ["https://example.test/releases/latest"]


def test_download_verified_installer_checks_sha256_and_rejects_tampering(monkeypatch, tmp_path):
    payload = b"fake-installer-binary-content"
    good_sha = hashlib.sha256(payload).hexdigest()
    bad_sha = "0" * 64

    def make_fake(sha_hex):
        def fake_urlopen(request, timeout=0):
            url = request.full_url
            if url.endswith("SHA256SUMS.txt"):
                return BytesIO(f"{sha_hex}  ai_help_chat-0.2.0-setup.exe\n".encode("utf-8"))
            return BytesIO(payload)
        return fake_urlopen

    info = {
        "version": "0.2.0",
        "setup_name": "ai_help_chat-0.2.0-setup.exe",
        "setup_url": "https://github.com/202-TM/ai_help_chat/releases/download/v0.2.0/ai_help_chat-0.2.0-setup.exe",
        "sha256_url": "https://github.com/202-TM/ai_help_chat/releases/download/v0.2.0/SHA256SUMS.txt",
    }

    monkeypatch.setattr(update.urllib.request, "urlopen", make_fake(good_sha))
    path = update.download_verified_installer(info, dest_dir=str(tmp_path))
    assert path.endswith("ai_help_chat-0.2.0-setup.exe")
    with open(path, "rb") as f:
        assert f.read() == payload

    monkeypatch.setattr(update.urllib.request, "urlopen", make_fake(bad_sha))
    with pytest.raises(RuntimeError, match="SHA-256"):
        update.download_verified_installer(info, dest_dir=str(tmp_path / "tampered"))
    assert not list((tmp_path / "tampered").glob("*.part"))
