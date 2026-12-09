package io.github.aihelpchat.mobile;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ComponentName;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.service.notification.NotificationListenerService;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import java.util.Map;
import android.webkit.WebViewClient;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private WebView web;
    private long lastRebindAttempt;
    private long lastRefreshAttempt;
    @android.annotation.SuppressLint("SetJavaScriptEnabled") // Bundled assets only; navigation, file/content access and mixed content blocked.
    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        LocalStore store = LocalStore.get(this);
        try {
            Map<String, String> remapped = store.consolidateDuplicates();
            String savedPeer = getPreferences(0).getString("activePeer", "");
            if (savedPeer != null && remapped.containsKey(savedPeer)) {
                savedPeer = remapped.get(savedPeer);
                getPreferences(0).edit().putString("activePeer", savedPeer).commit();
            }
            String canonical = store.canonicalPeer(savedPeer);
            if (!canonical.equals(savedPeer)) getPreferences(0).edit().putString("activePeer", canonical).commit();
        } catch (Exception error) {
            // Keep the stored data when cleanup cannot run, but leave a trace.
            android.util.Log.w("aihelp", "conversation consolidation failed", error);
        }
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.getSettings().setDomStorageEnabled(false);
        web.getSettings().setMixedContentMode(android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.addJavascriptInterface(new Bridge(), "Native");
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) { return true; }
        });
        setContentView(web);
        web.loadUrl("file:///android_asset/index.html");
    }
    @Override protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        ChatNotificationService.refreshActive();
        ComponentName listener = new ComponentName(this, ChatNotificationService.class);
        NotificationListenerService.requestRebind(listener);
        if (web == null || ChatNotificationService.connected || !notificationGranted()) return;
        // Some systems keep an approved listener unbound until a second explicit rebind.
        web.postDelayed(() -> {
            if (!ChatNotificationService.connected && notificationGranted())
                NotificationListenerService.requestRebind(listener);
        }, 1200);
    }
    @Override protected void onPause() { if (web != null) web.onPause(); super.onPause(); }
    @Override protected void onDestroy() { web.removeJavascriptInterface("Native"); web.destroy(); super.onDestroy(); }
    private boolean installed(String pkg) {
        try { getPackageManager().getPackageInfo(pkg, 0); return true; } catch (Exception ignored) { return false; }
    }
    private String appVersionName() {
        try {
            String name = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            return name == null ? "" : name;
        } catch (Exception ignored) {
            return "";
        }
    }
    private boolean notificationGranted() {
        String enabled = Settings.Secure.getString(getContentResolver(), "enabled_notification_listeners");
        String component = new ComponentName(this, ChatNotificationService.class).flattenToString();
        return enabled != null && java.util.Arrays.asList(enabled.split(":")).contains(component);
    }
    private void openNotificationSettings() {
        ComponentName component = new ComponentName(this, ChatNotificationService.class);
        Intent intent;
        if (android.os.Build.VERSION.SDK_INT >= 30) {
            intent = new Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS);
            intent.putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, component.flattenToString());
        } else {
            intent = new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS);
        }
        try { startActivity(intent); }
        catch (Exception ignored) { startActivity(new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)); }
    }

    private String bridgeLink() {
        return getPreferences(0).getString("bridgeLink", "");
    }

    private JSONObject peerById(String id) throws Exception {
        org.json.JSONArray peers = LocalStore.get(this).peers();
        for (int i = 0; i < peers.length(); i++) {
            JSONObject peer = peers.getJSONObject(i);
            if (id.equals(peer.getString("id"))) return peer;
        }
        throw new IllegalArgumentException("会话不存在，请重新选择联系人");
    }

    private void startBridgeSync(String link, String id) throws Exception {
        LanPolicy.validate(link);
        JSONObject peer = peerById(id);
        if (!getPreferences(0).edit().putString("bridgeLink", link).commit())
            throw new IllegalArgumentException("电脑连接未保存，请重试");
        LanClient.syncHistory(this, link, id, peer.getString("name"), peer.getString("platform"));
    }

    final class Bridge {
        @JavascriptInterface public String call(String action, String payload) {
            try {
                JSONObject data = new JSONObject(payload);
                switch (action) {
                    case "state": {
                        JSONObject model;
                        try { model = ModelConfig.publicState(MainActivity.this); } catch (Exception e) { model = new JSONObject().put("hasKey",false).put("error","本机密钥暂时无法解密，请检查系统锁屏与应用数据；会话仍可使用"); }
                        boolean hasKey=model.optBoolean("hasKey");
                        boolean granted = notificationGranted();
                        if (granted && !ChatNotificationService.connected && System.currentTimeMillis() - lastRebindAttempt > 5000) {
                            lastRebindAttempt = System.currentTimeMillis();
                            NotificationListenerService.requestRebind(new ComponentName(MainActivity.this, ChatNotificationService.class));
                        }
                        if (granted && ChatNotificationService.connected && System.currentTimeMillis() - lastRefreshAttempt > 3000) {
                            lastRefreshAttempt = System.currentTimeMillis();
                            ChatNotificationService.refreshActive();
                        }
                        String activePeer = getPreferences(0).getString("activePeer", "");
                        try { activePeer = LocalStore.get(MainActivity.this).canonicalPeer(activePeer); } catch (Exception ignored) { }
                        UpdateChecker.checkAsync(appVersionName(), false);
                        return new JSONObject().put("ok", true).put("peers", LocalStore.get(MainActivity.this).peers())
                            .put("model", model).put("transfer", LanClient.state()).put("update", UpdateChecker.state(appVersionName()))
                            .put("hasKey", hasKey).put("granted", granted).put("connected", ChatNotificationService.connected)
                            .put("qqInstalled", installed("com.tencent.mobileqq")).put("wechatInstalled", installed("com.tencent.mm"))
                            .put("bridgeLink", getPreferences(0).getString("bridgeLink", ""))
                            .put("bridgeAuto", getPreferences(0).getBoolean("bridgeAuto", true))
                            .put("guideSeen", getPreferences(0).getBoolean("guideSeen", false))
                            .put("setupComplete", getPreferences(0).getBoolean("setupComplete", false))
                            .put("activePeer", activePeer)
                            .put("soundMuted", getPreferences(0).getBoolean("soundMuted", false))
                            .put("draft", SetupState.draft(MainActivity.this)).toString();
                    }
                    case "key": ModelConfig.save(MainActivity.this, data); break;
                    case "transferExport": return new JSONObject().put("ok", true).put("packet", SessionTransfer.exportPacket(MainActivity.this, data.getString("id"))).toString();
                    case "transferImport": {
                        String id = SessionTransfer.apply(MainActivity.this, data.getJSONObject("packet"), data.optString("id"));
                        return new JSONObject().put("ok", true).put("id", id).toString();
                    }
                    case "lanPull": LanClient.start(MainActivity.this, data.getString("link"), null); break;
                    case "lanPush": LanClient.start(MainActivity.this, data.getString("link"), SessionTransfer.exportPacket(MainActivity.this, data.getString("id"))); break;
                    case "bridgeSave": {
                        String link = data.optString("link", "").trim();
                        if (!link.isEmpty()) LanPolicy.validate(link);
                        if (!getPreferences(0).edit().putString("bridgeLink", link)
                            .putBoolean("bridgeAuto", data.optBoolean("auto", true)).commit())
                            throw new IllegalArgumentException("电脑连接未保存，请重试");
                        break;
                    }
                    case "bridgeSync": startBridgeSync(data.optString("link", bridgeLink()).trim(), data.getString("id")); break;
                    case "bridgeImportCurrent": {
                        String link = data.optString("link", bridgeLink()).trim();
                        LanPolicy.validate(link);
                        if (!getPreferences(0).edit().putString("bridgeLink", link).commit())
                            throw new IllegalArgumentException("电脑连接未保存，请重试");
                        LanClient.importCurrent(MainActivity.this, link);
                        break;
                    }
                    case "bridgeForget":
                        if (!getPreferences(0).edit().remove("bridgeLink").commit())
                            throw new IllegalArgumentException("电脑连接未断开，请重试");
                        LanClient.resetHistory();
                        break;
                    case "save":
                        LocalStore.get(MainActivity.this).saveSession(data);
                        if (!getPreferences(0).edit().putString("activePeer", data.getString("id")).commit())
                            throw new IllegalArgumentException("会话已保存，但启动恢复未保存，请重试");
                        ChatNotificationService.refreshActiveNow();
                        if (data.optBoolean("bridge", false) && !bridgeLink().isEmpty()) {
                            try { startBridgeSync(bridgeLink(), data.getString("id")); }
                            catch (Exception ignored) { /* The manual sync button reports connection errors. */ }
                        }
                        break;
                    case "markReplied": LocalStore.get(MainActivity.this).markReplied(data.getString("id")); break;
                    case "generate": {
                        String peerId = data.getString("id");
                        if (data.has("goal") || data.has("draft")) {
                            LocalStore.get(MainActivity.this).saveCoachingInput(peerId, data.optString("goal", ""), data.optString("draft", ""));
                        }
                        DraftEngine.schedule(MainActivity.this, peerId, true);
                        break;
                    }
                    case "permission": runOnUiThread(MainActivity.this::openNotificationSettings); break;
                    case "rebind":
                        lastRebindAttempt = System.currentTimeMillis();
                        NotificationListenerService.requestRebind(new ComponentName(MainActivity.this, ChatNotificationService.class));
                        web.postDelayed(() -> {
                            if (!ChatNotificationService.connected) runOnUiThread(MainActivity.this::openNotificationSettings);
                        }, 1200);
                        break;
                    case "checkUpdate": UpdateChecker.checkAsync(appVersionName(), true); break;
                    case "openUpdate": {
                        String url = data.optString("url", "").trim();
                        if (!UpdateChecker.isTrustedUrl(url)) throw new IllegalArgumentException("更新链接不在受信任的 GitHub 域名内");
                        runOnUiThread(() -> startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))));
                        break;
                    }
                    case "getKey": runOnUiThread(() -> startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://platform.deepseek.com/api_keys")))); break;
                    case "setupDraft": SetupState.saveDraft(MainActivity.this, data); break;
                    case "uiPrefs":
                        if (!getPreferences(0).edit().putBoolean("soundMuted", data.optBoolean("soundMuted")).commit())
                            throw new IllegalArgumentException("音效设置未保存，请重试");
                        break;
                    case "guideLater": if(!getPreferences(0).edit().putBoolean("guideSeen", true).commit())throw new IllegalArgumentException("进度未保存，请重试"); break;
                    case "guideDone":
                        SetupState.checkReady(ModelConfig.publicState(MainActivity.this).optBoolean("hasKey"), notificationGranted(),
                            ChatNotificationService.connected, LocalStore.get(MainActivity.this).session(data.getString("id")));
                        if (!getPreferences(0).edit().putBoolean("guideSeen", true).putBoolean("setupComplete", true)
                            .putString("activePeer", data.getString("id")).commit()) throw new IllegalArgumentException("完成状态未保存，请重试");
                        break;
                    case "copy": {
                        JSONObject scope = LocalStore.get(MainActivity.this).session(data.getString("id"));
                        int index = data.getInt("index");
                        String text = CandidatePolicy.copy(scope, index, data.getLong("revision"), data.getString("text"));
                        runOnUiThread(() -> ((ClipboardManager)getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("候选回复", text)));
                        break;
                    }
                    default: throw new IllegalArgumentException("不支持的操作");
                }
                return "{\"ok\":true}";
            } catch (Exception error) {
                return "{\"ok\":false,\"error\":" + JSONObject.quote(error instanceof IllegalArgumentException ? error.getMessage() : "操作失败（" + error.getClass().getSimpleName() + "），请重试") + "}";
            }
        }
    }
}
