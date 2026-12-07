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
    static JSONObject mergeHistory(Context context,JSONObject packet,String target) throws Exception {
        return mergeHistory(LocalStore.get(context),packet,target);
    }
    static JSONObject mergeHistory(LocalStore store,JSONObject packet,String target) throws Exception {
        JSONObject clean=clean(packet),source=clean.getJSONObject("session");
        JSONObject scope=store.session(target);
        if(scope==null)throw new IllegalArgumentException("请先保存当前会话，再从电脑同步历史");
        String platform=null;
        JSONArray peers=store.peers();
        for(int i=0;i<peers.length();i++)if(target.equals(peers.getJSONObject(i).getString("id")))
            platform=peers.getJSONObject(i).getString("platform");
        if(platform==null)throw new IllegalArgumentException("当前会话身份不存在，请重新选择联系人");
        if(!platform.equals(source.getString("platform")))
            throw new IllegalArgumentException("电脑会话平台与当前联系人不同，请确认是否同一个人或群");
        int added=0;
        JSONArray rows=clean.getJSONArray("messages");
        for(int i=0;i<rows.length();i++){
            JSONObject row=rows.getJSONObject(i);
            String identity=messageIdentity(source.optString("profile"),row.getString("id"));
            if(store.appendBackfill(target,identity,row.getLong("ts")*1000,row.getBoolean("mine"),
                row.optString("sender"),row.getString("text")))added++;
        }
        JSONArray current=store.context(store.session(target));
        return new JSONObject().put("added",added).put("total",current.length());
    }

    static String apply(Context context,JSONObject packet,String target) throws Exception {
        return apply(LocalStore.get(context),packet,target,false);
    }
    static String apply(Context context,JSONObject packet,String target,boolean enableListen) throws Exception {
        return apply(LocalStore.get(context),packet,target,enableListen);
    }
    static String apply(LocalStore store,JSONObject packet,String target) throws Exception {
        return apply(store,packet,target,false);
    }
    static String apply(LocalStore store,JSONObject packet,String target,boolean enableListen) throws Exception {
        JSONObject clean=clean(packet),source=clean.getJSONObject("session");
        synchronized(store){
            var db=store.getWritableDatabase();db.beginTransaction();
            try{
                String platform=source.getString("platform"),name=source.optString("name","导入会话");
                if(target.isEmpty())target=store.peerForImport(platform,name);
                if(target==null||target.isEmpty()){
                    // Use a normal peer id so the same conversation can later bind
                    // notifications and start listening. Older builds used
                    // "import:", which permanently disabled both.
                    target="peer:"+NotificationIdentity.digest(platform+"\u0000"+NotificationIdentity.normalizeTitle(name));
                    store.rememberPeer(target,platform,name,"通知会话");
                } else {
                    try(Cursor c=db.rawQuery("SELECT platform FROM peers WHERE id=?",new String[]{target})){
                        if(!c.moveToFirst()||!c.getString(0).equals(platform))throw new IllegalArgumentException("接收对象的平台不匹配，请重新选择");
                    }
                }
                store.absorbImport(target,platform,name,source.getString("date_from"),source.getString("date_to"),
                    source.getInt("context"),source.optString("persona"),source.optString("relation"),source.optString("style"),
                    source.optLong("context_from")*1000,enableListen);
                JSONArray rows=clean.getJSONArray("messages");
                java.util.Set<String> existing=new java.util.HashSet<>();
                java.util.Set<String> signatures=new java.util.HashSet<>();
                try(Cursor c=db.rawQuery("SELECT id,ts,mine,sender,body FROM messages WHERE peer=?",new String[]{target})){
                    while(c.moveToNext()){
                        existing.add(messageIdentity(target,c.getString(0)));
                        signatures.add(c.getLong(1)+"\u0000"+c.getInt(2)+"\u0000"+c.getString(3)+"\u0000"+c.getString(4));
                    }
                }
                for(int i=0;i<rows.length();i++){
                    JSONObject r=rows.getJSONObject(i);String identity=messageIdentity(source.optString("profile"),r.getString("id"));
                    long ts=r.getLong("ts")*1000;
                    String signature=ts+"\u0000"+(r.getBoolean("mine")?1:0)+"\u0000"+r.optString("sender")+"\u0000"+r.getString("text");
                    if(!existing.add(identity)||!signatures.add(signature))continue;
                    ContentValues v=new ContentValues();v.put("peer",target);v.put("id",identity);
                    v.put("ts",ts);v.put("mine",r.getBoolean("mine")?1:0);v.put("sender",r.optString("sender"));v.put("body",r.getString("text"));
                    db.insertWithOnConflict("messages",null,v,android.database.sqlite.SQLiteDatabase.CONFLICT_IGNORE);
                }
                db.execSQL("DELETE FROM messages WHERE peer=? AND rowid NOT IN(SELECT rowid FROM messages WHERE peer=? ORDER BY ts DESC,rowid DESC LIMIT 500)",new Object[]{target,target});
                db.setTransactionSuccessful();return target;
            }finally{db.endTransaction();}
        }
    }
}
