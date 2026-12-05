package io.github.aihelpchat.mobile;

import org.json.JSONArray;
import org.json.JSONObject;

final class ModelApi {
    static JSONObject request(JSONObject config,String api,String system,String user) throws Exception {
        JSONObject result=new JSONObject().put("model",config.getString("model")).put("max_tokens",700);
        JSONArray messages=new JSONArray();
        if(api.equals("anthropic"))result.put("system",system);
        else messages.put(new JSONObject().put("role","system").put("content",system));
        messages.put(new JSONObject().put("role","user").put("content",user));
        result.put("messages",messages);
        if(config.getString("provider").equals("deepseek"))result.put("thinking",new JSONObject().put("type","disabled"));
        return result;
    }
    static String content(JSONObject response,String api) throws Exception {
        if(!api.equals("anthropic"))return response.getJSONArray("choices").getJSONObject(0).getJSONObject("message").getString("content");
        StringBuilder value=new StringBuilder();JSONArray blocks=response.getJSONArray("content");
        for(int i=0;i<blocks.length();i++)if(blocks.getJSONObject(i).optString("type").equals("text"))value.append(blocks.getJSONObject(i).optString("text"));
        return value.toString();
    }
}
