from datetime import datetime, timedelta, timezone as utc
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase

from .models import BagRecord, Notification, OccupancyIncident, PhotoEvidence, Post, Reservation, RoomState


@override_settings(STUDYROOM_ALERT_REPEAT_SECONDS=10, STUDYROOM_ALLOW_UNREQUESTED_PHOTOS=False)
class StudyRoomTests(APITestCase):
    base = datetime(2026, 12, 3, 1, tzinfo=utc.utc)
    samples = '/api/edge/samples/'
    photos = '/api_root/Post/'

    @classmethod
    def setUpTestData(cls):
        cls.edge = User.objects.create_user('edge-camera')
        cls.edge.groups.add(Group.objects.create(name='edge'))
        cls.member = User.objects.create_user('member')
        cls.other = User.objects.create_user('other')
        cls.admin = User.objects.create_superuser('manager')

    def setUp(self):
        self.next_id = 1
        self.camera = self.client_for(self.edge)
        self.manager = self.client_for(self.admin)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=directory.name))

    def client_for(self, user):
        client = APIClient()
        token, _ = Token.objects.get_or_create(user=user)
        client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
        return client

    def time(self, seconds):
        return self.base + timedelta(seconds=seconds)

    def reserve(self, start, end, user=None):
        return Reservation.objects.create(user=user or self.member,
                                          starts_at=self.time(start), ends_at=self.time(end))

    def data(self, seconds, person=False, bag=False, frame_ok=True):
        value = {
            'sample_id': self.next_id,
            'captured_at': self.time(seconds).isoformat() if frame_ok else None,
            'observed_at': None if frame_ok else self.time(seconds).isoformat(),
            'frame_ok': frame_ok,
            'person_detected': person if frame_ok else None,
            'bag_detected': bag if frame_ok else None,
        }
        self.next_id += 1
        return value

    def send(self, data, now):
        with patch('django.utils.timezone.now', return_value=self.time(now)):
            response = self.camera.post(self.samples, data, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def observe(self, seconds, person=False, bag=False, frame_ok=True):
        return self.send(self.data(seconds, person, bag, frame_ok), seconds)['photo_request']

    def empty(self, start, stop, bag=False):
        for seconds in range(start, stop + 1):
            self.observe(seconds, bag=bag)

    def get(self, client, path, seconds):
        with patch('django.utils.timezone.now', return_value=self.time(seconds)):
            response = client.get(path)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def jpeg(self, image_format='JPEG', color='blue'):
        stream = BytesIO()
        Image.new('RGB', (8, 6), color=color).save(stream, image_format)
        return stream.getvalue()

    def upload(self, request_id, at, image=None):
        values = {'photo_request_id': request_id}
        if image is not None:
            values['image'] = SimpleUploadedFile('scene.jpg', image)
        with patch('django.utils.timezone.now', return_value=self.time(at)):
            return self.camera.post(self.photos, values, format='multipart')

    def test_booking_overlap_is_rejected_and_adjacency_is_allowed(self):
        booking = self.reserve(0, 10)
        self.reserve(10, 20)
        with self.assertRaises(ValidationError):
            self.reserve(9, 11)
        with self.assertRaises(ValidationError):
            self.reserve(30, 30)
        booking.ends_at = self.time(11)
        with self.assertRaises(ValidationError):
            booking.save()
        self.assertEqual(Reservation.objects.count(), 2)

    def test_django_admin_adds_a_booking_and_displays_overlap_error(self):
        admin = APIClient()
        admin.force_login(self.admin)
        data = {'user': self.member.pk, 'starts_at_0': '2026-12-03', 'starts_at_1': '10:00:00',
                'ends_at_0': '2026-12-03', 'ends_at_1': '10:01:00', '_save': 'Save'}
        url = '/admin/blog/reservation/add/'
        self.assertEqual(admin.post(url, data).status_code, 302)
        booking = Reservation.objects.get()
        self.assertEqual(booking.starts_at, self.time(0))
        response = admin.post(url, data)
        self.assertContains(response, '같은 룸에 등록된 예약과 시간이 겹칩니다.')
        self.assertEqual(Reservation.objects.count(), 1)

    def test_overstay_reentry_and_bag_phases_produce_four_distinct_photo_requests(self):
        self.member.first_name = '예약자'
        self.member.last_name = 'A'
        self.member.save(update_fields=['first_name', 'last_name'])
        previous = self.reserve(0, 10)
        self.reserve(100, 110, user=self.other)
        self.observe(8, bag=True)
        self.observe(9, person=True, bag=True)
        self.assertFalse(PhotoEvidence.objects.exists())
        original = self.data(10, person=True, bag=True)
        overstay = self.send(original, 10)['photo_request']
        self.assertEqual(overstay['reason'], 'overstay')
        jpeg = self.jpeg()
        created = self.upload(overstay['id'], 10, jpeg)
        self.assertEqual(created.status_code, 201, created.data)
        overstay_post = created.data['id']
        for at in range(11, 21):
            self.assertIsNone(self.observe(at, person=True, bag=True))
        replay = self.send(original, 20)
        self.assertEqual(replay['result'], 'duplicate')
        self.assertEqual(replay['photo_request'], overstay)
        alerts = self.get(self.manager, '/api/me/alerts/', 20)
        self.assertEqual([(n['type'], n['round'], n['post_id']) for n in alerts],
                         [('repeat', 2, overstay_post), ('initial', 1, overstay_post)])
        self.assertFalse(Notification.objects.filter(kind=Notification.Kind.CHECKOUT).exists())

        self.empty(21, 23, bag=True)
        self.assertFalse(BagRecord.objects.exists())
        left_sample = self.data(24, bag=True)
        left = self.send(left_sample, 24)['photo_request']
        self.assertEqual((left['purpose'], left['sample_id']), ('bag_left', left_sample['sample_id']))
        self.assertIsNone(self.observe(25, bag=True))
        record = BagRecord.objects.get()
        self.assertEqual((record.status, record.reservation_id), ('left', previous.pk))
        response = self.get(self.manager, '/api/admin/bag-records/', 25)[0]
        self.assertEqual(response['left_photo'], {'photo_status': 'pending', 'post_id': None})
        self.assertEqual(response['room'], previous.room)
        reservation = response['reservation']
        self.assertEqual(set(reservation), {'id', 'room', 'booked_by', 'starts_at', 'ends_at'})
        self.assertEqual((reservation['id'], reservation['room'], reservation['booked_by']),
                         (previous.pk, previous.room, '예약자 A'))
        self.assertEqual(datetime.fromisoformat(reservation['starts_at']), self.time(0))
        self.assertEqual(datetime.fromisoformat(reservation['ends_at']), self.time(10))
        left_jpeg = self.jpeg(color='orange')
        left_upload = self.upload(left['id'], 25, left_jpeg)
        self.assertEqual(left_upload.status_code, 201)
        left_post = left_upload.data['id']
        self.assertEqual(self.send(left_sample, 25)['photo_request'], left)
        self.assertEqual(self.upload(left['id'], 25, left_jpeg).data['id'], left_post)
        delayed = OccupancyIncident.objects.get()
        self.assertEqual(delayed.ends_at, self.time(24))
        reentry = self.observe(26, person=True, bag=True)
        self.assertEqual(reentry['reason'], 'unreserved')
        self.assertTrue(reentry['previously_empty'])
        self.assertEqual(self.upload(reentry['id'], 27, jpeg).status_code, 201)
        self.observe(27, person=True)
        self.empty(28, 35)
        record.refresh_from_db()
        self.assertIsNone(record.recovery_estimated_at)
        recovery = self.observe(36)
        self.assertEqual(recovery['reason'], 'recovery_estimated')
        self.assertEqual(recovery['sample_id'], self.next_id - 1)
        recovery_jpeg = self.jpeg(color='gray')
        uploaded = self.upload(recovery['id'], 36, recovery_jpeg)
        self.assertEqual(uploaded.status_code, 201)
        pending = self.get(self.manager, '/api/admin/bag-records/', 36)[0]
        self.assertEqual(pending['reservation'], reservation)
        self.assertEqual((pending['status'], pending['post_id'], pending['photo_status']),
                         ('recovery_estimated', uploaded.data['id'], 'ready'))
        self.assertEqual(pending['left_photo'], {'photo_status': 'ready', 'post_id': left_post})
        self.assertEqual(pending['recovery_photo'], {'photo_status': 'ready', 'post_id': uploaded.data['id']})
        self.assertNotEqual(left_post, uploaded.data['id'])
        record.refresh_from_db()
        self.assertEqual(record.recovery_estimated_at, self.time(36))
        self.assertEqual(BagRecord.objects.count(), 1)
        self.assertEqual(PhotoEvidence.objects.count(), 4)
        self.assertEqual(Post.objects.count(), 4)
        for post_id, expected in ((overstay_post, jpeg), (left_post, left_jpeg), (uploaded.data['id'], recovery_jpeg)):
            image = self.manager.get(f'{self.photos}{post_id}/image/', HTTP_ACCEPT='image/*')
            self.assertEqual(b''.join(image.streaming_content), expected)

    def test_contiguous_bookings_do_not_create_overstay_or_attribute_a_bag(self):
        self.reserve(0, 10)
        second = self.reserve(10, 40, user=self.other)
        self.observe(9, person=True, bag=True)
        self.assertIsNone(self.observe(10, person=True, bag=True))
        self.empty(11, 14, bag=True)
        room = self.get(self.manager, '/api/admin/room/', 14)
        self.assertEqual(room['reservation']['id'], second.pk)
        self.assertEqual(room['observation'], 'empty')
        self.assertFalse(OccupancyIncident.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(BagRecord.objects.exists())

    def test_transient_exit_and_late_bag_sighting(self):
        booking = self.reserve(0, 10)
        self.observe(9, person=True)
        self.assertIsNone(self.observe(10))
        self.assertIsNone(self.observe(11))
        self.assertEqual(self.observe(12, person=True)['reason'], 'overstay')
        self.empty(13, 20)
        self.assertFalse(BagRecord.objects.exists())
        left = self.observe(21, bag=True)
        self.assertEqual((left['purpose'], left['sample_id']), ('bag_left', self.next_id - 1))
        self.assertEqual(BagRecord.objects.get().reservation_id, booking.pk)
        self.assertEqual(BagRecord.objects.get().first_seen_at, self.time(21))

    def test_older_bag_history_keeps_its_recovery_photo_without_a_fabricated_left_photo(self):
        booking = self.reserve(0, 4)
        old = BagRecord.objects.create(reservation=booking, status=BagRecord.Status.RECOVERED,
                                       first_seen_at=self.time(9), recovery_estimated_at=self.time(23))
        evidence = PhotoEvidence.objects.create(bag_record=old, purpose=PhotoEvidence.Purpose.BAG, sample_id=20,
                                               sample_at=self.time(23), expires_at=self.time(53))
        upload = self.upload(evidence.pk, 24, self.jpeg())
        self.assertEqual(upload.status_code, 201)
        data = self.get(self.manager, '/api/admin/bag-records/', 24)[0]
        self.assertEqual(data['reservation']['booked_by'], self.member.username)
        self.assertEqual(data['left_photo'], {'photo_status': None, 'post_id': None})
        self.assertEqual(data['recovery_photo'], {'photo_status': 'ready', 'post_id': upload.data['id']})

    def test_photo_date_filter_uses_korean_capture_date_and_legacy_publication_date(self):
        midnight = self.base.replace(hour=15)  # 2026-12-04 00:00 in Asia/Seoul
        before = midnight - timedelta(seconds=1)
        published = midnight + timedelta(seconds=20)
        posts = []
        for sample_id, captured in enumerate((before, midnight), start=1):
            post = Post.objects.create(author=self.edge, title='[1234] unreserved',
                                       text='sample', published_date=published)
            incident = OccupancyIncident.objects.create(kind=OccupancyIncident.Kind.UNRESERVED,
                                                         starts_at=captured, ends_at=published)
            PhotoEvidence.objects.create(incident=incident, purpose=PhotoEvidence.Purpose.INCIDENT,
                                         sample_id=sample_id, sample_at=captured,
                                         expires_at=published + timedelta(seconds=30), post=post)
            posts.append(post)
        legacy = Post.objects.create(author=self.edge, title='기존 사진', text='demo', published_date=published)

        previous_day = self.manager.get(self.photos, {'day': '2026-12-03'})
        self.assertEqual([post['id'] for post in previous_day.data], [posts[0].pk])
        self.assertEqual(previous_day.data[0]['display_title'], '[1234] 예약 외 재실')
        self.assertIsNotNone(previous_day.data[0]['captured_at'])
        current_day = self.manager.get(self.photos, {'day': '2026-12-04', 'sort': 'photo_date'})
        self.assertEqual([post['id'] for post in current_day.data], [legacy.pk, posts[1].pk])
        self.assertIsNone(current_day.data[0]['captured_at'])
        self.assertEqual(self.manager.get(self.photos, {'day': '2026-02-30'}).status_code, 400)

        web = APIClient()
        web.force_login(self.admin)
        with patch('django.utils.timezone.now', return_value=published):
            gallery = web.get('/', {'day': '2026-12-03'})
        self.assertContains(gallery, f'/post/{posts[0].pk}/')
        self.assertNotContains(gallery, f'/post/{posts[1].pk}/')

    def test_reservation_during_disconnect_ends_incident_at_start(self):
        self.reserve(20, 25)
        self.empty(0, 3)
        self.assertEqual(self.observe(4, person=True)['reason'], 'unreserved')
        self.assertEqual(self.get(self.manager, '/api/admin/room/', 8)['observation'], 'unavailable')
        self.assertIsNone(self.get(self.manager, '/api/admin/room/', 25)['incident_id'])
        self.assertIsNone(self.observe(29, person=True))
        old = OccupancyIncident.objects.get()
        self.assertEqual((old.ends_at, old.end_reason), (self.time(20), 'reservation_started'))
        self.assertEqual(Notification.objects.count(), 1)

    def test_camera_failure_discards_partial_exit_and_continues_same_incident(self):
        self.empty(0, 3)
        self.observe(4, person=True)
        self.empty(5, 6)
        self.observe(7, frame_ok=False)
        self.assertEqual(self.get(self.manager, '/api/admin/room/', 7)['observation'], 'unavailable')
        self.observe(24, person=True)
        incident = OccupancyIncident.objects.get()
        self.assertIsNone(incident.ends_at)
        self.assertEqual(incident.alert_round, 2)
        self.assertEqual(incident.last_alert_at, self.time(24))
        self.empty(25, 27)
        incident.refresh_from_db()
        self.assertIsNone(incident.ends_at)
        self.empty(28, 28)
        incident.refresh_from_db()
        self.assertEqual(incident.ends_at, self.time(28))

    def test_reservation_prevents_bag_recovery_timer_until_new_unreserved_sample(self):
        self.reserve(0, 5)
        self.reserve(17, 24, user=self.other)
        self.observe(4, person=True, bag=True)
        self.empty(5, 8, bag=True)
        self.observe(9, person=True, bag=True)
        self.empty(10, 16)
        self.empty(17, 28)
        self.assertEqual(BagRecord.objects.get().status, 'left')
        request = self.observe(29)
        self.assertEqual(request['purpose'], 'bag_recovery')
        self.assertEqual(BagRecord.objects.get().status, 'recovery_estimated')

    def test_reentry_cancels_pending_attribution_to_previous_reservation(self):
        self.reserve(0, 5)
        self.observe(4, person=True)
        self.empty(5, 8)
        self.assertEqual(self.observe(9, person=True, bag=True)['reason'], 'unreserved')
        self.empty(10, 13, bag=True)
        self.assertFalse(BagRecord.objects.exists())

    def test_camera_failure_requires_a_new_visit_and_bag_reappearance_resets_the_timer(self):
        self.reserve(0, 5)
        self.observe(4, person=True, bag=True)
        self.empty(5, 8, bag=True)
        self.observe(9, person=True, bag=True)
        self.observe(10, frame_ok=False)
        self.empty(11, 19)
        self.assertEqual(BagRecord.objects.get().status, 'left')
        self.observe(20, person=True)
        self.empty(21, 26)
        self.observe(27, bag=True)
        self.empty(28, 32)
        self.assertEqual(BagRecord.objects.get().status, 'left')
        self.assertEqual(self.observe(33)['purpose'], 'bag_recovery')

    def test_stale_and_out_of_order_samples_leave_state_unchanged(self):
        self.empty(0, 3)
        old = self.data(2, person=True)
        self.assertEqual(self.send(old, 3)['reason'], 'out_of_order')
        stale = self.data(4, person=True)
        self.assertEqual(self.send(stale, 8)['reason'], 'outside_observation_window')
        self.assertEqual(self.send(stale, 9)['result'], 'ignored')
        self.assertEqual(RoomState.objects.get().last_sample_at, self.time(3))
        self.assertFalse(OccupancyIncident.objects.exists())

    def test_evidence_upload_is_idempotent_even_after_expiry_and_rejects_expired_request(self):
        self.empty(0, 3)
        first = self.observe(4, person=True)
        image = self.jpeg()
        invalid = self.upload(first['id'], 4, self.jpeg('PNG'))
        self.assertEqual(invalid.status_code, 400)
        created = self.upload(first['id'], 4, image)
        self.assertEqual(created.status_code, 201)
        for replay in (self.upload(first['id'], 5, image), self.upload(first['id'], 35)):
            self.assertEqual(replay.status_code, 200, replay.data)
            self.assertEqual(replay.data['id'], created.data['id'])
        self.empty(5, 8)
        second = self.observe(9, person=True)
        pending = self.get(self.manager, '/api/me/alerts/', 9)[0]
        self.assertEqual(pending['photo_status'], 'pending')
        self.assertEqual(self.upload(second['id'], 39, image).status_code, 410)
        expired = self.get(self.manager, '/api/me/alerts/', 39)[0]
        self.assertEqual(expired['photo_status'], 'unavailable')
        self.assertEqual(Post.objects.count(), 1)

    def test_route_permissions_and_sample_shape(self):
        booking = self.reserve(0, 10)
        self.reserve(10, 20, user=self.other)
        member = self.client_for(self.member)
        room = self.get(self.manager, '/api/admin/room/', 1)
        self.assertEqual(room['reservation']['id'], booking.pk)
        self.assertEqual(member.get('/api/me/reservations/').status_code, 404)
        self.assertEqual(member.get('/api/me/alerts/').status_code, 403)
        self.assertEqual(member.get('/api/admin/room/').status_code, 403)
        self.assertEqual(member.get('/api/admin/bag-records/').status_code, 403)
        self.assertEqual(self.camera.get('/api/admin/bag-records/').status_code, 403)
        self.assertEqual(self.camera.get('/api/me/alerts/').status_code, 403)
        self.assertEqual(self.manager.post(self.samples, self.data(1), format='json').status_code, 403)
        self.assertEqual(self.client.post(self.samples, self.data(1), format='json').status_code, 401)
        failure = self.data(2, frame_ok=False)
        failure['person_detected'] = False
        self.assertEqual(self.camera.post(self.samples, failure, format='json').status_code, 400)
        self.assertEqual(self.camera.post(self.photos, {}, format='multipart').status_code, 400)
        self.assertEqual(self.upload(100, 3).status_code, 404)

    @override_settings(STUDYROOM_ALLOW_UNREQUESTED_PHOTOS=True)
    def test_stage_one_photo_upload_remains_available_in_local_demo_mode(self):
        image = SimpleUploadedFile('scene.jpg', self.jpeg())
        response = self.camera.post(self.photos, {'title': 'local test', 'text': 'demo', 'image': image})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.manager.get(self.photos).data[0]['id'], response.data['id'])
