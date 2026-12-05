import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDateEdit
from app import settings
from app.overlay import Overlay


def test_guide_applies_real_scope_and_restores_it_without_resetting_settings(monkeypatch, tmp_path):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, '_CONFIG', str(tmp_path / 'config.json'))
    selected, pulled = [], []
    key = 'qq:test:private:friend'
    pane = SimpleNamespace(profile_key_for=lambda title: key, listenCheck=SimpleNamespace(setChecked=lambda v: selected.append(v)),
                           dateFrom=QDateEdit(), dateTo=QDateEdit(), pull_selected=lambda: pulled.append(True))
    owner = SimpleNamespace(qqGroup=pane, _back_home=lambda: None,
        platformFilter=SimpleNamespace(setCurrentIndex=lambda i: selected.append(i)),
        select_manual_chat=lambda title: selected.append(title), set_status=lambda *args: None)
    payload = dict(title='Synthetic friend · QQ 私聊', profile_key=key, date_from='2026-01-01',
                   date_to='2026-01-02', listen=True, auto=False, context=12, persona='warm',
                   background='project friend', restore=True)
    assert Overlay._apply_onboarding_session(owner, payload)
    assert pane.dateFrom.date() == QDate(2026, 1, 1)
    assert pane.dateTo.date() == QDate(2026, 1, 2)
    assert pulled == [True]
    assert settings.session_context(key) == 12
    assert not settings.session_auto(key)
    assert settings.profile_of(payload['title'], profile_key=key)['persona'] == 'warm'
    settings.save(style_text='new style')
    assert settings.startup_session()['profile_key'] == key
    assert settings.startup_session()['date_to'] == '2026-01-02'

    # Reopening setup for the already displayed chat must also reload its controls
    # and invalidate an in-flight reply based on the old persona.
    changed, refreshed = [], []
    owner._shown = payload['title']
    owner.on_persona_changed = changed.append
    owner._refresh_persona_ui = lambda: refreshed.append('persona')
    pane.set_active_chat = lambda title: refreshed.append(title)
    assert Overlay._apply_onboarding_session(owner, {**payload, 'auto': True, 'context': 20})
    assert changed == [payload['title']]
    assert refreshed == [payload['title'], 'persona']
