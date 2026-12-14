"""Resume a truncated Subsonic response without replacing the mpv request."""
from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator

import aiohttp

from .nextcloud import NextcloudClient, NextcloudError


def bounds(response: aiohttp.ClientResponse) -> tuple[int, int, int] | None:
    if response.headers.get("Content-Encoding", "identity") != "identity":
        return None
    length = response.content_length
    if response.status == 200 and length:
        return 0, length - 1, length
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
    if response.status == 206 and match:
        start, end, size = map(int, match.groups())
        if start <= end < size and length in (None, end - start + 1):
            return start, end, size
    return None


async def chunks(client: NextcloudClient, track_id: str, remote: aiohttp.ClientResponse) -> AsyncIterator[bytes]:
    span = bounds(remote)
    tag = remote.headers.get("ETag")
    start, end, size = span or (0, 0, 0)
    retries = 0
    try:
        while True:
            try:
                async for data in remote.content.iter_chunked(65536):
                    start += len(data)
                    yield data
                if not span or start == end + 1:
                    return
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                if not span:
                    raise ConnectionError("Обрыв потока без диапазона") from None
                if start == end + 1:
                    return
            remote.release()
            while retries < 3:
                retries += 1
                await asyncio.sleep(0.3 * 2 ** (retries - 1))
                try:
                    remote = await client.open_stream(track_id, f"bytes={start}-{end}")
                except NextcloudError:
                    continue
                if (remote.status != 206 or bounds(remote) != (start, end, size)
                        or (tag and remote.headers.get("ETag") != tag)):
                    raise ConnectionError("Источник изменил файл или диапазон")
                break
            else:
                raise ConnectionError("Повторные попытки исчерпаны")
    finally:
        remote.release()
