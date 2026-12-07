package io.github.aihelpchat.mobile;
import org.junit.Test;
import static org.junit.Assert.*;
public class ModelPolicyTest {
    @Test public void originChangeCannotReuseAnotherKey() {
        assertTrue(ModelPolicy.sameScope("deepseek","https://api.deepseek.com/","deepseek","https://api.deepseek.com"));
        assertFalse(ModelPolicy.sameScope("deepseek","https://api.deepseek.com","custom_openai","https://other.example"));
    }
    @Test public void malformedAndCredentialUrlsAreRejected() {
        for(String value:new String[]{"http://example.com","https://user:pass@example.com","https://example.com?token=foo","https://example.com/#x"}) {
            try {ModelPolicy.validateBase(value);fail(value);}catch(IllegalArgumentException expected){}
        }
        ModelPolicy.validateBase("https://example.com/v1");
    }
    @Test public void commonSensitiveDataDoesNotReachTheModel() {
        String raw="13800138000 a@example.com 11010519491231002X 群号:12345678 wxid_abcdef123 sk-abcdefghijklmnopqrstuvwxyz";
        String value=ModelPolicy.redact(raw);
        assertFalse(value.contains("13800138000"));assertFalse(value.contains("a@example.com"));
        assertFalse(value.contains("11010519491231002X"));assertFalse(value.contains("12345678"));
        assertFalse(value.contains("wxid_abcdef123"));assertFalse(value.contains("sk-abcdefghijklmnopqrstuvwxyz"));
    }
}
