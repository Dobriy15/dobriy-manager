import re
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from cryptography.fernet import Fernet, InvalidToken

from dobriy.config import (
    KICK_CLIENT_ID,
    KICK_CLIENT_SECRET,
    TOKEN_KEY,
    TWITCH_CLIENT_ID,
    TWITCH_CLIENT_SECRET,
    YOUTUBE_API_KEY,
)

TWITCH_API = "https://api.twitch.tv/helix"
TWITCH_ID = "https://id.twitch.tv/oauth2"
KICK_API = "https://api.kick.com/public/v1"
KICK_ID = "https://id.kick.com/oauth/token"
YOUTUBE_API = "https://www.googleapis.com/youtube/v3"
YOUTUBE_FEED = "https://www.youtube.com/feeds/videos.xml"
TIMEOUT = 15.0
VIEWER_SCOPE = "user:read:subscriptions"

TWITCH_LOGIN = re.compile(r"^(?:https?://)?(?:www\.|m\.)?(?:twitch\.tv/)?@?([A-Za-z0-9_]{3,25})/?$")
KICK_SLUG = re.compile(r"^(?:https?://)?(?:www\.)?(?:kick\.com/)?@?([A-Za-z0-9_-]{2,40})/?$")
YOUTUBE_CHANNEL = re.compile(r"(UC[A-Za-z0-9_-]{22})")
YOUTUBE_HANDLE = re.compile(r"^(?:https?://)?(?:www\.|m\.)?(?:youtube\.com/)?@([A-Za-z0-9._-]{3,30})/?")

ATOM = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


@dataclass
class Live:
    live: bool
    stream_id: str = ""
    title: str = ""
    game: str = ""
    viewers: int = 0
    started_at: float = 0.0
    thumbnail: str = ""


@dataclass
class Video:
    video_id: str
    title: str
    url: str
    published: float
    state: str = "none"
    thumbnail: str = ""
    viewers: int = 0
    extra: dict = field(default_factory=dict)


class PlatformError(Exception):
    pass


def iso(value: str | None) -> float:
    if not value:
        return 0.0
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def parse_twitch(text: str) -> str | None:
    match = TWITCH_LOGIN.match(text.strip())
    return match.group(1).lower() if match else None


def parse_kick(text: str) -> str | None:
    match = KICK_SLUG.match(text.strip())
    return match.group(1).lower() if match else None


def parse_youtube(text: str) -> tuple[str, str] | None:
    text = text.strip()
    if match := YOUTUBE_CHANNEL.search(text):
        return "id", match.group(1)
    if match := YOUTUBE_HANDLE.match(text):
        return "handle", match.group(1)
    if text.startswith("@") and len(text) > 3:
        return "handle", text[1:]
    return None


class Vault:
    def __init__(self, key: str = TOKEN_KEY):
        self.fernet = Fernet(key.encode()) if key else None

    def seal(self, value: str) -> str:
        if not self.fernet:
            raise PlatformError("TOKEN_KEY is not set")
        return self.fernet.encrypt(value.encode()).decode()

    def open(self, value: str) -> str:
        if not self.fernet:
            raise PlatformError("TOKEN_KEY is not set")
        try:
            return self.fernet.decrypt(value.encode()).decode()
        except InvalidToken as e:
            raise PlatformError("Token cannot be decrypted") from e


class Twitch:
    def __init__(self, client_id: str = TWITCH_CLIENT_ID, secret: str = TWITCH_CLIENT_SECRET, transport=None):
        self.client_id = client_id
        self.secret = secret
        self.http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport)
        self._token = ""
        self._token_until = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.client_id and self.secret)

    async def close(self) -> None:
        await self.http.aclose()

    async def _app_token(self) -> str:
        if self._token and time.time() < self._token_until - 300:
            return self._token
        response = await self.http.post(
            f"{TWITCH_ID}/token",
            data={"client_id": self.client_id, "client_secret": self.secret, "grant_type": "client_credentials"},
        )
        if response.status_code != 200:
            raise PlatformError(f"Twitch token: {response.status_code}")
        body = response.json()
        self._token, self._token_until = body["access_token"], time.time() + int(body.get("expires_in", 3600))
        return self._token

    async def _get(self, path: str, params, token: str | None = None) -> httpx.Response:
        bearer = token or await self._app_token()
        response = await self.http.get(
            f"{TWITCH_API}/{path}",
            params=params,
            headers={"Client-Id": self.client_id, "Authorization": f"Bearer {bearer}"},
        )
        if response.status_code == 401 and token is None:
            self._token = ""
            bearer = await self._app_token()
            response = await self.http.get(
                f"{TWITCH_API}/{path}",
                params=params,
                headers={"Client-Id": self.client_id, "Authorization": f"Bearer {bearer}"},
            )
        return response

    async def user(self, login: str) -> dict | None:
        response = await self._get("users", {"login": login})
        if response.status_code != 200:
            raise PlatformError(f"Twitch users: {response.status_code}")
        data = response.json().get("data", [])
        return data[0] if data else None

    async def streams(self, user_ids: list[str]) -> dict[str, Live]:
        result: dict[str, Live] = {}
        for start in range(0, len(user_ids), 100):
            chunk = user_ids[start : start + 100]
            response = await self._get("streams", [("user_id", uid) for uid in chunk] + [("first", "100")])
            if response.status_code != 200:
                raise PlatformError(f"Twitch streams: {response.status_code}")
            for item in response.json().get("data", []):
                result[item["user_id"]] = Live(
                    live=item.get("type", "live") == "live",
                    stream_id=item.get("id", ""),
                    title=item.get("title", ""),
                    game=item.get("game_name", ""),
                    viewers=int(item.get("viewer_count", 0)),
                    started_at=iso(item.get("started_at")),
                    thumbnail=item.get("thumbnail_url", "").replace("{width}", "1280").replace("{height}", "720"),
                )
        return result

    async def latest_archive(self, user_id: str) -> Video | None:
        response = await self._get("videos", {"user_id": user_id, "type": "archive", "first": "1"})
        if response.status_code != 200:
            return None
        data = response.json().get("data", [])
        if not data:
            return None
        item = data[0]
        return Video(item["id"], item.get("title", ""), item.get("url", ""), iso(item.get("created_at")))

    async def clips(self, user_id: str, since: float, limit: int = 5) -> list[Video]:
        started = datetime.fromtimestamp(since, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        response = await self._get("clips", {"broadcaster_id": user_id, "started_at": started, "first": "20"})
        if response.status_code != 200:
            return []
        items = sorted(response.json().get("data", []), key=lambda item: item.get("view_count", 0), reverse=True)
        return [
            Video(
                item["id"],
                item.get("title", ""),
                item.get("url", ""),
                iso(item.get("created_at")),
                viewers=int(item.get("view_count", 0)),
                extra={"creator": item.get("creator_name", "")},
            )
            for item in items[:limit]
        ]

    async def schedule(self, user_id: str) -> list[dict]:
        response = await self._get("schedule", {"broadcaster_id": user_id, "first": "25"})
        if response.status_code != 200:
            return []
        segments = (response.json().get("data") or {}).get("segments") or []
        return [
            {
                "start": iso(item.get("start_time")),
                "title": item.get("title") or "",
                "game": (item.get("category") or {}).get("name", ""),
            }
            for item in segments
            if not item.get("canceled_until")
        ]

    async def start_device(self) -> dict:
        response = await self.http.post(
            f"{TWITCH_ID}/device", data={"client_id": self.client_id, "scopes": VIEWER_SCOPE}
        )
        if response.status_code != 200:
            raise PlatformError(f"Twitch device: {response.status_code}")
        return response.json()

    async def poll_device(self, device_code: str) -> dict | None:
        data = {
            "client_id": self.client_id,
            "scopes": VIEWER_SCOPE,
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }
        if self.secret:
            data["client_secret"] = self.secret
        response = await self.http.post(f"{TWITCH_ID}/token", data=data)
        if response.status_code == 200:
            return response.json()
        message = str(response.json().get("message", "")) if response.content else ""
        if "pending" in message:
            return None
        raise PlatformError(message or f"Twitch device token: {response.status_code}")

    async def refresh(self, refresh_token: str) -> dict:
        data = {"client_id": self.client_id, "grant_type": "refresh_token", "refresh_token": refresh_token}
        if self.secret:
            data["client_secret"] = self.secret
        response = await self.http.post(f"{TWITCH_ID}/token", data=data)
        if response.status_code != 200:
            raise PlatformError(f"Twitch refresh: {response.status_code}")
        return response.json()

    async def me(self, token: str) -> dict:
        response = await self._get("users", {}, token=token)
        if response.status_code != 200:
            raise PlatformError(f"Twitch me: {response.status_code}")
        return response.json()["data"][0]

    async def is_subscribed(self, token: str, broadcaster_id: str, user_id: str) -> bool:
        response = await self._get(
            "subscriptions/user", {"broadcaster_id": broadcaster_id, "user_id": user_id}, token=token
        )
        if response.status_code == 200:
            return bool(response.json().get("data"))
        if response.status_code == 404:
            return False
        raise PlatformError(f"Twitch subscription check: {response.status_code}")


class Kick:
    def __init__(self, client_id: str = KICK_CLIENT_ID, secret: str = KICK_CLIENT_SECRET, transport=None):
        self.client_id = client_id
        self.secret = secret
        self.http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport)
        self._token = ""
        self._token_until = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.client_id and self.secret)

    async def close(self) -> None:
        await self.http.aclose()

    async def _app_token(self) -> str:
        if self._token and time.time() < self._token_until - 300:
            return self._token
        response = await self.http.post(
            KICK_ID,
            data={"client_id": self.client_id, "client_secret": self.secret, "grant_type": "client_credentials"},
        )
        if response.status_code != 200:
            raise PlatformError(f"Kick token: {response.status_code}")
        body = response.json()
        self._token, self._token_until = body["access_token"], time.time() + int(body.get("expires_in", 3600))
        return self._token

    async def channels(self, slugs: list[str]) -> dict[str, dict]:
        result: dict[str, dict] = {}
        for start in range(0, len(slugs), 50):
            chunk = slugs[start : start + 50]
            token = await self._app_token()
            response = await self.http.get(
                f"{KICK_API}/channels",
                params=[("slug", slug) for slug in chunk],
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code == 401:
                self._token = ""
            if response.status_code != 200:
                raise PlatformError(f"Kick channels: {response.status_code}")
            for item in response.json().get("data", []):
                result[str(item.get("slug", "")).lower()] = item
        return result

    async def live(self, slugs: list[str]) -> dict[str, Live]:
        result = {}
        for slug, item in (await self.channels(slugs)).items():
            stream = item.get("stream") or {}
            result[slug] = Live(
                live=bool(stream.get("is_live")),
                stream_id=str(stream.get("start_time") or ""),
                title=item.get("stream_title") or "",
                game=(item.get("category") or {}).get("name", ""),
                viewers=int(stream.get("viewer_count") or 0),
                started_at=iso(stream.get("start_time")) if stream.get("start_time") else 0.0,
                thumbnail=stream.get("thumbnail") or "",
            )
        return result


class YouTube:
    def __init__(self, api_key: str = YOUTUBE_API_KEY, transport=None):
        self.api_key = api_key
        self.http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport, follow_redirects=True)

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def close(self) -> None:
        await self.http.aclose()

    async def channel(self, kind: str, value: str) -> dict | None:
        params = {"part": "snippet", "key": self.api_key}
        params["id" if kind == "id" else "forHandle"] = value if kind == "id" else f"@{value}"
        response = await self.http.get(f"{YOUTUBE_API}/channels", params=params)
        if response.status_code != 200:
            raise PlatformError(f"YouTube channels: {response.status_code}")
        items = response.json().get("items", [])
        if not items:
            return None
        return {"id": items[0]["id"], "title": items[0]["snippet"].get("title", ""), "handle": value}

    async def feed(self, channel_id: str) -> list[tuple[str, float]]:
        response = await self.http.get(YOUTUBE_FEED, params={"channel_id": channel_id})
        if response.status_code != 200:
            raise PlatformError(f"YouTube feed: {response.status_code}")
        root = ElementTree.fromstring(response.content)
        result = []
        for entry in root.findall("atom:entry", ATOM):
            video_id = entry.findtext("yt:videoId", default="", namespaces=ATOM)
            published = entry.findtext("atom:published", default="", namespaces=ATOM)
            if video_id:
                result.append((video_id, iso(published)))
        return result

    async def videos(self, ids: list[str]) -> dict[str, Video]:
        result: dict[str, Video] = {}
        for start in range(0, len(ids), 50):
            chunk = ids[start : start + 50]
            response = await self.http.get(
                f"{YOUTUBE_API}/videos",
                params={"part": "snippet,liveStreamingDetails", "id": ",".join(chunk), "key": self.api_key},
            )
            if response.status_code != 200:
                raise PlatformError(f"YouTube videos: {response.status_code}")
            for item in response.json().get("items", []):
                snippet = item.get("snippet", {})
                details = item.get("liveStreamingDetails", {})
                thumbs = snippet.get("thumbnails", {})
                thumb = (thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium") or {}).get("url", "")
                result[item["id"]] = Video(
                    item["id"],
                    snippet.get("title", ""),
                    f"https://www.youtube.com/watch?v={item['id']}",
                    iso(snippet.get("publishedAt")),
                    state=snippet.get("liveBroadcastContent", "none"),
                    thumbnail=thumb,
                    viewers=int(details.get("concurrentViewers") or 0),
                    extra={
                        "started": iso(details.get("actualStartTime")),
                        "ended": iso(details.get("actualEndTime")),
                        "was_live": bool(details),
                    },
                )
        return result


@dataclass
class Clients:
    twitch: Twitch
    kick: Kick
    youtube: YouTube

    async def close(self) -> None:
        for client in (self.twitch, self.kick, self.youtube):
            await client.close()
