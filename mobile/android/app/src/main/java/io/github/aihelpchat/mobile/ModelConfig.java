package io.github.aihelpchat.mobile;

import android.content.Context;
import org.json.JSONArray;
import org.json.JSONObject;
import java.nio.charset.StandardCharsets;

final class ModelConfig {
    static JSONArray catalog(Context context) throws Exception {
        try (var input=context.getAssets().open("providers.json");var output=new java.io.ByteArrayOutputStream()) {
            byte[] buffer=new byte[4096];int count;
            while((count=input.read(buffer))!=-1)output.write(buffer,0,count);
            return new JSONArray(new String(output.toByteArray(),StandardCharsets.UTF_8));
        }
    }
    static JSONObject entry(Context context,String id) throws Exception {
        JSONArray rows=catalog(context);
        for(int i=0;i<rows.length();i++)if(rows.getJSONObject(i).getString("id").equals(id))return rows.getJSONObject(i);
        throw new IllegalArgumentException("不支持的模型来源");
    }
    static JSONObject load(Context context) throws Exception {
        String saved=KeyVault.read(context);
        if(saved.startsWith("{"))return new JSONObject(saved);
        JSONObject defaults=entry(context,"deepseek");
        return new JSONObject().put("provider","deepseek").put("base",defaults.getString("base"))
            .put("model",defaults.getString("model")).put("redact",true).put("key",saved);
    }
    static JSONObject publicState(Context context) throws Exception {
        JSONObject state=load(context);
        return new JSONObject().put("provider",state.getString("provider")).put("base",state.getString("base"))
            .put("model",state.getString("model")).put("redact",state.optBoolean("redact",true))
            .put("hasKey",!state.optString("key").isEmpty());
    }
    static void save(Context context,JSONObject input) throws Exception {
        JSONObject previous;
        try { previous=load(context); }
        catch(Exception error) {
            if(input.optString("key").trim().isEmpty())throw new IllegalArgumentException("旧密钥无法读取，请重新填写所选服务的完整密钥");
            JSONObject fallback=entry(context,"deepseek");
            previous=new JSONObject().put("provider","deepseek").put("base",fallback.getString("base")).put("key","");
        }
        String provider=input.optString("provider",previous.getString("provider"));
        JSONObject defaults=entry(context,provider);
        String base=input.optString("base",defaults.getString("base")).trim().replaceAll("/+$","");
        ModelPolicy.validateBase(base);
        // Preset URLs are fixed; alternate URLs use an explicit custom source.
        if(!provider.startsWith("custom_")&&!base.equals(defaults.getString("base").replaceAll("/+$","")))
            throw new IllegalArgumentException("预设服务地址不可更改；需要其他地址请选择自定义来源");
        String model=input.optString("model",defaults.getString("model")).trim();
        if(model.isEmpty()||model.length()>100)throw new IllegalArgumentException("请填写正确的模型名称");
        String key=input.optString("key").trim();
        if(key.isEmpty()) {
            if(!ModelPolicy.sameScope(provider,base,previous.getString("provider"),previous.getString("base")))
                throw new IllegalArgumentException("更换服务或地址时，请重新填写该服务的密钥；不会复用其他来源的 Key");
            key=previous.optString("key");
        }
        if(key.length()<8)throw new IllegalArgumentException("请填写完整 API Key");
        JSONObject state=new JSONObject().put("provider",provider).put("base",base).put("model",model)
            .put("redact",input.optBoolean("redact",true)).put("key",key);
        // Credentials and their origin are one encrypted, atomically saved value.
        KeyVault.save(context,state.toString());
    }
}
