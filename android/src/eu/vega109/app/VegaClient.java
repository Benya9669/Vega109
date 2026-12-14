package eu.vega109.app;

import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpCookie;
import java.security.GeneralSecurityException;
import javax.crypto.Cipher;
import android.util.Base64;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Locale;
import java.util.Map;

final class VegaClient {
    interface Callback<T> {
        void accept(T value);
    }

    private static final String COOKIE = "vega_session";
    private static final int CONNECT_TIMEOUT = 5000;
    private static final int READ_TIMEOUT = 35000;
    private final String origin;
    private final SharedPreferences preferences;
    private String session = "";
    private long expires;
    // null = ordinary session, empty = biometric enabled but a fresh login is needed.
    private String sealed;
    private boolean closed;

    VegaClient(String origin, SharedPreferences preferences) {
        this.origin = origin;
        this.preferences = preferences;
        sealed = preferences.getString(SavedPlayers.sealedKey(origin), null);
        if (sealed==null) session = preferences.getString(SavedPlayers.tokenKey(origin), "");
        expires = preferences.getLong(SavedPlayers.expiryKey(origin), 0);
    }

    synchronized boolean protectedLogin() { return sealed!=null; }

    synchronized boolean canUnlock() {
        return !closed && sealed!=null && !sealed.isEmpty() && expires>System.currentTimeMillis();
    }

    synchronized byte[] nonce() throws GeneralSecurityException {
        if(!canUnlock() || sealed.indexOf('.')<1) throw new GeneralSecurityException();
        return Base64.decode(sealed.substring(0,sealed.indexOf('.')),Base64.NO_WRAP);
    }

    synchronized void unlock(Cipher cipher) throws GeneralSecurityException {
        if(!canUnlock() || !sealed.equals(preferences.getString(SavedPlayers.sealedKey(origin),null)))
            throw new GeneralSecurityException();
        cipher.updateAAD((origin+"\n"+expires).getBytes(StandardCharsets.UTF_8));
        byte[] data=Base64.decode(sealed.substring(sealed.indexOf('.')+1),Base64.NO_WRAP);
        String token=new String(cipher.doFinal(data),StandardCharsets.US_ASCII);
        if(!token.matches("[A-Za-z0-9_-]+")) throw new GeneralSecurityException();
        session=token;
    }

    synchronized void protect(Cipher cipher) throws GeneralSecurityException {
        if(closed || session.isEmpty() || expires<=System.currentTimeMillis()) throw new GeneralSecurityException();
        cipher.updateAAD((origin+"\n"+expires).getBytes(StandardCharsets.UTF_8));
        byte[] data=cipher.doFinal(session.getBytes(StandardCharsets.US_ASCII));
        sealed=Base64.encodeToString(cipher.getIV(),Base64.NO_WRAP)+"."+Base64.encodeToString(data,Base64.NO_WRAP);
        preferences.edit().remove(SavedPlayers.tokenKey(origin)).putString(SavedPlayers.sealedKey(origin),sealed)
                .putLong(SavedPlayers.expiryKey(origin),expires).apply();
    }

    // Only the explicit in-process media controller receives the unlocked session.
    synchronized VegaClient forControls() {
        if(closed || session.isEmpty() || expires<=System.currentTimeMillis()) return null;
        VegaClient copy=new VegaClient(origin,preferences);
        copy.session=session;
        copy.expires=expires;
        copy.sealed=sealed;
        return copy;
    }

    static String normalize(String input) throws URISyntaxException {
        String value = input.trim();
        if (!value.contains("://")) value = "http://" + value;
        URI uri = new URI(value);
        if (uri.getScheme()==null) throw new URISyntaxException("", "Укажите адрес проигрывателя");
        String scheme = uri.getScheme().toLowerCase(Locale.ROOT);
        String host = uri.getHost();
        int port = uri.getPort();
        if ((!scheme.equals("http") && !scheme.equals("https"))
                || host == null || uri.getRawUserInfo() != null
                || uri.getRawQuery() != null || uri.getRawFragment() != null
                || !(uri.getRawPath().isEmpty() || "/".equals(uri.getRawPath()))
                || port == 0 || port > 65535) {
            throw new URISyntaxException("", "Некорректный адрес проигрывателя");
        }
        if (port == -1) port = scheme.equals("https") ? 443 : 8080;
        if (host.contains(":") && !host.startsWith("[")) host = "[" + host + "]";
        // Keep the hostname case-insensitive while preserving a possible IPv6 scope.
        if (!host.startsWith("[")) host = host.toLowerCase(Locale.ROOT);
        int defaultPort = scheme.equals("https") ? 443 : 80;
        return scheme + "://" + host + (port == defaultPort ? "" : ":" + port);
    }

    String address() { return SavedPlayers.address(origin); }

    String origin() {
        return origin;
    }

    synchronized void close() {
        closed = true;
        session = "";
    }

    synchronized void forgetSession() {
        if (sealed!=null) {
            if(sealed.equals(preferences.getString(SavedPlayers.sealedKey(origin),null))) {
                preferences.edit().putString(SavedPlayers.sealedKey(origin),"")
                        .remove(SavedPlayers.expiryKey(origin)).apply();
            }
            sealed="";
        } else if (session.equals(preferences.getString(SavedPlayers.tokenKey(origin), ""))) {
            preferences.edit().remove(SavedPlayers.tokenKey(origin))
                    .remove(SavedPlayers.expiryKey(origin)).apply();
        }
        session = "";
        expires = 0;
    }

    private synchronized String cookie() throws IOException {
        if (closed) throw new IOException("Подключение закрыто");
        if (!session.isEmpty() && expires <= System.currentTimeMillis()) forgetSession();
        return session;
    }

    private synchronized void acceptCookie(HttpURLConnection connection) {
        if (closed) return;
        for (Map.Entry<String, List<String>> header : connection.getHeaderFields().entrySet()) {
            if (!"Set-Cookie".equalsIgnoreCase(header.getKey())) continue;
            for (String value : header.getValue()) {
                try {
                    for (HttpCookie cookie : HttpCookie.parse(value)) {
                        if (!COOKIE.equals(cookie.getName())) continue;
                        if (cookie.getMaxAge() == 0 || cookie.getValue().isEmpty()) {
                            forgetSession();
                        } else if ((!cookie.getSecure() || origin.startsWith("https://"))
                                && cookie.getValue().matches("[A-Za-z0-9_-]+")) {
                            session = cookie.getValue();
                            long lifetime = Math.min(30 * 24 * 3600, cookie.getMaxAge());
                            expires = System.currentTimeMillis()
                                    + (lifetime < 0 ? 30 * 24 * 3600 : lifetime) * 1000;
                            SharedPreferences.Editor edit=preferences.edit();
                            if(sealed!=null) {
                                sealed="";
                                edit.putString(SavedPlayers.sealedKey(origin),"").remove(SavedPlayers.tokenKey(origin));
                            } else edit.putString(SavedPlayers.tokenKey(origin),session);
                            edit.putLong(SavedPlayers.expiryKey(origin),expires).apply();
                        }
                    }
                } catch (IllegalArgumentException ignored) {
                    // A malformed cookie cannot establish a session.
                }
            }
        }
    }

    private HttpURLConnection open(String path, String accept, String token) throws IOException {
        if (!path.startsWith("/api/")) throw new IOException("Некорректный путь API");
        HttpURLConnection connection = (HttpURLConnection) new URL(origin + path).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(CONNECT_TIMEOUT);
        connection.setReadTimeout(READ_TIMEOUT);
        connection.setUseCaches(false);
        connection.setRequestProperty("Accept", accept);
        if (!token.isEmpty()) connection.setRequestProperty("Cookie", COOKIE + "=" + token);
        return connection;
    }

    JSONObject request(String path, JSONObject body) throws IOException, JSONException {
        String token = cookie();
        HttpURLConnection connection = open(path, "application/json", token);
        try {
            if (body != null) {
                byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
                connection.setRequestMethod("POST");
                connection.setRequestProperty("X-Vega-Request", "1");
                connection.setRequestProperty("Origin", origin);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(data.length);
                try (OutputStream output = connection.getOutputStream()) {
                    output.write(data);
                }
            }
            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) {
                String message = "Ошибка HTTP " + status;
                try {
                    JSONObject error = jsonResponse(connection.getErrorStream()).optJSONObject("error");
                    if (error != null) {
                        message = error.optString("message", message);
                        String hint = error.optString("hint");
                        if (!hint.isEmpty()) message += "\n" + hint;
                    }
                } catch (IOException | JSONException ignored) {
                    // A reverse proxy may return HTML instead of a Vega API error.
                }
                throw new HttpError(status, message, token);
            }
            JSONObject result = jsonResponse(connection.getInputStream());
            if (path.startsWith("/api/auth/")) acceptCookie(connection);
            return result;
        } finally {
            connection.disconnect();
        }
    }

    void downloadRemote(OutputStream out) throws IOException {
        HttpURLConnection conn=open("/api/android/vega-109-android.apk","application/vnd.android.package-archive",cookie());
        try {
            if(conn.getResponseCode()!=200) throw new IOException("APK unavailable");
            try(java.io.InputStream in=conn.getInputStream()) {
                int limit=32*1024*1024, n;
                byte[] buf=new byte[32768];
                while((n=in.read(buf))!=-1) {
                    if((limit-=n)<0) throw new IOException("APK too large");
                    out.write(buf,0,n);
                }
            }
        } finally { conn.disconnect(); }
    }

    Bitmap cover(String path) throws IOException {
        if (!path.startsWith("/api/cover/")) return null;
        HttpURLConnection connection = open(path, "image/*", cookie());
        try {
            if (connection.getResponseCode() != 200) return null;
            byte[] data = read(connection.getInputStream(), 8 * 1024 * 1024);
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data, 0, data.length, options);
            if (options.outWidth < 1 || options.outHeight < 1) return null;
            options.inSampleSize = 1;
            while (Math.max(options.outWidth, options.outHeight) / options.inSampleSize > 768) {
                options.inSampleSize *= 2;
            }
            options.inJustDecodeBounds = false;
            return BitmapFactory.decodeByteArray(data, 0, data.length, options);
        } finally {
            connection.disconnect();
        }
    }

    private static JSONObject jsonResponse(InputStream input) throws IOException, JSONException {
        return new JSONObject(new String(read(input, 16 * 1024 * 1024), StandardCharsets.UTF_8));
    }

    private static byte[] read(InputStream input, int limit) throws IOException {
        if (input == null) return new byte[0];
        try (InputStream stream = input; ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[8192];
            int count;
            while ((count = stream.read(buffer)) != -1) {
                if (output.size() > limit - count) throw new IOException("Слишком большой ответ Vega");
                output.write(buffer, 0, count);
            }
            return output.toByteArray();
        }
    }

    synchronized boolean expired(HttpError error) {
        if (closed || error.status != 401 || !session.equals(error.token)) return false;
        forgetSession();
        return true;
    }

    final class EventStream {
        private final String endpoint;

        EventStream() { this("/api/events"); }
        EventStream(String endpoint) { this.endpoint = endpoint; }

        private volatile boolean stopped;
        private volatile HttpURLConnection connection;
        private Thread thread;

        void start(Callback<JSONObject> state, Runnable disconnected, Runnable unauthorized) {
            thread = new Thread(() -> {
                while (!stopped) {
                    try {
                        readEvents(state);
                    } catch (HttpError error) {
                        if (!stopped && expired(error)) {
                            unauthorized.run();
                            return;
                        }
                    } catch (IOException | JSONException ignored) {
                        // Recover by opening a new SSE stream with a fresh snapshot.
                    }
                    if (stopped) return;
                    disconnected.run();
                    try {
                        Thread.sleep(3000);
                    } catch (InterruptedException stoppedDuringRetry) {
                        return;
                    }
                }
            }, "vega-events");
            thread.start();
        }

        void stop() {
            stopped = true;
            thread.interrupt();
            HttpURLConnection current = connection;
            if (current != null) new Thread(current::disconnect, "vega-events-close").start();
        }

        private void readEvents(Callback<JSONObject> state) throws IOException, JSONException {
            String token = cookie();
            HttpURLConnection current = open(endpoint, "text/event-stream", token);
            connection = current;
            try {
                if (stopped) return;
                int status = current.getResponseCode();
                if (status != 200) throw new HttpError(status, "Ошибка HTTP " + status, token);
                String type = current.getContentType();
                if (type == null || !type.startsWith("text/event-stream")) {
                    throw new IOException("Ожидался поток событий Vega");
                }
                try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                        current.getInputStream(), StandardCharsets.UTF_8))) {
                    String event = "";
                    StringBuilder payload = new StringBuilder();
                    String line;
                    while (!stopped && (line = reader.readLine()) != null) {
                        if (line.isEmpty()) {
                            if ("state".equals(event) && payload.length() > 0) {
                                state.accept(new JSONObject(payload.toString()));
                            }
                            event = "";
                            payload.setLength(0);
                        } else if (line.startsWith("event:")) {
                            event = line.substring(6).trim();
                        } else if (line.startsWith("data:")) {
                            if (payload.length() + line.length() > 1024 * 1024) {
                                throw new IOException("Слишком большой снимок состояния");
                            }
                            if (payload.length() > 0) payload.append('\n');
                            payload.append(line.substring(5).trim());
                        }
                    }
                }
            } finally {
                connection = null;
                current.disconnect();
            }
        }
    }

    static final class HttpError extends IOException {
        private static final long serialVersionUID = 1L;
        final int status;
        private final String token;

        HttpError(int status, String message, String token) {
            super(message);
            this.status = status;
            this.token = token;
        }
    }
}
