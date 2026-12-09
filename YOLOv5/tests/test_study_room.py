# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Edge tests for frame identity, failures and independent delivery."""

import time
import unittest
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import Mock, call, patch

import numpy as np
import requests

from changedetection import ChangeDetection
from study_room import FRAME_RETENTION, StudyRoomEdge
from utils.dataloaders import LoadRoomCamera


class StudyRoomEdgeTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=ChangeDetection)
        self.client.appeared.side_effect = ChangeDetection.appeared
        self.client.encode_jpeg.return_value = b"test JPEG"
        with patch("study_room.ChangeDetection", return_value=self.client):
            self.edge = StudyRoomEdge(["person", "backpack", "handbag", "suitcase"], "http://example.invalid")

    def offer(self, frame, detected=(1, 0, 0, 0), read_at=None):
        captured = datetime.now(timezone.utc)
        self.edge.offer(captured, read_at if read_at is not None else time.monotonic(), detected, frame)
        return self.edge.latest

    def request(self, sample_id, expires_after=30):
        return {
            "id": 41, "sample_id": sample_id, "purpose": "incident_initial", "reason": "unreserved",
            "previously_empty": True,
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_after)).isoformat(),
        }

    def test_only_the_approved_frame_is_encoded_and_a_duplicate_is_queued_once(self):
        requested_frame = object()
        first = self.offer(requested_frame, detected=(1, 0, 1, 0))
        newer = self.offer(object())
        self.assertTrue(first.payload["bag_detected"])
        self.assertFalse(newer.payload["bag_detected"])
        self.assertLess(first.payload["sample_id"], newer.payload["sample_id"])
        self.client.encode_jpeg.assert_not_called()
        request = self.request(first.payload["sample_id"])
        self.edge.approve_photo(request)
        self.edge.approve_photo(request)
        self.client.encode_jpeg.assert_called_once_with(requested_frame)
        self.assertEqual(self.edge.photo_jobs.qsize(), 1)
        self.assertEqual(self.edge.photo_jobs.get_nowait().sample_id, first.payload["sample_id"])

    def test_unavailable_or_expired_requests_never_use_a_newer_frame(self):
        old = self.offer(object(), read_at=time.monotonic() - FRAME_RETENTION - 1)
        newest = self.offer(object())
        self.edge.approve_photo(self.request(old.payload["sample_id"]))
        self.edge.approve_photo(self.request(newest.payload["sample_id"], expires_after=-1))
        self.client.encode_jpeg.assert_not_called()
        self.assertTrue(self.edge.photo_jobs.empty())

    def test_bag_evidence_checks_the_approved_frame_for_each_phase(self):
        occupied = self.offer(object(), detected=(1, 1, 0, 0))
        left_frame = object()
        left = self.offer(left_frame, detected=(0, 1, 0, 0))
        recovered_frame = object()
        recovered = self.offer(recovered_frame, detected=(0, 0, 0, 0))

        left_request = self.request(occupied.payload["sample_id"])
        left_request.update(id=42, purpose="bag_left", reason="bag_left")
        with self.assertRaises(ValueError):
            self.edge.approve_photo(left_request)
        left_request["sample_id"] = left.payload["sample_id"]
        self.edge.approve_photo(left_request)

        recovery_request = self.request(left.payload["sample_id"])
        recovery_request.update(id=43, purpose="bag_recovery", reason="recovery_estimated")
        with self.assertRaises(ValueError):
            self.edge.approve_photo(recovery_request)
        recovery_request["sample_id"] = recovered.payload["sample_id"]
        self.edge.approve_photo(recovery_request)

        self.assertEqual(self.client.encode_jpeg.call_args_list, [call(left_frame), call(recovered_frame)])
        self.assertEqual([self.edge.photo_jobs.get_nowait().request_id for _ in range(2)], [42, 43])

    def test_failure_has_no_capture_or_detection_and_retries_the_identical_sample(self):
        self.edge.offer()
        sample = self.edge.latest
        for key in ("captured_at", "person_detected", "bag_detected"):
            self.assertIsNone(sample.payload[key])
        self.assertFalse(sample.payload["frame_ok"])
        self.assertIsNotNone(sample.payload["observed_at"])
        self.client.authenticated_post.side_effect = [
            requests.ReadTimeout(), {"sample_id": sample.payload["sample_id"], "result": "duplicate"},
        ]
        self.edge.send_sample(sample)
        expected = call("/api/edge/samples/", json=sample.payload, timeout=(1.0, 1.25), refresh=True)
        self.assertEqual(self.client.authenticated_post.call_args_list, [expected, expected])

    def test_unreserved_request_needs_a_visible_person_and_confirmed_empty_room(self):
        sample = self.offer(object(), detected=(0, 1, 0, 0))
        with self.assertRaises(ValueError):
            self.edge.approve_photo(self.request(sample.payload["sample_id"]))
        sample = self.offer(object())
        request = self.request(sample.payload["sample_id"])
        request.pop("previously_empty")
        with self.assertRaises(ValueError):
            self.edge.approve_photo(request)
        self.client.encode_jpeg.assert_not_called()

    def test_upload_retry_keeps_the_same_jpeg_and_request_id(self):
        sample = self.offer(object())
        self.edge.approve_photo(self.request(sample.payload["sample_id"]))
        job = self.edge.photo_jobs.get_nowait()
        self.client.publish_jpeg.side_effect = [requests.ReadTimeout(), 17]
        with patch.object(self.edge.stop, "wait") as wait:
            self.edge.send_photo(job)
        wait.assert_called_once_with(1)
        args1, args2 = (entry.args for entry in self.client.publish_jpeg.call_args_list)
        self.assertEqual(args1, args2)
        self.assertEqual(args1[2]["photo_request_id"], 41)
        self.assertIs(args1[1], job.jpeg)

    def test_sample_worker_keeps_running_while_photo_upload_is_blocked(self):
        upload_started = Event()
        release_upload = Event()
        next_sample_arrived = Event()

        def record_sample(path, json, **_):
            sample_id = json["sample_id"]
            if json["frame_ok"]:
                return {"sample_id": sample_id, "result": "processed", "photo_request": self.request(sample_id)}
            next_sample_arrived.set()
            return {"sample_id": sample_id, "result": "processed"}

        def upload(*_, **__):
            upload_started.set()
            release_upload.wait(timeout=3)
            return 17

        self.client.authenticated_post.side_effect = record_sample
        self.client.publish_jpeg.side_effect = upload
        with self.edge:
            try:
                self.offer(object())
                self.assertTrue(upload_started.wait(timeout=2))
                self.edge.offer()
                self.assertTrue(next_sample_arrived.wait(timeout=2))
            finally:
                release_upload.set()

    def test_401_renews_authentication_once_and_reuses_the_jpeg(self):
        initial = Mock()
        initial.json.return_value = {"token": "old"}
        unauthorized = Mock(status_code=401)
        renewed = Mock()
        renewed.json.return_value = {"token": "new"}
        uploaded = Mock(status_code=201)
        uploaded.json.return_value = {"id": 8}
        with patch.dict("os.environ", {"YOLO_USERNAME": "demo", "YOLO_PASSWORD": "demo"}):
            with patch("changedetection.requests.post", side_effect=[initial, unauthorized, renewed, uploaded]) as post:
                client = ChangeDetection(["person"])
                self.assertEqual(client.publish_jpeg("frame.jpg", b"photo", {"photo_request_id": 2}, refresh=True), 8)
        first, retry = post.call_args_list[1], post.call_args_list[3]
        self.assertEqual(first.kwargs["files"], retry.kwargs["files"])
        self.assertEqual(first.kwargs["data"], retry.kwargs["data"])
        self.assertEqual(first.kwargs["headers"]["Authorization"], "Token old")
        self.assertEqual(retry.kwargs["headers"]["Authorization"], "Token new")

    def test_camera_timestamp_is_preserved_and_a_frame_is_never_reused(self):
        camera = LoadRoomCamera(1, img_size=(64, 64), stride=32, auto=True)
        image = np.zeros((80, 120, 3), dtype=np.uint8)
        captured_at = datetime.now(timezone.utc)
        camera.latest = (captured_at, time.monotonic(), image)
        camera.next_sample_at = 0
        _, batch, originals, _, _ = next(camera)
        self.assertIsNotNone(batch)
        self.assertIs(originals[0], image)
        self.assertEqual(camera.captured_at, captured_at)
        camera.next_sample_at = 0
        self.assertIsNone(next(camera)[1])
        self.assertIsNone(camera.captured_at)
