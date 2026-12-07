package io.github.aihelpchat.mobile;

import java.net.URI;
import java.util.Base64;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

final class LanPolicy {
    static URI validate(String link) throws Exception {
        URI uri=new URI(link);String host=uri.getHost();
        if(!"http".equals(uri.getScheme())||host==null||uri.getUserInfo()!=null||uri.getQuery()!=null||!"/".equals(uri.getPath())||uri.getPort()<1||uri.getPort()>65535)throw new IllegalArgumentException("请粘贴电脑生成的局域网配对链接");
        if("127.0.0.1".equals(host)){
            String loopback=uri.getFragment();if(loopback==null||!loopback.startsWith("pair=")||Base64.getUrlDecoder().decode(loopback.substring(5)).length!=32)throw new IllegalArgumentException("配对链接不完整");
            return uri;
        }
        String[] parts=host.split("\\.");if(parts.length!=4)throw new IllegalArgumentException("仅支持局域网 IPv4 地址");
        int[] ip=new int[4];for(int i=0;i<4;i++){ip[i]=Integer.parseInt(parts[i]);if(ip[i]<0||ip[i]>255||!parts[i].equals(""+ip[i]))throw new IllegalArgumentException("地址无效");}
        if(!(ip[0]==10||(ip[0]==172&&ip[1]>=16&&ip[1]<=31)||(ip[0]==192&&ip[1]==168)))throw new IllegalArgumentException("配对地址必须属于同一局域网");
        String fragment=uri.getFragment();if(fragment==null||!fragment.startsWith("pair=")||Base64.getUrlDecoder().decode(fragment.substring(5)).length!=32)throw new IllegalArgumentException("配对链接不完整");
        return uri;
    }
    static byte[] crypt(boolean encrypt,byte[] key,byte[] nonce,byte[] body,String direction) throws Exception {
        if(key.length!=32||nonce.length!=12)throw new IllegalArgumentException("配对数据无效");
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");cipher.init(encrypt?Cipher.ENCRYPT_MODE:Cipher.DECRYPT_MODE,new SecretKeySpec(key,"AES"),new GCMParameterSpec(128,nonce));
        cipher.updateAAD(direction.getBytes(java.nio.charset.StandardCharsets.UTF_8));return cipher.doFinal(body);
    }
}
