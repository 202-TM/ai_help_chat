package io.github.aihelpchat.mobile;

import android.app.Notification;
import android.app.Person;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import org.json.JSONObject;

public final class ChatNotificationService extends NotificationListenerService {
    static volatile boolean connected = false;
    private static volatile ChatNotificationService instance;
    @Override public void onCreate() { super.onCreate(); instance = this; }
    @Override public void onListenerConnected() {
        connected = true;
        captureActive();
    }
    @Override public void onListenerDisconnected() { connected = false; }
    @Override public void onDestroy() { connected = false; if (instance == this) instance = null; super.onDestroy(); }
    @Override public void onNotificationPosted(StatusBarNotification notification) { collect(notification, true); }
    /** Re-read active notifications so a selected session can use its existing history as context. */
    static void refreshActive() {
        ChatNotificationService service = instance;
        if (service == null || !connected) return;
        new android.os.Handler(android.os.Looper.getMainLooper()).post(service::captureActive);
    }
    /** Synchronous variant for a user action that should show backfill immediately. */
    static void refreshActiveNow() {
        ChatNotificationService service = instance;
        if (service == null || !connected) return;
        service.captureActive();
    }
    private void captureActive() {
        if (instance != this) return;
        // Context backfill must not auto-generate replies for older messages.
        try { for (StatusBarNotification notification : getActiveNotifications()) collect(notification, true, null, true); }
        catch (RuntimeException ignored) { connected = false; }
    }
    private void collect(StatusBarNotification sbn, boolean acceptMessages) {
        collect(sbn, acceptMessages, null);
    }
    void collect(StatusBarNotification sbn, boolean acceptMessages, LocalStore store) {
        collect(sbn, acceptMessages, store, false);
    }
    void collect(StatusBarNotification sbn, boolean acceptMessages, LocalStore store, boolean backfill) {
        String pkg = sbn.getPackageName();
        if (!pkg.equals("com.tencent.mobileqq") && !pkg.equals("com.tencent.mm")) return;
        Notification notification = sbn.getNotification();
        Bundle extras = notification.extras;
        boolean wechat = pkg.equals("com.tencent.mm");
        String title = NotificationIdentity.conversationTitle(
            extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE),
            extras.getCharSequence(Notification.EXTRA_TITLE), wechat ? "微信" : "QQ");
        if (title == null) return;
        String platform = wechat ? "wechat" : "qq";
        try {
            // QQ NT's shortcut id is not reliable across notification updates; its
            // normalized conversation title is the stable identity. WeChat's
            // shortcut is authoritative when present.
            String shortcut = wechat ? notification.getShortcutId() : null;
            String candidate = NotificationIdentity.peerId(pkg, sbn.getUser().hashCode(), shortcut, title);
            if (candidate == null) return;
            if (store == null) store = LocalStore.get(this);
            // Earlier builds derived the peer from a notification key that can change per message.
            // Keep an existing selection instead of silently starting a new conversation.
            String peer = store.resolvePeer(candidate, platform, title);
            String kind = extras.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION) ? "群聊通知" : "通知会话";
            store.rememberPeer(peer, platform, title, kind);
            JSONObject scope = store.session(peer);
            // System delivers notifications broadly; unselected conversations stop here, before extracting body.
            if (!acceptMessages || scope == null || scope.optLong("listenFrom") == 0) return;
            java.util.List<Notification.MessagingStyle.Message> messages = android.os.Build.VERSION.SDK_INT >= 30
                ? Notification.MessagingStyle.Message.getMessagesFromBundleArray(extras.getParcelableArray(Notification.EXTRA_MESSAGES))
                : java.util.Collections.emptyList();
            boolean changed = false;
            if (!messages.isEmpty()) {
                Person me = extras.getParcelable(Notification.EXTRA_MESSAGING_PERSON);
                for (Notification.MessagingStyle.Message message : messages) {
                    if (message.getText() == null) continue;
                    Person sender = message.getSenderPerson();
                    boolean mine = NotificationIdentity.isSelfMessage(
                        me == null ? null : me.getKey(), me == null ? null : me.getName(),
                        sender == null ? null : sender.getKey(), sender == null ? null : sender.getName());
                    String who = sender == null || NotificationIdentity.normalizeTitle(sender.getName()).isEmpty()
                        ? title : NotificationIdentity.normalizeTitle(sender.getName());
                    String text = message.getText().toString();
                    String id = NotificationIdentity.digest(peer + ":" + message.getTimestamp() + ":" + who + ":" + text);
                    boolean added = backfill
                        ? store.appendBackfill(peer, id, message.getTimestamp(), mine, who, text)
                        : store.append(peer, id, message.getTimestamp(), mine, who, text);
                    if (!backfill && RealtimePolicy.shouldTrigger(added, mine, scope.optBoolean("auto"), message.getTimestamp(), scope.optLong("listenFrom"))) changed = true;
                }
            } else {
                CharSequence body = extras.getCharSequence(Notification.EXTRA_BIG_TEXT);
                if (body == null) body = extras.getCharSequence(Notification.EXTRA_TEXT);
                if (body != null && !body.toString().trim().isEmpty() && !NotificationIdentity.isUnreadSummary(body)) {
                    long ts = notification.when > 0 ? notification.when : sbn.getPostTime();
                    String text = body.toString();
                    boolean added = backfill
                        ? store.appendBackfill(peer, NotificationIdentity.digest(peer + ":" + ts + ":" + text), ts, false, title, text)
                        : store.append(peer, NotificationIdentity.digest(peer + ":" + ts + ":" + text), ts, false, title, text);
                    if (!backfill) changed = RealtimePolicy.shouldTrigger(added, false, scope.optBoolean("auto"), ts, scope.optLong("listenFrom"));
                }
            }
            if (changed) {
                var latest = store.context(store.session(peer));
                if (latest.length() > 0 && !latest.getJSONObject(0).optBoolean("mine")) DraftEngine.schedule(this, peer, false);
            }
        } catch (Exception ignored) { /* Never log message bodies, keys or notification payloads. */ }
    }
}
