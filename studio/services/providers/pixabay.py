"""Pixabay stock videos: free API key, no attribution required. Most clips are landscape; they are
centre-cropped to 9:16 during assembly. Vertical clips are preferred when the search has them."""
import random

import requests

from studio.conf import cfg

from .base import JobStatus, ProviderError, VideoProvider, check_response

URL = "https://pixabay.com/api/videos/"


class PixabayProvider(VideoProvider):
    name = "pixabay"
    durations = (5, 10, 15, 20)
    stock = True

    def is_configured(self):
        return bool(cfg.PIXABAY_API_KEY)

    def cost(self, seconds):
        return 0.0

    def _search(self, query):
        params = {"key": cfg.PIXABAY_API_KEY, "q": query[:100], "video_type": "film", "safesearch": "true",
                  "per_page": 30, "order": "popular"}
        return check_response(requests.get(URL, params=params, timeout=30), "pixabay").get("hits", [])

    def submit(self, prompt, seconds, query="", image=None):
        query = query or " ".join(prompt.split()[:4])
        hits = self._search(query)
        if not hits and len(query.split()) > 1:  # broaden: drop the last word
            hits = self._search(" ".join(query.split()[:-1]))
        vertical, landscape = [], []
        for hit in hits:
            if hit.get("duration", 0) < seconds:
                continue
            renditions = [r for r in (hit.get("videos") or {}).values() if r.get("url") and r.get("height")]
            if not renditions:
                continue
            tall = [r for r in renditions if r["height"] > r["width"] and r["height"] >= 1280]
            if tall:
                vertical.append(min(tall, key=lambda r: r["height"]))
                continue
            wide = [r for r in renditions if r["height"] >= 1080]
            if wide:
                landscape.append(min(wide, key=lambda r: r["height"]))
        pool = vertical[:5] or landscape[:5]
        if not pool:
            raise ProviderError(f"pixabay: no usable clip for '{query}'")
        return random.choice(pool)["url"]  # the job id is the download URL

    def poll(self, job_id):
        return JobStatus("done", video_url=job_id)
