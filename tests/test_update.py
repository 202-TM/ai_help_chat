from app import update


def test_update_check_is_offline_by_default(monkeypatch):
    monkeypatch.delenv(update.UPDATE_ENV, raising=False)
    calls = []
    monkeypatch.setattr(update.urllib.request, "urlopen", lambda *args, **kwargs: calls.append(1))

    assert update.check_latest("1.0.0") is None
    assert calls == []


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
