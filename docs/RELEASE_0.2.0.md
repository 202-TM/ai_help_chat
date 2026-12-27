# v0.2.0 · 稳定正式版

AI Help Chat（efHelpme）`v0.2.0` 稳定正式版，新增**双端用户级聊天目的与话术改写/对话引导**以及**双端官方 Release 更新机制**。支持直接覆盖升级旧版并保留全部本地配置与会话历史；助手仅生成候选供你确认，**绝不自动发送任何 QQ / 微信消息**。

## 下载选择

- **Windows x64 安装版**：`ai_help_chat-0.2.0-setup.exe`（按当前用户安装，无需管理员权限；支持直接覆盖升级 `v0.1.0` 及旧 beta 版本）。
- **Windows x64 便携版**：`ai_help_chat-0.2.0-pc-win64.zip`（解压后运行 `ai_help_chat.exe`，须保留完整目录）。
- **Android 9 及以上**：`ai_help_chat-0.2.0-android.apk`（独立运行的 Android 应用，`versionCode 5`，支持覆盖升级保留现有会话）。
- **完整性校验**：`SHA256SUMS.txt` 用于核对以上三个下载文件。

## 本版新增与改进

1. **双端用户级输入：聊天目的、话术改进与对话引导**
   - **PC 桌面端**：主面板紧贴「对象设定」新增默认折叠的「目的引导」单行入口（不挤压下方候选卡片），点击「设置目的/改写」可输入本轮聊天目的与准备发的原话草稿，按会话独立暂存，支持回车或一键「按此目的生成」。
   - **Android 端**：在「候选回复」卡片内直接提供本轮聊天目的与原话草稿输入区及一键清空，留空时 100% 保持原纯 AI 辅助对话模式。
   - **模型与隐私**：传入目的或原话草稿前同步执行本地敏感信息脱敏（手机号/邮箱/昵称等），单次起草同时返回 **3 条围绕目的或润色改写后的候选回复** + **话术改进要点** + **下一步对话引导建议**。
2. **双端应用内更新机制**
   - **PC 桌面端**：默认对接官方 GitHub Release API（`202-TM/ai_help_chat`），支持启动检查与设置页「立即检查更新」；发现新版本后支持安全域名白名单 + **SHA-256 强制校验**下载 `setup.exe` 并拉起安装向导，校验不通过自动删除临时文件。
   - **Android 端**：内置 `UpdateChecker`（原生 HTTPS + GitHub 官方域名白名单校验），支持启动静默检查、顶部更新横幅与设置页「版本与更新」手动检查，一键跳转下载新版 APK 覆盖升级。

## 验证覆盖

- **PC 自动化**：`compileall`、`git diff --check`、全量 `pytest` 通过（含 `test_user_coaching.py` 与 `test_update.py` SHA-256 校验与篡改拒绝回归）。
- **Android 自动化**：Gradle `testDebugUnitTest`（含 `DraftCoachingTest` 与 `UpdateCheckerTest`）、`assembleDebug`、`lintDebug` 全绿。
