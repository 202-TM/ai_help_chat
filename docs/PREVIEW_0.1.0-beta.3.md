# v0.1.0-beta.3 · 预发布版

本版本供提前体验与反馈，不是正式稳定版。基于 `feat/dev-consolidation` 构建，重点补齐 PC 端 UIA 控件填入路径、Android 通知会话归并/上下文回填，以及「电脑历史载入 → 联系人非免打扰 → 手机端增量增长历史记录」核心闭环。

## 下载选择

- Windows x64：`ai_help_chat-0.1.0-beta.3-setup.exe`，按当前用户安装，无需管理员权限；也可使用同版本 `ai_help_chat-0.1.0-beta.3-pc-win64.zip` 解压后运行 `ai_help_chat.exe`，须保留完整目录。
- Android 9 及以上：`ai_help_chat-0.1.0-beta.3-android.apk`，独立运行的 Android 安装应用（`versionCode 3`，测试签名）。
- `SHA256SUMS.txt` 用于核对以上三个下载文件。

## 本版新增与修复

1. **PC 端 UIA 控件填入路径**（详见 [FILL_FIX.md](FILL_FIX.md)）
   - 改为独立子进程 UIA 语义定位聊天输入控件（带超时与退出回收），优先 `ValuePattern.SetValue`，不支持时控件聚焦粘贴并读回确认，绝不按 Enter 或点击发送。
   - 适配 QQ NT 的 `ProseMirror ExEditor-qq-msg-editor`（空草稿换行归一化、有效矩形过滤占位符、仅对 Chromium 编辑器豁免 offscreen 误报），已在真实 QQ 独立聊天窗口跑通完整 `fill()` 编排。
   - 已在真实微信 4.x（`Weixin.exe` / `Qt51514QWindowIcon` / `MMUIRenderSubWindowHW`）实机探测与编排验证：硬件渲染层不暴露 UIA 输入控件时安全中止并提示手动粘贴，不盲点坐标、不发送。
2. **Android 通知会话归并、上下文回填与电脑历史增量增长**（详见 [ANDROID_BACKFILL.md](ANDROID_BACKFILL.md)）
   - 同一联系人不再因通知 key 变化或未读后缀拆成多条会话；过滤纯未读摘要；启动时自动归并旧重名身份并保留消息。
   - 支持从当前通知回填历史上下文（不触发自动生成），无新消息时也可手动生成候选；回到前台自动重绑通知监听并提供手动重连按钮。
   - **电脑历史直连 + 非免打扰增量增长**：点击「载入电脑当前对话」后，直接载入电脑选中会话的历史记录并自动开启该会话的增量监听（默认关闭自动生成，不擅自产生 API 费用），修复 `absorbImport` 写入 `sessions` 时遗漏主键 `id` 的缺陷；随后在 QQ / 微信关闭该联系人的「消息免打扰」（保持非免打扰并开启通知预览），后续新消息会自动增量续写进同一份历史记录。

## 验证覆盖与边界说明

- **PC 自动化**：`compileall`、`git diff --check`、全量 `pytest`（`251 passed, 4 skipped`）通过；合成原生 EDIT 窗口真实 UIA 与真实 QQ 独立窗口完整 `fill()` 编排通过；真实微信 4.x UIA 安全拒绝路径已验证。
- **Android 自动化与真机**：JVM 单测、`lintDebug`、真机（`526a87ff`）全部 `LocalChecks` instrumentation（含电脑直连导入后开启增量监听 + 非免打扰新消息增量增长闭环）通过。
- **限制说明**：微信 4.x 硬件渲染层未开放 UIA 输入控件，需复制后手动粘贴；Android 增量接收依赖系统通知访问授权及联系人在 QQ / 微信中的非免打扰与内容预览设置；助手绝不自动发送任何聊天消息。
