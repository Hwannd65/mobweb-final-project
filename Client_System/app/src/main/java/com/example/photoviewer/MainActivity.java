package com.example.photoviewer;

import android.Manifest;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.graphics.Bitmap;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.EdgeToEdge;
import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.ContextCompat;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowInsetsCompat;

import com.google.android.material.appbar.MaterialToolbar;
import com.google.android.material.tabs.TabLayout;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

public class MainActivity extends AppCompatActivity {
    static final String SITE_URL = BuildConfig.PHOTO_BLOG_URL;
    private static final int[] ADMIN_TABS = {R.string.room_photos, R.string.room_bags};
    private final ExecutorService networkExecutor = Executors.newSingleThreadExecutor();
    private PhotoBlogClient photoBlogClient;
    private String displayedUsername = "";
    private TabLayout roomTabs;
    private RoomPanel roomPanel;
    private int restoredTab;
    private View accountBar;
    private View openAlerts;
    private MaterialToolbar alertsHeader;
    private boolean alertsOpen;
    private TextView textView;
    private Button loginButton;
    private Button logoutButton;
    private TextView accountStatus;
    private AlertDialog loginDialog;
    private AlertDialog recordDialog;
    private boolean networkBusy;
    private Runnable pendingNetworkAction;
    private final OnBackPressedCallback closeAlerts = new OnBackPressedCallback(false) {
        @Override public void handleOnBackPressed() { setAlertsOpen(false); }
    };
    private final ActivityResultLauncher<String> localNetworkPermission =
            registerForActivityResult(new ActivityResultContracts.RequestPermission(), granted -> {
                Runnable action = pendingNetworkAction;
                pendingNetworkAction = null;
                if (granted && action != null) {
                    action.run();
                } else if (!granted) {
                    textView.setText(R.string.local_network_permission_denied);
                    Toast.makeText(this, R.string.local_network_permission_denied,
                            Toast.LENGTH_LONG).show();
                }
            });

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        PhotoViewerApplication app = (PhotoViewerApplication) getApplication();
        photoBlogClient = app.client();
        EdgeToEdge.enable(this);
        setContentView(R.layout.activity_main);
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.main), (v, insets) -> {
            Insets systemBars = insets.getInsets(WindowInsetsCompat.Type.systemBars());
            int bottom = Math.max(systemBars.bottom,
                    insets.getInsets(WindowInsetsCompat.Type.ime()).bottom);
            v.setPadding(systemBars.left, systemBars.top, systemBars.right, bottom);
            return insets;
        });
        textView = findViewById(R.id.textView);
        accountBar = findViewById(R.id.account_bar);
        loginButton = findViewById(R.id.btn_account);
        logoutButton = findViewById(R.id.btn_logout);
        accountStatus = findViewById(R.id.account_status);
        loginButton.setOnClickListener(view -> {
            if (!networkBusy) showLogin();
        });
        logoutButton.setOnClickListener(view -> {
            if (!networkBusy) runWithLocalNetworkPermission(this::startLogout);
        });
        openAlerts = findViewById(R.id.room_open_alerts);
        openAlerts.setOnClickListener(view -> setAlertsOpen(true));
        alertsHeader = findViewById(R.id.room_alerts_header);
        alertsHeader.setNavigationOnClickListener(view -> setAlertsOpen(false));
        getOnBackPressedDispatcher().addCallback(this, closeAlerts);
        roomTabs = findViewById(R.id.room_tabs);
        roomPanel = new RoomPanel(this, findViewById(R.id.room_panel), photoBlogClient);
        roomTabs.addOnTabSelectedListener(new TabLayout.OnTabSelectedListener() {
            @Override public void onTabSelected(TabLayout.Tab tab) { showTab(tab.getPosition()); }
            @Override public void onTabUnselected(TabLayout.Tab tab) {}
            @Override public void onTabReselected(TabLayout.Tab tab) {}
        });
        restoredTab = savedInstanceState == null ? 0 : savedInstanceState.getInt("room_tab", 0);
        roomTabs.setSaveEnabled(false);
        showTab(-1);
        updateAccount();
        if (savedInstanceState != null && photoBlogClient.isLoggedIn()) {
            roomPanel.restorePhotoFilters(savedInstanceState.getString("photo_day", ""),
                    savedInstanceState.getBoolean("photo_room_one"));
            if (savedInstanceState.getBoolean("alerts_open")) setAlertsOpen(true);
        }
        app.identity().observe(this, ignored -> updateAccount());
    }

    private void updateAccount() {
        boolean signedIn = photoBlogClient.isLoggedIn();
        String username = photoBlogClient.getCurrentUsername();
        if (!displayedUsername.equals(username)) {
            displayedUsername = username;
            roomPanel.resetAccount();
            if (recordDialog != null) recordDialog.dismiss();
            configureTabs(signedIn);
        }
        accountStatus.setText(signedIn
                ? getString(R.string.room_account_admin, username)
                : getString(R.string.account_guest));
        loginButton.setVisibility(signedIn ? View.GONE : View.VISIBLE);
        logoutButton.setVisibility(signedIn ? View.VISIBLE : View.GONE);
    }

    private void configureTabs(boolean signedIn) {
        roomTabs.removeAllTabs();
        setAlertsOpen(false);
        openAlerts.setVisibility(signedIn ? View.VISIBLE : View.GONE);
        if (signedIn) {
            for (int title : ADMIN_TABS) roomTabs.addTab(roomTabs.newTab().setText(title), false);
            roomTabs.selectTab(roomTabs.getTabAt(Math.max(0, Math.min(restoredTab, ADMIN_TABS.length - 1))));
        }
        restoredTab = 0;
    }

    private void setAlertsOpen(boolean open) {
        if (open && (networkBusy || !photoBlogClient.isLoggedIn())) return;
        alertsOpen = open;
        accountBar.setVisibility(open ? View.GONE : View.VISIBLE);
        alertsHeader.setVisibility(open ? View.VISIBLE : View.GONE);
        roomTabs.setVisibility(!open && photoBlogClient.isLoggedIn() ? View.VISIBLE : View.GONE);
        closeAlerts.setEnabled(open);
        if (open) {
            roomPanel.show(RoomPanel.Screen.ALERTS);
        } else {
            showTab(roomTabs.getSelectedTabPosition());
        }
    }

    private void showTab(int index) {
        textView.setVisibility(index < 0 ? View.VISIBLE : View.GONE);
        RoomPanel.Screen selected = null;
        if (index == 0) selected = RoomPanel.Screen.PHOTOS;
        else if (index == 1) selected = RoomPanel.Screen.BAGS;
        roomPanel.show(selected);
    }

    void showPhotoPost(int id) {
        if (networkBusy || !photoBlogClient.isLoggedIn() || recordDialog != null) return;
        LinearLayout content = recordContent();
        ImageView image = new ImageView(this);
        image.setAdjustViewBounds(true);
        image.setMaxHeight(Math.round(getResources().getDisplayMetrics().heightPixels * 0.62f));
        image.setContentDescription(getString(R.string.post_image));
        TextView info = new TextView(this);
        info.setText(R.string.room_loading);
        info.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        content.addView(info);
        content.addView(image, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));
        AlertDialog dialog = openRecordDialog(getString(R.string.room_photo_number, id), content);
        Future<?> pending = networkExecutor.submit(() -> {
            try {
                JSONObject post = photoBlogClient.getPostDetails(id);
                if (post.getInt("id") != id) throw new JSONException("Post ID does not match");
                Bitmap photo = photoBlogClient.downloadPostImage(id);
                String captured = post.isNull("captured_at") ? "" : getString(
                        R.string.room_photo_taken, RoomPanel.date(post, "captured_at"));
                String registered = getString(R.string.room_photo_registered, RoomPanel.date(post,
                        post.isNull("published_date") ? "created_date" : "published_date"));
                runOnUiThread(() -> {
                    if (recordDialog != dialog || !photoBlogClient.isLoggedIn()) return;
                    dialog.setTitle(getString(R.string.post_title_with_id, id, post.optString("display_title", post.optString("title"))));
                    info.setText(captured.isEmpty() ? registered : captured + "\n" + registered);
                    image.setImageBitmap(photo);
                });
            } catch (IOException | JSONException error) {
                runOnUiThread(() -> {
                    if (recordDialog == dialog) info.setText(R.string.room_photo_load_failed);
                });
            }
        });
        cancelRecordLoadOnDismiss(dialog, Collections.singletonList(pending));
    }

    void showBagRecord(String title, String reservation, List<RoomPanel.Evidence> photos) {
        if (networkBusy || !photoBlogClient.isLoggedIn() || recordDialog != null) return;
        LinearLayout content = recordContent();
        TextView booking = new TextView(this);
        booking.setText(reservation);
        content.addView(booking);
        AlertDialog dialog = openRecordDialog(title, content);
        List<Future<?>> pending = new ArrayList<>();
        for (RoomPanel.Evidence photo : photos) {
            TextView label = new TextView(this);
            label.setTextAppearance(com.google.android.material.R.style.TextAppearance_Material3_TitleSmall);
            label.setPadding(0, dp(14), 0, dp(4));
            label.setText(photo.label);
            content.addView(label);
            if (photo.postId <= 0) continue;

            ImageView image = new ImageView(this);
            image.setAdjustViewBounds(true);
            image.setMaxHeight(dp(170));
            image.setContentDescription(getString(R.string.room_bag_photo_description, photo.label, photo.postId));
            content.addView(image, new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));
            pending.add(networkExecutor.submit(() -> {
                try {
                    Bitmap bitmap = photoBlogClient.downloadPostImage(photo.postId);
                    runOnUiThread(() -> {
                        if (recordDialog == dialog && photoBlogClient.isLoggedIn()) image.setImageBitmap(bitmap);
                    });
                } catch (IOException error) {
                    runOnUiThread(() -> {
                        if (recordDialog == dialog) label.append("\n" + getString(R.string.room_photo_load_failed));
                    });
                }
            }));
        }
        cancelRecordLoadOnDismiss(dialog, pending);
    }

    private LinearLayout recordContent() {
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(20), dp(10), dp(20), dp(8));
        return content;
    }

    private AlertDialog openRecordDialog(String title, LinearLayout content) {
        ScrollView scroll = new ScrollView(this);
        scroll.addView(content);
        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle(title)
                .setView(scroll)
                .setPositiveButton(android.R.string.ok, null)
                .create();
        recordDialog = dialog;
        dialog.show();
        return dialog;
    }

    private void cancelRecordLoadOnDismiss(AlertDialog dialog, List<Future<?>> pending) {
        dialog.setOnDismissListener(ignored -> {
            if (recordDialog == dialog) recordDialog = null;
            for (Future<?> task : pending) task.cancel(true);
        });
    }

    private int dp(int size) {
        return Math.round(size * getResources().getDisplayMetrics().density);
    }

    private void showLogin() {
        if (loginDialog != null) return;
        View form = getLayoutInflater().inflate(R.layout.dialog_login, null);
        EditText username = form.findViewById(R.id.login_username);
        EditText password = form.findViewById(R.id.login_password);
        TextView feedback = form.findViewById(R.id.login_feedback);
        loginDialog = new AlertDialog.Builder(this)
                .setTitle(R.string.login)
                .setView(form)
                .setPositiveButton(R.string.login, null)
                .setNegativeButton(R.string.cancel, null)
                .create();
        loginDialog.setOnDismissListener(dialog -> {
            password.setText("");
            loginDialog = null;
        });
        loginDialog.setOnShowListener(dialog -> loginDialog.getButton(AlertDialog.BUTTON_POSITIVE)
                .setOnClickListener(button -> {
                    String name = username.getText().toString().trim();
                    String secret = password.getText().toString();
                    if (name.isEmpty()) {
                        username.setError(getString(R.string.required_field));
                        return;
                    }
                    if (secret.isEmpty()) {
                        password.setError(getString(R.string.required_field));
                        return;
                    }
                    runWithLocalNetworkPermission(() -> {
                        if (loginDialog == null || !loginDialog.isShowing()) return;
                        password.setText("");
                        setNetworkBusy(true);
                        feedback.setText(R.string.login_loading);
                        networkExecutor.execute(() -> {
                            try {
                                photoBlogClient.login(name, secret);
                                runOnUiThread(() -> {
                                    if (isFinishing() || isDestroyed()) return;
                                    setNetworkBusy(false);
                                    if (loginDialog != null) loginDialog.dismiss();
                                    updateAccount();
                                });
                            } catch (IOException | JSONException error) {
                                runOnUiThread(() -> {
                                    if (isFinishing() || isDestroyed()) return;
                                    setNetworkBusy(false);
                                    feedback.setText(accountErrorMessage(error));
                                });
                            }
                        });
                    });
                }));
        loginDialog.show();
    }

    private void startLogout() {
        setNetworkBusy(true);
        textView.setText(R.string.logout_loading);
        networkExecutor.execute(() -> {
            try {
                photoBlogClient.logout();
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed()) return;
                    setNetworkBusy(false);
                    updateAccount();
                    textView.setText(R.string.logout_success);
                });
            } catch (IOException | JSONException error) {
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed()) return;
                    setNetworkBusy(false);
                    textView.setText(accountErrorMessage(error));
                    if (textView.getVisibility() != View.VISIBLE) {
                        Toast.makeText(this, accountErrorMessage(error), Toast.LENGTH_LONG).show();
                    }
                });
            }
        });
    }

    private String accountErrorMessage(Exception error) {
        if (error instanceof PhotoBlogClient.ApiException) {
            int status = ((PhotoBlogClient.ApiException) error).getStatus();
            if (status == 400) return getString(R.string.login_invalid_credentials);
            if (status == 401) return getString(R.string.auth_expired);
            if (status == 403) return getString(R.string.room_admin_login_required);
            if (status == 404) return getString(R.string.auth_server_not_ready);
            if (status == 429) return getString(R.string.auth_rate_limited);
            return getString(R.string.auth_failed, status);
        }
        if (error instanceof JSONException) return getString(R.string.auth_invalid_response);
        return getString(R.string.auth_connection_failed);
    }

    private void runWithLocalNetworkPermission(Runnable action) {
        if (Build.VERSION.SDK_INT >= 37
                && SITE_URL.startsWith("http://10.0.2.2:")
                && ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_LOCAL_NETWORK)
                        != PackageManager.PERMISSION_GRANTED) {
            pendingNetworkAction = action;
            localNetworkPermission.launch(Manifest.permission.ACCESS_LOCAL_NETWORK);
            return;
        }
        action.run();
    }

    private void setNetworkBusy(boolean busy) {
        networkBusy = busy;
        loginButton.setEnabled(!busy);
        logoutButton.setEnabled(!busy);
        if (loginDialog != null && loginDialog.isShowing()) {
            loginDialog.setCancelable(!busy);
            loginDialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(!busy);
            loginDialog.getButton(AlertDialog.BUTTON_NEGATIVE).setEnabled(!busy);
            loginDialog.findViewById(R.id.login_username).setEnabled(!busy);
            loginDialog.findViewById(R.id.login_password).setEnabled(!busy);
        }
    }

    @Override
    protected void onStart() {
        super.onStart();
        roomPanel.start();
    }

    @Override
    protected void onStop() {
        roomPanel.stop();
        super.onStop();
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        state.putInt("room_tab", roomTabs.getSelectedTabPosition());
        state.putString("photo_day", roomPanel.selectedPhotoDate());
        state.putBoolean("photo_room_one", roomPanel.isRoomOneSelected());
        state.putBoolean("alerts_open", alertsOpen);
        super.onSaveInstanceState(state);
    }

    @Override
    protected void onDestroy() {
        pendingNetworkAction = null;
        roomPanel.close();
        if (recordDialog != null) recordDialog.dismiss();
        if (loginDialog != null) loginDialog.dismiss();
        networkExecutor.shutdownNow();
        super.onDestroy();
    }
}
