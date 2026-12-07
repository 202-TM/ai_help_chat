"""Open a known, locally installed chat client; never infer that launch means connected."""
from pathlib import Path
import os


def launch_client(platform: str) -> tuple[bool, str]:
    if platform not in ('qq', 'wechat'):
        return False, '请选择 QQ 或微信。'
    label = 'QQ' if platform == 'qq' else '微信'
    if os.name != 'nt':
        return False, f'请从系统应用列表打开{label}，登录后打开目标对话。'
    import winreg
    names = ('QQ.exe',) if platform == 'qq' else ('Weixin.exe', 'WeChat.exe')
    candidates = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for name in names:
                try:
                    with winreg.OpenKey(hive, 'SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\' + name,
                                        0, winreg.KEY_READ | view) as key:
                        value, _ = winreg.QueryValueEx(key, None)
                        candidates.append(Path(os.path.expandvars(value.strip('"'))))
                except OSError:
                    pass
    relative = ('Tencent/QQNT/QQ.exe',) if platform == 'qq' else ('Tencent/Weixin/Weixin.exe', 'Tencent/WeChat/WeChat.exe')
    for root in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        if os.environ.get(root):
            candidates.extend(Path(os.environ[root]) / name for name in relative)
    for path in candidates:
        if path.name.lower() not in {name.lower() for name in names} or not path.is_file():
            continue
        try:
            os.startfile(str(path))
            return True, f'已请求打开{label}。请登录，双击目标联系人或群打开对话窗口，再回到助手点“我已打开，重新检测”。'
        except OSError:
            continue
    return False, f'未找到本机{label}安装位置。请点“官网下载”安装，或从 Windows 开始菜单手动打开{label}。'
