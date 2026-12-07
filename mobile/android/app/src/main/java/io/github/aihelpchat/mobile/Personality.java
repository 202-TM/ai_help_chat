package io.github.aihelpchat.mobile;

import android.content.Context;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;

final class Personality {
    static String instruction(Context context, String id) throws Exception {
        byte[] bytes;
        try (var input = context.getAssets().open("personas.json"); var output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[4096]; int count;
            while ((count = input.read(buffer)) != -1) output.write(buffer, 0, count);
            bytes = output.toByteArray();
        }
        JSONArray catalog = new JSONArray(new String(bytes, StandardCharsets.UTF_8));
        for (int index = 0; index < catalog.length(); index++) {
            var persona = catalog.getJSONObject(index);
            if (persona.getString("id").equals(id)) return persona.getString("instruction");
        }
        return catalog.getJSONObject(0).getString("instruction");
    }
}
