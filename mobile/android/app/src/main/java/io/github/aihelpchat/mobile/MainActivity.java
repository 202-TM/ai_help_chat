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
import android.webkit.WebViewClient;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private WebView web;
    @android.annotation.SuppressLint("SetJavaScriptEnabled") // Bundled assets only; navigation, file/content access and mixed content blocked.
    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        LocalStore.get(this);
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
        NotificationListenerService.requestRebind(new ComponentName(this, ChatNotificationService.class));
        if (web != null) web.onResume();
    }
    @Override protected void onPause() { if (web != null) web.onPause(); super.onPause(); }
    @Override protected void onDestroy() { web.removeJavascriptInterface("Native"); web.destroy(); super.onDestroy(); }
    private boolean installed(String pkg) {
        try { getPackageManager().getPackageInfo(pkg, 0); return true; } catch (Exception ignored) { return false; }
    }
    private boolean notificationGranted() {
        String enabled = Settings.Secure.getString(getContentResolver(), "enabled_notification_listeners");
        String component = new ComponentName(this, ChatNotificationService.class).flattenToString();
        return enabled != null && java.util.Arrays.asList(enabled.split(":")).contains(component);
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
                        return new JSONObject().put("ok", true).put("peers", LocalStore.get(MainActivity.this).peers())
                            .put("model", model).put("transfer", LanClient.state()).put("hasKey", hasKey).put("granted", granted).put("connected", ChatNotificationService.connected)
                            .put("qqInstalled", installed("com.tencent.mobileqq")).put("wechatInstalled", installed("com.tencent.mm"))
                            .put("guideSeen", getPreferences(0).getBoolean("guideSeen", false))
                            .put("setupComplete", getPreferences(0).getBoolean("setupComplete", false))
                            .put("activePeer", getPreferences(0).getString("activePeer", ""))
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
                    case "save":
                        LocalStore.get(MainActivity.this).saveSession(data);
                        if (!getPreferences(0).edit().putString("activePeer", data.getString("id")).commit())
                            throw new IllegalArgumentException("会话已保存，但启动恢复未保存，请重试");
                        break;
                    case "markReplied": LocalStore.get(MainActivity.this).markReplied(data.getString("id")); break;
                    case "generate": DraftEngine.schedule(MainActivity.this, data.getString("id"), true); break;
                    case "permission": runOnUiThread(() -> startActivity(new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))); break;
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
