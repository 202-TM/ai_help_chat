---
name: ai-help-chat-query
description: 查询本机 AI-Help-Chat 的 QQ 归档及微信 Moect 记录，支持搜索群或联系人、读取指定会话、按日期和关键词查找发言。
---

在仓库根目录用项目 Python 环境运行查询脚本。聊天窗口和助手界面可以关闭。

```powershell
$py = '.\.venv\Scripts\python.exe'
$query = '.\.agents\skills\ai-help-chat-query\scripts\query.py'
& $py -B -X utf8 $query wechat chats --name '羽毛球'
& $py -B -X utf8 $query qq chats --name '项目组'
& $py -B -X utf8 $query wechat messages --kind group --peer '<上一步的 peer>' --date today --contains '报名'
& $py -B -X utf8 $query qq messages --kind private --peer '<上一步的 peer>' --limit 15
```

先用 `chats` 找到用户指定的会话。使用返回的 `peer` 和 `kind` 读取消息；重名且无法区分时，请用户选择。脚本输出 JSON，消息按时间升序排列。`--date` 接受北京时间的 `today` 或 `YYYY-MM-DD`，默认返回最近 20 条匹配。要理解一句话的含义，可去掉关键词、保留会话与日期读取上下文。

QQ 使用配置主号的 SQLite 归档，以只读模式打开。优先使用 `AI_HELP_CHAT_QQ_ARCHIVE_CONFIG`，其次是仓库的 `services/qq_chat_archive/config.json`，最后尝试用户目录的 `Apps/QQ-Chat-Archive/config.json`。微信复用项目的 MoectReader，来源可能是本地库或历史快照。查询微信默认扫描最近 500 条，可用 `--scan` 增至 10000；结合返回的时间范围与 `scan_may_be_incomplete` 说明覆盖范围。查询不到不能证明当天没有相关发言。
