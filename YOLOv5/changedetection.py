# Ultralytics 🚀 AGPL-3.0 License - https://ultralytics.com/license
"""Ch08 pages 8-10: login, detect class appearances, and upload an image."""

import getpass
import math
import os
import pathlib
import time
from datetime import datetime
from threading import Lock

import cv2
import requests


class ChangeDetection:
    result_prev = []
    HOST = "http://127.0.0.1:8000"
    username = ""
    password = ""
    token = ""

    def __init__(self, names, host=None):
        self.HOST = (host or self.HOST).rstrip("/")
        self.result_prev = [0 for i in range(len(names))]
        # Enter real credentials at runtime; never save or print them in source.
        self.username = os.environ.get("YOLO_USERNAME") or input("Django username: ")
        self.password = os.environ.get("YOLO_PASSWORD") or getpass.getpass("Django password: ")
        self.token_lock = Lock()
        self.login()

    def login(self):
        res = requests.post(
            self.HOST + "/api-token-auth/",
            {"username": self.username, "password": self.password},
            timeout=(3, 10),
        )
        res.raise_for_status()
        self.token = res.json()["token"]

    def authenticated_post(self, path, *, timeout, refresh=False, **kwargs):
        def post(token):
            return requests.post(
                self.HOST + path, headers={"Authorization": "Token " + token, "Accept": "application/json"},
                timeout=timeout, **kwargs,
            )

        token = self.token
        response = post(token)
        if refresh and response.status_code == 401:
            with self.token_lock:
                if self.token == token:
                    self.login()
            response = post(self.token)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def encode_jpeg(image):
        resized = cv2.resize(image, dsize=(320, 240), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", resized)
        if not ok:
            raise OSError("Could not encode JPEG")
        return encoded.tobytes()

    @staticmethod
    def appeared(names, previous, current):
        return [names[i] for i, present in enumerate(current) if present and not previous[i]]

    def add(self, names, detected_current, save_dir, image):
        appeared = self.appeared(names, self.result_prev, detected_current)
        self.result_prev = detected_current[:]
        if appeared:
            title = appeared[-1]
            tag = os.environ.get("STUDYROOM_POST_TAG")
            if tag:
                title = f"[{tag}] {title}"
            return self.send(save_dir, image, title=title, text=", ".join(appeared) + ", ")

    def send(self, save_dir, image, *, title, text):
        now = datetime.now()
        save_path = pathlib.Path(save_dir) / "detected" / str(now.year) / str(now.month) / str(now.day)
        pathlib.Path(save_path).mkdir(parents=True, exist_ok=True)
        full_path = save_path / f"{now:%H-%M-%S-%f}.jpg"
        full_path.write_bytes(self.encode_jpeg(image))
        with full_path.open("rb") as image_file:
            post_id = self.publish_jpeg(full_path.name, image_file, {"title": title, "text": text})
        print(f"Django post created: id={post_id}, classes={text}, image={full_path}", flush=True)
        return post_id

    def publish_jpeg(self, filename, jpeg, fields, *, timeout=(3, 10), refresh=False):
        return self.authenticated_post(
            "/api_root/Post/", data=fields, files={"image": (filename, jpeg, "image/jpeg")},
            timeout=timeout, refresh=refresh,
        )["id"]


class StablePresence:
    """Optional convenience feature: hold presence through brief missed detections."""

    def __init__(self, count, absence_seconds):
        if not math.isfinite(absence_seconds) or absence_seconds < 0:
            raise ValueError("absence_seconds must be a finite, non-negative number")
        self.absence_seconds = absence_seconds
        self.previous = [0] * count
        self.missing_since: list[float | None] = [None] * count

    def update(self, detected_current):
        current = detected_current[:]
        now = time.monotonic()
        for i, detected in enumerate(detected_current):
            if detected:
                self.missing_since[i] = None
            elif self.previous[i]:
                missing_since = self.missing_since[i]
                if missing_since is None:
                    missing_since = now
                    self.missing_since[i] = missing_since
                if now - missing_since < self.absence_seconds:
                    current[i] = 1
        self.previous = current
        return current
