package io.github.aihelpchat.mobile;

import org.json.JSONObject;
import org.junit.Test;
import static org.junit.Assert.*;

public class DraftCoachingTest {
    @Test
    public void buildsCoachingPromptWhenGoalOrDraftProvided() {
        String sysCoach = DraftCoaching.buildSystemPrompt(true);
        assertTrue(sysCoach.contains("rewrite_tip"));
        assertTrue(sysCoach.contains("dialogue_guide"));

        String sysPlain = DraftCoaching.buildSystemPrompt(false);
        assertFalse(sysPlain.contains("rewrite_tip"));

        String user = DraftCoaching.buildUserPrompt("温和自然", "短句", "同事",
            "委婉拒绝加班", "周六不去别找我", "对方: 周六能加班吗\n");
        assertTrue(user.contains("本轮聊天目的"));
        assertTrue(user.contains("委婉拒绝加班"));
        assertTrue(user.contains("用户准备发的原话草稿"));
        assertTrue(user.contains("周六不去别找我"));
    }

    @Test
    public void parsesCoachingAndKeepsBackwardCompatibility() throws Exception {
        String rich = "```json\n{\"candidates\":[\"这周六不太方便，周一我早点来补上\",\"周六有安排了\"],"
            + "\"rewrite_tip\":\"去掉对立词并给替代方案\","
            + "\"dialogue_guide\":\"对方若追问则把重点拉回周一交付\"}\n```";
        JSONObject parsed = DraftCoaching.parseResponse(rich, "委婉拒绝加班", "周六不去");
        assertEquals(2, parsed.getJSONArray("candidates").length());
        JSONObject coaching = parsed.getJSONObject("coaching");
        assertEquals("委婉拒绝加班", coaching.getString("goal"));
        assertEquals("去掉对立词并给替代方案", coaching.getString("rewriteTip"));
        assertEquals("对方若追问则把重点拉回周一交付", coaching.getString("dialogueGuide"));

        String plain = "{\"candidates\":[\"好的\",\"晚点聊\"]}";
        JSONObject parsedPlain = DraftCoaching.parseResponse(plain, "", "");
        assertEquals(2, parsedPlain.getJSONArray("candidates").length());
        assertEquals(0, parsedPlain.getJSONObject("coaching").length());
    }

    @Test
    public void injectsPursuitLevelHintIntoUserPrompt() {
        String plain = DraftCoaching.buildUserPrompt("温和自然", "", "朋友", "", "", 0, "对方: 在干嘛\n");
        assertFalse(plain.contains("攻略强度"));

        String max = DraftCoaching.buildUserPrompt("温和自然", "", "朋友", "", "", 3, "对方: 在干嘛\n");
        assertTrue(max.contains("攻略强度：最高"));
    }
}
