package io.github.aihelpchat.mobile;

import org.junit.Test;
import org.json.JSONObject;
import org.json.JSONArray;
import static org.junit.Assert.*;
import java.nio.charset.StandardCharsets;

public class SessionProtocolTest {
    private JSONObject packet() throws Exception {
        return new JSONObject().put("schema",SessionTransfer.SCHEMA).put("session",new JSONObject().put("name","Synthetic").put("platform","qq").put("profile","qq:test")
            .put("date_from","2026-01-01").put("date_to","2026-01-02").put("context",12).put("persona","warm").put("context_from",1767400000))
            .put("messages",new JSONArray().put(new JSONObject().put("id","1").put("ts",1767500000).put("mine",false).put("text","synthetic incoming")));
    }
    @Test public void schemaKeepsLiveContextAndStripsSecrets() throws Exception {
        JSONObject raw=packet().put("key","secret");raw.getJSONObject("session").put("key","secret");
        JSONObject clean=SessionTransfer.clean(raw);assertFalse(clean.toString().contains("secret"));assertEquals(1767400000,clean.getJSONObject("session").getLong("context_from"));
        raw.getJSONArray("messages").getJSONObject(0).put("mine","false");
        try{SessionTransfer.clean(raw);fail();}catch(IllegalArgumentException expected){}
    }
    @Test public void schemasRejectWrongDateAndPlatform() throws Exception {
        JSONObject raw=packet();raw.getJSONObject("session").put("platform","other");
        try{SessionTransfer.clean(raw);fail();}catch(IllegalArgumentException expected){}
        raw=packet();raw.getJSONObject("session").put("date_from","2027-01-01");
        try{SessionTransfer.clean(raw);fail();}catch(IllegalArgumentException expected){}
    }
    @Test public void bothModelProtocolsSerializeAndExtractCandidates() throws Exception {
        JSONObject config=new JSONObject().put("provider","deepseek").put("model","synthetic-model");
        JSONObject openai=ModelApi.request(config,"openai","system","user");
        assertEquals(2,openai.getJSONArray("messages").length());assertEquals("disabled",openai.getJSONObject("thinking").getString("type"));
        config.put("provider","anthropic");JSONObject anthropic=ModelApi.request(config,"anthropic","system","user");
        assertEquals("system",anthropic.getString("system"));assertEquals(1,anthropic.getJSONArray("messages").length());assertFalse(anthropic.has("thinking"));
        assertEquals("draft",ModelApi.content(new JSONObject("{\"choices\":[{\"message\":{\"content\":\"draft\"}}]}"),"openai"));
        assertEquals("draft",ModelApi.content(new JSONObject("{\"content\":[{\"type\":\"thinking\",\"thinking\":\"hidden\"},{\"type\":\"text\",\"text\":\"draft\"}]}"),"anthropic"));
    }
    @Test public void wireCipherMatchesPythonServerVector() throws Exception {
        byte[] encrypted=LanPolicy.crypt(true,new byte[32],new byte[12],"{\"action\":\"pull\"}".getBytes(StandardCharsets.UTF_8),"request");
        StringBuilder hex=new StringBuilder();for(byte b:encrypted)hex.append(String.format(java.util.Locale.ROOT,"%02x",b&255));
        assertEquals("b585215e390904002574e7a3cf9ff13a0fa814dd6efea1c74a02b464bb748c893d",hex.toString());
    }
}
