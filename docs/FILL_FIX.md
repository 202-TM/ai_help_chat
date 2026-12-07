# PC 填入修复：UIA 控件路径

本地未发布修复，不替换已安装或已发布版本。填入链路优先按 UI Automation 语义定位聊天输入控件，核对当前会话和已有草稿；只填草稿，不发消息。

## 实施细则

- UIA provider 在独立子进程运行，单次调用有超时，退出时回收；先枚举控件元数据，选定输入控件后才读取其草稿。
- 输入控件按“控件类型为 Edit”或“类名包含已知编辑器标记”筛选。QQ NT 的输入框实际是 `ProseMirror ExEditor-qq-msg-editor`（Pane，`ValuePattern` 不可用），因此不能再只查 Edit 类型或精确类名。
- 控件支持可写 `ValuePattern` 时优先 `SetValue` 追加，并读回校验；不支持时聚焦该控件后粘贴。只有控件聚焦失败才使用该控件实时返回的边界点击，不使用 OCR 固定坐标。
- 粘贴前后核对草稿与焦点；一次操作最多写入/粘贴一次，结果不明、读回失败或超时都不自动重试。
- QQ NT 空草稿经 `TextPattern` 读作单个换行，适配器将其归一化为空字符串，避免读回比较出现假失败。
- 不发送 Enter、不点击发送按钮。找不到唯一输入控件、无法核对目标会话、草稿不可读或控件只读时停止。

## 真实 QQ 探测结果（2026-12-06）

- 当前 QQ 窗口类为 `Chrome_WidgetWin_1`；窄栏模式下只有搜索 Edit，没有聊天输入控件；打开会话后，真实输入控件为 `ProseMirror ExEditor-qq-msg-editor`，是 Pane 而不是 Edit。
- 该控件 `ValuePattern` 不可用，`SetValue` 返回“尚未实现”；`TextPattern.DocumentRange` 可以准确读出草稿，包括中文和多行内容。
- UIA `SetFocus` 只能把 QQ 窗口带到前台，不能把键盘焦点放进 ProseMirror；必须点击该控件实时返回的边界中心。点击后输入可以正常进入，随后用 `TextPattern` 读回确认。
- QQ 的 ProseMirror 会误报 `IsOffscreen=True`，但实时边界有效。代码现在只在“已知编辑器类名 + 有效矩形”同时成立时接受这个误报，其他 offscreen 控件仍然拒绝。
- 用临时测试标记验证了真实 QQ 的点击、输入和 `TextPattern` 读回；`Ctrl+A` 后使用 `{DEL}` 才能清空，`{Delete}` 无效。清空后草稿为单个换行，适配器按空草稿处理。
- 验证过程中没有按 Enter、没有点击发送。随后 QQ 进程退出，因此本轮还没有在真实 QQ 上跑完整的 `fill_control` 编排；已完成的控件级结果不能替代这一步。
- 微信本轮未运行，未探测；不同 QQ/微信版本的控件结构仍可能变化。

## 真实 QQ 完整编排验证（2026-12-06）

- 本轮在真实 QQ 独立聊天窗口上跑通了完整的 `fill()` → `fill_control()` 编排：目标会话「不努力梦！」，`FillResult(confirmed=True, already_present=False, method='paste')`。
- 读回确认草稿为 `AIHELPUIA-FULL-1`，随后 `Ctrl+A` + `DEL` 清空，读回为空字符串。全程没有按 Enter、没有点击发送。
- 修复了一个只有真实 QQ 才暴露的缺陷：ProseMirror 编辑器内部的 `ProseMirror-trailingBreak` 换行占位符也带 `ProseMirror` 类名标记，但矩形为 `(0,0,0,0)`，此前会被当成第二个候选并触发「检测到多个聊天输入控件」。现在已知编辑器类必须有有效矩形才算候选。
- offscreen 豁免收紧为仅限 `prosemirror` / `exeditor` 这一类 Chromium 内容编辑器；其他 offscreen 控件仍然拒绝。
- 验证记录更新：`tests/test_fill_target.py` 37 passed；全量 251 passed / 4 skipped。
- 微信 4.x 实机探测与编排验证（2026-12-07）：本机运行 `Weixin.exe`（`Qt51514QWindowIcon` 独立聊天窗口），UIA 树仅暴露 2 个壳节点（`Qt51514QWindowIcon` 与硬件渲染子窗口 `MMUIRenderSubWindowHW`）；发送标准 `WM_GETOBJECT(OBJID_CLIENT)` 后仍不暴露任何内部输入控件或草稿模式。完整调用 `fill(..., app_key='wechat', expected_chat=...)` 后安全中止并给出明确提示「未找到可识别的聊天输入控件；请打开目标对话并露出输入框，当前版本未开放控件时可手动粘贴」，不盲点坐标、不粘贴、不发送，UIA 子进程正常回收。微信 4.x 硬件渲染层未开放 UIA 控件时由用户复制后手动粘贴。

## 验证记录

- `tests/test_fill_target.py`：36 passed（新增 ProseMirror offscreen 矩形和已有草稿追加回归）。
- 全量 `pytest`：242 passed / 4 skipped。
- `compileall`、`git diff --check` 通过。
- 独立合成 Windows 原生 EDIT 窗口通过真实 UIA：`ValuePattern.SetValue`、读回、保留草稿、重复抑制、最小化恢复、UIA 聚焦粘贴；发送按钮和 Enter 计数均为 0，剪贴板已恢复。
- 该结果不代表真实 QQ/微信所有版本已通过；真实窗口只验证了当前 QQ 版本的控件定位、聚焦和一次粘贴读回。
