from types import SimpleNamespace

from app.overlay import Overlay


class _Label:
    def __init__(self):
        self.text = ""
        self.visible = True

    def setText(self, value):
        self.text = value

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


def _overlay_stub():
    statuses = []
    overlay = SimpleNamespace(
        _shown=None,
        _busy=False,
        cands=[],
        qqGroup=SimpleNamespace(configured=True),
        emptyTitle=_Label(),
        emptyHint=_Label(),
        setupButton=_Label(),
        set_status=lambda text, kind="idle": statuses.append((text, kind)),
    )
    return overlay, statuses


def test_no_session_without_key_prompts_setup(monkeypatch):
    monkeypatch.setattr("app.overlay.settings.has_key", lambda: False)
    overlay, statuses = _overlay_stub()

    Overlay._capture_text(overlay, False)

    assert statuses[-1] == ("请先在设置中配置模型", "warning")
    assert overlay.emptyTitle.text == "先设置，再开始"
    assert overlay.setupButton.visible is True


def test_no_session_with_key_prompts_conversation_selection(monkeypatch):
    monkeypatch.setattr("app.overlay.settings.has_key", lambda: True)
    overlay, statuses = _overlay_stub()

    Overlay._capture_text(overlay, False)

    assert statuses[-1] == ("请先选择一个会话", "idle")
    assert overlay.emptyTitle.text == "先选择一个会话"
    assert "不会预读其他会话正文" in overlay.emptyHint.text
    assert overlay.setupButton.visible is False
