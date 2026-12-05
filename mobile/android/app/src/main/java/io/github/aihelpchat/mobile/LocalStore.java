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
            .put("relation", value.optString("relation", "").substring(0, Math.min(400, value.optString("relation", "").length())))
            .put("style", value.optString("style", "").substring(0, Math.min(200, value.optString("style", "").length())));
        ContentValues row = new ContentValues(); row.put("id", id); row.put("config", clean.toString());
        row.put("revision", previous == null ? 1 : previous.optLong("revision") + 1);
        row.put("status", listen ? "正在监听，等待新消息" : "已暂停监听"); row.put("candidates", "[]");
        getWritableDatabase().insertWithOnConflict("sessions", null, row, SQLiteDatabase.CONFLICT_REPLACE);
    }
    synchronized boolean append(String peer, String id, long ts, boolean mine, String sender, String text) throws Exception {
        JSONObject session = session(peer);
        if (session == null || session.optLong("listenFrom") == 0 || ts < session.optLong("listenFrom") || ts > System.currentTimeMillis() + 5000) return false;
        ContentValues row = new ContentValues(); row.put("peer", peer); row.put("id", id); row.put("ts", ts);
        row.put("mine", mine ? 1 : 0); row.put("sender", sender); row.put("body", text.substring(0, Math.min(4000, text.length())));
        boolean added = getWritableDatabase().insertWithOnConflict("messages", null, row, SQLiteDatabase.CONFLICT_IGNORE) != -1;
        if (added) {
            getWritableDatabase().execSQL("DELETE FROM messages WHERE peer=? AND rowid NOT IN(SELECT rowid FROM messages WHERE peer=? ORDER BY ts DESC,rowid DESC LIMIT 500)",new Object[]{peer,peer});
            getWritableDatabase().execSQL("UPDATE sessions SET revision=revision+1,candidates='[]',status=? WHERE id=?", new Object[]{mine ? "你已发言，等待新消息" : "收到新消息", peer});
        }
        return added;
    }
    synchronized JSONArray context(JSONObject scope) throws Exception {
        JSONArray result = new JSONArray();
        String sql = "SELECT ts,mine,sender,body FROM messages WHERE peer=? AND ((ts>=? AND ts<?) OR (? > 0 AND ts>=?)) ORDER BY ts DESC,rowid DESC LIMIT ?";
        long contextFrom = scope.optLong("contextFrom", scope.optLong("listenFrom"));
        try (Cursor cursor = getReadableDatabase().rawQuery(sql, new String[]{scope.getString("id"), ""+scope.getLong("from"), ""+scope.getLong("to"), ""+contextFrom, ""+contextFrom, ""+scope.optInt("limit", 10)})) {
            while (cursor.moveToNext()) result.put(new JSONObject().put("ts", cursor.getLong(0)).put("mine", cursor.getInt(1) == 1).put("sender", cursor.getString(2)).put("text", cursor.getString(3)));
        }
        return result;
    }
    synchronized void update(String peer, long revision, String status, JSONArray candidates) {
        ContentValues row = new ContentValues(); row.put("status", status);
        if (candidates != null) row.put("candidates", candidates.toString());
        getWritableDatabase().update("sessions", row, "id=? AND revision=?", new String[]{peer, ""+revision});
    }
    synchronized void markReplied(String id) {
        getWritableDatabase().execSQL("UPDATE sessions SET revision=revision+1,status='已标记回复，等待新消息',candidates='[]' WHERE id=?",new Object[]{id});
    }
    synchronized void recoverInterrupted() {
        getWritableDatabase().execSQL("UPDATE sessions SET revision=revision+1,status='上次生成已中断，请重新生成',candidates='[]' WHERE status LIKE '%生成回复%' OR status LIKE '%准备生成%' OR status LIKE '%合并连续%'");
    }
    synchronized JSONArray peers() throws Exception {
        JSONArray result = new JSONArray();
        try (Cursor cursor = getReadableDatabase().rawQuery("SELECT id,platform,name,kind FROM peers ORDER BY name", null)) {
            while (cursor.moveToNext()) {
                String id = cursor.getString(0);
                JSONObject session = session(id);
                result.put(new JSONObject().put("id", id).put("platform", cursor.getString(1)).put("name", cursor.getString(2)).put("kind", cursor.getString(3)).put("session", session == null ? JSONObject.NULL : session));
            }
        }
        return result;
    }
}
