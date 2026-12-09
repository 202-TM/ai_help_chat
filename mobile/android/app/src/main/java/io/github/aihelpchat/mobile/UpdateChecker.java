package io.github.aihelpchat.mobile;

import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/** Official GitHub Release update checker for Android. Pure parsing helpers are JVM-testable. */
final class UpdateChecker {
    static final String DEFAULT_API = "https://api.github.com/repos/202-TM/ai_help_chat/releases/latest";
    private static final Set<String> TRUSTED_HOSTS = new HashSet<>(Arrays.asList(
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com"
    ));
    private static final ExecutorService executor = Executors.newSingleThreadExecutor();
    private static boolean busy = false;
    private static boolean checked = false;
    private static boolean hasUpdate = false;
    private static String latestVersion = "";
    private static String releaseUrl = "";
    private static String apkUrl = "";
    private static String status = "";

    private UpdateChecker() {}

    static int[] parseVersion(String raw) {
        if (raw == null) return null;
        String s = raw.trim();
        if (s.startsWith("v") || s.startsWith("V")) s = s.substring(1);
        if (s.isEmpty()) return null;
        String[] parts = s.split("\\.");
        int[] nums = new int[parts.length];
        for (int i = 0; i < parts.length; i++) {
            String p = parts[i];
            if (p.isEmpty()) return null;
            for (int j = 0; j < p.length(); j++) {
                if (!Character.isDigit(p.charAt(j))) return null;
            }
            try {
                nums[i] = Integer.parseInt(p);
            } catch (NumberFormatException e) {
                return null;
            }
        }
        return nums;
    }

    static boolean isNewer(String current, String latest) {
        int[] cur = parseVersion(current);
        int[] lat = parseVersion(latest);
        if (cur == null || lat == null) return false;
        int len = Math.max(cur.length, lat.length);
        for (int i = 0; i < len; i++) {
            int a = i < cur.length ? cur[i] : 0;
            int b = i < lat.length ? lat[i] : 0;
            if (b != a) return b > a;
        }
        return false;
    }

    static boolean isTrustedUrl(String url) {
        if (url == null || url.trim().isEmpty()) return false;
        try {
            URI uri = new URI(url.trim());
            if (!"https".equalsIgnoreCase(uri.getScheme())) return false;
            String host = uri.getHost();
            return host != null && TRUSTED_HOSTS.contains(host.toLowerCase(java.util.Locale.ROOT));
        } catch (Exception ignored) {
            return false;
        }
    }

    static JSONObject parseReleaseJson(String current, String body) throws Exception {
        JSONObject data = new JSONObject(body);
        String tag = data.optString("tag_name", "").trim();
        String ver = (tag.startsWith("v") || tag.startsWith("V")) ? tag.substring(1) : tag;
        String htmlUrl = data.optString("html_url", "").trim();
        String foundApk = "";
        JSONArray assets = data.optJSONArray("assets");
        if (assets != null) {
            for (int i = 0; i < assets.length(); i++) {
                JSONObject asset = assets.optJSONObject(i);
                if (asset == null) continue;
                String name = asset.optString("name", "").trim().toLowerCase(java.util.Locale.ROOT);
                String dl = asset.optString("browser_download_url", "").trim();
                if (name.endsWith(".apk") && isTrustedUrl(dl)) {
                    foundApk = dl;
                    break;
                }
            }
        }
        boolean newer = isNewer(current, ver) && isTrustedUrl(htmlUrl);
        return new JSONObject()
            .put("hasUpdate", newer)
            .put("latestVersion", newer ? ver : "")
            .put("releaseUrl", newer ? htmlUrl : "")
            .put("apkUrl", newer ? foundApk : "");
    }

    static synchronized JSONObject state(String currentVersion) throws Exception {
        String ver = currentVersion == null ? "" : currentVersion;
        String text = status;
        if (text.isEmpty()) text = "当前版本 v" + ver;
        return new JSONObject()
            .put("currentVersion", ver)
            .put("busy", busy)
            .put("checked", checked)
            .put("hasUpdate", hasUpdate)
            .put("latestVersion", latestVersion)
            .put("releaseUrl", releaseUrl)
            .put("apkUrl", apkUrl)
            .put("status", text);
    }

    static void checkAsync(String currentVersion, boolean manual) {
        if (parseVersion(currentVersion) == null) return;
        synchronized (UpdateChecker.class) {
            if (busy) return;
            if (!manual && checked) return;
            busy = true;
            if (manual) status = "正在检查 GitHub 最新版本…";
        }
        executor.execute(() -> {
            HttpsURLConnection connection = null;
            try {
                connection = (HttpsURLConnection) new URL(DEFAULT_API).openConnection();
                connection.setInstanceFollowRedirects(false);
                connection.setConnectTimeout(8000);
                connection.setReadTimeout(10000);
                connection.setRequestMethod("GET");
                connection.setRequestProperty("Accept", "application/vnd.github+json");
                connection.setRequestProperty("User-Agent", "ai_help_chat_android/" + currentVersion);
                int code = connection.getResponseCode();
                if (code != 200) throw new IllegalStateException("HTTP " + code);
                byte[] bytes;
                try (var input = connection.getInputStream(); var out = new ByteArrayOutputStream()) {
                    byte[] buf = new byte[4096];
                    int n;
                    while ((n = input.read(buf)) != -1) {
                        out.write(buf, 0, n);
                        if (out.size() > 262144) break;
                    }
                    bytes = out.toByteArray();
                }
                JSONObject parsed = parseReleaseJson(currentVersion, new String(bytes, StandardCharsets.UTF_8));
                synchronized (UpdateChecker.class) {
                    checked = true;
                    hasUpdate = parsed.optBoolean("hasUpdate");
                    latestVersion = parsed.optString("latestVersion");
                    releaseUrl = parsed.optString("releaseUrl");
                    apkUrl = parsed.optString("apkUrl");
                    status = hasUpdate
                        ? ("发现新版本 v" + latestVersion + "（当前 v" + currentVersion + "）")
                        : ("当前已是最新版本 v" + currentVersion);
                }
            } catch (Exception error) {
                synchronized (UpdateChecker.class) {
                    if (manual) status = "检查更新失败，请确认可访问 GitHub 后重试";
                }
            } finally {
                if (connection != null) connection.disconnect();
                synchronized (UpdateChecker.class) { busy = false; }
            }
        });
    }
}
