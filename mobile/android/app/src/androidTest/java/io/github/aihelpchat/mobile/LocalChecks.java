package io.github.aihelpchat.mobile;

import android.app.Instrumentation;
import android.app.Notification;
import android.app.Person;
import android.os.Bundle;
import android.service.notification.StatusBarNotification;
import org.json.JSONObject;
import org.json.JSONArray;

/** Synthetic, local-only Android storage checks. Never accesses QQ/WeChat or the model. */
public final class LocalChecks extends Instrumentation {
    @Override public void onCreate(Bundle args) { super.onCreate(args); start(); }
    private void check(boolean result, String label) { if (!result) throw new AssertionError(label); }
    @Override public void onStart() {
        Bundle result = new Bundle(); LocalStore store = null;
        String database = "local-contract-checks.db";
        try {
            getTargetContext().deleteDatabase(database);
            store = new LocalStore(getTargetContext(), database);
            store.rememberPeer("qq-test", "qq", "Synthetic friend", "通知会话");
            store.rememberPeer("wx-test", "wechat", "Synthetic friend", "通知会话");
            JSONObject payload = new JSONObject().put("id", "qq-test").put("dateFrom", "2020-01-01")
                .put("dateTo", "2020-01-02").put("listen", true).put("auto", false).put("limit", 3);
            store.saveSession(payload);
            long ts = System.currentTimeMillis() + 1;
            check(store.append("qq-test", "one", ts, false, "Friend", "synthetic incoming"), "Selected live message accepted");
            check(!store.append("qq-test", "one", ts, false, "Friend", "synthetic incoming"), "Duplicate rejected");
            check(!store.append("wx-test", "one", ts, false, "Friend", "other"), "Unselected identity rejected");
            check(!store.append("qq-test", "old", 1600000000000L, false, "Friend", "old"), "Old notification not replayed");
            JSONObject scope = store.session("qq-test");
            JSONArray rows = store.context(scope);
            check(rows.length() == 1, "Historical end must not exclude live message");
            long rev = scope.getLong("revision");
            store.update("qq-test", rev-1, "stale reply", new JSONArray().put("stale"));
            check(store.session("qq-test").getJSONArray("candidates").length() == 0, "Stale request ignored");
            store.update("qq-test", rev, "ready", new JSONArray().put("draft"));
            check(store.context(scope).length() == 1, "Draft is not an outgoing message");
            check(store.append("qq-test", "sent", ts+1, true, "Me", "actual observed outgoing"), "Observed outgoing accepted");
            check(store.session("qq-test").getJSONArray("candidates").length() == 0, "Own reply clears candidate");
            store.saveSession(payload.put("listen", false));
            check(store.context(store.session("qq-test")).length() == 2, "Pausing keeps the collected session context");
            check(!store.append("qq-test", "paused", ts+2, false, "Friend", "paused"), "Paused session rejects input");
            store.close(); store = new LocalStore(getTargetContext(), database);
            check(store.session("qq-test") != null, "Session survives restart");
            var collector = new ChatNotificationService();
            var me = new Person.Builder().setName("Me").setKey("me").build();
            var friend = new Person.Builder().setName("Friend").setKey("friend").build();
            long notificationTime = System.currentTimeMillis() + 1;
            var notification = new Notification.Builder(getTargetContext(), "local-test")
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Synthetic notification")
                .setShortcutId("local-contract-chat").setWhen(notificationTime)
                .setStyle(new Notification.MessagingStyle(me).setConversationTitle("Synthetic notification")
                    .setGroupConversation(true).addMessage("synthetic message", notificationTime, friend)).build();
            var packet = new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq", 1, "local-test", 10000, 1, 0,
                notification, android.os.Process.myUserHandle(), notificationTime);
            collector.collect(packet, true, store);
            String notificationPeer = ChatNotificationService.digest("com.tencent.mobileqq:" + android.os.Process.myUserHandle().hashCode() + ":shortcut:local-contract-chat");
            check(store.session(notificationPeer) == null, "Unselected notification only creates a list identity");
            store.saveSession(new JSONObject().put("id", notificationPeer).put("dateFrom", "2020-01-01")
                .put("dateTo", "2020-01-02").put("listen", true).put("auto", false));
            // Advance only synthetic message time; no notification is posted to the OS.
            notificationTime = System.currentTimeMillis() + 2;
            notification = new Notification.Builder(getTargetContext(), "local-test").setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("Synthetic notification").setShortcutId("local-contract-chat").setWhen(notificationTime)
                .setStyle(new Notification.MessagingStyle(me).setConversationTitle("Synthetic notification")
                    .addMessage("new synthetic incoming", notificationTime, friend)
                    .addMessage("synthetic observed outgoing", notificationTime+1, me)).build();
            packet = new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq", 1, "local-test", 10000, 1, 0,
                notification, android.os.Process.myUserHandle(), notificationTime);
            collector.collect(packet, true, store);
            JSONArray received = store.context(store.session(notificationPeer));
            check(received.length() == 2, "MessagingStyle extraction receives selected messages");
            check(received.getJSONObject(0).getBoolean("mine"), "MessagingStyle own message identified");
            collector.collect(packet, true, store);
            check(store.context(store.session(notificationPeer)).length() == 2, "Repeated notification does not append duplicates");
            JSONObject draft = SetupState.normalizeDraft(new JSONObject().put("key", "never-store-this")
                .put("token", "never-store-this").put("step", 99).put("relation", "project friend").put("limit", 999));
            check(!draft.has("key") && !draft.has("token"), "Setup drafts exclude secrets");
            check(draft.getInt("step") == 3 && draft.getInt("limit") == 30, "Setup drafts normalize progress and range");
            JSONObject readyScope = new JSONObject().put("listenFrom", 1).put("auto", false);
            for (boolean[] readiness : new boolean[][]{{false, true, true}, {true, false, true}, {true, true, false}}) {
                boolean rejected = false;
                try { SetupState.checkReady(readiness[0], readiness[1], readiness[2], readyScope); }
                catch (IllegalArgumentException expected) { rejected = true; }
                check(rejected, "Setup cannot complete without a key or connected receiver");
            }
            boolean missingScope = false;
            try { SetupState.checkReady(true, true, true, null); }
            catch (IllegalArgumentException expected) { missingScope = true; }
            check(missingScope, "Setup cannot complete without a session");
            SetupState.checkReady(true, true, true, readyScope);
            result.putString("stream", "22 local Android storage/notification/setup checks passed; no real chats or API calls.\n");
            finish(-1, result);
        } catch (Throwable failure) {
            result.putString("stream", failure.getClass().getSimpleName() + ": " + failure.getMessage()); finish(0, result);
        } finally {
            if (store != null) store.close();
            getTargetContext().deleteDatabase(database);
        }
    }
}
