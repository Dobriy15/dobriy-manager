import json
from urllib.parse import parse_qs

import httpx

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
{entries}
</feed>"""
ENTRY = "<entry><yt:videoId>{id}</yt:videoId><published>2026-12-30T10:00:00+00:00</published></entry>"


class FakePlatforms:
    def __init__(self):
        self.twitch_live = {}
        self.kick_live = {}
        self.youtube_feed = ["old1", "old2"]
        self.youtube_videos = {}
        self.subscribers = set()
        self.device_polls = 0
        self.requests = []
        self.archive_created = "2026-12-30T10:00:00Z"
        self.segments = []
        self.clips = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.requests.append((request.method, url.host, url.path))
        query = parse_qs(url.query.decode())
        form = parse_qs(request.content.decode()) if request.method == "POST" else {}
        if url.host == "id.twitch.tv" and url.path == "/oauth2/device":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev",
                    "user_code": "ABCD1234",
                    "verification_uri": "https://www.twitch.tv/activate?public=true&device-code=ABCD1234",
                    "expires_in": 60,
                    "interval": 1,
                },
            )
        if url.host == "id.twitch.tv" and url.path == "/oauth2/token":
            grant = form.get("grant_type", [""])[0]
            if grant == "client_credentials":
                return httpx.Response(200, json={"access_token": "app", "expires_in": 5000000})
            if grant.endswith("device_code"):
                self.device_polls += 1
                if self.device_polls == 1:
                    return httpx.Response(400, json={"status": 400, "message": "authorization_pending"})
                return httpx.Response(200, json={"access_token": "viewer", "refresh_token": "r1", "expires_in": 14000})
            if grant == "refresh_token":
                return httpx.Response(200, json={"access_token": "viewer2", "refresh_token": "r2", "expires_in": 14000})
        if url.host == "api.twitch.tv":
            path = url.path.removeprefix("/helix/")
            auth = request.headers.get("Authorization", "")
            if path == "users":
                if "login" in query:
                    login = query["login"][0]
                    data = [] if login == "missing" else [{"id": f"tw-{login}", "login": login}]
                    return httpx.Response(200, json={"data": data})
                return httpx.Response(200, json={"data": [{"id": "viewer-id", "login": "viewer"}]})
            if path == "streams":
                data = [
                    {"type": "live", "user_id": uid, "id": f"s-{uid}", "title": info["title"], "game_name": "Chess",
                     "viewer_count": info["viewers"], "started_at": "2026-12-30T10:00:00Z",
                     "thumbnail_url": "https://static-cdn.jtvnw.net/x-{width}x{height}.jpg"}
                    for uid, info in self.twitch_live.items() if uid in query.get("user_id", [])
                ]  # fmt: skip
                return httpx.Response(200, json={"data": data})
            if path == "videos":
                return httpx.Response(
                    200,
                    json={"data": [{"id": "v1", "title": "VOD", "url": "https://www.twitch.tv/videos/1",
                                    "created_at": self.archive_created}]},
                )  # fmt: skip
            if path == "clips":
                return httpx.Response(200, json={"data": self.clips})
            if path == "schedule":
                return httpx.Response(200, json={"data": {"segments": self.segments}})
            if path == "subscriptions/user":
                assert auth.startswith("Bearer viewer")
                if query["user_id"][0] in self.subscribers:
                    return httpx.Response(200, json={"data": [{"tier": "1000"}]})
                return httpx.Response(404, json={"message": "not subscribed"})
        if url.host == "id.kick.com":
            return httpx.Response(200, json={"access_token": "kick", "expires_in": 3600})
        if url.host == "api.kick.com" and url.path == "/public/v1/channels":
            data = []
            for slug in query.get("slug", []):
                if slug == "missing":
                    continue
                live = self.kick_live.get(slug)
                data.append(
                    {"slug": slug, "broadcaster_user_id": 77, "stream_title": live["title"] if live else "",
                     "category": {"name": "IRL"},
                     "stream": {"is_live": bool(live), "viewer_count": live["viewers"] if live else 0,
                                "start_time": "2026-12-30T10:00:00Z" if live else None}}
                )  # fmt: skip
            return httpx.Response(200, json={"data": data})
        if url.host == "www.googleapis.com" and url.path == "/youtube/v3/channels":
            handle = query.get("forHandle", [""])[0]
            if handle == "@missing":
                return httpx.Response(200, json={"items": []})
            return httpx.Response(200, json={"items": [{"id": "UC" + "a" * 22, "snippet": {"title": "Tube"}}]})
        if url.host == "www.youtube.com" and url.path == "/feeds/videos.xml":
            body = FEED.format(entries="".join(ENTRY.format(id=video) for video in self.youtube_feed))
            return httpx.Response(200, content=body.encode())
        if url.host == "www.googleapis.com" and url.path == "/youtube/v3/videos":
            ids = query["id"][0].split(",")
            items = [self.youtube_videos[video] for video in ids if video in self.youtube_videos]
            return httpx.Response(200, json={"items": items})
        return httpx.Response(404, content=json.dumps({"url": str(url)}).encode())


def youtube_video(video_id: str, state: str = "none", live: bool = False) -> dict:
    item = {
        "id": video_id,
        "snippet": {
            "title": f"Video {video_id}",
            "publishedAt": "2026-12-30T10:00:00Z",
            "liveBroadcastContent": state,
            "thumbnails": {"high": {"url": f"https://i.ytimg.com/{video_id}.jpg"}},
        },
    }
    if live:
        item["liveStreamingDetails"] = {"actualStartTime": "2026-12-30T10:00:00Z", "concurrentViewers": "321"}
    return item


RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Example News</title>
{items}
</channel></rss>"""
ITEM = "<item><guid>{guid}</guid><title>{title}</title><link>https://news.example.com/{guid}</link>\
<description>&lt;p&gt;{body}&lt;/p&gt;</description></item>"


class NewsFeed:
    def __init__(self):
        self.items = [("a2", "Second story", "More text"), ("a1", "First story", "Some text")]
        self.fail = False

    async def resolve(self, host: str, port: int) -> bool:
        return host != "internal.example"

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://news.example.com/feed"})
        if self.fail or request.url.path != "/feed":
            return httpx.Response(500)
        items = "".join(ITEM.format(guid=g, title=title, body=body) for g, title, body in self.items)
        return httpx.Response(200, content=RSS.format(items=items).encode())
