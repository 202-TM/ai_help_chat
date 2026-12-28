package io.github.aihelpchat.mobile;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import org.json.JSONArray;
import org.json.JSONObject;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

final class LocalStore extends SQLiteOpenHelper {
    private static LocalStore instance;
    static synchronized LocalStore get(Context context) {
        if (instance == null) {
            LocalStore opened = new LocalStore(context.getApplicationContext());
            opened.recoverInterrupted();
            instance = opened;
        }
        return instance;
    }
    private LocalStore(Context context) { this(context, "sessions.db"); }
    LocalStore(Context context, String name) { super(context, name, null, 1); }
    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE peers(id TEXT PRIMARY KEY, platform TEXT, name TEXT, kind TEXT)");
        db.execSQL("CREATE TABLE sessions(id TEXT PRIMARY KEY, config TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT '等待新消息', candidates TEXT NOT NULL DEFAULT '[]')");
        db.execSQL("CREATE TABLE messages(peer TEXT NOT NULL, id TEXT NOT NULL, ts INTEGER NOT NULL, mine INTEGER NOT NULL, sender TEXT, body TEXT NOT NULL, PRIMARY KEY(peer,id))");
        db.execSQL("CREATE INDEX messages_time ON messages(peer,ts)");
    }
    @Override public void onUpgrade(SQLiteDatabase db, int old, int next) { throw new IllegalStateException("Unsupported schema migration"); }
    synchronized void rememberPeer(String id, String platform, String name, String kind) {
        ContentValues values = new ContentValues(); values.put("id", id); values.put("platform", platform);
        values.put("name", name); values.put("kind", kind);
        getWritableDatabase().insertWithOnConflict("peers", null, values, SQLiteDatabase.CONFLICT_REPLACE);
    }
    synchronized JSONObject session(String id) throws Exception {
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT config,revision,status,candidates FROM sessions WHERE id=?", new String[]{id})) {
            if (!cursor.moveToFirst()) return null;
            JSONObject value = new JSONObject(cursor.getString(0));
            return value.put("revision", cursor.getLong(1)).put("status", cursor.getString(2)).put("candidates", new JSONArray(cursor.getString(3)));
        }
    }
    /** Prefer the stable peer id, but carry an existing selection forward from older per-key identities. */
    synchronized String resolvePeer(String candidate, String platform, String name) throws Exception {
        String preferred = preferredPeer(platform, name);
        if (preferred != null) return preferred;
        String target = NotificationIdentity.normalizeTitle(name);
        if (target.isEmpty()) return candidate;
        // Reuse an existing identity even before a session is selected, so older ghosts do not multiply.
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,name FROM peers WHERE platform=? ORDER BY id", new String[]{platform})) {
            while (cursor.moveToNext()) {
                if (target.equals(NotificationIdentity.normalizeTitle(cursor.getString(1)))) return cursor.getString(0);
            }
        }
        return candidate;
    }
    /** Id the UI should keep for the stored selection when duplicates already exist. */
    synchronized String canonicalPeer(String id) throws Exception {
        if (id == null) return "";
        if (id.isEmpty()) return "";
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT platform,name FROM peers WHERE id=?", new String[]{id})) {
            if (!cursor.moveToFirst()) {
                // The stored id was merged away by an older build. Fall back to the
                // richest existing session so the UI never opens on a dead selection.
                String fallback = richestSession();
                return fallback == null ? id : fallback;
            }
            String preferred = preferredPeer(cursor.getString(0), cursor.getString(1));
            return preferred == null ? id : preferred;
        }
    }
    private synchronized String richestSession() {
        try (Cursor cursor = getReadableDatabase().rawQuery(
            "SELECT s.id FROM sessions s LEFT JOIN messages m ON m.peer=s.id GROUP BY s.id ORDER BY COUNT(m.id) DESC,s.id LIMIT 1", null)) {
            return cursor.moveToFirst() ? cursor.getString(0) : null;
        } catch (Exception error) {
            return null;
        }
    }
    private synchronized String preferredPeer(String platform, String name) throws Exception {
        String target = NotificationIdentity.normalizeTitle(name);
        if (target.isEmpty()) return null;
        String best = null;
        long bestCount = -1, bestListen = -1, bestRevision = -1;
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,name FROM peers WHERE platform=? ORDER BY id", new String[]{platform})) {
            while (cursor.moveToNext()) {
                if (!target.equals(NotificationIdentity.normalizeTitle(cursor.getString(1)))) continue;
                String id = cursor.getString(0);
                JSONObject scope = session(id);
                if (scope == null) continue;
                long count = messageCount(id);
                long listen = scope.optLong("listenFrom"), revision = scope.optLong("revision");
                if (best == null || count > bestCount || (count == bestCount && revision > bestRevision)
                    || (count == bestCount && revision == bestRevision && listen > bestListen)) {
                    best = id; bestCount = count; bestListen = listen; bestRevision = revision;
                }
            }
        }
        return best;
    }
    /** Existing notification peer that describes the same conversation as a PC import. */
    synchronized String peerForImport(String platform, String name) throws Exception {
        String target = NotificationIdentity.normalizeTitle(name);
        if (target.isEmpty()) return null;
        String best = null;
        long bestCount = -1;
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,name FROM peers WHERE platform=? ORDER BY id", new String[]{platform})) {
            while (cursor.moveToNext()) {
                String id = cursor.getString(0);
                if (id.startsWith("import:")) continue;
                if (!target.equals(NotificationIdentity.normalizeTitle(cursor.getString(1)))) continue;
                long count = messageCount(id);
                if (best == null || count > bestCount) { best = id; bestCount = count; }
            }
        }
        return best;
    }
    /**
     * Apply imported PC history metadata to a peer without stopping an existing listener.
     * Direct PC imports can enable incremental listening right away (with auto-generation off)
     * so subsequent unmuted notifications keep appending to the same history thread.
     */
    synchronized void absorbImport(String peer, String platform, String name, String dateFrom, String dateTo,
                                   int limit, String persona, String relation, String style, long contextFrom) throws Exception {
        absorbImport(peer, platform, name, dateFrom, dateTo, limit, persona, relation, style, contextFrom, false);
    }
    synchronized void absorbImport(String peer, String platform, String name, String dateFrom, String dateTo,
                                   int limit, String persona, String relation, String style, long contextFrom,
                                   boolean enableListen) throws Exception {
        JSONObject previous = session(peer);
        long from = LocalDate.parse(dateFrom).atStartOfDay(ZoneId.of("Asia/Shanghai")).toInstant().toEpochMilli();
        long to = LocalDate.parse(dateTo).plusDays(1).atStartOfDay(ZoneId.of("Asia/Shanghai")).toInstant().toEpochMilli();
        if (from >= to) throw new IllegalArgumentException("开始日期不能晚于结束日期");
        long now = System.currentTimeMillis();
        JSONObject clean;
        String status;
        if (previous == null) {
            long listenFrom = enableListen ? now : 0;
            long mergedContext = contextFrom > 0
                ? (listenFrom > 0 ? Math.min(contextFrom, listenFrom) : contextFrom)
                : listenFrom;
            clean = new JSONObject().put("id", peer).put("dateFrom", dateFrom).put("dateTo", dateTo)
                .put("source", platform).put("from", from).put("to", to).put("listenFrom", listenFrom)
                .put("contextFrom", mergedContext).put("auto", false)
                .put("limit", Math.max(3, Math.min(30, limit)))
                .put("persona", persona == null ? "" : persona)
                .put("relation", relation == null ? "" : relation)
                .put("style", style == null ? "" : style);
            status = enableListen
                ? "已载入电脑历史 · 增量监听已开启（请关闭该联系人免打扰）"
                : "已导入上下文 · 监听与自动生成已暂停";
        } else {
            clean = new JSONObject(previous.toString());
            clean.remove("revision"); clean.remove("status"); clean.remove("candidates");
            if (previous.optLong("listenFrom") == 0 && messageCount(peer) == 0) {
                clean.put("dateFrom", dateFrom).put("dateTo", dateTo).put("from", from).put("to", to);
            }
            long listenFrom = previous.optLong("listenFrom");
            if (listenFrom == 0 && enableListen) {
                listenFrom = now;
                clean.put("listenFrom", listenFrom);
            }
            long existingContext = previous.optLong("contextFrom", listenFrom);
            long merged = existingContext <= 0 ? contextFrom
                : (contextFrom <= 0 ? existingContext : Math.min(existingContext, contextFrom));
            if (listenFrom > 0) merged = merged <= 0 ? listenFrom : Math.min(merged, listenFrom);
            clean.put("contextFrom", merged);
            if (clean.optInt("limit", 10) < limit) clean.put("limit", Math.max(3, Math.min(30, limit)));
            if (clean.optString("persona", "").isEmpty() && persona != null && !persona.isEmpty()) clean.put("persona", persona);
            status = listenFrom > 0
                ? "已合并电脑历史 · 增量监听中（关闭免打扰即可持续记录）"
                : "已导入上下文 · 监听与自动生成已暂停";
        }
        ContentValues row = new ContentValues();
        row.put("id", peer);
        row.put("config", clean.toString());
        row.put("revision", previous == null ? 1 : previous.optLong("revision") + 1);
        row.put("status", status);
        row.put("candidates", "[]");
        getWritableDatabase().insertWithOnConflict("sessions", null, row, SQLiteDatabase.CONFLICT_REPLACE);
    }
    synchronized long messageCount(String peer) {
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT COUNT(*) FROM messages WHERE peer=?", new String[]{peer})) {
            return cursor.moveToFirst() ? cursor.getLong(0) : 0;
        }
    }
    /** Ensures an explicitly selected peer has an active listening session (auto-generation off). */
    synchronized JSONObject ensureSession(String id, String source) throws Exception {
        if (id == null || id.trim().isEmpty()) throw new IllegalArgumentException("请先选择一个聊天对象");
        if (id.startsWith("import:")) return session(id);
        String platform = null;
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT platform FROM peers WHERE id=?", new String[]{id})) {
            if (!cursor.moveToFirst()) throw new IllegalArgumentException("请从列表选择通知会话");
            platform = cursor.getString(0);
        }
        JSONObject existing = session(id);
        if (existing != null) return existing;
        LocalDate today = LocalDate.now(ZoneId.of("Asia/Shanghai"));
        String dateFrom = today.minusDays(29).toString();
        String dateTo = today.toString();
        long from = today.minusDays(29).atStartOfDay(ZoneId.of("Asia/Shanghai")).toInstant().toEpochMilli();
        long to = today.plusDays(1).atStartOfDay(ZoneId.of("Asia/Shanghai")).toInstant().toEpochMilli();
        long now = System.currentTimeMillis();
        String cleanSource = (source != null && (source.equals("all") || source.equals("qq") || source.equals("wechat")))
            ? source : (platform == null || platform.isEmpty() ? "all" : platform);
        JSONObject clean = new JSONObject().put("id", id).put("dateFrom", dateFrom)
            .put("source", cleanSource)
            .put("dateTo", dateTo).put("from", from).put("to", to).put("listenFrom", now).put("contextFrom", now)
            .put("auto", false).put("limit", 10)
            .put("persona", "warm").put("pursuitLevel", 0).put("relation", "").put("style", "");
        ContentValues row = new ContentValues();
        row.put("id", id); row.put("config", clean.toString()); row.put("revision", 1L);
        row.put("status", "已开启监听 · 正在获取通知上下文"); row.put("candidates", "[]");
        getWritableDatabase().insertWithOnConflict("sessions", null, row, SQLiteDatabase.CONFLICT_REPLACE);
        return session(id);
    }
    /** Returns the latest N messages for UI context preview in chronological order (oldest -> newest). */
    synchronized JSONArray recentMessages(String peer, int limit) throws Exception {
        JSONArray result = new JSONArray();
        if (peer == null || peer.trim().isEmpty()) return result;
        int cap = Math.max(1, Math.min(20, limit));
        List<JSONObject> rows = new ArrayList<>();
        try (Cursor cursor = getReadableDatabase().rawQuery(
            "SELECT ts,mine,sender,body FROM messages WHERE peer=? ORDER BY ts DESC,rowid DESC LIMIT ?",
            new String[]{peer, String.valueOf(cap)})) {
            while (cursor.moveToNext()) {
                rows.add(new JSONObject().put("ts", cursor.getLong(0))
                    .put("mine", cursor.getInt(1) == 1)
                    .put("sender", cursor.getString(2))
                    .put("text", cursor.getString(3)));
            }
        }
        for (int i = rows.size() - 1; i >= 0; i--) result.put(rows.get(i));
        return result;
    }
    /** Lets the user paste chat snippets directly into the selected peer's context (no auto-generation). */
    synchronized int appendManualContext(String peer, String rawText) throws Exception {
        if (peer == null || peer.trim().isEmpty()) throw new IllegalArgumentException("请先选择一个聊天对象");
        String peerName = "对方";
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT name FROM peers WHERE id=?", new String[]{peer})) {
            if (!cursor.moveToFirst()) throw new IllegalArgumentException("会话不存在，请重新选择联系人");
            String n = NotificationIdentity.normalizeTitle(cursor.getString(0));
            if (!n.isEmpty()) peerName = n;
        }
        if (session(peer) == null) ensureSession(peer, "all");
        if (rawText == null || rawText.trim().isEmpty()) throw new IllegalArgumentException("请粘贴至少一条聊天内容");
        String[] rawLines = rawText.split("\\r?\\n");
        List<String> lines = new ArrayList<>();
        for (String line : rawLines) {
            String trimmed = line.trim();
            if (!trimmed.isEmpty()) lines.add(trimmed);
            if (lines.size() >= 30) break;
        }
        if (lines.isEmpty()) throw new IllegalArgumentException("请粘贴至少一条聊天内容");
        long now = System.currentTimeMillis();
        int added = 0;
        for (int i = 0; i < lines.size(); i++) {
            String line = lines.get(i);
            boolean mine = false;
            String sender = peerName;
            String text = line;
            if (line.startsWith("我:") || line.startsWith("我：")) {
                mine = true; sender = "我"; text = line.substring(2).trim();
            } else if (line.startsWith("对方:") || line.startsWith("对方：")) {
                mine = false; sender = peerName; text = line.substring(3).trim();
            } else {
                String[] pair = NotificationIdentity.splitSenderAndText(line, peerName, false);
                sender = pair[0]; text = pair[1];
            }
            if (text.isEmpty()) continue;
            long ts = Math.max(1L, now - (lines.size() - i) * 1000L);
            String id = NotificationIdentity.digest("manual:" + peer + ":" + ts + ":" + i + ":" + mine + ":" + text);
            if (appendBackfill(peer, id, ts, mine, sender, text)) added++;
        }
        return added;
    }
    /**
     * One-time-per-launch cleanup for identities created by older builds: keep the visible
     * representative of each conversation, drop empty duplicate sessions and stale ghost peers.
     * Sessions that still hold messages are never deleted.
     */
    synchronized Map<String, String> consolidateDuplicates() throws Exception {
        Map<String, String> remapped = new LinkedHashMap<>();
        // A NULL primary key from an older interrupted write breaks every
        // "NOT IN (SELECT id FROM sessions)" comparison in SQLite. Drop it first.
        getWritableDatabase().execSQL("DELETE FROM sessions WHERE id IS NULL");
        // Merge old per-notification identities that describe the same visible
        // conversation. Messages are moved to the representative, so the user
        // sees one row and generation keeps every collected message.
        Map<String, List<String>> groups = new LinkedHashMap<>();
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,platform,name FROM peers", null)) {
            while (cursor.moveToNext()) {
                String id = cursor.getString(0);
                if (id.startsWith("import:")) continue;
                String key = cursor.getString(1) + "\u0000" + NotificationIdentity.normalizeTitle(cursor.getString(2));
                groups.computeIfAbsent(key, ignored -> new ArrayList<>()).add(id);
            }
        }
        for (List<String> group : groups.values()) {
            if (group.size() < 2) continue;
            String best = null;
            long bestCount = -1, bestRevision = -1, bestListen = -1;
            for (String id : group) {
                JSONObject scope = session(id);
                long count = messageCount(id);
                long revision = scope == null ? -1 : scope.optLong("revision");
                long listen = scope == null ? -1 : scope.optLong("listenFrom");
                JSONObject currentBest = best == null ? null : session(best);
                if (best == null || (scope != null && currentBest == null)
                    || (scope != null && currentBest != null && (count > bestCount
                    || (count == bestCount && revision > bestRevision)
                    || (count == bestCount && revision == bestRevision && listen > bestListen)))) {
                    best = id; bestCount = count; bestRevision = revision; bestListen = listen;
                }
            }
            for (String id : group) {
                if (id.equals(best)) continue;
                getWritableDatabase().execSQL(
                    "INSERT OR IGNORE INTO messages(peer,id,ts,mine,sender,body) SELECT ?,id,ts,mine,sender,body FROM messages WHERE peer=?",
                    new Object[]{best, id});
                try (Cursor cursor = getReadableDatabase().rawQuery("SELECT MIN(ts) FROM messages WHERE peer=?", new String[]{id})) {
                    if (cursor.moveToFirst() && !cursor.isNull(0)) extendContextFrom(best, cursor.getLong(0));
                }
                getWritableDatabase().delete("messages", "peer=?", new String[]{id});
                getWritableDatabase().delete("sessions", "id=?", new String[]{id});
                getWritableDatabase().delete("peers", "id=?", new String[]{id});
            }
        }
        // Older builds stored PC imports as "import:" peers. Promote them so the
        // same contact can start listening, or merge them into a real notification
        // identity that already exists for that conversation.
        List<String> imports = new ArrayList<>();
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id FROM peers WHERE id LIKE 'import:%'", null)) {
            while (cursor.moveToNext()) imports.add(cursor.getString(0));
        }
        for (String importId : imports) {
            String platform = null, name = null;
            try (Cursor cursor = getReadableDatabase().rawQuery("SELECT platform,name FROM peers WHERE id=?", new String[]{importId})) {
                if (cursor.moveToFirst()) { platform = cursor.getString(0); name = cursor.getString(1); }
            }
            if (platform == null || name == null) continue;
            String real = peerForImport(platform, name);
            if (real != null) { mergePeer(importId, real); remapped.put(importId, real); }
            else remapped.put(importId, promoteImportPeer(importId, platform, name));
        }
        // Instrumentation fixtures use a "Synthetic " prefix. If a test build is
        // ever run against the live database, drop its leftover placeholders.
        getWritableDatabase().execSQL("DELETE FROM messages WHERE peer IN(SELECT id FROM peers WHERE name LIKE 'Synthetic %'" +
            " AND id NOT IN(SELECT id FROM sessions))");
        getWritableDatabase().execSQL("DELETE FROM peers WHERE name LIKE 'Synthetic %'" +
            " AND id NOT IN(SELECT id FROM sessions)");
        return remapped;
    }
    private synchronized String mergePeer(String from, String to) throws Exception {
        Set<String> signatures = new HashSet<>();
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT ts,mine,sender,body FROM messages WHERE peer=?", new String[]{to})) {
            while (cursor.moveToNext()) signatures.add(cursor.getLong(0) + "\u0000" + cursor.getInt(1) + "\u0000" + cursor.getString(2) + "\u0000" + cursor.getString(3));
        }
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,ts,mine,sender,body FROM messages WHERE peer=?", new String[]{from})) {
            while (cursor.moveToNext()) {
                String signature = cursor.getLong(1) + "\u0000" + cursor.getInt(2) + "\u0000" + cursor.getString(3) + "\u0000" + cursor.getString(4);
                if (!signatures.add(signature)) continue;
                ContentValues row = new ContentValues();
                row.put("peer", to); row.put("id", cursor.getString(0)); row.put("ts", cursor.getLong(1));
                row.put("mine", cursor.getInt(2)); row.put("sender", cursor.getString(3)); row.put("body", cursor.getString(4));
                getWritableDatabase().insertWithOnConflict("messages", null, row, SQLiteDatabase.CONFLICT_IGNORE);
            }
        }
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT MIN(ts) FROM messages WHERE peer=?", new String[]{from})) {
            if (cursor.moveToFirst() && !cursor.isNull(0)) extendContextFrom(to, cursor.getLong(0));
        }
        JSONObject importSession = session(from);
        if (importSession != null && session(to) == null) {
            JSONObject config = new JSONObject(importSession.toString());
            config.remove("revision"); config.remove("status"); config.remove("candidates");
            config.put("id", to);
            ContentValues row = new ContentValues();
            row.put("id", to); row.put("config", config.toString());
            row.put("revision", importSession.optLong("revision"));
            row.put("status", "已导入上下文 · 监听与自动生成已暂停"); row.put("candidates", "[]");
            getWritableDatabase().insertWithOnConflict("sessions", null, row, SQLiteDatabase.CONFLICT_REPLACE);
        }
        getWritableDatabase().delete("messages", "peer=?", new String[]{from});
        getWritableDatabase().delete("sessions", "id=?", new String[]{from});
        getWritableDatabase().delete("peers", "id=?", new String[]{from});
        return to;
    }
    private synchronized String promoteImportPeer(String from, String platform, String name) throws Exception {
        String target = "peer:" + NotificationIdentity.digest(platform + "\u0000" + NotificationIdentity.normalizeTitle(name));
        if (session(target) != null || messageCount(target) > 0) return mergePeer(from, target);
        JSONObject scope = session(from);
        getWritableDatabase().execSQL("UPDATE peers SET id=?,kind='通知会话' WHERE id=?", new Object[]{target, from});
        getWritableDatabase().execSQL("UPDATE messages SET peer=? WHERE peer=?", new Object[]{target, from});
        if (scope != null) {
            JSONObject config = new JSONObject(scope.toString());
            config.remove("revision"); config.remove("status"); config.remove("candidates");
            config.put("id", target);
            ContentValues row = new ContentValues();
            row.put("id", target); row.put("config", config.toString());
            row.put("revision", scope.optLong("revision"));
            row.put("status", scope.optString("status"));
            JSONArray candidates = scope.optJSONArray("candidates");
            row.put("candidates", candidates == null ? "[]" : candidates.toString());
            getWritableDatabase().insertWithOnConflict("sessions", null, row, SQLiteDatabase.CONFLICT_REPLACE);
            getWritableDatabase().delete("sessions", "id=?", new String[]{from});
        }
        return target;
    }
    synchronized void saveSession(JSONObject value) throws Exception {
        String id = value.getString("id");
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id FROM peers WHERE id=?", new String[]{id})) {
            if (!cursor.moveToFirst()) throw new IllegalArgumentException("请从列表选择通知会话");
        }
        long from = LocalDate.parse(value.getString("dateFrom")).atStartOfDay(ZoneId.of("Asia/Shanghai")).toInstant().toEpochMilli();
        long to = LocalDate.parse(value.getString("dateTo")).plusDays(1).atStartOfDay(ZoneId.of("Asia/Shanghai")).toInstant().toEpochMilli();
        if (from >= to) throw new IllegalArgumentException("开始日期不能晚于结束日期");
        JSONObject previous = session(id);
        boolean listen = value.optBoolean("listen");
        if(listen && id.startsWith("import:"))throw new IllegalArgumentException("这是导入上下文，尚未绑定通知。请先选择真实通知会话，再将内容导入该会话；不能在这里开启监听");
        if (value.optBoolean("auto") && !listen) throw new IllegalArgumentException("自动生成需要持续监听新消息");
        boolean sameRange = previous != null && value.getString("dateFrom").equals(previous.optString("dateFrom"))
            && value.getString("dateTo").equals(previous.optString("dateTo"));
        long listenFrom = listen ? (sameRange && previous.optLong("listenFrom") > 0
            ? previous.optLong("listenFrom") : System.currentTimeMillis()) : 0;
        long contextFrom = sameRange ? previous.optLong("contextFrom", previous.optLong("listenFrom")) : 0;
        if (contextFrom == 0 && listenFrom > 0) contextFrom = listenFrom;
        JSONObject clean = new JSONObject().put("id", id).put("dateFrom", value.getString("dateFrom"))
            .put("source", value.optString("source", "all"))
            .put("dateTo", value.getString("dateTo")).put("from", from).put("to", to).put("listenFrom", listenFrom).put("contextFrom", contextFrom)
            .put("auto", value.optBoolean("auto")).put("limit", Math.max(3, Math.min(30, value.optInt("limit", 10))))
            .put("persona", value.optString("persona", "温和自然").substring(0, Math.min(100, value.optString("persona", "温和自然").length())))
            .put("pursuitLevel", Math.max(0, Math.min(3, value.optInt("pursuitLevel", 0))))
            .put("relation", value.optString("relation", "").substring(0, Math.min(400, value.optString("relation", "").length())))
            .put("style", value.optString("style", "").substring(0, Math.min(200, value.optString("style", "").length())));
        ContentValues row = new ContentValues(); row.put("id", id); row.put("config", clean.toString());
        row.put("revision", previous == null ? 1 : previous.optLong("revision") + 1);
        row.put("status", listen ? "正在监听，等待新消息" : "已暂停监听"); row.put("candidates", "[]");
        getWritableDatabase().insertWithOnConflict("sessions", null, row, SQLiteDatabase.CONFLICT_REPLACE);
    }
    synchronized boolean append(String peer, String id, long ts, boolean mine, String sender, String text) throws Exception {
        return append(peer, id, ts, mine, sender, text, false);
    }
    /** Store a message read from a currently active notification as conversation context. */
    synchronized boolean appendBackfill(String peer, String id, long ts, boolean mine, String sender, String text) throws Exception {
        return append(peer, id, ts, mine, sender, text, true);
    }
    private synchronized boolean append(String peer, String id, long ts, boolean mine, String sender, String text, boolean backfill) throws Exception {
        JSONObject session = session(peer);
        if (session == null || ts > System.currentTimeMillis() + 5000) return false;
        if (!backfill && session.optLong("listenFrom") == 0) return false;
        // Backfill may carry notifications older than listenFrom or outside the
        // selected range. They become context only; automatic generation still
        // requires a new message at or after listenFrom.
        if (!backfill && !RealtimePolicy.inContext(ts, session.optLong("from"), session.optLong("to"),
            session.optLong("contextFrom", session.optLong("listenFrom")))) return false;
        ContentValues row = new ContentValues(); row.put("peer", peer); row.put("id", id); row.put("ts", ts);
        row.put("mine", mine ? 1 : 0); row.put("sender", sender); row.put("body", text.substring(0, Math.min(4000, text.length())));
        boolean added = getWritableDatabase().insertWithOnConflict("messages", null, row, SQLiteDatabase.CONFLICT_IGNORE) != -1;
        if (added) {
            if (backfill) extendContextFrom(peer, ts);
            getWritableDatabase().execSQL("DELETE FROM messages WHERE peer=? AND rowid NOT IN(SELECT rowid FROM messages WHERE peer=? ORDER BY ts DESC,rowid DESC LIMIT 500)",new Object[]{peer,peer});
            getWritableDatabase().execSQL("UPDATE sessions SET revision=revision+1,candidates='[]',status=? WHERE id=?", new Object[]{mine ? "你已发言，等待新消息" : "收到新消息", peer});
        }
        return added;
    }
    private void extendContextFrom(String peer, long ts) throws Exception {
        JSONObject stored = session(peer);
        if (stored == null) return;
        long current = stored.optLong("contextFrom", stored.optLong("listenFrom"));
        long next = current <= 0 ? ts : Math.min(current, ts);
        if (next == current) return;
        JSONObject config = new JSONObject(stored.toString());
        config.remove("revision"); config.remove("status"); config.remove("candidates");
        config.put("contextFrom", next);
        ContentValues row = new ContentValues(); row.put("config", config.toString());
        getWritableDatabase().update("sessions", row, "id=?", new String[]{peer});
    }
    synchronized JSONArray context(JSONObject scope) throws Exception {
        JSONArray result = new JSONArray();
        String sql = "SELECT ts,mine,sender,body FROM messages WHERE peer=? AND ((ts>=? AND ts<?) OR (? > 0 AND ts>=?)) ORDER BY ts DESC,rowid DESC LIMIT ?";
        long contextFrom = scope.optLong("contextFrom", scope.optLong("listenFrom"));
        try (Cursor cursor = getReadableDatabase().rawQuery(sql, new String[]{scope.getString("id"), ""+scope.getLong("from"), ""+scope.getLong("to"), ""+contextFrom, ""+contextFrom, ""+scope.optInt("limit", 10)})) {
            while (cursor.moveToNext()) result.put(new JSONObject().put("ts", cursor.getLong(0)).put("mine", cursor.getInt(1) == 1).put("sender", cursor.getString(2)).put("text", cursor.getString(3)));
        }
        if (result.length() == 0) {
            // The chosen range may not intersect the stored context yet. Manual
            // generation should still use the latest collected messages.
            try (Cursor cursor = getReadableDatabase().rawQuery(
                "SELECT ts,mine,sender,body FROM messages WHERE peer=? ORDER BY ts DESC,rowid DESC LIMIT ?",
                new String[]{scope.getString("id"), ""+scope.optInt("limit", 10)})) {
                while (cursor.moveToNext()) result.put(new JSONObject().put("ts", cursor.getLong(0)).put("mine", cursor.getInt(1) == 1).put("sender", cursor.getString(2)).put("text", cursor.getString(3)));
            }
        }
        return result;
    }
    synchronized void saveCoachingInput(String peer, String goal, String draft) throws Exception {
        JSONObject stored = session(peer);
        if (stored == null) throw new IllegalArgumentException("请先保存当前会话后再设置本轮目的或话术");
        String cleanGoal = goal == null ? "" : goal.trim();
        if (cleanGoal.length() > 300) cleanGoal = cleanGoal.substring(0, 300);
        String cleanDraft = draft == null ? "" : draft.trim();
        if (cleanDraft.length() > 400) cleanDraft = cleanDraft.substring(0, 400);
        if (cleanGoal.equals(stored.optString("goal", "")) && cleanDraft.equals(stored.optString("draft", ""))) return;
        JSONObject config = new JSONObject(stored.toString());
        config.remove("revision"); config.remove("status"); config.remove("candidates");
        config.put("goal", cleanGoal).put("draft", cleanDraft);
        config.remove("coaching");
        ContentValues row = new ContentValues();
        row.put("config", config.toString());
        row.put("revision", stored.optLong("revision") + 1);
        getWritableDatabase().update("sessions", row, "id=?", new String[]{peer});
    }
    synchronized void update(String peer, long revision, String status, JSONArray candidates) {
        update(peer, revision, status, candidates, null);
    }
    synchronized void update(String peer, long revision, String status, JSONArray candidates, JSONObject coaching) {
        ContentValues row = new ContentValues(); row.put("status", status);
        if (candidates != null) row.put("candidates", candidates.toString());
        if (coaching != null) {
            try {
                JSONObject stored = session(peer);
                if (stored != null && stored.optLong("revision") == revision) {
                    JSONObject config = new JSONObject(stored.toString());
                    config.remove("revision"); config.remove("status"); config.remove("candidates");
                    if (coaching.length() > 0) config.put("coaching", coaching);
                    else config.remove("coaching");
                    row.put("config", config.toString());
                }
            } catch (Exception ignored) { }
        }
        getWritableDatabase().update("sessions", row, "id=? AND revision=?", new String[]{peer, ""+revision});
    }
    synchronized void markReplied(String id) {
        getWritableDatabase().execSQL("UPDATE sessions SET revision=revision+1,status='已标记回复，等待新消息',candidates='[]' WHERE id=?",new Object[]{id});
    }
    synchronized void recoverInterrupted() {
        getWritableDatabase().execSQL("UPDATE sessions SET revision=revision+1,status='上次生成已中断，请重新生成',candidates='[]' WHERE status LIKE '%生成回复%' OR status LIKE '%准备生成%' OR status LIKE '%合并连续%'");
    }
    synchronized JSONArray peers() throws Exception {
        List<JSONObject> rows = new ArrayList<>();
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,platform,name,kind FROM peers ORDER BY name,id", null)) {
            while (cursor.moveToNext()) {
                String id = cursor.getString(0);
                JSONObject session = session(id);
                rows.add(new JSONObject().put("id", id).put("platform", cursor.getString(1))
                    .put("name", NotificationIdentity.normalizeTitle(cursor.getString(2))).put("kind", cursor.getString(3))
                    .put("session", session == null ? JSONObject.NULL : session)
                    .put("messageCount", session == null ? 0 : messageCount(id)));
            }
        }
        Map<String, JSONObject> unique = new LinkedHashMap<>();
        for (JSONObject row : rows) {
            String id = row.getString("id");
            if (id.startsWith("import:")) { unique.put(id, row); continue; }
            String key = row.getString("platform") + "\u0000" + NotificationIdentity.normalizeTitle(row.getString("name"));
            JSONObject current = unique.get(key);
            if (current == null || betterPeer(row, current)) unique.put(key, row);
        }
        JSONArray result = new JSONArray();
        for (JSONObject row : unique.values()) result.put(row);
        return result;
    }
    private static boolean betterPeer(JSONObject candidate, JSONObject current) {
        JSONObject a = candidate.optJSONObject("session"), b = current.optJSONObject("session");
        if ((a == null) != (b == null)) return a != null;
        if (a == null) return false;
        int countA = candidate.optInt("messageCount"), countB = current.optInt("messageCount");
        if (countA != countB) return countA > countB;
        long revisionA = a.optLong("revision"), revisionB = b.optLong("revision");
        if (revisionA != revisionB) return revisionA > revisionB;
        return a.optLong("listenFrom") > b.optLong("listenFrom");
    }
}
