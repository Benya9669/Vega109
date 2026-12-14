from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import asynccontextmanager

import pytest
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL as ParsedURL

from vega import podcasts
from vega.app import AppConfig, VegaApp
from vega.model import Track
from vega.web import create_app

URL = "https://audio.example.org/rss?private=original"
RSS = """<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
<title>Проверка &amp; звук</title><itunes:image href="/covers/a.png"/>
<item><title>Передача 1</title><guid>fixed</guid><itunes:duration>1:02:03</itunes:duration>
<enclosure url="ep.mp3?private=first" type="audio/mpeg"/></item>
<item><title>Повтор</title><guid>fixed</guid><enclosure url="repeat.mp3"/></item>
<item><title>Передача 2</title><itunes:duration>19:09</itunes:duration>
<enclosure url="https://example.net/stream" type="audio/mp4"/></item>
<item><enclosure url="http://127.0.0.1/x.mp3"/></item>
<item><enclosure url="file:///episode.mp3"/></item>
<item><enclosure url="list.m3u" type="audio/x-mpegurl"/></item>
</channel></rss>""".encode()


def test_rss_parsing_and_limits():
    title, art, entries = podcasts.parse_feed(RSS, URL, "one")
    assert title == "Проверка & звук" and art == "https://audio.example.org/covers/a.png"
    assert len(entries) == 2 and entries[0][3].endswith("/ep.mp3?private=first")
    assert entries[0][4:6] == (3723, "mp3") and entries[1][4:6] == (1149, "m4a")
    assert podcasts.parse_feed(RSS, URL, "two")[2][0][0] != entries[0][0]
    for malformed in (b"<!DOCTYPE rss>"+RSS, b"\0"+RSS, b"<rss/>", RSS[:40], b" "* (podcasts.RSS_LIMIT+1)):
        with pytest.raises(ValueError):
            podcasts.parse_feed(malformed, URL, "one")
    assert not podcasts.audio_prefix(b"#EXTM3U\n")
    assert not podcasts.audio_prefix(b"<!DOCTYPE html>")


def test_refresh_window_and_queue_links(tmp_path, monkeypatch):
    async def run():
        library = podcasts.Podcasts(tmp_path/"podcasts.sqlite3")
        responses = [RSS, RSS.replace(b"first", b"second"), b"broken"]
        async def sample(url):
            assert url == URL
            return responses.pop(0), url
        monkeypatch.setattr(podcasts, "fetch", sample)
        for url in ("http://localhost/rss","http://192.168.0.3/test","https://user@domain.org/private",None):
            with pytest.raises(ValueError):
                await library.change("subscribe", {"url":url})
        key = await library.change("subscribe", {"url":URL})
        before = library.page(key,0)
        first = before["tracks"][0]["id"]
        await library.change("refresh", {"id":key})
        assert library.page(key,0)==before and library._episode(first)[0].endswith("private=second")
        with pytest.raises(ValueError):
            await library.change("refresh", {"id":key})
        assert library.page(key,0)==before
        many = "".join(f'<item><enclosure url="{i}.mp3"/></item>' for i in range(55))
        body = f"<rss><channel><title>New</title>{many}</channel></rss>".encode()
        library._store(key,URL,podcasts.parse_feed(body,URL,key))
        assert library.page(key,0)["more"] and len(library.page(key,50)["tracks"])==7
        assert library._episode(first)[0].endswith("private=second")
        await library.change("remove", {"id":key})
        assert library.page("",0)=={"feeds":[]}
        with pytest.raises(ValueError):
            await library.stream_path(first)
    asyncio.run(run())


def test_api_subscribe_queue_seek_and_private_audio(tmp_path, monkeypatch):
    async def run():
        config = AppConfig(str(tmp_path/"state"), str(tmp_path/"cache"), ".")
        app = VegaApp(config)
        headers = {"X-Vega-Request":"1"}
        data = {"action":"subscribe","url":URL}

        async def sample(url):
            return RSS, url
        monkeypatch.setattr(podcasts, "fetch", sample)
        async with TestClient(TestServer(create_app(app))) as client:
            assert (await client.get("/api/podcasts")).status == 401
            assert (await client.post("/api/podcasts",json=data,headers=headers)).status == 401
            await client.post("/api/auth/setup",json={"password":secrets.token_urlsafe(16)},headers=headers)
            assert (await client.post("/api/podcasts",json=data)).status == 403
            result = await client.post("/api/podcasts",json=data,headers=headers)
            page = await result.json()
            track = page["tracks"][0]
            assert track["source"] == "podcast" and track["resume"]==0
            assert "private" not in json.dumps(page)
            assert track["cover_art"] == "podcast-art-"+page["id"]
            queued = await client.post("/api/queue/add",json={"tracks":[track]},headers=headers)
            assert queued.status==200
            assert "private" not in json.dumps(app.snapshot())
            await app.player.seek(61)
            result=await client.get("/api/podcasts?id="+page["id"])
            assert (await result.json())["tracks"][0]["resume"] == 61
            link = await app._stream_url(Track.from_json(track))
            assert link.startswith("http://127.0.0.1:") and "private" not in link
            path = "/internal/"+link.split("/internal/")[1]
            assert (await client.get("/internal/podcast/unknown")).status==404
            @asynccontextmanager
            async def audio(url,byte_range):
                assert url.endswith("private=first") and byte_range=="bytes=8-"
                class File:
                    content_type="audio/mpeg"
                    status=206
                    headers={"Content-Length":"4","Content-Range":"bytes 8-11/12","Location":URL}
                    @property
                    def content(self):
                        return self
                    async def iter_chunked(self, size):
                        yield b"tail"
                yield File()
            monkeypatch.setattr(podcasts, "remote", audio)
            response = await client.get(path,headers={"Range":"bytes=8-"})
            assert response.status==206 and await response.read()==b"tail"
            assert response.headers["Content-Range"]=="bytes 8-11/12" and "Location" not in response.headers
        await app.state.close()
        restored = VegaApp(config)
        assert restored.player.current.id == track["id"] and restored.player.position == 61
        assert restored.podcasts.page("",0)["feeds"][0]["total"] == 2
        await restored.state.close()
    asyncio.run(run())


def test_redirect_policy_and_range_syntax(monkeypatch):
    async def run():
        for destination in ("http://127.0.0.1/x", "https://speaker.local/x",
                            "file:///x", "http://audio.example.org/not-secure"):
            visited = []
            class Redirect:
                status = 302
                url = ParsedURL(URL)
                headers = {"Location":destination}

            @asynccontextmanager
            async def get(self, url, **kwargs):
                visited.append(url)
                assert not kwargs["allow_redirects"]
                yield Redirect()

            monkeypatch.setattr(podcasts.aiohttp.ClientSession, "get", get)
            with pytest.raises(ValueError):
                async with podcasts.remote(URL):
                    pytest.fail("redirect followed")
            assert visited == [URL]
        with pytest.raises(ValueError):
            async with podcasts.remote(URL, "bytes=0-4,9-20"):
                pytest.fail("multipart range accepted")
    asyncio.run(run())
