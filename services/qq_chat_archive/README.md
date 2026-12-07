# QQ 聊天归档

## 首次配置 QQ Dump

下面命令在项目根目录执行。需要项目 Python 环境；QQ Dump 仓库独立放置，不复制到本仓库。

```powershell
$py = '.\.venv\Scripts\python.exe'
$archive = '.\services\qq_chat_archive\archive.py'
& $py -m pip install -r .\services\qq_chat_archive\requirements.txt
```

已有 QQ Dump 导出的明文数据库时，校验账号和数据库结构后生成本地配置：

```powershell
& $py $archive configure --qqdump-dir 'C:\Tools\qq-dump' --account '你的QQ号' --profile-db 'C:\Snapshots\profile_info.db' --message-db 'C:\Snapshots\nt_msg.db'
& $py $archive index
& $py $archive stats
```

历史导入默认只接受一个联系人或群及其日期范围，日期为北京时间自然日，结束日期包含当天：

```powershell
& $py $archive import --table private --peer '对方QQ号或UID' --date-from '2026-01-01' --date-to '2026-01-31'
& $py $archive import --table group --peer '群号' --date-from '2026-01-01' --date-to '2026-01-31'
```

全量导入只作为显式的旧版兼容操作，必须自己写明 `--all-conversations`；不要用它代替日常按会话拉取。

只有 QQNT 原始加密库时，可以先准备快照。`--qqdump-python` 必须是能运行 QQ Dump 的 Python 3.11+ 解释器，`--sqlcipher-dir` 内需包含可运行的 SQLCipher CLI 及其依赖 DLL：

```powershell
& $py $archive prepare --qqdump-dir 'C:\Tools\qq-dump' --qqdump-python 'C:\Python311\python.exe' --qq-data-root "$env:USERPROFILE\Documents\Tencent Files" --account '你的QQ号' --sqlcipher-dir 'C:\Tools\sqlcipher\bin'
```

成功后再运行 `import`。`prepare` 获取并验证选定账号的读取密钥，复制时间戳稳定的数据库及 WAL，在临时副本上解密，完整校验成功才更新配置；不修改 QQ 原数据库。源文件持续变化时会失败，需在获取密钥后关闭 QQ 再重试。密钥、快照和导入库均放在已被 Git 忽略的 `data/` 中，不会打印密钥或聊天正文。已有配置更新前备份到 `backups/`；不允许把另一个账号直接写进已有归档。

QQ Dump 对部分超过 1 GiB 的数据库存在锁页迁移限制；若报告锁页属于溢出链等不支持情形，会中止准备，不会生成成功配置，也不会把部分导出当作完整历史。此时实时 OneBot 接入与历史快照导入应分别处理，不能据此认为历史已接通。

该路径只准备和导入本机历史快照，不会自动轮询 QQ Dump，也不会自动调用模型或发送消息。实时消息仍需单独连接 SnowLuma/OneBot。应用已打开时，首次配置后需重新启动应用以重新发现数据源。

已有归档服务的启动方式：

双击桌面 **QQ 聊天归档**，或者运行本目录的 `启动聊天归档.cmd`。页面可以按会话浏览、搜索消息和点击图片打开已保存的文件。搜索 `[图片]` 可以找到包含独立图片段的消息。页面关闭后，后台服务继续采集。Windows 重启后，打开一次快捷方式即可启动归档服务。

### 手机 / 平板访问（可选，仅可信局域网）

归档服务默认只监听 `127.0.0.1`，手机无法直接打开。需要在 `config.json` 显式开启后才会监听局域网地址：

```json
"lan_access": true
```

如果本机有多个网卡或主机名解析不到目标地址，也可以只放行指定来源（条目可带 `http://`，端口可省略，默认使用 `port`）：

```json
"allowed_hosts": ["192.168.1.50:6296"]
```

然后让手机与电脑连同一个 Wi-Fi，用 `http://<电脑局域网IP>:6296/?token=<ui_token>` 打开一次。页面会把 token 存入浏览器本地并立即从地址栏清掉，之后可直接访问 `http://<电脑局域网IP>:6296/`。首次访问若失败，检查 Windows 防火墙是否放行该端口、两台设备是否在同一网段，以及 `allowed_hosts` 是否包含实际访问的 IP。

`lan_access` 会把归档页面暴露给同一局域网内的设备；只在可信网络临时开启，用完后改回 `false` 并重启归档服务。API 仍然要求 token，`/static/`、`/` 和 `/health` 之外的接口没有 token 会返回 401。

- 实时消息来自已连接主号的 SnowLuma。归档使用独立的 OneBot 连接，发送和接收事件先写入本机日志表，再归并到聊天记录。重连时会尝试补拉最近的会话，页面会显示剩余缺口和失败会话数。
- 历史消息读 QQ Dump 生成的明文快照。应用里先选择一个联系人/群和起止日期，再点击「拉取所选会话」；归档服务会按这个范围触发一次增量导入，其他会话的正文不会被读取。取了新快照后也可运行 `导入历史记录.cmd`，程序会重新索引 QQ 图片缓存，并继续导入。相同快照支持断点续导。
- 图片保存在 `data/images`，按 SHA-256 共用相同文件，保留取得的原始字节。实时优先，历史图片从 QQ 缓存复制。原图不可用时，页面会标记已取得的预览图或缺失状态。QQ 重新加载图片后可以重新索引缓存，并在页面点击 **重试缺失图片**。
- `data/archive.sqlite3` 保存原始事件、历史消息数据、会话和图片定位信息。备份时一起备份数据库和 `data/images`。服务运行期间，请使用支持 SQLite 在线备份的工具生成数据库副本。本版包含图片保存和预览，OCR 和 AstrBot 查询插件待接入。

## 运行与诊断

- 查看进度：`.venv\Scripts\python.exe archive.py stats`。
- 历史导入中断时：用相同 `--table`、`--peer`、`--date-from`、`--date-to` 重新运行 `archive.py import`，会从该范围最近一次已提交批次继续。
- 对照本地快照与已采集消息：`.venv\Scripts\python.exe archive.py reconcile-snapshot`，只归并序号、会话、时间和内容相符的记录。
- 测试：`.venv\Scripts\python.exe -m unittest -q test_archive`。
- 如需重新应用归档连接：`.venv\Scripts\python.exe connect_source.py`。加 `--disconnect` 可以移除归档连接。连接配置会在修改前备份到 `backups`。
