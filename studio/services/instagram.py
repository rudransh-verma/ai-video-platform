"""Publish a Reel through the Instagram Graph API (Instagram Business or Creator account)."""
import time

import requests
from django.conf import settings

from studio.conf import cfg


class InstagramError(Exception):
    pass


def _graph(method, path, **params):
    url = f"https://graph.facebook.com/{cfg.GRAPH_API_VERSION}/{path}"
    params["access_token"] = cfg.INSTAGRAM_ACCESS_TOKEN
    resp = requests.request(method, url, data=params if method == "POST" else None,
                            params=params if method == "GET" else None, timeout=60)
    data = resp.json()
    if resp.status_code >= 400 or "error" in data:
        raise InstagramError(f"Graph API {path}: {data.get('error', data)}")
    return data


def create_container(video_url: str, caption: str) -> str:
    data = _graph("POST", f"{cfg.INSTAGRAM_USER_ID}/media", media_type="REELS", video_url=video_url,
                  caption=caption, share_to_feed="true")
    return data["id"]


def wait_until_ready(container_id: str, timeout: int = 600, interval: int = 10):
    deadline = time.monotonic() + timeout
    while True:
        data = _graph("GET", container_id, fields="status_code,status")
        code = data.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise InstagramError(f"Container {container_id} {code}: {data.get('status')}")
        if time.monotonic() > deadline:
            raise InstagramError(f"Container {container_id} still {code} after {timeout}s")
        time.sleep(interval)


def publish(container_id: str) -> str:
    return _graph("POST", f"{cfg.INSTAGRAM_USER_ID}/media_publish", creation_id=container_id)["id"]


def permalink(media_id: str) -> str:
    try:
        return _graph("GET", media_id, fields="permalink").get("permalink", "")
    except InstagramError:
        return ""


def post_reel(video_url: str, caption: str, container_id: str = "", poll_interval: int = 10) -> dict:
    """Full flow. Pass an existing container_id to resume after a crash."""
    if cfg.INSTAGRAM_DRY_RUN:
        return {"container_id": "dry-run", "media_id": "dry-run", "permalink": ""}
    container_id = container_id or create_container(video_url, caption)
    wait_until_ready(container_id, interval=poll_interval)
    media_id = publish(container_id)
    return {"container_id": container_id, "media_id": media_id, "permalink": permalink(media_id)}
