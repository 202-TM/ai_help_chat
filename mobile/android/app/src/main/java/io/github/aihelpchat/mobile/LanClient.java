package io.github.aihelpchat.mobile;

import android.content.Context;
import org.json.JSONObject;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.concurrent.Executors;

final class LanClient {
    private static boolean busy;
    private static JSONObject preview;
    private static String status="尚未连接";
    private static final java.util.concurrent.ExecutorService executor=Executors.newSingleThreadExecutor();
    static synchronized JSONObject state() throws Exception{return new JSONObject().put("busy",busy).put("status",status).put("packet",preview==null?JSONObject.NULL:preview);}
    static synchronized void start(Context context,String link,JSONObject packet) throws Exception {
        URI uri=LanPolicy.validate(link);if(busy)throw new IllegalArgumentException("正在传输，请稍候");
        busy=true;preview=null;status="正在连接电脑并加密传输…";
        executor.execute(()->{
            HttpURLConnection connection=null;
            try{
                byte[] key=Base64.getUrlDecoder().decode(uri.getFragment().substring(5));byte[] nonce=new byte[12];new SecureRandom().nextBytes(nonce);
                JSONObject request=new JSONObject().put("action",packet==null?"pull":"push");if(packet!=null)request.put("packet",SessionTransfer.clean(packet));
                JSONObject envelope=new JSONObject().put("nonce",Base64.getEncoder().encodeToString(nonce)).put("data",Base64.getEncoder().encodeToString(LanPolicy.crypt(true,key,nonce,request.toString().getBytes(StandardCharsets.UTF_8),"request")));
                connection=(HttpURLConnection)new URI("http",null,uri.getHost(),uri.getPort(),"/exchange",null,null).toURL().openConnection();
                connection.setInstanceFollowRedirects(false);connection.setConnectTimeout(5000);connection.setReadTimeout(10000);connection.setRequestMethod("POST");connection.setDoOutput(true);connection.setRequestProperty("Content-Type","application/json");
                try(var out=connection.getOutputStream()){out.write(envelope.toString().getBytes(StandardCharsets.UTF_8));}
                if(connection.getResponseCode()!=200)throw new IllegalArgumentException("电脑未接受连接；请重新启用共享并复制新链接");
                byte[] bytes;
                try(var input=connection.getInputStream();var output=new java.io.ByteArrayOutputStream()){
                    byte[] buffer=new byte[8192];int count;while((count=input.read(buffer))!=-1){output.write(buffer,0,count);if(output.size()>1024*1024)throw new IllegalArgumentException("共享数据过大");}bytes=output.toByteArray();
                }
                JSONObject response=new JSONObject(new String(bytes,StandardCharsets.UTF_8));
                byte[] plain=LanPolicy.crypt(false,key,Base64.getDecoder().decode(response.getString("nonce")),Base64.getDecoder().decode(response.getString("data")),"response");
                JSONObject result=new JSONObject(new String(plain,StandardCharsets.UTF_8));if(!Base64.getEncoder().encodeToString(nonce).equals(result.optString("request_nonce")))throw new IllegalArgumentException("收到的共享结果不属于本次请求，请重试");if(!result.optBoolean("ok"))throw new IllegalArgumentException(result.optString("error","传输失败"));
                synchronized(LanClient.class){
                    preview=packet==null?SessionTransfer.clean(result.getJSONObject("packet")):null;
                    JSONObject session=preview==null?null:preview.getJSONObject("session");
                    status=preview==null?"已送达电脑，等待电脑确认导入；尚未应用":("收到预览："+session.optString("platform")+" · "+session.optString("name")+" · "+preview.getJSONArray("messages").length()+" 条，"+session.optString("date_from")+" 至 "+session.optString("date_to")+"；请核对接收对象后确认");
                }
            }catch(Exception e){synchronized(LanClient.class){status=e instanceof IllegalArgumentException?e.getMessage():"连接失败，请确认同一 Wi-Fi、电脑共享已启用及防火墙允许；未修改会话";}}
            finally{if(connection!=null)connection.disconnect();synchronized(LanClient.class){busy=false;}}
        });
    }
}
