package io.github.aihelpchat.mobile;

import java.net.URI;

final class ModelPolicy {
    static void validateBase(String base) {
        try {
            URI uri=new URI(base);
            if(!"https".equals(uri.getScheme())||uri.getHost()==null||uri.getUserInfo()!=null||uri.getQuery()!=null||uri.getFragment()!=null)
                throw new IllegalArgumentException();
        }catch(Exception failure){throw new IllegalArgumentException("API 地址需为不含账号、查询参数和片段的 HTTPS 地址");}
    }
    static boolean sameScope(String firstProvider,String firstBase,String secondProvider,String secondBase) {
        return firstProvider.equals(secondProvider)&&firstBase.replaceAll("/+$","").equals(secondBase.replaceAll("/+$",""));
    }
    static String redact(String value) {
        return value.replaceAll("(?i)(?<![\\w.+-])[\\w.!#$%&'*+/=?^`{|}~-]+@[a-z0-9-]+(?:\\.[a-z0-9-]+)+","[邮箱]")
            .replaceAll("(?<![0-9A-Za-z])[1-9]\\d{5}(?:18|19|20)\\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\\d|3[01])\\d{3}[\\dXx](?![0-9A-Za-z])","[身份证号]")
            .replaceAll("(?<!\\d)(?:\\+?86[- ]?)?1[3-9]\\d{9}(?!\\d)","[手机号]")
            .replaceAll("(?<!\\d)(?:\\+?86[- ]?)?0\\d{2,3}[- ]?\\d{7,8}(?!\\d)","[电话号码]")
            .replaceAll("(?<!\\d)(?:\\d[ -]?){15,18}\\d(?!\\d)","[银行卡号]")
            .replaceAll("\\b(?:sk|pk)-[A-Za-z0-9_-]{20,}\\b","[密钥]")
            .replaceAll("\\b\\d{6,16}@chatroom\\b","[群聊ID]")
            .replaceAll("\\bwxid_[A-Za-z0-9_-]{6,32}\\b","[账号ID]")
            .replaceAll("((?:QQ群|群号|群聊|QQ号|企鹅号|微信号)\\s*[：:#(（]?\\s*)[1-9]\\d{5,11}(?!\\d)","$1[群号/账号]")
            .replaceAll("@([1-9]\\d{5,11})(?!\\d)","@[成员账号]");
    }
}
