from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .models import (
    STUDY_ROOM, BagRecord, Notification, OccupancyIncident, PhotoEvidence, Reservation, RoomState,
)

OBSERVATION_WINDOW = timedelta(seconds=3)
CONFIRM_EMPTY_AFTER = timedelta(seconds=3)
CHECK_FOR_BAG_FOR = timedelta(seconds=5)
CONFIRM_RECOVERY_AFTER = timedelta(seconds=5)
PHOTO_REQUEST_LIFETIME = timedelta(seconds=30)

Observation = RoomState.Observation
BagProgress = RoomState.BagProgress


def reservations():
    return Reservation.objects.filter(room=STUDY_ROOM)


def reservation_at(at):
    return reservations().filter(starts_at__lte=at, ends_at__gt=at).first()


def reservation_started_between(after, through):
    if after is not None:
        return reservations().filter(starts_at__gt=after, starts_at__lte=through).first()
    return None


def open_incident():
    return OccupancyIncident.objects.filter(room=STUDY_ROOM, ends_at__isnull=True).first()


def photo_request(evidence):
    if evidence is None:
        return None
    if evidence.incident_id:
        reason = evidence.incident.kind
    else:
        reason = 'bag_left' if evidence.purpose == PhotoEvidence.Purpose.BAG_LEFT else 'recovery_estimated'
    result = {
        'id': evidence.pk,
        'sample_id': evidence.sample_id,
        'purpose': evidence.purpose,
        'reason': reason,
        'expires_at': evidence.expires_at,
    }
    if reason == OccupancyIncident.Kind.UNRESERVED:
        result['previously_empty'] = True
    return result


def photo_status(evidence, now):
    if evidence is None:
        return {'photo_status': None, 'post_id': None}
    if evidence.post_id is not None:
        return {'photo_status': 'ready', 'post_id': evidence.post_id}
    status = 'unavailable' if now >= evidence.expires_at else 'pending'
    return {'photo_status': status, 'post_id': None}


def _clear_exit(state):
    state.exit_reservation = None
    state.bag_check_until = None


def _lose_observation(state):
    state.observation = Observation.UNKNOWN
    state.person_detected = None
    state.bag_detected = None
    state.person_missing_since = None
    state.last_reservation = None
    _clear_exit(state)
    state.bag_missing_since = None
    if state.bag_progress == BagProgress.EXIT:
        state.bag_progress = BagProgress.ENTRY


def _observe(state, sample, at):
    previous = state.observation
    state.person_detected = sample['person_detected']
    state.bag_detected = sample['bag_detected']
    state.last_normal_at = at
    if state.person_detected:
        state.observation = Observation.OCCUPIED
        state.person_missing_since = None
    elif state.observation != Observation.EMPTY:
        state.person_missing_since = state.person_missing_since or at
        if at - state.person_missing_since >= CONFIRM_EMPTY_AFTER:
            state.observation = Observation.EMPTY
    return previous


def _record_admin_alert(incident, at, kind):
    incident.alert_round += 1
    incident.last_alert_at = at
    incident.save(update_fields=('alert_round', 'last_alert_at'))
    recipients = get_user_model().objects.filter(is_staff=True, is_active=True).values_list('pk', flat=True)
    Notification.objects.bulk_create(
        Notification(incident=incident, recipient_id=recipient, kind=kind,
                     round=incident.alert_round, created_at=at)
        for recipient in recipients
    )


def _close_incident(incident, at, reason):
    incident.ends_at = at
    incident.end_reason = reason
    incident.save(update_fields=('ends_at', 'end_reason'))


def _start_incident(kind, reservation, at):
    incident = OccupancyIncident.objects.create(kind=kind, reservation=reservation, starts_at=at)
    _record_admin_alert(incident, at, Notification.Kind.INITIAL)
    return incident


def _process_incident(state, incident, previously_empty, at):
    if not state.person_detected:
        if incident is not None and state.observation == Observation.EMPTY:
            _close_incident(incident, at, OccupancyIncident.EndReason.EMPTY)
        return None
    if incident is not None:
        repeat_after = timedelta(seconds=settings.STUDYROOM_ALERT_REPEAT_SECONDS)
        if at - incident.last_alert_at >= repeat_after:
            _record_admin_alert(incident, at, Notification.Kind.REPEAT)
        return None
    if state.exit_reservation_id is not None:
        return _start_incident(OccupancyIncident.Kind.OVERSTAY, state.exit_reservation, at)
    if previously_empty:
        return _start_incident(OccupancyIncident.Kind.UNRESERVED, None, at)
    return None


def _check_left_bag(state, existing_bag, at):
    if state.exit_reservation_id is None or state.observation != Observation.EMPTY:
        return None
    state.bag_check_until = state.bag_check_until or at + CHECK_FOR_BAG_FOR
    if existing_bag is not None or at > state.bag_check_until:
        _clear_exit(state)
    elif state.bag_detected:
        bag = BagRecord.objects.create(reservation=state.exit_reservation, first_seen_at=at)
        state.bag_progress = BagProgress.ENTRY
        state.bag_missing_since = None
        _clear_exit(state)
        return bag
    return None


def _check_recovery(state, bag, previous, reserved, at):
    if bag is None:
        return None
    if (state.bag_progress == BagProgress.ENTRY
            and previous == Observation.EMPTY and state.person_detected):
        state.bag_progress = BagProgress.EXIT
    if state.bag_progress == BagProgress.EXIT and state.observation == Observation.EMPTY:
        state.bag_progress = BagProgress.ABSENCE
    can_time_recovery = (
        state.bag_progress == BagProgress.ABSENCE and state.observation == Observation.EMPTY
        and not state.bag_detected and not reserved
    )
    if not can_time_recovery:
        state.bag_missing_since = None
        return None
    state.bag_missing_since = state.bag_missing_since or at
    if at - state.bag_missing_since < CONFIRM_RECOVERY_AFTER:
        return None
    bag.status = BagRecord.Status.RECOVERED
    bag.recovery_estimated_at = at
    bag.save(update_fields=('status', 'recovery_estimated_at'))
    state.bag_progress = BagProgress.ENTRY
    state.bag_missing_since = None
    return bag


def _process_normal_sample(state, sample, incident, active, boundary, at):
    if state.last_normal_at is None or at - state.last_normal_at > OBSERVATION_WINDOW:
        _lose_observation(state)
    if active is not None or boundary is not None:
        _clear_exit(state)
        state.bag_missing_since = None
    elif (state.last_reservation_id is not None and state.last_reservation.ends_at <= at
          and state.observation == Observation.OCCUPIED):
        state.exit_reservation = state.last_reservation
    state.last_reservation = active
    previous = _observe(state, sample, at)

    new_incident = None
    left_bag = None
    open_bag = BagRecord.objects.filter(room=STUDY_ROOM, status=BagRecord.Status.LEFT).first()
    if active is None:
        # A new entrance after the bag-check window opens belongs to a new occupancy incident.
        if state.person_detected and state.bag_check_until is not None:
            _clear_exit(state)
        new_incident = _process_incident(state, incident, previous == Observation.EMPTY and boundary is None, at)
        left_bag = _check_left_bag(state, open_bag, at)
    if left_bag is not None:
        return None, left_bag, PhotoEvidence.Purpose.BAG_LEFT
    recovered_bag = _check_recovery(state, open_bag, previous, active is not None, at)
    if recovered_bag is not None:
        return None, recovered_bag, PhotoEvidence.Purpose.BAG
    return new_incident, None, PhotoEvidence.Purpose.INCIDENT


@transaction.atomic
def process_sample(sample):
    now = timezone.now()
    at = sample['captured_at'] if sample['frame_ok'] else sample['observed_at']
    sample_id = sample['sample_id']
    state, _ = RoomState.objects.select_for_update().get_or_create(room=STUDY_ROOM)
    if state.last_sample_id is not None and sample_id <= state.last_sample_id:
        evidence = PhotoEvidence.objects.filter(sample_id=sample_id, sample_at=at).first()
        if evidence is not None or (sample_id == state.last_sample_id and at == state.last_sample_at):
            return {'result': 'duplicate', 'sample_id': sample_id, 'photo_request': photo_request(evidence)}
        return {'result': 'ignored', 'reason': 'out_of_order', 'sample_id': sample_id, 'photo_request': None}
    if state.last_sample_at is not None and at <= state.last_sample_at:
        return {'result': 'ignored', 'reason': 'out_of_order', 'sample_id': sample_id, 'photo_request': None}
    if at < now - OBSERVATION_WINDOW or at > now + OBSERVATION_WINDOW:
        return {'result': 'ignored', 'reason': 'outside_observation_window',
                'sample_id': sample_id, 'photo_request': None}

    active = reservation_at(at)
    boundary = reservation_started_between(state.last_sample_at, at)
    incident = open_incident()
    if incident is not None and (boundary is not None or active is not None):
        start = (boundary or active).starts_at
        _close_incident(incident, max(start, incident.starts_at), OccupancyIncident.EndReason.RESERVATION)
        incident = None

    evidence = None
    if not sample['frame_ok']:
        _lose_observation(state)
    else:
        new_incident, bag, purpose = _process_normal_sample(state, sample, incident, active, boundary, at)
        if new_incident or bag:
            evidence = PhotoEvidence.objects.create(
                incident=new_incident, bag_record=bag, sample_id=sample_id, sample_at=at, purpose=purpose,
                expires_at=now + PHOTO_REQUEST_LIFETIME,
            )
    state.last_sample_id = sample_id
    state.last_sample_at = at
    state.save()
    return {'result': 'processed', 'sample_id': sample_id, 'photo_request': photo_request(evidence)}
