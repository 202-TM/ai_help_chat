<p align="center">
  <img src="https://raw.githubusercontent.com/202-TM/ai_help_chat/main/docs/assets/readme-mark.svg" width="88" height="88" alt="AI Help Chat · efHelpme" />
</p>

# AI Help Chat · efHelpme

<p align="center">
  <a href="https://github.com/202-TM/ai_help_chat/releases/latest"><img alt="Release v0.3.1" src="https://img.shields.io/badge/version-v0.3.1-18745a" /></a>
  <a href="https://github.com/202-TM/ai_help_chat/releases/latest"><img alt="Platform Windows & Android" src="https://img.shields.io/badge/platform-Windows%20%7C%20Android-1f6f8b" /></a>
  <a href="https://github.com/202-TM/ai_help_chat/stargazers"><img alt="GitHub Stars" src="https://img.shields.io/github/stars/202-TM/ai_help_chat?color=18745a" /></a>
  <a href="LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/license-MIT-18745a" /></a>
  <a href="https://github.com/202-TM/ai_help_chat/actions/workflows/ci.yml"><img alt="CI Status" src="https://github.com/202-TM/ai_help_chat/actions/workflows/ci.yml/badge.svg" /></a>
</p>

**AI Help Chat（efHelpme）** 是由 [202.TM](https://github.com/202-TM) 打造的开源本地隐私优先 **微信与 QQ** AI 聊天养成与回复助手，提供 **Windows 桌面端（纯 PySide6）** 与 **独立 Android 客户端**。支持微信 4.x 单窗口 UIA 直读、多轮「参谋对话」与联系人长期记忆、8 种表达人格、4 档攻略强度、本轮目标与草稿润色；**两端统一「一键复制 → 自行确认发送」，绝不自动发消息，不申请无障碍权限**。

<p align="center">
  <strong><a href="https://github.com/202-TM/ai_help_chat/releases/latest">下载 v0.3.1 双端安装包</a></strong>
  · <a href="使用教程.md">用户使用与感情养成指南</a>
  · <a href="docs/FIRST_RUN.md">首次安装与配置</a>
  · <a href="https://github.com/202-TM">访问 202.TM 组织主页</a>
</p>

> 安全与隐私承诺：单会话只读处理、默认关闭自动扣费、默认开启发送前敏感信息脱敏、Windows 归档密钥 DPAPI 加密 + SSRF 拦截、绝不自动点击发送，也不操作转账与红包。完整说明见 [用户使用与感情养成指南](使用教程.md) 与 [首次安装与配置](docs/FIRST_RUN.md)。

### 界面与视觉预览（简约漫画分镜风格）

<p align="center">
  <img src="https://raw.githubusercontent.com/202-TM/ai_help_chat/main/docs/assets/social-preview.png" width="820" alt="AI Help Chat · efHelpme 产品概览：微信与 QQ 双端 AI 聊天养成与高情商回复助手（Windows + Android）" />
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <strong>Windows 桌面端（纯 PySide6 简约漫画）</strong><br />
      <img src="https://raw.githubusercontent.com/202-TM/ai_help_chat/main/docs/assets/preview-desktop.png" width="320" alt="Windows 桌面端简约漫画分镜界面预览：关系养成、对话参考与折角候选回复气泡" />
    </td>
    <td align="center" width="50%">
      <strong>Android 独立端（移动简约漫画）</strong><br />
      <img src="https://raw.githubusercontent.com/202-TM/ai_help_chat/main/docs/assets/preview-mobile.png" width="320" alt="Android 独立端简约漫画分镜界面预览：平台切换、通知上下文与折角回复气泡" />
    </td>
  </tr>
</table>

<a id="highlights"></a>

## 核心亮点

| 使用场景 | 提供的能力与设计 |
| :--- | :--- |
| PC 微信 4.x / QQ 实时开窗 | 微信 4.x 优先通过 Windows UIA 仅读取当前打开的单个聊天窗口（约 180ms，零大文件扫描），QQ 支持主窗口与独立窗识别；顶部支持「自动 / 微信 / QQ」持久化切换与一键「聚焦聊天窗口」。 |
| 多轮参谋对话与长期记忆 | PC 端新增默认折叠的纯 PySide6「参谋对话」抽屉，可用自然语言补充线下背景、追问局势并实时微调 3 条候选；参谋提炼出长期偏好后需由你点击「存入记忆」才写入联系人档案，送模前自动脱敏。 |
| 关系养成与话术打磨 | 按联系人独立保存关系画像，内置 8 种表达人格 + 4 档私聊攻略强度（群聊自动禁用攻略），支持「本轮聊天目的」与「原话草稿润色改写」，PC 端支持一键「AI 读懂关系」与微信合并转发/视频号卡片解析。 |
| Android 手机独立使用 | 手机无需连电脑即可独立运行：首次选中通知会话自动开启监听并回填状态栏上下文，支持手动贴入上下文与 Android 13–16 受限设置引导，不申请任何无障碍服务权限。 |
| 安全存储、加密同步与更新 | Web 归档助手采用 Windows DPAPI 加密密钥 + HTTPS/公网 IP SSRF 拦截；跨设备局域网同步使用 AES-GCM 端到端加密；双端内置官方 Release 更新检查，PC 端强制校验 `SHA256SUMS.txt`。 |

<a id="start"></a>

## 快速上手

推荐直接从 [GitHub Releases](https://github.com/202-TM/ai_help_chat/releases/latest) 下载 `ai_help_chat-0.3.1-setup.exe`（Windows 安装版）、`ai_help_chat-0.3.1-pc-win64.zip`（便携版）或 `ai_help_chat-0.3.1-android.apk`（Android 9+）。如需从源码运行与测试（Windows Python 3.11）：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
# 运行全量测试与打包 Windows 便携版
.\.venv\Scripts\python.exe -m pytest -q
.\build.bat
# 本地构建与测试 Android APK（需 Gradle 8.14.3 / JDK 17 / Android SDK）
.\mobile\android\build-local.ps1
```

## 项目结构

| 目录或文件 | 用途 |
| :--- | :--- |
| [main.py](main.py) · [app/](app/) | Windows 入口、纯 PySide6 漫画分镜界面、微信 4.x UIA 直读、全局快捷键与托盘维护 |
| [core/](core/) | 对话判断、起草、多轮参谋对话（[copilot.py](core/copilot.py)）、DPAPI 密钥保护（[dpapi.py](core/dpapi.py)）、8 种人格、4 档攻略、本地脱敏与局域网传输 |
| [mobile/android/](mobile/android/) | 独立 Android 应用（`NotificationListenerService` 上下文抓取、本机加密存储、WebView 界面，零无障碍权限） |
| [services/qq_chat_archive/](services/qq_chat_archive/) | QQ 本地归档服务、DPAPI/SSRF 加固助手与可选 Web 浏览端 |
| [tests/](tests/) · [tools/](tools/) | 306+ 项 PC/归档/Android 自动化回归、图标生成与防密钥泄漏发布脚本 [release_guard.py](tools/release_guard.py) |
| [docs/](docs/) · [使用教程.md](使用教程.md) | 首次安装配置、感情养成操作指南与视觉资源 |

<a id="boundaries"></a>

## 工程边界与可核验保证

| 环节 | 可核对的证据 | 异常与安全兜底 |
| :--- | :--- | :--- |
| 单窗口读取与内存处理 | PC 端微信 4.x 走单窗口 UIA 直读，OCR 兜底帧全程驻留内存绝不落盘；Android 仅对用户选中的通知会话保存正文。 | 窗口最小化或会话切换时立刻中止读取并提示确认，绝不跨会话静默送模。 |
| 密钥保护、SSRF 防护与脱敏 | PC 密钥存于用户环境变量，Web 归档助手密钥采用 Windows DPAPI 加密，Android 使用 Keystore 加密；自定义 API 强制 HTTPS + 公网 IP 校验 + 禁重定向，发送前默认脱敏敏感信息。 | 局域网共享与配置导出自动剥离密钥；发版前经 `tools/release_guard.py` 拦截任何凭据模式。 |
| 用户确认与零自动发送 | PC 与 Android 均仅提供「复制回复」按钮，不注入自动按键、不申请 Android 无障碍权限；长期记忆仅在用户显式点击「存入记忆」后写入。 | 由用户在原聊天窗口核对收件人与文案后手动粘贴并决定是否发送。 |
| 可核验发版与更新 | Release 附带 `SHA256SUMS.txt`；PC 更新器白名单校验 GitHub 官方域名并比对 SHA-256。 | 哈希不一致或非受信任域名立即拒绝并清理临时文件。 |

<a id="faq"></a>

## 常见问题（FAQ）

**为什么两端都采用「复制回复」而不是自动填入或自动发送？**

直接向微信/QQ 注入输入或申请 Android 无障碍权限容易触发系统受限策略与客户端风控，也存在窗口切换误发风险。采用「一键复制 → 自行粘贴发送」既安全可控，也方便你发前做最后一句口吻微调；PC 端顶部保留了一键「聚焦聊天窗口」准星按钮方便快速切回对话。

**多轮「参谋对话」和联系人「长期记忆」怎么用？会私自保存隐私吗？**

在 PC 端「关系养成」卡片点「参谋对话」即可展开折叠抽屉，用自然语言补充线下背景或要求微调候选回复。参谋若提炼出值得长期记住的偏好，只会在抽屉里弹出建议条，必须由你手动点「存入记忆」才会保存到当前联系人档案，也可在「调教画像」里随时编辑或清空；所有内容送模前默认脱敏。

**微信 4.x 识别窗口标题和对话需要读取整个聊天数据库吗？**

不需要。针对微信 4.x 实现了单窗口 Windows UIA 直读（`app/uia_chat_reader.py`），只读取当前打开的这一个聊天窗口标题与视口内可见的几条消息，耗时约 180ms，不扫描任何大文件或全量本地库。

**手机端需要一直连着电脑才能用吗？Android 13–16 授权开关变灰怎么办？**

不需要，Android APK 可完全独立运行（通过通知监听获取选中好友上下文并直连你配置的模型 API）。只有想把电脑上的多天历史补齐到手机时才需要局域网临时配对。若 Android 13–16 系统通知授权开关呈灰色，在应用弹窗点「打开应用详情（解锁受限设置）」→ 右上角 `⋮` → 允许受限设置后再返回开启即可。

<a id="english"></a>

## English Overview

**AI Help Chat (efHelpme)** by [202.TM](https://github.com/202-TM) is an open-source, local-first AI reply and relationship-coaching companion for **WeChat and QQ**, built for **Windows (pure PySide6)** and standalone **Android (9+)**. On Windows, it reads only the single currently open WeChat 4.x chat window via Windows UI Automation (with RapidOCR fallback for QQ/KakaoTalk), supports multi-turn conversational advisor refinement with opt-in per-contact durable memories, parses WeChat merged-forward and Channels cards, and hardens the optional Web Archive assistant with Windows DPAPI key encryption and SSRF/no-redirect protection. On Android, it runs standalone via opt-in `NotificationListenerService` without Accessibility permissions. Both platforms enforce a **copy-only, human-confirmed sending** workflow with default local PII redaction, AES-GCM encrypted LAN history sync, and SHA-256 verified releases under the MIT License.

## 许可

本项目主体采用 **[MIT License](LICENSE)** 开源发布。桌面端使用 PySide6，前端基础模板采用 **[Apache-2.0](LICENSE-APACHE-2.0)**，完整第三方组件许可与署名见 [NOTICE](NOTICE)。
