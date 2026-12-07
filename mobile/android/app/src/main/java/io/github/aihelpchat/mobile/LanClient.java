package io.github.aihelpchat.mobile;

import android.content.Context;
import org.json.JSONObject;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.concurrent.Executors;

final class LanClient {
    private static boolean busy;
    private static JSONObject preview;
    private static String status = "尚未连接";
    private static boolean historyBusy;
    private static String historyStatus = "尚未连接电脑";
    private static int historyAdded;
    private static int historyTotal;
    private static boolean importBusy;
    private static String importStatus = "尚未从电脑加载过会话";
    private static String importedId = "";
    private static String importedName = "";
    private static int importedCount;
    private static final java.util.concurrent.ExecutorService executor = Executors.newSingleThreadExecutor();
    private static final java.util.concurrent.ExecutorService historyExecutor = Executors.newSingleThreadExecutor();
    private static final java.util.concurrent.ExecutorService importExecutor = Executors.newSingleThreadExecutor();

    static synchronized JSONObject state() throws Exception {
        return new JSONObject().put("busy", busy).put("status", status)
            .put("packet", preview == null ? JSONObject.NULL : preview)
            .put("historyBusy", historyBusy).put("historyStatus", historyStatus)
            .put("historyAdded", historyAdded).put("historyTotal", historyTotal)
            .put("importBusy", importBusy).put("importStatus", importStatus)
            .put("importedId", importedId).put("importedName", importedName)
            .put("importedCount", importedCount);
    }

    static synchronized void resetHistory() {
        historyBusy = false;
        historyStatus = "尚未连接电脑";
        historyAdded = 0;
        historyTotal = 0;
        importBusy = false;
        importStatus = "尚未从电脑加载过会话";
        importedId = "";
        importedName = "";
        importedCount = 0;
    }

    static void importCurrent(Context context, String link) throws Exception {
        URI uri = LanPolicy.validate(link);
        synchronized (LanClient.class) {
            if (importBusy) throw new IllegalArgumentException("正在从电脑加载，请稍候");
            importBusy = true;
            importStatus = "正在读取电脑当前对话…";
            importedId = "";
            importedName = "";
            importedCount = 0;
        }
        Context app = context.getApplicationContext();
        importExecutor.execute(() -> {
            try {
                JSONObject result = exchange(uri, new JSONObject().put("action", "pull"));
                JSONObject packet = SessionTransfer.clean(result.getJSONObject("packet"));
                JSONObject session = packet.getJSONObject("session");
                String id = SessionTransfer.apply(app, packet, "", true);
                context.getSharedPreferences("MainActivity", Context.MODE_PRIVATE).edit()
                    .putString("activePeer", id).commit();
                ChatNotificationService.refreshActive();
                synchronized (LanClient.class) {
                    importedId = id;
                    importedName = session.optString("name", "电脑会话");
                    importedCount = packet.getJSONArray("messages").length();
                    importStatus = "已载入「" + importedName + "」 · " + importedCount
                        + " 条电脑历史 · 增量监听已开启；请在 QQ/微信关闭该联系人免打扰，后续新消息会自动续写进历史";
                }
            } catch (Exception error) {
                synchronized (LanClient.class) {
                    importStatus = error instanceof IllegalArgumentException ? error.getMessage()
                        : "从电脑加载失败，请确认同一 Wi-Fi、电脑共享已启用及防火墙允许；未修改会话";
                }
            } finally {
                synchronized (LanClient.class) { importBusy = false; }
            }
        });
    }

    static void start(Context context, String link, JSONObject packet) throws Exception {
        URI uri = LanPolicy.validate(link);
        synchronized (LanClient.class) {
            if (busy) throw new IllegalArgumentException("正在传输，请稍候");
            busy = true;
            preview = null;
            status = "正在连接电脑并加密传输…";
        }
        executor.execute(() -> {
            try {
                JSONObject request = new JSONObject().put("action", packet == null ? "pull" : "push");
                if (packet != null) request.put("packet", SessionTransfer.clean(packet));
                JSONObject result = exchange(uri, request);
                synchronized (LanClient.class) {
                    preview = packet == null ? SessionTransfer.clean(result.getJSONObject("packet")) : null;
                    JSONObject session = preview == null ? null : preview.getJSONObject("session");
                    status = preview == null ? "已发送到电脑，等待电脑确认导入；尚未应用"
                        : ("收到预览：" + session.optString("platform") + " · " + session.optString("name")
                           + " · " + preview.getJSONArray("messages").length() + " 条，"
                           + session.optString("date_from") + " 至 " + session.optString("date_to")
                           + "；请核对接收对象后确认");
                }
            } catch (Exception error) {
                synchronized (LanClient.class) {
                    status = error instanceof IllegalArgumentException ? error.getMessage()
                        : "连接失败，请确认同一 Wi-Fi、电脑共享已启用及防火墙允许；未修改会话";
                }
            } finally {
                synchronized (LanClient.class) { busy = false; }
            }
        });
    }

    static void syncHistory(Context context, String link, String id, String name, String platform) throws Exception {
        URI uri = LanPolicy.validate(link);
        synchronized (LanClient.class) {
            if (historyBusy) throw new IllegalArgumentException("正在从电脑同步，请稍候");
            historyBusy = true;
            historyStatus = "正在从电脑读取当前会话历史…";
            historyAdded = 0;
            historyTotal = 0;
        }
        Context app = context.getApplicationContext();
        historyExecutor.execute(() -> {
            try {
                JSONObject request = new JSONObject().put("action", "history")
                    .put("name", name).put("platform", platform);
                JSONObject result = exchange(uri, request);
                if (!result.optBoolean("ok"))
                    throw new IllegalArgumentException(result.optString("error", "电脑端没有返回历史"));
                JSONObject merged = SessionTransfer.mergeHistory(app, result.getJSONObject("packet"), id);
                synchronized (LanClient.class) {
                    historyAdded = merged.optInt("added");
                    historyTotal = merged.optInt("total");
                    historyStatus = historyAdded > 0
                        ? "已从电脑补齐 " + historyAdded + " 条历史 · 当前共 " + historyTotal + " 条上下文；监听与自动生成未改动"
                        : "电脑历史已是最新 · 当前共 " + historyTotal + " 条上下文；监听与自动生成未改动";
                }
            } catch (Exception error) {
                synchronized (LanClient.class) {
                    historyStatus = error instanceof IllegalArgumentException ? error.getMessage()
                        : "从电脑同步失败，请确认同一 Wi-Fi、电脑共享已启用及防火墙允许；未修改会话";
                }
            } finally {
                synchronized (LanClient.class) { historyBusy = false; }
            }
        });
    }

    private static JSONObject exchange(URI uri, JSONObject request) throws Exception {
        HttpURLConnection connection = null;
        try {
            byte[] key = Base64.getUrlDecoder().decode(uri.getFragment().substring(5));
            byte[] nonce = new byte[12];
            new SecureRandom().nextBytes(nonce);
            JSONObject envelope = new JSONObject()
                .put("nonce", Base64.getEncoder().encodeToString(nonce))
                .put("data", Base64.getEncoder().encodeToString(
                    LanPolicy.crypt(true, key, nonce, request.toString().getBytes(StandardCharsets.UTF_8), "request")));
            connection = (HttpURLConnection) new URI("http", null, uri.getHost(), uri.getPort(),
                "/exchange", null, null).toURL().openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(5000);
            connection.setReadTimeout(15000);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            try (var out = connection.getOutputStream()) {
                out.write(envelope.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (connection.getResponseCode() != 200)
                throw new IllegalArgumentException("电脑未接受连接；请重新启用共享并复制新链接");
            byte[] bytes;
            try (var input = connection.getInputStream(); var output = new java.io.ByteArrayOutputStream()) {
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    output.write(buffer, 0, count);
                    if (output.size() > 1024 * 1024) throw new IllegalArgumentException("共享数据过大");
                }
                bytes = output.toByteArray();
            }
            JSONObject response = new JSONObject(new String(bytes, StandardCharsets.UTF_8));
            byte[] plain = LanPolicy.crypt(false, key,
                Base64.getDecoder().decode(response.getString("nonce")),
                Base64.getDecoder().decode(response.getString("data")), "response");
            JSONObject result = new JSONObject(new String(plain, StandardCharsets.UTF_8));
            if (!Base64.getEncoder().encodeToString(nonce).equals(result.optString("request_nonce")))
                throw new IllegalArgumentException("收到的共享结果不属于本次请求，请重试");
            if (!result.optBoolean("ok"))
                throw new IllegalArgumentException(result.optString("error", "传输失败"));
            return result;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }
}
