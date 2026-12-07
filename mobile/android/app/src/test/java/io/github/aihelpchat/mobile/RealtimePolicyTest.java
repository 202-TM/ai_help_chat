package io.github.aihelpchat.mobile;
import org.junit.Test;
import static org.junit.Assert.*;
public class RealtimePolicyTest {
    @Test public void historyEndDoesNotExcludeLiveMessagesOrIncludeGap() {
        assertTrue(RealtimePolicy.inContext(15, 10, 20, 100));
        assertFalse(RealtimePolicy.inContext(50, 10, 20, 100));
        assertTrue(RealtimePolicy.inContext(101, 10, 20, 100));
    }
    @Test public void ownDuplicateAndManualUpdatesDoNotGenerate() {
        assertFalse(RealtimePolicy.shouldTrigger(false, false, true, 101, 100));
        assertFalse(RealtimePolicy.shouldTrigger(true, true, true, 101, 100));
        assertFalse(RealtimePolicy.shouldTrigger(true, false, false, 101, 100));
        assertFalse(RealtimePolicy.shouldTrigger(true, false, true, 99, 100));
        assertTrue(RealtimePolicy.shouldTrigger(true, false, true, 101, 100));
    }
    @Test public void newMessagesInvalidateInFlightRequests() {
        assertFalse(RealtimePolicy.current(1, 2)); assertTrue(RealtimePolicy.current(2, 2));
    }
}
