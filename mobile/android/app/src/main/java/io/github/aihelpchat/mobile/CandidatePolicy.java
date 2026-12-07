package io.github.aihelpchat.mobile;

import org.json.JSONObject;

/** Copy only the exact candidate the user actually saw and selected. */
final class CandidatePolicy {
    static String copy(JSONObject scope,int index,long revision,String displayed) throws Exception {
        if(scope==null||scope.optLong("revision")!=revision||index<0||index>=scope.getJSONArray("candidates").length())
            throw new IllegalArgumentException("候选已更新，请查看最新回复后再复制");
        String current=scope.getJSONArray("candidates").getString(index);
        if(!current.equals(displayed))throw new IllegalArgumentException("候选已更新，请查看最新回复后再复制");
        return current;
    }
}
