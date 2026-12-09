# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Send live room samples and publish only the frames requested by Django."""

import hashlib
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from queue import Empty, Queue
from threading import Condition, Event, Thread

import requests

from changedetection import ChangeDetection

FRAME_RETENTION = 10.0
SAMPLE_FRESHNESS = 3.0
BAG_CLASSES = {"backpack", "handbag", "suitcase"}
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Sample:
    payload: dict
    read_at: float
    frame: object


@dataclass(frozen=True)
class PhotoJob:
    request_id: int
    sample_id: int
    deadline: float
    fields: dict
    jpeg: bytes


def temporary_error(error):
    if isinstance(error, (requests.ConnectionError, requests.Timeout)):
        return True
    response = getattr(error, "response", None)
    return response is not None and (response.status_code in (408, 429) or response.status_code >= 500)


class StudyRoomEdge:
    def __init__(self, names, host):
        self.client = ChangeDetection(names, host)
        self.names = names
        self.condition = Condition()
        self.stop = Event()
        self.latest = None
        self.last_id = 0
        self.frames = {}
        self.photo_jobs = Queue()
        self.queued_requests = {}
        self.sample_thread = Thread(target=self.send_samples, name="study-room-samples", daemon=True)
        self.photo_thread = Thread(target=self.send_photos, name="study-room-photos", daemon=True)

    def __enter__(self):
        self.sample_thread.start()
        self.photo_thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        self.sample_thread.join(timeout=3)
        self.photo_thread.join(timeout=3)

    def offer(self, captured_at=None, read_at=None, detected=None, frame=None):
        frame_ok = captured_at is not None
        observed = captured_at if frame_ok else datetime.now(timezone.utc)
        read_at = read_at if frame_ok else time.monotonic()
        sample_id = max(self.last_id + 1, (observed - EPOCH) // timedelta(microseconds=1))
        self.last_id = sample_id
        labels = {self.names[i] for i, present in enumerate(detected) if present} if frame_ok else set()
        payload = {
            "sample_id": sample_id,
            "captured_at": observed.isoformat() if frame_ok else None,
            "observed_at": None if frame_ok else observed.isoformat(),
            "frame_ok": frame_ok,
            "person_detected": "person" in labels if frame_ok else None,
            "bag_detected": bool(labels & BAG_CLASSES) if frame_ok else None,
        }
        sample = Sample(payload, read_at, frame)
        with self.condition:
            self.prune_frames(time.monotonic())
            if frame_ok:
                self.frames[sample_id] = sample
            self.latest = sample
            self.condition.notify()

    def prune_frames(self, now):
        for sample_id, sample in tuple(self.frames.items()):
            if now - sample.read_at >= FRAME_RETENTION:
                del self.frames[sample_id]

    def send_samples(self):
        while not self.stop.is_set():
            with self.condition:
                self.condition.wait_for(lambda: self.latest is not None or self.stop.is_set())
                if self.stop.is_set():
                    return
                sample, self.latest = self.latest, None
            if time.monotonic() - sample.read_at < SAMPLE_FRESHNESS:
                self.send_sample(sample)
            del sample

    def send_sample(self, sample):
        sample_id = sample.payload["sample_id"]
        for attempt in range(2):
            try:
                reply = self.client.authenticated_post("/api/edge/samples/", json=sample.payload,
                                                       timeout=(1.0, 1.25), refresh=True)
                break
            except requests.RequestException as error:
                retry = (attempt == 0 and temporary_error(error) and not self.stop.is_set()
                         and time.monotonic() - sample.read_at < FRAME_RETENTION)
                if not retry:
                    print(f"Sample failed: sample_id={sample_id}, {error}", flush=True)
                    return
        try:
            if reply["sample_id"] != sample_id:
                raise ValueError("response sample_id does not match")
            request = reply.get("photo_request")
            print(f"Room sample: sample_id={sample_id}, captured_at={sample.payload['captured_at']}, "
                  f"frame_ok={sample.payload['frame_ok']}, person={sample.payload['person_detected']}, "
                  f"bag={sample.payload['bag_detected']}, result={reply['result']}, "
                  f"photo_request_id={request['id'] if request is not None else None}", flush=True)
            if request is not None and not self.stop.is_set():
                self.approve_photo(request)
        except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
            print(f"Invalid room response: sample_id={sample_id}, {error}", flush=True)

    def approve_photo(self, request):
        request_id = int(request["id"])
        sample_id = int(request["sample_id"])
        now = time.monotonic()
        remaining = (datetime.fromisoformat(request["expires_at"]) - datetime.now(timezone.utc)).total_seconds()
        self.queued_requests = {key: deadline for key, deadline in self.queued_requests.items() if deadline > now}
        if remaining <= 0 or request_id in self.queued_requests:
            return
        with self.condition:
            self.prune_frames(now)
            sample = self.frames.get(sample_id)
        if sample is None:
            print(f"Requested frame unavailable: sample_id={sample_id}, photo_request_id={request_id}", flush=True)
            return
        reason = request["reason"]
        if reason == "unreserved":
            previously_empty = request.get("previously_empty") is True
            previous = [not previously_empty]
            current = [sample.payload["person_detected"]]
            if not self.client.appeared(["person"], previous, current):
                raise ValueError("unreserved photo requires a confirmed empty-to-person transition")
            purpose = "incident_initial"
        elif reason == "overstay":
            purpose = "incident_initial"
        elif reason in {"bag_left", "recovery_estimated"}:
            bag_left = reason == "bag_left"
            if sample.payload["person_detected"] or sample.payload["bag_detected"] != bag_left:
                raise ValueError("bag photo does not match the requested person and bag observations")
            purpose = "bag_left" if bag_left else "bag_recovery"
        else:
            raise ValueError(f"unknown photo reason: {reason}")
        if request["purpose"] != purpose:
            raise ValueError("photo purpose does not match its reason")
        jpeg = self.client.encode_jpeg(sample.frame)
        tag = os.environ.get("STUDYROOM_POST_TAG")
        fields = {
            "photo_request_id": request_id,
            "title": f"[{tag}] {reason}" if tag else reason,
            "text": f"sample_id={sample_id}",
        }
        self.queued_requests[request_id] = now + remaining
        self.photo_jobs.put(PhotoJob(request_id, sample_id, now + remaining, fields, jpeg))

    def send_photos(self):
        while not self.stop.is_set():
            try:
                job = self.photo_jobs.get(timeout=0.2)
            except Empty:
                continue
            try:
                self.send_photo(job)
            finally:
                del job

    def send_photo(self, job):
        delay = 1
        while not self.stop.is_set():
            remaining = job.deadline - time.monotonic()
            if remaining <= 0.1:
                print(f"Photo request expired: photo_request_id={job.request_id}", flush=True)
                return
            try:
                post_id = self.client.publish_jpeg(
                    f"{job.sample_id}.jpg", job.jpeg, job.fields,
                    timeout=(min(2.0, remaining / 2), min(4.0, remaining / 2)), refresh=True,
                )
            except requests.RequestException as error:
                if not temporary_error(error):
                    print(f"Photo rejected: photo_request_id={job.request_id}, {error}", flush=True)
                    return
                print(f"Photo retry: photo_request_id={job.request_id}, delay={delay}s", flush=True)
                self.stop.wait(min(delay, max(0, job.deadline - time.monotonic())))
                delay = min(delay * 2, 4)
            except (KeyError, TypeError, ValueError) as error:
                print(f"Invalid photo response: photo_request_id={job.request_id}, {error}", flush=True)
                return
            else:
                print(f"Django post created: sample_id={job.sample_id}, photo_request_id={job.request_id}, "
                      f"post_id={post_id}, sha256={hashlib.sha256(job.jpeg).hexdigest()}", flush=True)
                return
