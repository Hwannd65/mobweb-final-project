from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.conf import settings
from django.utils import timezone

STUDY_ROOM = 'study-room'

class Post(models.Model):
    author = models.ForeignKey('auth.User', on_delete=models.CASCADE)
    title = models.CharField(max_length=200)
    text = models.TextField()
    created_date = models.DateTimeField(default=timezone.now)
    published_date = models.DateTimeField(blank=True, null=True)
    image = models.ImageField(upload_to='images/%Y/%m/%d/', default='images/default_error.png')

    def publish(self):
        self.published_date = timezone.now()
        self.save()

    def __str__(self):
        return self.title

    @property
    def photo_label(self):
        evidence = getattr(self, 'photoevidence', None)
        if evidence is None:
            return '기타 사진'
        if evidence.incident_id:
            return evidence.incident.get_kind_display()
        return evidence.get_purpose_display()

    @property
    def display_title(self):
        if not hasattr(self, 'photoevidence'):
            return self.title
        first, separator, _ = self.title.partition('] ')
        if self.title.startswith('[') and separator:
            return f'{first}] {self.photo_label}'
        return self.photo_label

class Recommendation(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='recommendations')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_date = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('post', 'user'), name='unique_recommendation_per_user_post'),
        ]


class Comment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    text = models.TextField()
    created_date = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ('created_date', 'pk')


class Reservation(models.Model):
    room = models.SlugField(max_length=32, default=STUDY_ROOM, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()

    class Meta:
        ordering = ('starts_at', 'pk')
        indexes = [models.Index(fields=('room', 'starts_at'))]
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')),
                                   name='reservation_ends_after_start'),
        ]

    def __str__(self):
        return f'{self.room} · {self.user} · {timezone.localtime(self.starts_at):%Y-%m-%d %H:%M}'

    def clean(self):
        if self.starts_at is None or self.ends_at is None:
            return
        if self.ends_at <= self.starts_at:
            raise ValidationError({'ends_at': '종료 시각은 시작 시각 이후여야 합니다.'})
        overlapping = Reservation.objects.filter(
            room=self.room, starts_at__lt=self.ends_at, ends_at__gt=self.starts_at,
        ).exclude(pk=self.pk)
        if overlapping.exists():
            raise ValidationError('같은 룸에 등록된 예약과 시간이 겹칩니다.')

    @transaction.atomic
    def save(self, *args, **kwargs):
        RoomState.objects.select_for_update().get_or_create(room=self.room)
        self.clean()
        return super().save(*args, **kwargs)


class RoomState(models.Model):
    class Observation(models.TextChoices):
        UNKNOWN = 'unavailable', '관측 불가'
        OCCUPIED = 'occupied', '재실'
        EMPTY = 'empty', '빈 룸'

    class BagProgress(models.TextChoices):
        ENTRY = 'entry', '입실 대기'
        EXIT = 'exit', '퇴실 대기'
        ABSENCE = 'absence', '연속 미검출 대기'

    room = models.SlugField(max_length=32, primary_key=True, default=STUDY_ROOM)
    observation = models.CharField(max_length=12, choices=Observation, default=Observation.UNKNOWN)
    last_sample_id = models.PositiveBigIntegerField(null=True)
    last_sample_at = models.DateTimeField(null=True)
    last_normal_at = models.DateTimeField(null=True)
    person_detected = models.BooleanField(null=True)
    bag_detected = models.BooleanField(null=True)
    person_missing_since = models.DateTimeField(null=True)
    last_reservation = models.ForeignKey(Reservation, null=True, on_delete=models.SET_NULL, related_name='+')
    exit_reservation = models.ForeignKey(Reservation, null=True, on_delete=models.SET_NULL, related_name='+')
    bag_check_until = models.DateTimeField(null=True)
    bag_progress = models.CharField(max_length=8, choices=BagProgress, default=BagProgress.ENTRY)
    bag_missing_since = models.DateTimeField(null=True)


class OccupancyIncident(models.Model):
    class Kind(models.TextChoices):
        OVERSTAY = 'overstay', '퇴실 지연'
        UNRESERVED = 'unreserved', '예약 외 재실'

    class EndReason(models.TextChoices):
        EMPTY = 'room_empty', '빈 룸 확인'
        RESERVATION = 'reservation_started', '다음 예약 시작'

    room = models.SlugField(max_length=32, default=STUDY_ROOM)
    reservation = models.ForeignKey(Reservation, null=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=12, choices=Kind)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True)
    end_reason = models.CharField(max_length=20, choices=EndReason, blank=True)
    last_alert_at = models.DateTimeField(null=True)
    alert_round = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('room',), condition=models.Q(ends_at__isnull=True),
                                    name='one_open_incident_per_room'),
            models.CheckConstraint(
                condition=(models.Q(kind='overstay', reservation__isnull=False)
                           | models.Q(kind='unreserved', reservation__isnull=True)),
                name='incident_reservation_matches_kind',
            ),
        ]


class Notification(models.Model):
    class Kind(models.TextChoices):
        INITIAL = 'initial', '관리자 최초 알림'
        REPEAT = 'repeat', '관리자 반복 알림'
        CHECKOUT = 'checkout', '이용자 퇴실 확인'

    incident = models.ForeignKey(OccupancyIncident, on_delete=models.CASCADE)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(max_length=10, choices=Kind)
    round = models.PositiveIntegerField()
    created_at = models.DateTimeField()

    class Meta:
        ordering = ('-created_at', '-pk')
        constraints = [
            models.UniqueConstraint(fields=('incident', 'recipient', 'kind', 'round'),
                                    name='unique_incident_notification'),
        ]


class BagRecord(models.Model):
    class Status(models.TextChoices):
        LEFT = 'left', '남아 있음'
        RECOVERED = 'recovery_estimated', '회수 추정'

    room = models.SlugField(max_length=32, default=STUDY_ROOM)
    reservation = models.ForeignKey(Reservation, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, choices=Status, default=Status.LEFT)
    first_seen_at = models.DateTimeField()
    recovery_estimated_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ('-first_seen_at', '-pk')
        constraints = [
            models.UniqueConstraint(fields=('room',), condition=models.Q(status='left'),
                                    name='one_unresolved_bag_per_room'),
        ]


class PhotoEvidence(models.Model):
    class Purpose(models.TextChoices):
        INCIDENT = 'incident_initial', '사건 최초 사진'
        BAG_LEFT = 'bag_left', '남아 있는 가방 사진'
        BAG = 'bag_recovery', '가방 회수 추정 사진'

    incident = models.OneToOneField(OccupancyIncident, null=True, on_delete=models.CASCADE, related_name='photo')
    bag_record = models.ForeignKey(BagRecord, null=True, on_delete=models.CASCADE, related_name='photos')
    purpose = models.CharField(max_length=20, choices=Purpose)
    sample_id = models.PositiveBigIntegerField(unique=True)
    sample_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    post = models.OneToOneField(Post, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(purpose='incident_initial', incident__isnull=False, bag_record__isnull=True)
                           | models.Q(purpose__in=('bag_left', 'bag_recovery'), incident__isnull=True,
                                      bag_record__isnull=False)),
                name='photo_evidence_has_expected_target',
            ),
            models.UniqueConstraint(fields=('bag_record', 'purpose'), name='one_photo_per_bag_purpose'),
        ]
