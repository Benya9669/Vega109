"""One explicit query, no background contacts or untrusted URLs in UI results."""
from __future__ import annotations

import asyncio
import json
import re
import time

import aiohttp

from . import __version__
from .inputs import PublicResolver, station

HOST = "https://de1.api.radio-browser.info/json/stations/search"
MAX_RESPONSE = 512 * 1024


def search_params(request: dict) -> dict:
    query = request.get("query", "")
    field = request.get("field", "name")
    if (field not in ("name", "tag") or not isinstance(query, str)
            or not 2 <= len(query.strip()) <= 64 or not query.isprintable()):
        raise ValueError("Укажите название или жанр от 2 до 64 символов")
    return {field:query.strip(), "limit":"40", "hidebroken":"true",
            "order":"clickcount", "reverse":"true"}


def parse_stations(rows: list) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError("Ожидался список станций")
    entries, seen = [], set()
    for row in rows[:40]:
        if not isinstance(row, dict) or row.get("hls") not in (0,False,"0"):
            continue
        codec = row.get("codec")
        if codec not in ("MP3","AAC","AAC+","OGG","OGG VORBIS","VORBIS","OPUS"):
            continue
        try:
            item = station(row.get("name"),row.get("url_resolved") or row.get("url"))
        except (ValueError,TypeError,UnicodeError):
            continue
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        info = [codec]
        rate, country = row.get("bitrate"), row.get("countrycode")
        if type(rate) is int and 0 < rate <= 10000:
            info.append(f"{rate} кбит/с")
        if isinstance(country,str) and re.fullmatch("[A-Z]{2}",country):
            info.append(country)
        entries.append({**item,"details":" · ".join(info)})
        if len(entries)==15:
            break
    return entries


async def fetch(params: dict) -> list:
    timeout = aiohttp.ClientTimeout(total=7)
    connector = aiohttp.TCPConnector(resolver=PublicResolver())
    async with aiohttp.ClientSession(connector=connector, timeout=timeout, auto_decompress=False,
            headers={"Accept-Encoding":"identity", "User-Agent":f"Vega-109/{__version__}"}) as client:
        async with client.get(HOST,params=params,allow_redirects=False) as response:
            if response.status != 200:
                raise OSError("Radio Browser unavailable")
            data = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                if len(data)+len(chunk)>MAX_RESPONSE:
                    raise ValueError("Response too large")
                data.extend(chunk)
            return json.loads(data)


class Directory:
    def __init__(self) -> None:
        self.results = {}
        self.lock = asyncio.Lock()

    async def search(self, request: dict, saved: list) -> dict:
        params = search_params(request)
        if self.lock.locked():
            raise ValueError("Дождитесь окончания поиска")
        async with self.lock:
            try:
                entries = parse_stations(await fetch(params))
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError, RecursionError):
                raise ValueError("Каталог Radio Browser недоступен. Попробуйте позже.") from None
        now = time.monotonic()
        # Multiple remotes can pick a result for ten minutes, within a bounded cache.
        self.results = {k:v for k,v in list(self.results.items())[-105:] if v[0] > now}
        urls = {item["url"] for item in saved}
        items = []
        for entry in entries:
            self.results[entry["id"]] = (now+600,entry)
            items.append({"id":entry["id"], "name":entry["name"], "details":entry["details"],
                          "saved":entry["url"] in urls})
        return {"items":items}

    def pick(self, key: str) -> dict:
        hit = self.results.get(key) if isinstance(key,str) else None
        if not hit or hit[0]<=time.monotonic():
            raise ValueError("Повторите поиск станции")
        return {"name":hit[1]["name"],"url":hit[1]["url"]}
