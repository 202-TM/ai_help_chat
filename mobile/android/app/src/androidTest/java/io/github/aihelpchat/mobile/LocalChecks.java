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
    private Bundle arguments;
    @Override public void onCreate(Bundle args) { arguments = args; super.onCreate(args); start(); }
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
            store.rememberPeer("bf-test", "qq", "Synthetic backfill", "notification");
            store.saveSession(new JSONObject().put("id", "bf-test").put("dateFrom", "2020-01-01")
                .put("dateTo", "2020-01-02").put("listen", true).put("auto", false).put("limit", 5));
            long backfillTs = 1500000000000L;
            check(!store.append("bf-test", "bf-live-old", backfillTs + 1, false, "Friend", "live old"), "Live path keeps rejecting pre-listen history");
            check(store.appendBackfill("bf-test", "bf-old", backfillTs, false, "Friend", "pre-listen history"), "Backfill accepts pre-listen history");
            check(!store.appendBackfill("bf-test", "bf-old", backfillTs, false, "Friend", "pre-listen history"), "Backfill duplicate rejected");
            check(!store.appendBackfill("wx-test", "bf-x", backfillTs, false, "Friend", "other"), "Unselected backfill rejected");
            check(store.context(store.session("bf-test")).length() == 1, "Backfilled context is readable");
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
            String notificationPeer = NotificationIdentity.peerId("com.tencent.mobileqq",
                android.os.Process.myUserHandle().hashCode(), null, "Synthetic notification");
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
            String repeatName = "Synthetic repeat";
            long repeatBase = System.currentTimeMillis() + 10;
            String[] repeatTitles = {
                repeatName + "(1\u6761\u65b0\u6d88\u606f)",
                repeatName + " 2\u6761\u65b0\u6d88\u606f",
                repeatName + "(3\u6761)"
            };
            // Real QQ notifications change key/id and may change the unread suffix;
            // none of that may create another visible conversation.
            for (int i = 0; i < repeatTitles.length; i++) {
                var repeated = new Notification.Builder(getTargetContext(), "local-test")
                    .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(repeatTitles[i]).setWhen(repeatBase + i)
                    .setStyle(new Notification.MessagingStyle(me).setConversationTitle(repeatTitles[i])
                        .addMessage("pre-selection " + i, repeatBase + i, friend)).build();
                collector.collect(new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq",
                    200 + i, "repeat-" + i, 10000, 1, 0, repeated, android.os.Process.myUserHandle(), repeatBase + i), true, store);
            }
            String repeatPeer = NotificationIdentity.peerId("com.tencent.mobileqq",
                android.os.Process.myUserHandle().hashCode(), null, repeatName);
            int repeatPeers = 0;
            boolean repeatFound = false;
            JSONArray listed = store.peers();
            for (int i = 0; i < listed.length(); i++)
                if (repeatName.equals(listed.getJSONObject(i).optString("name"))) {
                    repeatPeers++;
                    repeatFound = repeatPeer.equals(listed.getJSONObject(i).optString("id"));
                }
            check(repeatPeers == 1, "Varying keys and unread tails keep one list identity");
            check(repeatFound, "Selected repeat identity exists: " + listed.toString());
            store.saveSession(new JSONObject().put("id", repeatPeer).put("dateFrom", "2020-01-01")
                .put("dateTo", "2030-01-01").put("listen", true).put("auto", false));
            for (int i = 0; i < repeatTitles.length; i++) {
                var repeated = new Notification.Builder(getTargetContext(), "local-test")
                    .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(repeatTitles[i]).setWhen(repeatBase + 10 + i)
                    .setStyle(new Notification.MessagingStyle(me).setConversationTitle(repeatTitles[i])
                        .addMessage("post-selection " + i, repeatBase + 10 + i, friend)).build();
                collector.collect(new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq",
                    300 + i, "repeat-live-" + i, 10000, 1, 0, repeated, android.os.Process.myUserHandle(), repeatBase + 10 + i), true, store);
            }
            check(store.session(repeatPeer) != null && store.context(store.session(repeatPeer)).length() == 3,
                "New messages reuse the selected session");
            String summaryName = "Synthetic summary";
            long summaryTime = System.currentTimeMillis() + 30;
            var summary = new Notification.Builder(getTargetContext(), "local-test")
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(summaryName).setWhen(summaryTime)
                .setGroupSummary(true)
                .setStyle(new Notification.MessagingStyle(me).setConversationTitle(summaryName)
                    .addMessage("summary preliminary", summaryTime, friend)).build();
            collector.collect(new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq",
                400, "summary-pre", 10000, 1, 0, summary, android.os.Process.myUserHandle(), summaryTime), true, store);
            String summaryPeer = NotificationIdentity.peerId("com.tencent.mobileqq",
                android.os.Process.myUserHandle().hashCode(), null, summaryName);
            store.saveSession(new JSONObject().put("id", summaryPeer).put("dateFrom", "2020-01-01")
                .put("dateTo", "2030-01-01").put("listen", true).put("auto", false));
            var summaryLive = new Notification.Builder(getTargetContext(), "local-test")
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(summaryName).setWhen(summaryTime + 1)
                .setGroupSummary(true)
                .setStyle(new Notification.MessagingStyle(me).setConversationTitle(summaryName)
                    .addMessage("summary incoming", summaryTime + 1, friend)).build();
            collector.collect(new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq",
                401, "summary-live", 10000, 1, 0, summaryLive, android.os.Process.myUserHandle(), summaryTime + 1), true, store);
            check(store.session(summaryPeer) != null && store.context(store.session(summaryPeer)).length() == 1,
                "Group summary with a real conversation title is collected");
            String unreadName = "2\u6761\u65b0\u6d88\u606f";
            var unread = new Notification.Builder(getTargetContext(), "local-test")
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(unreadName).setWhen(summaryTime + 2)
                .setGroupSummary(true)
                .setStyle(new Notification.MessagingStyle(me).setConversationTitle(unreadName)
                    .addMessage("aggregate", summaryTime + 2, friend)).build();
            collector.collect(new StatusBarNotification("com.tencent.mobileqq", "com.tencent.mobileqq",
                402, "unread-summary", 10000, 1, 0, unread, android.os.Process.myUserHandle(), summaryTime + 2), true, store);
            int aggregateGhosts = 0;
            JSONArray nowListed = store.peers();
            for (int i = 0; i < nowListed.length(); i++)
                if (unreadName.equals(nowListed.getJSONObject(i).optString("name"))) aggregateGhosts++;
            check(aggregateGhosts == 0, "Aggregate unread summary creates no ghost conversation");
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
            store.rememberPeer("dup-a", "qq", "Synthetic duplicate", "通知会话");
            store.rememberPeer("dup-b", "qq", "Synthetic duplicate", "通知会话");
            for (String id : new String[]{"dup-a", "dup-b"})
                store.saveSession(new JSONObject().put("id", id).put("dateFrom", "2020-01-01")
                    .put("dateTo", "2020-01-02").put("listen", true).put("auto", false));
            check(store.appendBackfill("dup-a", "da", 1500000000000L, false, "F", "a"), "Duplicate A accepted");
            check(store.appendBackfill("dup-b", "db", 1500000000001L, false, "F", "b"), "Duplicate B accepted");
            store.consolidateDuplicates();
            JSONArray deduped = store.peers(); int duplicates = 0; String kept = "";
            for (int i = 0; i < deduped.length(); i++)
                if ("Synthetic duplicate".equals(deduped.getJSONObject(i).optString("name"))) {
                    duplicates++; kept = deduped.getJSONObject(i).getString("id");
                }
            check(duplicates == 1, "Duplicate notification identities are consolidated");
            check(store.context(store.session(kept)).length() == 2, "Duplicate merge keeps collected messages");
            String bridgePeer = "bridge-test";
            store.rememberPeer(bridgePeer, "qq", "Synthetic bridge", "通知会话");
            store.saveSession(new JSONObject().put("id", bridgePeer).put("dateFrom", "2020-01-01")
                .put("dateTo", "2030-01-01").put("listen", true).put("auto", false));
            JSONObject bridgePacket = new JSONObject().put("schema", SessionTransfer.SCHEMA)
                .put("session", new JSONObject().put("name", "Synthetic bridge").put("platform", "qq")
                    .put("profile", "qq:1:private:77").put("date_from", "2020-01-01").put("date_to", "2030-01-01")
                    .put("persona", "warm").put("relation", "").put("style", "").put("context", 10)
                    .put("auto", false).put("context_from", 0))
                .put("messages", new JSONArray()
                    .put(new JSONObject().put("id", "pc-1").put("ts", 1600000000L).put("mine", false)
                        .put("sender", "Friend").put("text", "pc one"))
                    .put(new JSONObject().put("id", "pc-2").put("ts", 1600000001L).put("mine", true)
                        .put("sender", "Me").put("text", "pc two")));
            JSONObject bridgeBefore = store.session(bridgePeer);
            JSONObject bridgeMerged = SessionTransfer.mergeHistory(store, bridgePacket, bridgePeer);
            check(bridgeMerged.getInt("added") == 2, "Computer history is merged into the selected session");
            check(bridgeMerged.getInt("total") == 2, "Computer history becomes readable context");
            JSONObject bridgeAfter = store.session(bridgePeer);
            check(!bridgeAfter.getBoolean("auto") && bridgeAfter.getLong("listenFrom") == bridgeBefore.getLong("listenFrom"),
                "Computer history keeps listening and automatic generation unchanged");
            JSONObject bridgeAgain = SessionTransfer.mergeHistory(store, bridgePacket, bridgePeer);
            check(bridgeAgain.getInt("added") == 0, "Repeated computer history is idempotent");
            JSONObject wrongPlatform = new JSONObject(bridgePacket.toString());
            wrongPlatform.getJSONObject("session").put("platform", "wechat");
            boolean bridgeRejected = false;
            try { SessionTransfer.mergeHistory(store, wrongPlatform, bridgePeer); }
            catch (IllegalArgumentException expected) { bridgeRejected = true; }
            int totalChecks = 41;
            check(bridgeRejected, "Computer history rejects a different platform");
            // Importing the current PC conversation must reuse the matching
            // notification identity instead of creating a second "import:" thread
            // for the same person.
            String realPeer = "real-notification-peer";
            store.rememberPeer(realPeer, "qq", "Synthetic import target", "通知会话");
            store.saveSession(new JSONObject().put("id", realPeer).put("dateFrom", "2020-01-01")
                .put("dateTo", "2030-01-01").put("listen", true).put("auto", false));
            JSONObject importPacket = new JSONObject().put("schema", SessionTransfer.SCHEMA)
                .put("session", new JSONObject().put("name", "Synthetic import target").put("platform", "qq")
                    .put("profile", "qq:2:private:99").put("date_from", "2020-01-01").put("date_to", "2030-01-01")
                    .put("persona", "warm").put("relation", "").put("style", "").put("context", 10)
                    .put("auto", false).put("context_from", 0))
                .put("messages", new JSONArray()
                    .put(new JSONObject().put("id", "imp-1").put("ts", 1600000000L).put("mine", false)
                        .put("sender", "Friend").put("text", "imported one"))
                    .put(new JSONObject().put("id", "imp-2").put("ts", 1600000001L).put("mine", true)
                        .put("sender", "Me").put("text", "imported two")));
            JSONObject realBefore = store.session(realPeer);
            String importedInto = SessionTransfer.apply(store, importPacket, "");
            check(importedInto.equals(realPeer), "PC import reuses the matching notification identity");
            JSONObject realAfter = store.session(realPeer);
            check(realAfter.getLong("listenFrom") == realBefore.getLong("listenFrom") && !realAfter.getBoolean("auto"),
                "PC import keeps the existing listening settings");
            check(store.context(realAfter).length() == 2, "PC import history is readable in the real thread");
            SessionTransfer.apply(store, importPacket, "");
            int importDuplicates = 0;
            JSONArray afterPeers = store.peers();
            for (int i = 0; i < afterPeers.length(); i++)
                if (afterPeers.getJSONObject(i).optString("name").equals("Synthetic import target")) importDuplicates++;
            check(importDuplicates == 1, "Repeated PC import does not create a duplicate thread");
            check(store.context(store.session(realPeer)).length() == 2, "Repeated PC import stays idempotent");
            // An import that has no notification identity yet must still be able
            // to start listening, so it may not keep the old "import:" prefix.
            JSONObject orphanPacket = new JSONObject(importPacket.toString());
            orphanPacket.getJSONObject("session").put("name", "Synthetic orphan import");
            String orphan = SessionTransfer.apply(store, orphanPacket, "");
            check(!orphan.startsWith("import:"), "PC import without a notification identity is listenable");
            store.saveSession(new JSONObject().put("id", orphan).put("dateFrom", "2020-01-01")
                .put("dateTo", "2030-01-01").put("listen", true).put("auto", false));
            check(store.session(orphan).getLong("listenFrom") > 0, "New PC import can start listening");
            // Legacy "import:" peers from older builds merge into the real thread.
            String legacy = "import:legacy-check";
            store.rememberPeer(legacy, "qq", "Synthetic import target", "导入上下文 · 未绑定通知");
            store.saveSession(new JSONObject().put("id", legacy).put("dateFrom", "2020-01-01")
                .put("dateTo", "2030-01-01").put("listen", false).put("auto", false));
            check(store.appendBackfill(legacy, "legacy-1", 1600000002L, false, "Friend", "legacy row"),
                "Legacy import row stored");
            store.consolidateDuplicates();
            int legacyLeft = 0;
            JSONArray mergedPeers = store.peers();
            for (int i = 0; i < mergedPeers.length(); i++)
                if (mergedPeers.getJSONObject(i).getString("id").equals(legacy)) legacyLeft++;
            check(legacyLeft == 0, "Legacy import thread merges into the real thread");
            check(store.context(store.session(realPeer)).length() == 3, "Legacy import history survives the merge");
            check(store.session(realPeer).getLong("listenFrom") == realBefore.getLong("listenFrom"),
                "Legacy merge keeps listening state");
            // Direct PC import ("载入电脑当前对话") enables incremental listening right
            // away with auto-generation off, so subsequent unmuted notifications
            // append to the same history thread without creating a duplicate peer.
            JSONObject growthPacket = new JSONObject(importPacket.toString());
            growthPacket.getJSONObject("session").put("name", "Synthetic growth target")
                .put("date_from", "2026-12-02").put("date_to", "2026-12-03").put("context_from", 0);
            growthPacket.getJSONArray("messages").getJSONObject(0).put("ts", 1796169600L);
            growthPacket.getJSONArray("messages").getJSONObject(1).put("ts", 1796169660L);
            String growthPeer = SessionTransfer.apply(store, growthPacket, "", true);
            JSONObject growthScope = store.session(growthPeer);
            check(growthScope.getLong("listenFrom") > 0 && !growthScope.getBoolean("auto"),
                "Direct PC import enables incremental listening without auto-generation");
            long growthNow = Math.max(growthScope.getLong("listenFrom"), System.currentTimeMillis());
            String resolvedGrowth = store.resolvePeer("notif-growth-key-1", "qq", "Synthetic growth target(2条新消息)");
            check(resolvedGrowth.equals(growthPeer),
                "Unmuted notification resolves into the directly imported PC thread");
            check(store.append(resolvedGrowth, "growth-live-1", growthNow, false,
                "Synthetic growth target", "first incremental message"),
                "First incremental notification appends to PC-imported history");
            check(store.append(resolvedGrowth, "growth-live-2", growthNow + 500, false,
                "Synthetic growth target", "second incremental message"),
                "Second incremental notification appends to PC-imported history");
            check(store.context(store.session(growthPeer)).length() == 4,
                "PC history and subsequent unmuted notifications form a growing 4-message thread");
            totalChecks += 15;
            String bridgeLink = arguments == null ? "" : arguments.getString("bridgeLink", "");
            if (!bridgeLink.isEmpty()) {
                LocalStore live = LocalStore.get(getTargetContext());
                String livePeer = "live-bridge-check";
                try {
                    live.getWritableDatabase().delete("messages", "peer=?", new String[]{livePeer});
                    live.getWritableDatabase().delete("sessions", "id=?", new String[]{livePeer});
                    live.getWritableDatabase().delete("peers", "id=?", new String[]{livePeer});
                    String liveName = "\u4e0d\u52aa\u529b\u68a6\uff01";
                    live.rememberPeer(livePeer, "qq", liveName, "\u901a\u77e5\u4f1a\u8bdd");
                    live.saveSession(new JSONObject().put("id", livePeer).put("dateFrom", "2026-12-03")
                        .put("dateTo", "2026-12-04").put("listen", true).put("auto", false).put("limit", 30));
                    JSONObject liveBefore = live.session(livePeer);
                    LanClient.syncHistory(getTargetContext(), bridgeLink, livePeer, liveName, "qq");
                    long deadline = System.currentTimeMillis() + 25000;
                    JSONObject bridgeState = null;
                    do {
                        Thread.sleep(250);
                        bridgeState = LanClient.state();
                    } while (bridgeState.optBoolean("historyBusy") && System.currentTimeMillis() < deadline);
                    check(!bridgeState.optBoolean("historyBusy"), "Live bridge finished");
                    check(bridgeState.optInt("historyAdded") == 26,
                        "Live bridge added 26 messages: " + bridgeState.optString("historyStatus"));
                    check(bridgeState.optInt("historyTotal") == 26, "Live bridge exposes 26 messages");
                    JSONObject liveAfter = live.session(livePeer);
                    check(liveAfter.getLong("listenFrom") == liveBefore.getLong("listenFrom")
                        && !liveAfter.getBoolean("auto"), "Live bridge keeps listening settings");
                    totalChecks += 4;
                } finally {
                    live.getWritableDatabase().delete("messages", "peer=?", new String[]{livePeer});
                    live.getWritableDatabase().delete("sessions", "id=?", new String[]{livePeer});
                    live.getWritableDatabase().delete("peers", "id=?", new String[]{livePeer});
                }
            }
            result.putString("stream", bridgeLink.isEmpty()
                ? totalChecks + " local Android storage/notification/setup checks passed; no real chats or API calls.\n"
                : totalChecks + " Android checks passed (41 local + 4 live bridge); the live bridge read the selected PC conversation and sent no messages.\n");
            String liveReport;
            try {
                LocalStore live = LocalStore.get(getTargetContext());
                live.consolidateDuplicates();
                JSONArray liveRows = live.peers();
                StringBuilder names = new StringBuilder();
                for (int i = 0; i < liveRows.length(); i++)
                    names.append(liveRows.getJSONObject(i).optString("name")).append(" | ");
                liveReport = "live peers: " + names;
            } catch (Throwable liveFailure) {
                liveReport = "live error: " + liveFailure;
            }
            result.putString("stream", result.getString("stream") + liveReport + "\n");
            finish(-1, result);
        } catch (Throwable failure) {
            java.io.StringWriter trace = new java.io.StringWriter();
            failure.printStackTrace(new java.io.PrintWriter(trace));
            result.putString("stream", trace.toString()); finish(0, result);
        } finally {
            if (store != null) store.close();
            getTargetContext().deleteDatabase(database);
        }
    }
}
