package io.github.aihelpchat.mobile;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/** Pure helpers for stable conversation identities and message ownership. */
public final class NotificationIdentity {
    private NotificationIdentity() {}
    /** Covers bracketed and unbracketed unread tails used by QQ/WeChat versions. */
    private static final java.util.regex.Pattern UNREAD_TAIL = java.util.regex.Pattern.compile(
        "\\s*(?:[\uff08(\\[\u3010]\\s*\\d+\\s*(?:\u6761)?\\s*(?:\u65b0\\s*)?(?:\u6d88\u606f)?\\s*[)\uff09\\]\u3011]|\\s+\\d+\\s*\u6761\\s*(?:\u65b0\\s*)?(?:\u6d88\u606f)?)\\s*$");
    private static final java.util.regex.Pattern UNREAD_SUFFIX = java.util.regex.Pattern.compile(
        "\\s*[（(\\[【]\\s*\\d+\\s*条(?:新)?消息\\s*[)）\\]】]\\s*$");
    private static final java.util.regex.Pattern UNREAD_ONLY = java.util.regex.Pattern.compile(
        "^\\s*\\d+\\s*条(?:新)?消息\\s*$");

    public static String digest(String value) {
        try {
            byte[] bytes = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder();
            for (byte b : bytes) result.append(String.format("%02x", b));
            return result.toString();
        } catch (Exception error) {
            throw new IllegalStateException("SHA-256 unavailable", error);
        }
    }

    public static String normalizeTitle(CharSequence raw) {
        if (raw == null) return "";
        String value = raw.toString().replace('\u00A0', ' ').trim().replaceAll("\\s+", " ");
        // QQ appends unread counts to the title; they must not create a new conversation identity.
        String previous;
        do {
            previous = value;
            value = UNREAD_TAIL.matcher(value).replaceFirst("").trim();
        } while (!value.equals(previous));
        return value;
    }

    /** Conversation name carried by the notification, or null when it is empty or only the app label. */
    public static String conversationTitle(CharSequence conversation, CharSequence title, CharSequence appLabel) {
        String value = normalizeTitle(conversation);
        if (value.isEmpty()) value = normalizeTitle(title);
        if (value.isEmpty()) return null;
        // Aggregate app summaries ("2条新消息") are not conversation names.
        if (isUnreadSummary(value)) return null;
        String label = normalizeTitle(appLabel);
        if (!label.isEmpty() && value.equals(label)) return null;
        return value;
    }

    /**
     * Notification keys and ids can change per message, so they are never used directly.
     * A shortcut id identifies one conversation when the app provides it; otherwise the
     * package, user and normalized conversation title do.
     */
    public static String peerId(String pkg, int userId, String shortcutId, String title) {
        String name = normalizeTitle(title);
        if (name.isEmpty()) return null;
        String shortcut = shortcutId == null ? "" : shortcutId.trim();
        return digest(pkg + ":" + userId + (shortcut.isEmpty() ? ":title:" + name : ":shortcut:" + shortcut));
    }

    /**
     * Only messages explicitly attributed to the signed-in person count as outgoing.
     * When either side carries a key, both keys must match; names are a fallback only without keys.
     */
    public static boolean isSelfMessage(CharSequence myKey, CharSequence myName, CharSequence senderKey, CharSequence senderName) {
        String mineKey = myKey == null ? "" : myKey.toString().trim();
        String whoKey = senderKey == null ? "" : senderKey.toString().trim();
        if (!mineKey.isEmpty() || !whoKey.isEmpty()) return !mineKey.isEmpty() && mineKey.equals(whoKey);
        String mineName = normalizeTitle(myName);
        return !mineName.isEmpty() && mineName.equals(normalizeTitle(senderName));
    }

    /** Summary notifications carry only an unread count, not a message to add to the context. */
    public static boolean isUnreadSummary(CharSequence raw) {
        return raw != null && UNREAD_ONLY.matcher(normalizeTitle(raw)).matches();
    }
}
