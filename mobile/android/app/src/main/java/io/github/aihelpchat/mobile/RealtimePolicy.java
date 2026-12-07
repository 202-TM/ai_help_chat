package io.github.aihelpchat.mobile;

/** Platform independent policy, shared by notification ingestion and context queries. */
public final class RealtimePolicy {
    private RealtimePolicy() {}
    public static boolean inContext(long timestamp, long from, long to, long listenFrom) {
        return (timestamp >= from && timestamp < to) || (listenFrom > 0 && timestamp >= listenFrom);
    }
    public static boolean shouldTrigger(boolean added, boolean mine, boolean auto, long timestamp, long listenFrom) {
        return added && !mine && auto && listenFrom > 0 && timestamp >= listenFrom;
    }
    public static boolean current(long requestRevision, long currentRevision) {
        return requestRevision == currentRevision;
    }
}
