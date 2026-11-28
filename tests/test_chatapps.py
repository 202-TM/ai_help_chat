import numpy as np

from app import chatapps
from app.capture import _pick_chat_window, chat_area
from app.ocr import who_said


def _qq_frame():
    frame = np.full((700, 500, 3), 245, np.uint8)
    frame[:40] = 229
    frame[90] = 229
    frame[550] = 229
    frame[:, 180] = 235
    frame[:, 495:] = 229
    frame[120:145, 220:360] = 255
    return frame


def test_qq_profile_and_default_bubble_colour():
    assert chatapps.by_exe("qq.exe") is chatapps.QQ
    assert chatapps.QQ.layout == "qq"
    assert chatapps.QQ.skip_titles == ("QQ",)
    assert chatapps.QQ.allow_main_fallback is False

    assert chatapps.QQ.is_me(np.array((0, 153, 255), np.uint8))
    assert not chatapps.QQ.is_me(np.array((255, 255, 255), np.uint8))
    assert not chatapps.QQ.is_me(np.array((245, 245, 245), np.uint8))


def test_qq_window_selection_skips_main_roster():
    main = (1, "QQ", 300_000, chatapps.QQ)
    chat = (2, "某个联系人等2个会话", 600_000, chatapps.QQ)

    assert _pick_chat_window([main, chat]) == (2, chatapps.QQ)
    assert _pick_chat_window([main]) is None


def test_qq_chat_area_uses_sidebar_divider_and_input_toolbar():
    frame = _qq_frame()

    area = chat_area(frame, layout="qq")

    assert area is not None
    x0, y0, x1, y1, bg, y_pane = area
    assert (x0, y0, x1, y1) == (181, 91, 495, 550)
    assert tuple(bg) == (245, 245, 245)
    assert y_pane == 40


def test_qq_chat_area_rejects_window_without_sidebar_divider():
    frame = np.full((700, 500, 3), 245, np.uint8)
    frame[:40] = 229
    frame[:, -5:] = 229

    assert chat_area(frame, layout="qq") is None


def test_who_said_reads_qq_blue_bubble_as_me():
    chat = np.full((60, 200, 3), 245, np.uint8)
    chat[10:50, 100:190] = (0, 153, 255)
    chat[25:30, 120:170] = 255
    box = np.array([[105, 12], [185, 12], [185, 48], [105, 48]], float)

    kind, _, _ = who_said(chat, box, chatapps.QQ)

    assert kind == "me"


def test_qq_probe_pad_recovers_bubble_colour_from_tight_text_box():
    chat = np.full((60, 200, 3), 245, np.uint8)
    chat[10:50, 100:190] = (0, 153, 255)
    chat[24:31, 120:170] = 255
    box = np.array([[122, 25], [168, 25], [168, 30], [122, 30]], float)

    kind, _, _ = who_said(chat, box, chatapps.QQ)

    assert kind == "me"
