"""Pexels stock footage: free, instant, no generation. Used for the cheap "stock" style."""
import random

import requests
from django.conf import settings

from studio.conf import cfg

from .base import JobStatus, ProviderError, VideoProvider, check_response


class PexelsProvider(VideoProvider):
    name = "pexels"
    stock = True
    durations = (5, 10, 15, 20)

    def is_configured(self):
        return bool(cfg.PEXELS_API_KEY)

    def cost(self, seconds):
        return 0.0

    def submit(self, prompt, seconds, query="", image=None):
        params = {"query": query or prompt[:60], "orientation": "portrait", "per_page": 15, "size": "medium"}
        data = check_response(requests.get("https://api.pexels.com/videos/search", params=params,
                                           headers={"Authorization": cfg.PEXELS_API_KEY}, timeout=30), "pexels")
        candidates = []
        for video in data.get("videos", []):
            if video.get("duration", 0) < seconds:
                continue
            files = [f for f in video.get("video_files", [])
                     if f.get("height") and f.get("width") and f["height"] > f["width"] and f["height"] >= 1280]
            if files:
                candidates.append(min(files, key=lambda f: f["height"]))
        if not candidates:
            raise ProviderError(f"pexels: no portrait clip for '{params['query']}'")
        return random.choice(candidates[:5])["link"]  # the job id *is* the download URL

    def poll(self, job_id):
        return JobStatus("done", video_url=job_id)
