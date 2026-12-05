package io.github.aihelpchat.mobile;

import android.app.Notification;
import android.app.Person;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import org.json.JSONObject;

public final class ChatNotificationService extends NotificationListenerService {
    static volatile boolean connected = false;
    @Override public void onListenerConnected() {
        connected = true;
        // Only seed conversation identities. Active notifications are not replayed as new messages.
        try { for (StatusBarNotification notification : getActiveNotifications()) collect(notification, false); }
        catch (RuntimeException ignored) { connected = false; }
    }
    @Override public void onListenerDisconnected() { connected = false; }
    @Override public void onDestroy() { connected = false; super.onDestroy(); }
    @Override public void onNotificationPosted(StatusBarNotification notification) { collect(notification, true); }
    static String digest(String value) throws Exception {
        byte[] bytes = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
        StringBuilder result = new StringBuilder(); for (byte b : bytes) result.append(String.format("%02x", b)); return result.toString();
    }
    private void collect(StatusBarNotification sbn, boolean acceptMessages) {
        collect(sbn, acceptMessages, null);
    }
    void collect(StatusBarNotification sbn, boolean acceptMessages, LocalStore store) {
        String pkg = sbn.getPackageName();
        if (!pkg.equals("com.tencent.mobileqq") && !pkg.equals("com.tencent.mm")) return;
        Notification notification = sbn.getNotification();
        if ((notification.flags & Notification.FLAG_GROUP_SUMMARY) != 0) return;
        Bundle extras = notification.extras;
        CharSequence titleValue = extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE);
        if (titleValue == null) titleValue = extras.getCharSequence(Notification.EXTRA_TITLE);
        String title = titleValue == null ? "" : titleValue.toString().trim();
        if (title.isEmpty() || title.equals("QQ") || title.equals("微信")) return;
        try {
            String shortcut = notification.getShortcutId();
            String binding = shortcut == null || shortcut.isEmpty() ? sbn.getKey() + ":" + title : "shortcut:" + shortcut;
            String peer = digest(pkg + ":" + sbn.getUser().hashCode() + ":" + binding);
            if (store == null) store = LocalStore.get(this);
            String kind = extras.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION) ? "群聊通知" : "通知会话";
            store.rememberPeer(peer, pkg.equals("com.tencent.mm") ? "wechat" : "qq", title, kind);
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
                    boolean mine = sender == null || (me != null && me.getKey() != null && me.getKey().equals(sender.getKey()));
                    String who = sender == null || sender.getName() == null ? "对方" : sender.getName().toString();
                    String text = message.getText().toString();
                    String id = digest(peer + ":" + message.getTimestamp() + ":" + who + ":" + text);
                    boolean added = store.append(peer, id, message.getTimestamp(), mine, who, text);
                    if (RealtimePolicy.shouldTrigger(added, mine, scope.optBoolean("auto"), message.getTimestamp(), scope.optLong("listenFrom"))) changed = true;
                }
            } else {
                CharSequence body = extras.getCharSequence(Notification.EXTRA_BIG_TEXT);
                if (body == null) body = extras.getCharSequence(Notification.EXTRA_TEXT);
                if (body != null && !body.toString().trim().isEmpty()) {
                    long ts = notification.when > 0 ? notification.when : sbn.getPostTime();
                    String text = body.toString();
                    boolean added = store.append(peer, digest(peer + ":" + ts + ":" + text), ts, false, title, text);
                    changed = RealtimePolicy.shouldTrigger(added, false, scope.optBoolean("auto"), ts, scope.optLong("listenFrom"));
                }
            }
            if (changed) {
                var latest = store.context(store.session(peer));
                if (latest.length() > 0 && !latest.getJSONObject(0).optBoolean("mine")) DraftEngine.schedule(this, peer, false);
            }
        } catch (Exception ignored) { /* Never log message bodies, keys or notification payloads. */ }
    }
}
