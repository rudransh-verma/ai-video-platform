"""Kling AI official API (JWT signed with access key + secret key)."""
import time

import jwt
import requests
from django.conf import settings

from studio.conf import cfg

from .base import JobStatus, ProviderError, VideoProvider, check_response


class KlingProvider(VideoProvider):
    name = "kling"
    durations = (5, 10)

    def is_configured(self):
        return bool(cfg.KLING_ACCESS_KEY and cfg.KLING_SECRET_KEY)

    def _headers(self):
        now = int(time.time())
        token = jwt.encode({"iss": cfg.KLING_ACCESS_KEY, "exp": now + 1800, "nbf": now - 5},
                           cfg.KLING_SECRET_KEY, algorithm="HS256", headers={"alg": "HS256", "typ": "JWT"})
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def submit(self, prompt, seconds, query=""):
        body = {"model_name": cfg.KLING_MODEL, "prompt": prompt[:2500], "aspect_ratio": "9:16",
                "duration": str(self.pick_duration(seconds)), "mode": "std"}
        data = check_response(requests.post(f"{settings.KLING_BASE_URL}/v1/videos/text2video", json=body,
                                            headers=self._headers(), timeout=60), "kling")
        if data.get("code") != 0:
            raise ProviderError(f"kling: {data.get('message')}")
        return data["data"]["task_id"]

    def poll(self, job_id):
        data = check_response(requests.get(f"{settings.KLING_BASE_URL}/v1/videos/text2video/{job_id}",
                                           headers=self._headers(), timeout=60), "kling")
        task = data.get("data") or {}
        status = task.get("task_status")
        if status == "succeed":
            return JobStatus("done", video_url=task["task_result"]["videos"][0]["url"])
        if status == "failed":
            return JobStatus("failed", error=task.get("task_status_msg") or "failed")
        return JobStatus("pending")
