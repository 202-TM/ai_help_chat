package io.github.aihelpchat.mobile;

import org.junit.Test;
import org.json.JSONArray;
import org.json.JSONObject;
import static org.junit.Assert.*;

public class ReviewRegressionTest {
    @Test public void copyingAChangedCandidateNeverCopiesDifferentText() throws Exception {
        JSONObject scope=new JSONObject().put("revision",7).put("candidates",new JSONArray().put("displayed"));
        assertEquals("displayed",CandidatePolicy.copy(scope,0,7,"displayed"));
        scope.put("candidates",new JSONArray().put("new result at same revision"));
        try{CandidatePolicy.copy(scope,0,7,"displayed");fail();}catch(IllegalArgumentException expected){}
        scope.put("candidates",new JSONArray().put("displayed")).put("revision",8);
        try{CandidatePolicy.copy(scope,0,7,"displayed");fail();}catch(IllegalArgumentException expected){}
    }
    @Test public void sharingPreservesChronologyAndEqualSecondOrder() throws Exception {
        JSONObject session=new JSONObject().put("platform","qq").put("date_from","2026-01-01").put("date_to","2026-01-02");
        JSONArray raw=new JSONArray().put(new JSONObject().put("id","z").put("ts",100).put("mine",false).put("text","question"))
            .put(new JSONObject().put("id","a").put("ts",100).put("mine",true).put("text","reply"))
            .put(new JSONObject().put("id","old").put("ts",90).put("mine",false).put("text","older"));
        JSONArray rows=SessionTransfer.clean(new JSONObject().put("schema",SessionTransfer.SCHEMA).put("session",session).put("messages",raw)).getJSONArray("messages");
        assertEquals("older",rows.getJSONObject(0).getString("text"));assertEquals("question",rows.getJSONObject(1).getString("text"));assertEquals("reply",rows.getJSONObject(2).getString("text"));
    }
    @Test public void messageIdentitySurvivesRoundTripsToTheOriginalPhone() throws Exception {
        String nativeId="synthetic-notification-message",phone="synthetic-phone-peer";
        String shared=SessionTransfer.messageIdentity(phone,nativeId);
        assertEquals(shared,SessionTransfer.messageIdentity("computer-peer",shared));
        assertEquals(shared,SessionTransfer.messageIdentity(phone,shared));
        assertNotEquals(shared,SessionTransfer.messageIdentity("different-phone-peer",nativeId));
    }
}
