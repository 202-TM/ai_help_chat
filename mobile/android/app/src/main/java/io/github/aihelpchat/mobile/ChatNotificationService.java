package io.github.aihelpchat.mobile;

import android.app.Notification;
import android.app.Person;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import org.json.JSONObject;

public final class ChatNotificationService extends NotificationListenerService {
    static volatile boolean connected = false;
    /** Non-sensitive per-peer structural hint when a selected notification only contains redacted placeholders. */
    private static final java.util.concurrent.ConcurrentHashMap<String, String> captureHints = new java.util.concurrent.ConcurrentHashMap<>();
    static String captureHintFor(String peer) {
        return (peer == null || peer.isEmpty()) ? "" : captureHints.getOrDefault(peer, "");
    }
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
            int extracted = 0;
            boolean isGroup = extras.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION);
            long baseTs = notification.when > 0 ? notification.when : sbn.getPostTime();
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
                    if (text.trim().isEmpty()) continue;
                    extracted++;
                    String id = NotificationIdentity.digest(peer + ":" + message.getTimestamp() + ":" + who + ":" + text);
                    boolean added = backfill
                        ? store.appendBackfill(peer, id, message.getTimestamp(), mine, who, text)
                        : store.append(peer, id, message.getTimestamp(), mine, who, text);
                    if (!backfill && RealtimePolicy.shouldTrigger(added, mine, scope.optBoolean("auto"), message.getTimestamp(), scope.optLong("listenFrom"))) changed = true;
                }
            }
            if (extracted == 0) {
                CharSequence[] lines = extras.getCharSequenceArray(Notification.EXTRA_TEXT_LINES);
                if (lines != null && lines.length > 0) {
                    java.util.List<String> valid = new java.util.ArrayList<>();
                    for (CharSequence line : lines) {
                        String cleaned = NotificationIdentity.cleanMessageText(line);
                        if (cleaned != null) valid.add(cleaned);
                    }
                    for (int i = 0; i < valid.size(); i++) {
                        String[] pair = NotificationIdentity.splitSenderAndText(valid.get(i), title, isGroup);
                        String who = pair[0], text = pair[1];
                        if (text.isEmpty()) continue;
                        extracted++;
                        long ts = Math.max(1L, baseTs - (valid.size() - 1 - i));
                        String id = NotificationIdentity.digest(peer + ":" + ts + ":" + who + ":" + text);
                        boolean added = backfill
                            ? store.appendBackfill(peer, id, ts, false, who, text)
                            : store.append(peer, id, ts, false, who, text);
                        if (!backfill && RealtimePolicy.shouldTrigger(added, false, scope.optBoolean("auto"), ts, scope.optLong("listenFrom"))) changed = true;
                    }
                }
            }
            if (extracted == 0) {
                CharSequence body = extras.getCharSequence(Notification.EXTRA_BIG_TEXT);
                if (body == null || NotificationIdentity.cleanMessageText(body) == null) body = extras.getCharSequence(Notification.EXTRA_TEXT);
                if (body != null && body.toString().indexOf('\n') >= 0) {
                    String[] parts = body.toString().split("\\r?\\n");
                    java.util.List<String> valid = new java.util.ArrayList<>();
                    for (String part : parts) {
                        String cleaned = NotificationIdentity.cleanMessageText(part);
                        if (cleaned != null) valid.add(cleaned);
                    }
                    for (int i = 0; i < valid.size(); i++) {
                        String[] pair = NotificationIdentity.splitSenderAndText(valid.get(i), title, isGroup);
                        String who = pair[0], text = pair[1];
                        if (text.isEmpty()) continue;
                        extracted++;
                        long ts = Math.max(1L, baseTs - (valid.size() - 1 - i));
                        String id = NotificationIdentity.digest(peer + ":" + ts + ":" + who + ":" + text);
                        boolean added = backfill
                            ? store.appendBackfill(peer, id, ts, false, who, text)
                            : store.append(peer, id, ts, false, who, text);
                        if (!backfill && RealtimePolicy.shouldTrigger(added, false, scope.optBoolean("auto"), ts, scope.optLong("listenFrom"))) changed = true;
                    }
                } else if (body != null) {
                    String cleaned = NotificationIdentity.cleanMessageText(body);
                    if (cleaned != null) {
                        String[] pair = NotificationIdentity.splitSenderAndText(cleaned, title, isGroup);
                        String who = pair[0], text = pair[1];
                        if (!text.isEmpty()) {
                            extracted++;
                            String id = NotificationIdentity.digest(peer + ":" + baseTs + ":" + who + ":" + text);
                            boolean added = backfill
                                ? store.appendBackfill(peer, id, baseTs, false, who, text)
                                : store.append(peer, id, baseTs, false, who, text);
                            if (!backfill) changed = RealtimePolicy.shouldTrigger(added, false, scope.optBoolean("auto"), baseTs, scope.optLong("listenFrom"));
                        }
                    } else if (NotificationIdentity.isPlaceholderBody(body)) {
                        captureHints.put(peer, "privacy_redacted");
                    }
                }
            }
            if (extracted == 0 && notification.tickerText != null) {
                String cleaned = NotificationIdentity.cleanMessageText(notification.tickerText);
                if (cleaned != null && !cleaned.equals(title) && !cleaned.equals(wechat ? "微信" : "QQ")) {
                    String[] pair = NotificationIdentity.splitSenderAndText(cleaned, title, isGroup);
                    String who = pair[0], text = pair[1];
                    if (!text.isEmpty()) {
                        extracted++;
                        String id = NotificationIdentity.digest(peer + ":" + baseTs + ":" + who + ":" + text);
                        boolean added = backfill
                            ? store.appendBackfill(peer, id, baseTs, false, who, text)
                            : store.append(peer, id, baseTs, false, who, text);
                        if (!backfill) changed = RealtimePolicy.shouldTrigger(added, false, scope.optBoolean("auto"), baseTs, scope.optLong("listenFrom"));
                    }
                }
            }
            if (extracted > 0) captureHints.remove(peer);
            if (changed) {
                var latest = store.context(store.session(peer));
                if (latest.length() > 0 && !latest.getJSONObject(0).optBoolean("mine")) DraftEngine.schedule(this, peer, false);
            }
        } catch (Exception ignored) { /* Never log message bodies, keys or notification payloads. */ }
    }
}
