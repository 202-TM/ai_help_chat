package io.github.aihelpchat.mobile;

import android.content.Context;
import org.json.JSONObject;

/** Setup progress is private, restartable and never contains an API key. */
final class SetupState {
    static JSONObject normalizeDraft(JSONObject input) throws Exception {
        JSONObject clean = new JSONObject();
        for (String name : new String[]{"id", "source", "dateFrom", "dateTo", "persona", "relation", "style"}) {
            String value = input.optString(name, "");
            clean.put(name, value.substring(0, Math.min(name.equals("relation") ? 400 : 200, value.length())));
        }
        clean.put("step", Math.max(0, Math.min(3, input.optInt("step"))));
        clean.put("limit", Math.max(3, Math.min(30, input.optInt("limit", 10))));
        clean.put("pursuitLevel", Math.max(0, Math.min(3, input.optInt("pursuitLevel", 0))));
        clean.put("listen", input.optBoolean("listen", true)).put("auto", input.optBoolean("auto"));
        return clean;
    }
    static void saveDraft(Context context, JSONObject value) throws Exception {
        if (!context.getSharedPreferences("setup", 0).edit().putString("draft", normalizeDraft(value).toString()).commit())
            throw new IllegalArgumentException("引导进度未保存，请重试");
    }
    static JSONObject draft(Context context) throws Exception {
        return new JSONObject(context.getSharedPreferences("setup", 0).getString("draft", "{}"));
    }
    static void checkReady(boolean hasKey, boolean granted, boolean connected, JSONObject scope) throws Exception {
        if (!hasKey) throw new IllegalArgumentException("请先在模型步骤保存 API Key");
        if (!granted || !connected) throw new IllegalArgumentException("通知接收尚未连接，请返回授权步骤确认");
        if (scope == null) throw new IllegalArgumentException("请先选择一个会话并保存范围");
        if (scope.optBoolean("auto") && scope.optLong("listenFrom") == 0)
            throw new IllegalArgumentException("自动生成需要开启持续监听");
    }
}
