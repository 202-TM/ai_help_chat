package io.github.aihelpchat.mobile;

import org.json.JSONObject;
import org.junit.Test;
import static org.junit.Assert.*;

public class UpdateCheckerTest {
    @Test
    public void comparesSemanticVersionsAndSkipsPrerelease() {
        assertTrue(UpdateChecker.isNewer("0.1.0", "0.2.0"));
        assertTrue(UpdateChecker.isNewer("0.1.0", "v0.1.1"));
        assertFalse(UpdateChecker.isNewer("0.2.0", "0.2.0"));
        assertFalse(UpdateChecker.isNewer("0.2.0", "0.1.9"));
        assertFalse(UpdateChecker.isNewer("0.1.0-beta.3", "0.2.0"));
        assertFalse(UpdateChecker.isNewer("0.1.0", "0.2.0-beta.1"));
    }

    @Test
    public void parsesReleaseJsonAndEnforcesTrustedGithubHosts() throws Exception {
        String json = "{\"tag_name\":\"v0.2.0\","
            + "\"html_url\":\"https://github.com/202-TM/ai_help_chat/releases/tag/v0.2.0\","
            + "\"assets\":["
            + "{\"name\":\"ai_help_chat-0.2.0-setup.exe\",\"browser_download_url\":\"https://github.com/202-TM/ai_help_chat/releases/download/v0.2.0/ai_help_chat-0.2.0-setup.exe\"},"
            + "{\"name\":\"ai_help_chat-0.2.0-android.apk\",\"browser_download_url\":\"https://github.com/202-TM/ai_help_chat/releases/download/v0.2.0/ai_help_chat-0.2.0-android.apk\"}"
            + "]}";
        JSONObject parsed = UpdateChecker.parseReleaseJson("0.1.0", json);
        assertTrue(parsed.getBoolean("hasUpdate"));
        assertEquals("0.2.0", parsed.getString("latestVersion"));
        assertTrue(parsed.getString("apkUrl").endsWith("ai_help_chat-0.2.0-android.apk"));

        // Untrusted host must be rejected
        String untrusted = "{\"tag_name\":\"v9.9.9\","
            + "\"html_url\":\"https://evil.example/release\","
            + "\"assets\":[{\"name\":\"app.apk\",\"browser_download_url\":\"http://evil.example/app.apk\"}]}";
        JSONObject blocked = UpdateChecker.parseReleaseJson("0.1.0", untrusted);
        assertFalse(blocked.getBoolean("hasUpdate"));
        assertEquals("", blocked.getString("apkUrl"));
    }
}
