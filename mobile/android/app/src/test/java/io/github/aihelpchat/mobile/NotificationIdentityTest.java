package io.github.aihelpchat.mobile;

import org.junit.Test;
import static org.junit.Assert.*;

public class NotificationIdentityTest {
    @Test public void conversationIdentityIgnoresPerMessageNotificationKeys() {
        String first = NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, "张三");
        String second = NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, " \u00A0张三 ");
        assertEquals(first, second);
    }

    @Test public void shortcutDistinguishesChatsThatShareADisplayName() {
        String first = NotificationIdentity.peerId("com.tencent.mm", 0, "conversation-1", "张三");
        assertNotEquals(first, NotificationIdentity.peerId("com.tencent.mm", 0, "conversation-2", "张三"));
        assertEquals(first, NotificationIdentity.peerId("com.tencent.mm", 0, " conversation-1 ", "张三"));
    }

    @Test public void identityKeepsChatsPackagesAndUsersApart() {
        String friend = NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, "张三");
        assertNotEquals(friend, NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, "李四"));
        assertNotEquals(friend, NotificationIdentity.peerId("com.tencent.mm", 0, null, "张三"));
        assertNotEquals(friend, NotificationIdentity.peerId("com.tencent.mobileqq", 10, null, "张三"));
    }

    @Test public void blankTitlesHaveNoIdentity() {
        assertNull(NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, ""));
        assertNull(NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, "  "));
        assertNull(NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, null));
        assertNull(NotificationIdentity.peerId("com.tencent.mobileqq", 0, "conversation-1", ""));
    }

    @Test public void conversationTitleFallsBackAndRejectsAppLabels() {
        assertEquals("张三", NotificationIdentity.conversationTitle(" 张三 ", "QQ", "QQ"));
        assertEquals("张三", NotificationIdentity.conversationTitle(null, "张三", "微信"));
        assertNull(NotificationIdentity.conversationTitle(null, "微信", "微信"));
        assertNull(NotificationIdentity.conversationTitle(null, "Q Q", "Q Q"));
        assertNull(NotificationIdentity.conversationTitle(" ", "", "QQ"));
    }

    @Test public void unreadCountersDoNotSplitAConversation() {
        assertEquals("艾铭轩", NotificationIdentity.normalizeTitle("艾铭轩(2条新消息)"));
        assertEquals("艾铭轩", NotificationIdentity.normalizeTitle("艾铭轩（2条新消息）"));
        assertEquals("艾铭轩", NotificationIdentity.normalizeTitle("艾铭轩 [3条新消息]"));
        assertEquals(NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, "艾铭轩"),
            NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, "艾铭轩(2条新消息)"));
        assertTrue(NotificationIdentity.isUnreadSummary("2条新消息"));
        assertTrue(NotificationIdentity.isUnreadSummary(" 3 条新消息 "));
        assertFalse(NotificationIdentity.isUnreadSummary("艾铭轩: 你好"));
    }

    @Test public void onlyExplicitlyAttributedMessagesCountAsSelf() {
        assertTrue(NotificationIdentity.isSelfMessage("me", "我", "me", "我"));
        assertFalse(NotificationIdentity.isSelfMessage("me", "我", "friend", "朋友"));
        assertFalse("未知发送者不能当成本人", NotificationIdentity.isSelfMessage(null, null, null, null));
        assertFalse("缺少来源标注时应保守视为对方", NotificationIdentity.isSelfMessage("me", "我", null, "我"));
        assertTrue("没有 key 时才允许按昵称兜底", NotificationIdentity.isSelfMessage(null, "我", null, " 我 "));
    }

    @Test public void digestIsStableHex() {
        String value = NotificationIdentity.digest("peer:1:message");
        assertEquals(64, value.length());
        assertEquals(value, NotificationIdentity.digest("peer:1:message"));
        assertNotEquals(value, NotificationIdentity.digest("peer:1:message2"));
    }

    @Test public void unreadTailVariantsKeepOneIdentity() {
        String name = "\u827e\u94ed\u8f69";
        String[] variants = {
            name + "(2\u6761\u65b0\u6d88\u606f)",
            name + "\uff082\u6761\u65b0\u6d88\u606f\uff09",
            name + "[2\u6761\u65b0\u6d88\u606f]",
            name + "\u30102\u6761\u65b0\u6d88\u606f\u3011",
            name + " 2\u6761\u65b0\u6d88\u606f",
            name + "(2\u6761)",
            name + "(2)"
        };
        for (String variant : variants) assertEquals(name, NotificationIdentity.normalizeTitle(variant));
        String base = NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, name);
        for (String variant : variants)
            assertEquals(base, NotificationIdentity.peerId("com.tencent.mobileqq", 0, null, variant));
    }

    @Test public void ordinaryTrailingNumbersAreNotTreatedAsUnreadCounts() {
        assertEquals("\u6d88\u606f2", NotificationIdentity.normalizeTitle("\u6d88\u606f2"));
        assertEquals("\u5c0f\u660e 2", NotificationIdentity.normalizeTitle("\u5c0f\u660e 2"));
    }

    @Test public void aggregateUnreadSummariesAreNotConversationNames() {
        assertNull(NotificationIdentity.conversationTitle("2\u6761\u65b0\u6d88\u606f", "QQ", "QQ"));
        assertNull(NotificationIdentity.conversationTitle(" 3 \u6761\u65b0\u6d88\u606f ", null, "QQ"));
        assertEquals("\u827e\u94ed\u8f69", NotificationIdentity.conversationTitle(
            "\u827e\u94ed\u8f69(2\u6761\u65b0\u6d88\u606f)", null, "QQ"));
    }

    @Test public void stripsUnreadPrefixAndRejectsPrivacyPlaceholders() {
        assertEquals("张三: 晚上吃啥", NotificationIdentity.stripUnreadPrefix("[2条] 张三: 晚上吃啥"));
        assertEquals("在吗", NotificationIdentity.stripUnreadPrefix("【3条新消息】在吗"));
        assertEquals("晚上吃啥", NotificationIdentity.cleanMessageText("[2条] 晚上吃啥"));
        assertNull(NotificationIdentity.cleanMessageText("2条新消息"));
        assertNull(NotificationIdentity.cleanMessageText("[1条] 你收到了一条新消息"));
        assertTrue(NotificationIdentity.isPlaceholderBody("你收到了一条新消息"));
        assertFalse(NotificationIdentity.isPlaceholderBody("你收到快递了吗"));
    }

    @Test public void splitsSenderPrefixWithoutBreakingUrls() {
        String[] dm = NotificationIdentity.splitSenderAndText("小明: 晚上吃火锅吗", "小明", false);
        assertEquals("小明", dm[0]);
        assertEquals("晚上吃火锅吗", dm[1]);

        String[] grp = NotificationIdentity.splitSenderAndText("小红：我七点到", "周末群", true);
        assertEquals("小红", grp[0]);
        assertEquals("我七点到", grp[1]);

        String[] url = NotificationIdentity.splitSenderAndText("https://example.com/a", "小明", false);
        assertEquals("小明", url[0]);
        assertEquals("https://example.com/a", url[1]);
    }
}
