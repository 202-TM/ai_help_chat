# QQ 聊天归档

双击桌面 **QQ 聊天归档**，或者运行本目录的 `启动聊天归档.cmd`。页面可以按会话浏览、搜索消息和点击图片打开已保存的文件。搜索 `[图片]` 可以找到包含独立图片段的消息。页面关闭后，后台服务继续采集。Windows 重启后，打开一次快捷方式即可启动归档服务。

- 实时消息来自已连接主号的 SnowLuma。归档使用独立的 OneBot 连接，发送和接收事件先写入本机日志表，再归并到聊天记录。重连时会尝试补拉最近的会话，页面会显示剩余缺口和失败会话数。
- 历史消息读 QQ Dump 生成的明文快照。取了新快照后运行 `导入历史记录.cmd`，程序会重新索引 QQ 图片缓存，并继续导入。相同快照支持断点续导，重复运行会跳过已完成的历史表。
- 图片保存在 `data/images`，按 SHA-256 共用相同文件，保留取得的原始字节。实时优先，历史图片从 QQ 缓存复制。原图不可用时，页面会标记已取得的预览图或缺失状态。QQ 重新加载图片后可以重新索引缓存，并在页面点击 **重试缺失图片**。
- `data/archive.sqlite3` 保存原始事件、历史消息数据、会话和图片定位信息。备份时一起备份数据库和 `data/images`。服务运行期间，请使用支持 SQLite 在线备份的工具生成数据库副本。本版包含图片保存和预览，OCR 和 AstrBot 查询插件待接入。

## 运行与诊断

- 查看进度：`.venv\Scripts\python.exe archive.py stats`。
- 历史导入中断时：`.venv\Scripts\python.exe -u archive.py import` 从最近一次已提交批次继续。
- 对照本地快照与已采集消息：`.venv\Scripts\python.exe archive.py reconcile-snapshot`，只归并序号、会话、时间和内容相符的记录。
- 测试：`.venv\Scripts\python.exe -m unittest -q test_archive`。
- 如需重新应用归档连接：`.venv\Scripts\python.exe connect_source.py`。加 `--disconnect` 可以移除归档连接。连接配置会在修改前备份到 `backups`。
