package com.example.photoviewer;

import android.app.DatePickerDialog;
import android.graphics.Bitmap;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ImageView;
import android.widget.TextView;

import androidx.annotation.NonNull;
import androidx.appcompat.widget.PopupMenu;
import androidx.recyclerview.widget.LinearLayoutManager;
import androidx.recyclerview.widget.RecyclerView;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import com.google.android.material.button.MaterialButton;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Collections;
import java.util.Date;
import java.util.EnumMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

final class RoomPanel {
    enum Screen { ALERTS, PHOTOS, BAGS }

    private static final long REFRESH_INTERVAL_MS = 2000;
    private static final TimeZone SEOUL = TimeZone.getTimeZone("Asia/Seoul");
    private final MainActivity activity;
    private final PhotoBlogClient client;
    private final View view;
    private final TextView feedback;
    private final SwipeRefreshLayout listRefresh;
    private final View photoFilter;
    private final MaterialButton photoRoom;
    private final MaterialButton photoDate;
    private final MaterialButton clearDate;
    private final RecyclerView records;
    private final RowAdapter adapter = new RowAdapter();
    private final AlertListAdapter alertAdapter;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable poll = this::load;
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final ExecutorService images = Executors.newSingleThreadExecutor();
    private final EnumMap<Screen, Snapshot> snapshots = new EnumMap<>(Screen.class);
    private final Set<Integer> loadingPhotos = new HashSet<>();
    private final Set<Integer> failedPhotos = new HashSet<>();
    private final LruCache<Integer, Bitmap> thumbnails = new LruCache<Integer, Bitmap>(3072) {
        @Override protected int sizeOf(Integer id, Bitmap bitmap) {
            return Math.max(1, bitmap.getAllocationByteCount() / 1024);
        }
    };
    private Screen screen;
    private boolean active;
    private boolean closed;
    private Future<?> loading;
    private int generation;
    private int accountGeneration;
    private String selectedDay = "";
    private boolean roomOneSelected;
    private String alertPayload;

    RoomPanel(MainActivity activity, View view, PhotoBlogClient client) {
        this.activity = activity;
        this.view = view;
        this.client = client;
        alertAdapter = new AlertListAdapter(activity);
        feedback = view.findViewById(R.id.room_feedback);
        listRefresh = view.findViewById(R.id.room_list_refresh);
        photoFilter = view.findViewById(R.id.room_photo_filter);
        photoRoom = view.findViewById(R.id.room_photo_room);
        photoDate = view.findViewById(R.id.room_photo_day);
        clearDate = view.findViewById(R.id.room_photo_clear);
        records = view.findViewById(R.id.room_records);
        records.setLayoutManager(new LinearLayoutManager(activity));
        records.setAdapter(adapter);
        listRefresh.setOnRefreshListener(() -> {
            failedPhotos.clear();
            load();
        });
        photoRoom.setOnClickListener(button -> pickPhotoRoom());
        photoDate.setOnClickListener(button -> pickPhotoDate());
        clearDate.setOnClickListener(button -> filterPhotos(""));
    }

    void show(Screen selected) {
        cancelLoad();
        screen = selected;
        view.setVisibility(selected == null ? View.GONE : View.VISIBLE);
        if (selected == null) {
            adapter.setRows(Collections.emptyList());
            return;
        }
        listRefresh.setEnabled(selected == Screen.PHOTOS);
        feedback.setVisibility(View.GONE);
        photoFilter.setVisibility(selected == Screen.PHOTOS ? View.VISIBLE : View.GONE);
        if (selected == Screen.ALERTS) {
            records.setAdapter(alertAdapter);
            alertAdapter.updateRelativeTimes();
        } else {
            if (records.getAdapter() != adapter) records.setAdapter(adapter);
            Snapshot saved = snapshots.get(selected);
            adapter.setRows(saved == null ? Collections.emptyList() : saved.rows);
        }
        records.scrollToPosition(0);
        load();
    }

    void start() {
        active = true;
        load();
    }

    void stop() {
        active = false;
        cancelLoad();
    }

    void resetAccount() {
        show(null);
        accountGeneration++;
        snapshots.clear();
        alertPayload = null;
        alertAdapter.resetAccount(client.getCurrentUsername());
        thumbnails.evictAll();
        loadingPhotos.clear();
        failedPhotos.clear();
        restorePhotoFilters("", false);
    }

    void close() {
        closed = true;
        stop();
        network.shutdownNow();
        images.shutdownNow();
    }

    private void cancelLoad() {
        generation++;
        handler.removeCallbacks(poll);
        if (loading != null) loading.cancel(true);
        loading = null;
        listRefresh.setRefreshing(false);
    }

    private void pickPhotoDate() {
        Calendar current = Calendar.getInstance(SEOUL);
        int year = current.get(Calendar.YEAR);
        int month = current.get(Calendar.MONTH);
        int day = current.get(Calendar.DAY_OF_MONTH);
        if (!selectedDay.isEmpty()) {
            String[] parts = selectedDay.split("-");
            year = Integer.parseInt(parts[0]);
            month = Integer.parseInt(parts[1]) - 1;
            day = Integer.parseInt(parts[2]);
        }
        new DatePickerDialog(activity, (picker, y, m, d) ->
                filterPhotos(String.format(Locale.US, "%04d-%02d-%02d", y, m + 1, d)), year, month, day).show();
    }

    String selectedPhotoDate() {
        return selectedDay;
    }

    boolean isRoomOneSelected() {
        return roomOneSelected;
    }

    void restorePhotoFilters(String day, boolean roomOne) {
        selectedDay = day;
        photoDate.setText(day.isEmpty() ? activity.getString(R.string.room_photo_pick_date) : day);
        clearDate.setVisibility(day.isEmpty() ? View.GONE : View.VISIBLE);
        selectPhotoRoom(roomOne);
    }

    private void pickPhotoRoom() {
        PopupMenu menu = new PopupMenu(activity, photoRoom);
        menu.getMenu().add(1, R.string.room_all_rooms, 0, R.string.room_all_rooms).setChecked(!roomOneSelected);
        menu.getMenu().add(1, R.string.room_name, 1, R.string.room_name).setChecked(roomOneSelected);
        menu.getMenu().setGroupCheckable(1, true, true);
        menu.setOnMenuItemClickListener(item -> {
            selectPhotoRoom(item.getItemId() == R.string.room_name);
            return true;
        });
        menu.show();
    }

    private void selectPhotoRoom(boolean roomOne) {
        // This installation records a single room, so both choices use the same feed.
        boolean changed = roomOneSelected != roomOne;
        roomOneSelected = roomOne;
        photoRoom.setText(roomOne ? R.string.room_name : R.string.room_all_rooms);
        if (changed && screen == Screen.PHOTOS) adapter.notifyDataSetChanged();
    }

    private void filterPhotos(String day) {
        if (screen != Screen.PHOTOS || !client.isLoggedIn() || selectedDay.equals(day)) return;
        restorePhotoFilters(day, roomOneSelected);
        snapshots.remove(Screen.PHOTOS);
        show(Screen.PHOTOS);
    }

    private void load() {
        handler.removeCallbacks(poll);
        if (!active || screen == null || loading != null) return;
        Screen selected = screen;
        String day = selectedDay;
        String previousAlerts = alertPayload;
        int request = generation;
        loading = network.submit(() -> {
            try {
                if (selected == Screen.ALERTS) {
                    JSONArray alerts = client.getAlerts();
                    String payload = alerts.toString();
                    if (payload.equals(previousAlerts)) {
                        handler.post(() -> finish(request, alertAdapter::updateRelativeTimes));
                    } else {
                        List<AlertListAdapter.Entry> entries = alertAdapter.prepareEntries(alerts);
                        handler.post(() -> finish(request, () -> {
                            alertPayload = payload;
                            alertAdapter.setEntries(entries);
                        }));
                    }
                } else {
                    Snapshot result = readScreen(selected, day);
                    handler.post(() -> finish(request, () -> updateRows(selected, result)));
                }
            } catch (IOException | JSONException error) {
                handler.post(() -> finish(request, null));
            }
        });
    }

    private void finish(int request, Runnable applyResult) {
        if (request != generation || !active || screen == null) return;
        loading = null;
        listRefresh.setRefreshing(false);
        if (applyResult == null) {
            if (screen == Screen.ALERTS) alertAdapter.updateRelativeTimes();
            feedback.setText(R.string.room_refresh_failed);
            feedback.setVisibility(View.VISIBLE);
        } else {
            applyResult.run();
            boolean emptyAlerts = screen == Screen.ALERTS && alertAdapter.getItemCount() == 0;
            if (emptyAlerts) feedback.setText(R.string.room_no_admin_alerts);
            feedback.setVisibility(emptyAlerts ? View.VISIBLE : View.GONE);
        }
        if (screen == Screen.ALERTS || screen == Screen.BAGS) {
            handler.postDelayed(poll, REFRESH_INTERVAL_MS);
        }
    }

    private void updateRows(Screen selected, Snapshot result) {
        Snapshot previous = snapshots.put(selected, result);
        if (selected == Screen.PHOTOS || previous == null || !previous.payload.equals(result.payload)) {
            adapter.setRows(result.rows);
        }
    }

    private Snapshot readScreen(Screen selected, String day) throws IOException, JSONException {
        List<Row> rows = new ArrayList<>();
        JSONArray data;
        switch (selected) {
            case PHOTOS:
                data = client.getRoomPhotos(day);
                addPhotoRows(rows, data);
                if (rows.isEmpty()) rows.add(empty(R.string.room_photos_empty));
                break;
            case BAGS:
                data = client.getBagRecords();
                for (int i = 0; i < data.length(); i++) rows.add(bagRow(data.getJSONObject(i)));
                if (rows.isEmpty()) rows.add(empty(R.string.room_no_bags));
                break;
            default:
                throw new IllegalStateException("Unknown screen: " + selected);
        }
        return new Snapshot(rows, data.toString());
    }

    private void addPhotoRows(List<Row> rows, JSONArray photos) throws JSONException {
        String previousDay = "";
        for (int i = 0; i < photos.length(); i++) {
            JSONObject photo = photos.getJSONObject(i);
            boolean captured = !photo.isNull("captured_at");
            String timestampField = captured ? "captured_at"
                    : photo.isNull("published_date") ? "created_date" : "published_date";
            Date timestamp = parseDate(photo.getString(timestampField));
            String day = formatDate(timestamp, "yyyy.MM.dd");
            if (!day.equals(previousDay)) {
                rows.add(new PhotoDay(day));
                previousDay = day;
            }
            String title = photo.optString("photo_label", activity.getString(R.string.room_other_photo));
            String time = formatDate(timestamp, "yyyy.MM.dd HH:mm");
            String body = captured ? time : activity.getString(R.string.room_photo_list_registered, time);
            rows.add(new Row(title, body, photo.getInt("id")));
        }
    }

    private Row bagRow(JSONObject bag) throws JSONException {
        boolean recovered = "recovery_estimated".equals(bag.getString("status"));
        int status = recovered ? R.string.room_bag_recovered : R.string.room_bag_left;
        String room = bag.optString("room", "study-room");
        String roomName = "study-room".equals(room) ? activity.getString(R.string.room_name) : room;
        String title = activity.getString(R.string.room_bag_title, roomName, activity.getString(status));
        boolean hasRecoveryTime = recovered && !bag.isNull("recovery_estimated_at");
        int timeLabel = hasRecoveryTime ? R.string.room_recovered_at : R.string.room_first_seen;
        String timestamp = hasRecoveryTime ? "recovery_estimated_at" : "first_seen_at";
        String body = activity.getString(timeLabel, date(bag, timestamp, "yyyy.MM.dd HH:mm"));
        List<Evidence> photos = new ArrayList<>();
        photos.add(evidence(bag.optJSONObject("left_photo"), R.string.room_left_photo, date(bag, "first_seen_at")));
        if (recovered) {
            JSONObject recovery = bag.optJSONObject("recovery_photo");
            photos.add(evidence(recovery == null ? bag : recovery, R.string.room_recovery_photo,
                    date(bag, "recovery_estimated_at")));
        }
        return new BagRow(title, body, bagReservation(bag), photos);
    }

    private String bagReservation(JSONObject bag) throws JSONException {
        String label = activity.getString(R.string.room_bag_reservation, bag.getInt("reservation_id"));
        JSONObject reservation = bag.optJSONObject("reservation");
        if (reservation == null) return label + "\n" + activity.getString(R.string.room_bag_reservation_unavailable);
        Date starts = parseDate(reservation.getString("starts_at"));
        Date ends = parseDate(reservation.getString("ends_at"));
        boolean sameDay = formatDate(starts, "yyyy.MM.dd").equals(formatDate(ends, "yyyy.MM.dd"));
        String start = formatDate(starts, "yyyy.MM.dd HH:mm:ss");
        String end = formatDate(ends, sameDay ? "HH:mm:ss" : "yyyy.MM.dd HH:mm:ss");
        return activity.getString(R.string.room_bag_booked_by, label, reservation.getString("booked_by"))
                + "\n" + activity.getString(R.string.room_bag_reservation_time, start, end);
    }

    private Evidence evidence(JSONObject record, int title, String time) {
        String status = record == null ? "" : record.optString("photo_status");
        int postId = "ready".equals(status) ? record.optInt("post_id") : 0;
        String caption = activity.getString(R.string.room_bag_photo_caption, activity.getString(title), time);
        if (postId == 0) caption += "\n" + missingPhotoLabel(status);
        return new Evidence(caption, postId);
    }

    private String missingPhotoLabel(String status) {
        return activity.getString("pending".equals(status)
                ? R.string.room_photo_pending : R.string.room_photo_unavailable);
    }

    private Row empty(int message) {
        return new Row(activity.getString(message), "");
    }

    static String date(JSONObject value, String field) throws JSONException {
        return date(value, field, "yyyy.MM.dd HH:mm:ss");
    }

    private static String date(JSONObject value, String field, String pattern) throws JSONException {
        if (value.isNull(field)) return "—";
        return formatDate(parseDate(value.getString(field)), pattern);
    }

    static Date parseDate(String value) throws JSONException {
        String input = value.replaceFirst("\\.\\d+", "");
        SimpleDateFormat parser = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", Locale.US);
        parser.setLenient(false);
        try {
            return parser.parse(input);
        } catch (ParseException error) {
            throw new JSONException("Invalid date: " + value);
        }
    }

    static String formatDate(Date date, String pattern) {
        SimpleDateFormat format = new SimpleDateFormat(pattern, Locale.KOREA);
        format.setTimeZone(SEOUL);
        return format.format(date);
    }

    private void loadThumbnail(int id) {
        if (failedPhotos.contains(id) || !loadingPhotos.add(id)) return;
        int account = accountGeneration;
        images.execute(() -> {
            Bitmap photo = null;
            try {
                Bitmap original = client.downloadPostImage(id);
                float scale = Math.min(1f, 320f / Math.max(original.getWidth(), original.getHeight()));
                photo = scale == 1f ? original : Bitmap.createScaledBitmap(original,
                        Math.max(1, Math.round(original.getWidth() * scale)),
                        Math.max(1, Math.round(original.getHeight() * scale)), true);
            } catch (IOException ignored) {
                // The detail action remains available and can retry independently.
            }
            Bitmap result = photo;
            handler.post(() -> {
                if (closed || account != accountGeneration) return;
                loadingPhotos.remove(id);
                if (result == null) failedPhotos.add(id);
                else {
                    thumbnails.put(id, result);
                    adapter.notifyDataSetChanged();
                }
            });
        });
    }

    private static final class Snapshot {
        final List<Row> rows;
        final String payload;

        Snapshot(List<Row> rows, String payload) {
            this.rows = rows;
            this.payload = payload;
        }
    }

    private static class Row {
        final String title;
        final String body;
        final int postId;

        Row(String title, String body) {
            this(title, body, 0);
        }

        Row(String title, String body, int postId) {
            this.title = title;
            this.body = body;
            this.postId = postId;
        }
    }

    private static final class BagRow extends Row {
        final String reservation;
        final List<Evidence> photos;

        BagRow(String title, String body, String reservation, List<Evidence> photos) {
            super(title, body);
            this.reservation = reservation;
            this.photos = photos;
        }
    }

    private static final class PhotoDay extends Row {
        PhotoDay(String day) {
            super(day, "");
        }
    }

    static final class Evidence {
        final String label;
        final int postId;

        Evidence(String label, int postId) {
            this.label = label;
            this.postId = postId;
        }
    }

    private final class RowAdapter extends RecyclerView.Adapter<RecyclerView.ViewHolder> {
        private static final int RECORD = 0;
        private static final int DATE = 1;
        private List<Row> rows = Collections.emptyList();

        void setRows(List<Row> rows) {
            this.rows = rows;
            notifyDataSetChanged();
        }

        @Override public int getItemViewType(int position) {
            return rows.get(position) instanceof PhotoDay ? DATE : RECORD;
        }

        @NonNull @Override public RecyclerView.ViewHolder onCreateViewHolder(@NonNull ViewGroup parent, int viewType) {
            LayoutInflater inflater = LayoutInflater.from(parent.getContext());
            if (viewType == DATE) return new PhotoDayHolder(inflater.inflate(R.layout.item_room_date, parent, false));
            return new RowHolder(inflater.inflate(R.layout.item_room_record, parent, false));
        }

        @Override public void onBindViewHolder(@NonNull RecyclerView.ViewHolder item, int position) {
            Row row = rows.get(position);
            if (item instanceof PhotoDayHolder) {
                ((PhotoDayHolder) item).title.setText(row.title);
                return;
            }
            RowHolder holder = (RowHolder) item;
            holder.title.setText(row.title);
            String body = screen == Screen.PHOTOS && row.postId > 0 && !roomOneSelected
                    ? activity.getString(R.string.room_photo_room_time, activity.getString(R.string.room_name), row.body)
                    : row.body;
            holder.body.setText(body);
            holder.body.setVisibility(body.isEmpty() ? View.GONE : View.VISIBLE);
            Bitmap image = row.postId > 0 ? thumbnails.get(row.postId) : null;
            holder.thumbnail.setImageBitmap(image);
            holder.thumbnail.setVisibility(image == null ? View.GONE : View.VISIBLE);
            if (row.postId > 0 && image == null) loadThumbnail(row.postId);

            View.OnClickListener open = null;
            if (row.postId > 0) {
                open = view -> activity.showPhotoPost(row.postId);
            } else if (row instanceof BagRow) {
                BagRow bag = (BagRow) row;
                open = view -> activity.showBagRecord(bag.title, bag.reservation, bag.photos);
            }
            holder.itemView.setOnClickListener(open);
            holder.itemView.setClickable(open != null);
            holder.itemView.setFocusable(open != null);
        }

        @Override public int getItemCount() { return rows.size(); }
    }

    private static final class PhotoDayHolder extends RecyclerView.ViewHolder {
        final TextView title;

        PhotoDayHolder(View view) {
            super(view);
            title = view.findViewById(R.id.room_list_date);
        }
    }

    private static final class RowHolder extends RecyclerView.ViewHolder {
        final TextView title;
        final TextView body;
        final ImageView thumbnail;

        RowHolder(View view) {
            super(view);
            title = view.findViewById(R.id.room_record_title);
            body = view.findViewById(R.id.room_record_body);
            thumbnail = view.findViewById(R.id.room_record_thumbnail);
        }
    }
}
