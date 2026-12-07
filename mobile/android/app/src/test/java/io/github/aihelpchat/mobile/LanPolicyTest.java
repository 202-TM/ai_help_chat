package io.github.aihelpchat.mobile;

import org.junit.Test;
import static org.junit.Assert.*;
import java.nio.charset.StandardCharsets;

public class LanPolicyTest {
    private String link(String host){return "http://"+host+":54321/#pair=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";}
    @Test public void onlyExplicitPrivatePairingIsAccepted() throws Exception {
        assertEquals("192.168.1.2",LanPolicy.validate(link("192.168.1.2")).getHost());
        assertEquals("127.0.0.1",LanPolicy.validate(link("127.0.0.1")).getHost());
        for(String host:new String[]{"8.8.8.8","evil.example","192.168.1.2.evil.example","169.254.1.2","user@192.168.1.2"}){
            try{LanPolicy.validate(link(host));fail(host);}catch(Exception expected){}
        }
    }
    @Test public void authenticationBindsDirectionAndRejectsTampering() throws Exception {
        byte[] key=new byte[32],nonce=new byte[12],plain="synthetic context".getBytes(StandardCharsets.UTF_8);
        byte[] encrypted=LanPolicy.crypt(true,key,nonce,plain,"request");
        assertArrayEquals(plain,LanPolicy.crypt(false,key,nonce,encrypted,"request"));
        try{LanPolicy.crypt(false,key,nonce,encrypted,"response");fail();}catch(javax.crypto.AEADBadTagException expected){}
        encrypted[0]^=1;
        try{LanPolicy.crypt(false,key,nonce,encrypted,"request");fail();}catch(javax.crypto.AEADBadTagException expected){}
    }
}
