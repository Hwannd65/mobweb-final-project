from django.utils import timezone
from django.utils.cache import patch_vary_headers
from rest_framework import serializers
from rest_framework.authentication import TokenAuthentication
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from . import room_service
from .models import STUDY_ROOM, BagRecord, Notification, PhotoEvidence, Reservation, RoomState
from .permissions import IsEdge


class SampleSerializer(serializers.Serializer):
    sample_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    captured_at = serializers.DateTimeField(allow_null=True)
    observed_at = serializers.DateTimeField(required=False, allow_null=True)
    frame_ok = serializers.BooleanField()
    person_detected = serializers.BooleanField(allow_null=True)
    bag_detected = serializers.BooleanField(allow_null=True)

    def validate(self, data):
        fields = ('captured_at', 'person_detected', 'bag_detected')
        if data['frame_ok']:
            if any(data[field] is None for field in fields):
                raise serializers.ValidationError('정상 프레임에는 촬영 시각과 사람·가방 검출값이 필요합니다.')
        elif data.get('observed_at') is None or any(data[field] is not None for field in fields):
            raise serializers.ValidationError('촬영 실패에는 확인 시각을 보내고 촬영 시각과 검출값은 null로 보냅니다.')
        return data


class ReservationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Reservation
        fields = ('id', 'room', 'starts_at', 'ends_at')


class BagReservationSerializer(ReservationSerializer):
    booked_by = serializers.SerializerMethodField()

    class Meta(ReservationSerializer.Meta):
        fields = (*ReservationSerializer.Meta.fields, 'booked_by')

    def get_booked_by(self, reservation):
        user = reservation.user
        return user.get_full_name() or user.get_username()


def private_response(data):
    response = Response(data)
    patch_vary_headers(response, ['Authorization', 'Cookie'])
    response['Cache-Control'] = 'private, no-store'
    return response


@api_view(['POST'])
@authentication_classes([TokenAuthentication])
@permission_classes([IsEdge])
def edge_samples(request):
    body = SampleSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    return private_response(room_service.process_sample(body.validated_data))


@api_view(['GET'])
@permission_classes([IsAdminUser])
def my_alerts(request):
    alerts = Notification.objects.filter(
        recipient=request.user, kind__in=(Notification.Kind.INITIAL, Notification.Kind.REPEAT),
    ).select_related('incident__photo')
    now = timezone.now()
    return private_response([
        {'id': alert.pk, 'type': alert.kind, 'created_at': alert.created_at, 'round': alert.round,
         'incident_id': alert.incident_id, 'incident_type': alert.incident.kind,
         **room_service.photo_status(getattr(alert.incident, 'photo', None), now)}
        for alert in alerts
    ])


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_room(request):
    now = timezone.now()
    state = RoomState.objects.filter(room=STUDY_ROOM).first()
    latest = state.last_normal_at if state else None
    observable = bool(
        latest and now - latest <= room_service.OBSERVATION_WINDOW
        and state.observation != RoomState.Observation.UNKNOWN
    )
    reservation = room_service.reservation_at(now)
    incident = room_service.open_incident()
    if incident and (reservation or room_service.reservation_started_between(incident.starts_at, now)):
        incident = None
    return private_response({
        'room': STUDY_ROOM,
        'observation': state.observation if observable else RoomState.Observation.UNKNOWN,
        'last_normal_at': latest,
        'person_detected': state.person_detected if observable else None,
        'bag_detected': state.bag_detected if observable else None,
        'reservation': ReservationSerializer(reservation).data if reservation else None,
        'incident_id': incident.pk if incident else None,
    })


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_bag_records(request):
    now = timezone.now()
    records = (
        BagRecord.objects.filter(room=STUDY_ROOM)
        .select_related('reservation__user')
        .prefetch_related('photos')
    )
    result = []
    for record in records:
        photos = {photo.purpose: photo for photo in record.photos.all()}
        left = room_service.photo_status(photos.get(PhotoEvidence.Purpose.BAG_LEFT), now)
        recovery = room_service.photo_status(photos.get(PhotoEvidence.Purpose.BAG), now)
        result.append({
            'id': record.pk, 'room': record.room, 'status': record.status,
            'reservation_id': record.reservation_id,
            'reservation': BagReservationSerializer(record.reservation).data,
            'first_seen_at': record.first_seen_at, 'recovery_estimated_at': record.recovery_estimated_at,
            'left_photo': left, 'recovery_photo': recovery, **recovery,
        })
    return private_response(result)
