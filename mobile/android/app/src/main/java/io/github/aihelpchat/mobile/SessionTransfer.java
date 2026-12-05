package io.github.aihelpchat.mobile;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import org.json.JSONArray;
import org.json.JSONObject;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDate;

final class SessionTransfer {
    static final String SCHEMA="ai-help-chat/session-v1";
    static String digest(String value) throws Exception {
        byte[] bytes=MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
        StringBuilder result=new StringBuilder();for(byte b:bytes)result.append(String.format(java.util.Locale.ROOT,"%02x",b&255));return result.toString();
    }
    static String messageIdentity(String profile,String id) throws Exception {
        return id.startsWith("shared:")?id:"shared:"+digest(profile+":"+id);
    }
    private static String text(JSONObject value,String key,int length){String s=value.optString(key,"");return s.substring(0,Math.min(length,s.length()));}
    static JSONObject clean(JSONObject packet) throws Exception {
        if(!SCHEMA.equals(packet.optString("schema")))throw new IllegalArgumentException("不支持的会话格式");
        JSONObject raw=packet.getJSONObject("session");String from=raw.getString("date_from"),to=raw.getString("date_to");
        if(LocalDate.parse(from).isAfter(LocalDate.parse(to)))throw new IllegalArgumentException("开始日期不能晚于结束日期");
        String platform=raw.getString("platform");if(!platform.equals("qq")&&!platform.equals("wechat"))throw new IllegalArgumentException("会话必须属于 QQ 或微信");
        JSONObject session=new JSONObject();
        for(String key:new String[]{"name","platform","profile","relation","style","persona"})session.put(key,text(raw,key,key.equals("relation")?400:key.equals("style")?200:key.equals("profile")?240:120));
        session.put("date_from",from).put("date_to",to).put("context",Math.max(3,Math.min(30,raw.optInt("context",10)))).put("auto",raw.optBoolean("auto")).put("context_from",Math.max(0,Math.min(4102444799L,raw.optLong("context_from"))));
        JSONArray rows=packet.getJSONArray("messages"),messages=new JSONArray();java.util.Set<String> seen=new java.util.HashSet<>();
        if(rows.length()>500)throw new IllegalArgumentException("单次最多共享 500 条消息");
        for(int i=0;i<rows.length();i++){
            JSONObject row=rows.getJSONObject(i);String id=text(row,"id",200),body=row.getString("text").trim();long ts=row.getLong("ts");
            if(!(row.get("mine") instanceof Boolean)||id.isEmpty()||ts<=0||ts>=4102444800L||body.isEmpty()||body.length()>4000)throw new IllegalArgumentException("消息身份、时间或正文不完整");
            if(seen.add(id))messages.put(new JSONObject().put("id",id).put("ts",ts).put("mine",row.getBoolean("mine")).put("sender",text(row,"sender",120)).put("text",body));
        }
        java.util.List<JSONObject> ordered=new java.util.ArrayList<>();
        for(int i=0;i<messages.length();i++)ordered.add(messages.getJSONObject(i));
        ordered.sort(java.util.Comparator.comparingLong(row->row.optLong("ts")));
        JSONObject result=new JSONObject().put("schema",SCHEMA).put("session",session).put("messages",new JSONArray(ordered));
        if(result.toString().getBytes(StandardCharsets.UTF_8).length>600000)throw new IllegalArgumentException("共享内容过大，请缩小日期范围后重试（正文合计最多约 600 KB）");
        return result;
    }
    static JSONObject exportPacket(Context context,String id) throws Exception {
        LocalStore store=LocalStore.get(context);JSONObject scope=store.session(id),peer=null;
        if(scope==null)throw new IllegalArgumentException("请先保存一个会话");JSONArray peers=store.peers();
        for(int i=0;i<peers.length();i++)if(peers.getJSONObject(i).getString("id").equals(id))peer=peers.getJSONObject(i);
        if(peer==null)throw new IllegalArgumentException("会话不存在");
        JSONObject session=new JSONObject().put("name",peer.getString("name")).put("platform",peer.getString("platform")).put("profile",id)
            .put("date_from",scope.getString("dateFrom")).put("date_to",scope.getString("dateTo")).put("persona",scope.optString("persona"))
            .put("relation",scope.optString("relation")).put("style",scope.optString("style")).put("context",scope.optInt("limit",10)).put("auto",scope.optBoolean("auto")).put("context_from",scope.optLong("contextFrom")/1000);
        JSONArray rows=new JSONArray();long live=scope.optLong("contextFrom");
        try(Cursor c=store.getReadableDatabase().rawQuery("SELECT id,ts,mine,sender,body FROM messages WHERE peer=? AND ((ts>=? AND ts<?) OR (? > 0 AND ts>=?)) ORDER BY ts DESC,rowid DESC LIMIT 500",new String[]{id,""+scope.getLong("from"),""+scope.getLong("to"),""+live,""+live})){
            while(c.moveToNext())rows.put(new JSONObject().put("id",c.getString(0)).put("ts",c.getLong(1)/1000).put("mine",c.getInt(2)==1).put("sender",c.getString(3)).put("text",c.getString(4)));
        }
        // SQL reads newest first. Reverse before second-resolution interchange
        // so equal-second messages retain their original chronological order.
        JSONArray chronological=new JSONArray();for(int i=rows.length()-1;i>=0;i--)chronological.put(rows.getJSONObject(i));
        return clean(new JSONObject().put("schema",SCHEMA).put("session",session).put("messages",chronological));
    }
    static String apply(Context context,JSONObject packet,String target) throws Exception {
        JSONObject clean=clean(packet),source=clean.getJSONObject("session");LocalStore store=LocalStore.get(context);
        synchronized(store){
            var db=store.getWritableDatabase();db.beginTransaction();
            try{
                if(target.isEmpty()){
                    target="import:"+digest(source.getString("platform")+":"+source.optString("profile")+":"+source.optString("name"));
                    store.rememberPeer(target,source.getString("platform"),source.optString("name","导入会话"),"导入上下文 · 未绑定通知");
                } else {
                    try(Cursor c=db.rawQuery("SELECT platform FROM peers WHERE id=?",new String[]{target})){
                        if(!c.moveToFirst()||!c.getString(0).equals(source.getString("platform")))throw new IllegalArgumentException("接收对象的平台不匹配，请重新选择");
                    }
                }
                store.saveSession(new JSONObject().put("id",target).put("source",source.getString("platform")).put("dateFrom",source.getString("date_from"))
                    .put("dateTo",source.getString("date_to")).put("limit",source.getInt("context")).put("persona",source.optString("persona"))
                    .put("relation",source.optString("relation")).put("style",source.optString("style")).put("listen",false).put("auto",false));
                JSONObject imported=store.session(target);imported.remove("revision");imported.remove("status");imported.remove("candidates");imported.put("contextFrom",source.optLong("context_from")*1000);
                ContentValues config=new ContentValues();config.put("config",imported.toString());db.update("sessions",config,"id=?",new String[]{target});
                JSONArray rows=clean.getJSONArray("messages");
                java.util.Set<String> existing=new java.util.HashSet<>();
                try(Cursor c=db.rawQuery("SELECT id FROM messages WHERE peer=?",new String[]{target})){
                    while(c.moveToNext())existing.add(messageIdentity(target,c.getString(0)));
                }
                for(int i=0;i<rows.length();i++){
                    JSONObject r=rows.getJSONObject(i);String identity=messageIdentity(source.optString("profile"),r.getString("id"));
                    if(!existing.add(identity))continue;
                    ContentValues v=new ContentValues();v.put("peer",target);v.put("id",identity);
                    v.put("ts",r.getLong("ts")*1000);v.put("mine",r.getBoolean("mine")?1:0);v.put("sender",r.optString("sender"));v.put("body",r.getString("text"));
                    db.insertWithOnConflict("messages",null,v,android.database.sqlite.SQLiteDatabase.CONFLICT_IGNORE);
                }
                db.execSQL("DELETE FROM messages WHERE peer=? AND rowid NOT IN(SELECT rowid FROM messages WHERE peer=? ORDER BY ts DESC,rowid DESC LIMIT 500)",new Object[]{target,target});
                JSONObject saved=store.session(target);store.update(target,saved.getLong("revision"),"已导入上下文 · 监听与自动生成已暂停",new JSONArray());
                db.setTransactionSuccessful();return target;
            }finally{db.endTransaction();}
        }
    }
}
