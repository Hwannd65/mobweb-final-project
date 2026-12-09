package com.example.photoviewer;

import android.content.Context;
import android.content.SharedPreferences;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.TextView;

import androidx.annotation.NonNull;
import androidx.core.view.ViewCompat;
import androidx.recyclerview.widget.RecyclerView;

import com.google.android.material.snackbar.Snackbar;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.TimeUnit;

final class AlertListAdapter extends RecyclerView.Adapter<RecyclerView.ViewHolder> {
    private static final int ALERT = 0;
    private static final int DATE = 1;
    private static final Object AGE_CHANGED = new Object();

    private final MainActivity activity;
    private final SharedPreferences preferences;
    private List<Entry> entries = Collections.emptyList();
    private Set<String> readIds = Collections.emptySet();
    private String accountKey;

    AlertListAdapter(MainActivity activity) {
        this.activity = activity;
        preferences = activity.getSharedPreferences("alert_read_state", Context.MODE_PRIVATE);
    }

    void resetAccount(String username) {
        accountKey = username.isEmpty() ? null : MainActivity.SITE_URL + "\n" + username;
        readIds = accountKey == null ? Collections.emptySet()
                : new HashSet<>(preferences.getStringSet(accountKey, Collections.emptySet()));
        setEntries(Collections.emptyList());
    }

    List<Entry> prepareEntries(JSONArray alerts) throws JSONException {
        List<Entry> result = new ArrayList<>();
        String previousDay = "";
        for (int i = 0; i < alerts.length(); i++) {
            JSONObject alert = alerts.getJSONObject(i);
            Date createdAt = RoomPanel.parseDate(alert.getString("created_at"));
            String day = RoomPanel.formatDate(createdAt, "yyyy.MM.dd");
            if (!day.equals(previousDay)) {
                result.add(new Entry(0, day, 0L, 0, false));
                previousDay = day;
            }
            int category = "overstay".equals(alert.getString("incident_type"))
                    ? R.string.room_overstay : R.string.room_unreserved;
            String message = activity.getString(category);
            if ("repeat".equals(alert.getString("type"))) {
                message = activity.getString(R.string.room_alert_continued, message);
            }
            String title = activity.getString(R.string.room_alert_title, activity.getString(R.string.room_name), message);
            String status = alert.optString("photo_status");
            int postId = "ready".equals(status) ? alert.optInt("post_id") : 0;
            result.add(new Entry(alert.getInt("id"), title, createdAt.getTime(), postId, "pending".equals(status)));
        }
        return result;
    }

    void setEntries(List<Entry> entries) {
        this.entries = entries;
        long now = System.currentTimeMillis();
        for (Entry entry : entries) {
            if (entry.notificationId != 0) entry.ageMinutes = minutesSince(entry, now);
        }
        notifyDataSetChanged();
    }

    void updateRelativeTimes() {
        long now = System.currentTimeMillis();
        for (int i = 0; i < entries.size(); i++) {
            Entry entry = entries.get(i);
            if (entry.notificationId == 0) continue;
            long minutes = minutesSince(entry, now);
            if (entry.ageMinutes != minutes) {
                entry.ageMinutes = minutes;
                notifyItemChanged(i, AGE_CHANGED);
            }
        }
    }

    private static long minutesSince(Entry entry, long now) {
        return TimeUnit.MILLISECONDS.toMinutes(Math.max(0L, now - entry.createdAt));
    }

    @Override public int getItemCount() {
        return entries.size();
    }

    @Override public int getItemViewType(int position) {
        return entries.get(position).notificationId == 0 ? DATE : ALERT;
    }

    @NonNull @Override public RecyclerView.ViewHolder onCreateViewHolder(@NonNull ViewGroup parent, int viewType) {
        LayoutInflater inflater = LayoutInflater.from(parent.getContext());
        if (viewType == DATE) return new DateHolder(inflater.inflate(R.layout.item_room_date, parent, false));
        return new AlertHolder(inflater.inflate(R.layout.item_room_alert, parent, false));
    }

    @Override public void onBindViewHolder(@NonNull RecyclerView.ViewHolder holder, int position) {
        Entry entry = entries.get(position);
        if (holder instanceof DateHolder) {
            ((DateHolder) holder).label.setText(entry.title);
            return;
        }
        AlertHolder alert = (AlertHolder) holder;
        alert.title.setText(entry.title);
        alert.age.setText(ageLabel(entry.ageMinutes));
        String id = Integer.toString(entry.notificationId);
        showReadState(alert, readIds.contains(id));
        alert.itemView.setOnClickListener(view -> {
            if (accountKey == null) return;
            if (readIds.add(id)) {
                preferences.edit().putStringSet(accountKey, new HashSet<>(readIds)).apply();
                showReadState(alert, true);
            }
            if (entry.postId > 0) {
                activity.showPhotoPost(entry.postId);
            } else {
                int message = entry.photoPending ? R.string.room_photo_pending : R.string.room_photo_unavailable;
                Snackbar.make(view, message, Snackbar.LENGTH_SHORT).show();
            }
        });
    }

    @Override public void onBindViewHolder(@NonNull RecyclerView.ViewHolder holder, int position,
                                           @NonNull List<Object> payloads) {
        if (payloads.contains(AGE_CHANGED)) {
            ((AlertHolder) holder).age.setText(ageLabel(entries.get(position).ageMinutes));
        } else {
            onBindViewHolder(holder, position);
        }
    }

    private String ageLabel(long minutes) {
        if (minutes == 0) return activity.getString(R.string.room_alert_age_now);
        if (minutes < 60) return activity.getString(R.string.room_alert_age_minutes, minutes);
        long hours = TimeUnit.MINUTES.toHours(minutes);
        if (hours < 24) return activity.getString(R.string.room_alert_age_hours, hours);
        return activity.getString(R.string.room_alert_age_days, TimeUnit.HOURS.toDays(hours));
    }

    private void showReadState(AlertHolder holder, boolean read) {
        holder.dot.setVisibility(read ? View.INVISIBLE : View.VISIBLE);
        ViewCompat.setStateDescription(holder.itemView,
                activity.getString(read ? R.string.room_alert_read : R.string.room_alert_unread));
    }

    static final class Entry {
        final int notificationId;
        final String title;
        final long createdAt;
        final int postId;
        final boolean photoPending;
        long ageMinutes;

        Entry(int notificationId, String title, long createdAt, int postId, boolean photoPending) {
            this.notificationId = notificationId;
            this.title = title;
            this.createdAt = createdAt;
            this.postId = postId;
            this.photoPending = photoPending;
        }
    }

    private static final class DateHolder extends RecyclerView.ViewHolder {
        final TextView label;

        DateHolder(View view) {
            super(view);
            label = view.findViewById(R.id.room_list_date);
        }
    }

    private static final class AlertHolder extends RecyclerView.ViewHolder {
        final TextView title;
        final TextView age;
        final View dot;

        AlertHolder(View view) {
            super(view);
            title = view.findViewById(R.id.room_alert_text);
            age = view.findViewById(R.id.room_alert_age);
            dot = view.findViewById(R.id.room_alert_unread_dot);
        }
    }
}
