package com.example.photoviewer;

import android.net.Uri;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.OutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;

// Called from a worker thread, never directly from the screen's main thread.
public final class PhotoBlogClient {
    private static final String TAG = "PhotoBlogClient";
    private final String siteUrl;
    // Credentials live only in this client instance, never in preferences, files or logs.
    private volatile Session session;
    interface SessionListener { void changed(String username); }
    private SessionListener sessionListener;
    void setSessionListener(SessionListener listener) { sessionListener = listener; }
    public void clearSession() {
        session = null;
        if (sessionListener != null) sessionListener.changed("");
    }

    private static final class Session {
        final String token;
        final String username;
        Session(String token, String username) {
            this.token = token;
            this.username = username;
        }
    }

    public boolean isLoggedIn() { return session != null; }

    public String getCurrentUsername() {
        Session current = session;
        return current == null ? "" : current.username;
    }

    public synchronized void login(String username, String password) throws IOException, JSONException {
        JSONObject credentials = new JSONObject();
        credentials.put("username", username);
        credentials.put("password", password);
        JSONObject result = new JSONObject(accountRequest("POST", "/api-token-auth/",
                credentials, null, HttpURLConnection.HTTP_OK));
        String token = result.getString("token");
        if (token.isEmpty() || token.contains("\r") || token.contains("\n")) {
            throw new JSONException("Invalid token response");
        }
        // Do not display a signed-in identity until the server verifies this token.
        JSONObject user = new JSONObject(accountRequest("GET", "/api/me/", null,
                token, HttpURLConnection.HTTP_OK));
        int userId = user.getInt("id");
        String name = user.getString("username");
        if (userId <= 0 || name.isEmpty()) throw new JSONException("Invalid user response");
        if (!"admin".equals(user.getString("role"))) throw new ApiException(403, "{}");
        session = new Session(token, name);
        if (sessionListener != null) sessionListener.changed(name);
    }

    public synchronized void logout() throws IOException, JSONException {
        Session current = session;
        if (current == null) return;
        try {
            accountRequest("POST", "/api/logout/", new JSONObject(), current.token,
                    HttpURLConnection.HTTP_NO_CONTENT);
        } catch (ApiException error) {
            // An already revoked token is also a completed logout on this device.
            if (error.getStatus() != HttpURLConnection.HTTP_UNAUTHORIZED) throw error;
        }
        clearSession();
    }

    private String accountRequest(String method, String path, JSONObject body,
                                  String token, int expectedStatus) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(siteUrl + path).openConnection();
        try {
            connection.setRequestMethod(method);
            connection.setInstanceFollowRedirects(false);
            connection.setRequestProperty("Accept", "application/json");
            connection.setConnectTimeout(3000);
            connection.setReadTimeout(10000);
            connection.setUseCaches(false);
            if (token != null) connection.setRequestProperty("Authorization", "Token " + token);
            if (body != null) {
                byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                connection.setFixedLengthStreamingMode(bytes.length);
                try (OutputStream output = connection.getOutputStream()) {
                    output.write(bytes);
                }
            }
            int status = connection.getResponseCode();
            // Neither credentials nor response bodies (which may contain a token) are logged.
            Log.d(TAG, method + " " + path + " -> HTTP " + status);
            String response = readBody(status >= 400
                    ? connection.getErrorStream() : connection.getInputStream());
            if (status != expectedStatus) throw new ApiException(status, response);
            return response;
        } finally {
            connection.disconnect();
        }
    }

    public PhotoBlogClient(String siteUrl) {
        this.siteUrl = siteUrl.replaceFirst("/+$", "");
    }

    JSONArray getBagRecords() throws IOException, JSONException {
        return new JSONArray(getRoomJson("/api/admin/bag-records/"));
    }

    JSONArray getAlerts() throws IOException, JSONException {
        return new JSONArray(getRoomJson("/api/me/alerts/"));
    }

    JSONObject getPostDetails(int postId) throws IOException, JSONException {
        return new JSONObject(getRoomJson("/api_root/Post/" + postId + "/"));
    }

    private String getRoomJson(String path) throws IOException {
        Session current = session;
        if (current == null) throw new ApiException(401, "{}");
        try {
            return accountRequest("GET", path, null, current.token, HttpURLConnection.HTTP_OK);
        } catch (ApiException error) {
            clearIfAccessLost(current, error);
            throw error;
        }
    }

    JSONArray getRoomPhotos(String day) throws IOException, JSONException {
        Uri.Builder path = Uri.parse("/api_root/Post/").buildUpon()
                .appendQueryParameter("sort", "photo_date");
        if (!day.isEmpty()) path.appendQueryParameter("day", day);
        return new JSONArray(getRoomJson(path.build().toString()));
    }

    private static String readBody(InputStream input) throws IOException {
        if (input == null) return "";
        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(input, StandardCharsets.UTF_8))) {
            StringBuilder body = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) body.append(line);
            return body.toString();
        }
    }

    public static final class ApiException extends IOException {
        private final int status;
        private final String responseBody;

        ApiException(int status, String responseBody) {
            super("서버 응답 HTTP " + status);
            this.status = status;
            this.responseBody = responseBody;
        }

        public int getStatus() { return status; }
        public String getResponseBody() { return responseBody; }
    }

    private HttpURLConnection openGet(URL url, String accept) throws IOException {
        URLConnection rawConnection = url.openConnection();
        if (!(rawConnection instanceof HttpURLConnection)) {
            throw new IOException("HTTP 또는 HTTPS 이미지 주소가 필요합니다.");
        }
        HttpURLConnection connection = (HttpURLConnection) rawConnection;
        connection.setRequestMethod("GET");
        connection.setRequestProperty("Accept", accept);
        connection.setConnectTimeout(3000);
        connection.setReadTimeout(5000);
        connection.setUseCaches(false);
        connection.setInstanceFollowRedirects(false);
        return connection;
    }

    private void requireOk(HttpURLConnection connection) throws IOException {
        // getResponseCode() starts the request and waits for the response headers.
        int status = connection.getResponseCode();
        URL url = connection.getURL();
        // Search phrases are user data: log the destination, without its query string.
        Log.d(TAG, "GET " + url.getProtocol() + "://" + url.getAuthority()
                + url.getPath() + " -> HTTP " + status);
        if (status != HttpURLConnection.HTTP_OK) {
            throw new ApiException(status, "{}");
        }
    }

    public Bitmap downloadPostImage(int postId) throws IOException {
        Session current = session;
        if (current == null) throw new ApiException(401, "{}");
        URL url = new URL(siteUrl + "/api_root/Post/" + postId + "/image/");
        HttpURLConnection connection = openGet(url, "image/*");
        try {
            connection.setRequestProperty("Authorization", "Token " + current.token);
            requireOk(connection);
            try (InputStream input = connection.getInputStream()) {
                Bitmap bitmap = BitmapFactory.decodeStream(input);
                if (bitmap == null) {
                    throw new IOException("다운로드한 데이터를 이미지로 읽을 수 없습니다.");
                }
                return bitmap;
            }
        } catch (ApiException error) {
            clearIfAccessLost(current, error);
            throw error;
        } finally {
            connection.disconnect();
        }
    }

    private void clearIfAccessLost(Session current, ApiException error) {
        int status = error.getStatus();
        if (session == current && (status == HttpURLConnection.HTTP_UNAUTHORIZED
                || status == HttpURLConnection.HTTP_FORBIDDEN)) {
            clearSession();
        }
    }
}
