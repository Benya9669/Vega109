from __future__ import annotations

import asyncio
import base64
import json
import secrets
from html import escape

from aiohttp import web
from aiohttp.test_utils import TestServer, TestClient
import pytest
from yarl import URL

from vega import webdav
from vega.app import AppConfig, VegaApp
from vega.model import Track
from vega.web import create_app

ROOT = "https://music.example.org/dav/Музыка/"
USER = "слушатель"


def response(href: str, folder: bool = False, status: int = 200) -> str:
    kind = "<D:collection/>" if folder else ""
    return f"""<D:response><D:href>{escape(href)}</D:href>
        <D:propstat><D:prop><D:resourcetype>{kind}</D:resourcetype></D:prop>
        <D:status>HTTP/1.1 {status} OK</D:status></D:propstat></D:response>"""


def listing(*rows: str) -> bytes:
    return ('<D:multistatus xmlns:D="DAV:">'+''.join(rows)+'</D:multistatus>').encode()


def test_only_confirmed_children_and_checked_paths():
    root = URL(ROOT)
    data = listing(response(root.raw_path, True), response("folder/", True),
                   response("cover.jpg"), response(str(root)+"01%20Test.flac"),
                   response("https://elsewhere.example.org"+root.raw_path+"oops.mp3"),
                   response("/other/file.flac"), response("child/something.wav"), response("x.mp3",status=403),
                   response("%2e%2e/hop.wav"), response("%2fhidden.mp3"), response("folder%5csecret.mp3"),
                   response("//other.example.org/music/"), response("x.mp3?private=1"))
    assert webdav.entries(data, root) == {"folder":True,"cover.jpg":False,"01 Test.flac":False}
    for bad in (b"<html/>", b"<!DOCTYPE x>"+data, listing(response("file.mp3")),
                listing(response(root.raw_path)), b"\0"+data):
        with pytest.raises(webdav.DavError):
            webdav.entries(bad,root)
    for url in ("file:///x", "https://test:pass@example.org","http://example.org/a/../b", ROOT+"?key=x",
                ROOT+"#part",ROOT+"%2e%2e", ROOT+"%252e%252e", ROOT+"a%2fb"):
        with pytest.raises(webdav.DavError):
            webdav.settings({"url":url},{})


def test_keys_and_credentials_bound_to_library():
    secret = secrets.token_urlsafe(24)
    given = {"url":ROOT,"username":USER,"password":secrets.token_urlsafe(24)}
    saved = webdav.settings(given,{})
    same = webdav.settings({"url":ROOT.rstrip("/"),"username":USER},saved)
    assert same == saved
    for change in ({"username":"other"},{"url":ROOT+"other/"}):
        with pytest.raises(webdav.DavError):
            webdav.settings({**given, "password":"", **change},saved)
    client = webdav.DavLibrary(saved,secret)
    path = "Чай/Лёд + №1 #2.flac"
    key = client._id(path)
    assert client.resolve(key) == path
    assert client._url(path).path.endswith(path)
    assert client.resolve(client._id("cover.jpg"),art=True)=="cover.jpg"
    for other in (client._id("../x.flac"),client._id("cover.jpg"), client._id("file.txt"), key+"A"):
        with pytest.raises(webdav.DavError):
            client.resolve(other)
    for change in ({"username":"other"},{"url":ROOT+"other/"}):
        with pytest.raises(webdav.DavError):
            webdav.DavLibrary(webdav.settings({**given, **change},{}),secret).resolve(key)


def test_index_cursor_survives_catalog_refresh():
    async def run():
        library = webdav.DavLibrary({}, "test")
        songs = [("one.mp3", None), ("two.mp3", None)]

        async def directory(path):
            return [], list(songs)

        library._directory = directory
        index = webdav.DavCatalog(library, indexing=True)
        assert (await index.tracks(0, 1))["has_more"]
        songs.insert(0, ("new.mp3", None))
        refreshed = await library.catalog.tracks(0, 1)
        assert refreshed["items"][0]["title"] == "new"
        last = await index.tracks(1, 1)
        assert last["items"][0]["title"] == "two" and not last["has_more"]

    asyncio.run(run())


def test_remote_library_end_to_end(tmp_path):
    async def run():
        password = secrets.token_urlsafe(24)
        expected = "Basic "+base64.b64encode(f"{USER}:{password}".encode()).decode()
        calls = []
        async def handler(request):
            calls.append((request.method, request.path, request.headers.get("Range")))
            if request.headers.get("Authorization")!=expected:
                return web.Response(status=401)
            if request.path=="/redirect/":
                raise web.HTTPFound("/secret")
            if request.method=="PROPFIND":
                assert request.headers.get("Depth")=="1"
                rows = [response(request.path,True)]
                if request.path=="/Music/":
                    rows += [response("/Music/Зима/",True),response("/Music/intro.mp3")]
                else:
                    rows += [response("01%20%23%20Снег.flac"),response("cover.jpg")]
                return web.Response(status=207,body=listing(*rows))
            if request.path=="/Music/Зима/01 # Снег.flac":
                if request.headers.get("Range")=="bytes=12-":
                    return web.Response(status=206,body=b"tail",headers={"Content-Range":"bytes 12-15/16"})
                return web.Response(body=b"fLaC12345678tail")
            if request.path.endswith(".lrc"):
                return web.Response(text="[00:01.00]Снег")
            return web.Response(status=404)

        origin=web.Application()
        origin.router.add_route("*","/{tail:.*}",handler)
        config=AppConfig(str(tmp_path/"data"), str(tmp_path/"cache"),".")
        app=VegaApp(config)
        headers={"X-Vega-Request":"1"}
        api="/api/settings/webdav"
        async with TestServer(origin) as remote, TestClient(TestServer(create_app(app))) as client:
            url=str(remote.make_url("/Music/"))
            data={"url":url,"username":USER,"password":password}
            assert (await client.get("/api/webdav/browse")).status==401
            assert (await client.post(api,json=data,headers=headers)).status==401
            await client.post("/api/auth/setup",json={"password":secrets.token_urlsafe(16)},headers=headers)
            assert (await client.post(api,json=data)).status==403
            assert (await client.post(api,json=data,headers=headers)).status==200
            scope = app.scope("webdav")
            for endpoint in ("/api/state","/api/settings","/api/diagnostics"):
                result = await client.get(endpoint)
                assert result.status == 200 and password not in await result.text()
            for change in ({"password":"wrong"},{"url":str(remote.make_url("/redirect/"))}):
                r=await client.post(api,json={**data,**change},headers=headers)
                assert r.status==409 and app.scope("webdav")==scope
            assert not any(path=="/secret" for _,path,_ in calls)
            assert (await client.get("/api/webdav/browse?path=../private")).status==409
            folders=await (await client.get("/api/webdav/browse")).json()
            assert folders["dirs"]==[{"name":"Зима","path":"Зима"}]
            page=await (await client.get("/api/webdav/browse",params={"path":"Зима"})).json()
            assert page["parent"]=="" and page["breadcrumbs"]==folders["dirs"]
            song=page["tracks"][0]
            assert song["title"]=="01 # Снег" and song["source"]=="webdav"
            assert song["cover_art"].startswith("dav-art-") and url not in json.dumps(page)
            assert app.webdav.resolve(song["cover_art"][8:],art=True)=="Зима/cover.jpg"
            first=await (await client.get("/api/webdav/tracks?limit=1")).json()
            second=await (await client.get("/api/webdav/tracks?limit=1&offset=1")).json()
            assert first["has_more"] and second["items"]==[song] and not second["has_more"]
            assert (await app.webdav.lyrics(song["id"]))[0]["text"]=="Снег"
            app.index_library("webdav")
            await app._index_task
            assert len(app.collection.page((scope,),"all","",0)["items"])==2
            assert (await client.post("/api/queue/add",json={"tracks":[song]},headers=headers)).status==200
            link=await app._stream_url(Track.from_json(song))
            assert password not in link and url not in link
            path="/internal/"+link.split("/internal/")[1]
            full=await client.get(path)
            assert full.status==200 and full.content_type=="audio/flac" and await full.read()==b"fLaC12345678tail"
            part=await client.get(path,headers={"Range":"bytes=12-"})
            assert part.status==206 and await part.read()==b"tail"
            assert part.headers["Content-Range"]=="bytes 12-15/16"
            await app.state.flush()
            restored=VegaApp(config)
            assert restored.webdav.resolve(restored.player.current.id)=="Зима/01 # Снег.flac"
            await restored.state.close()
            assert (await client.post(api+"/clear",headers=headers,json={})).status==200
            assert (await client.get(path)).status==404
            assert (await client.post("/api/queue/play",json={"tracks":[song]},headers=headers)).status==409
            assert app.player.current.id==song["id"]
            assert {method for method,_,_ in calls}=={"PROPFIND","GET"}
        await app.state.close()
    asyncio.run(run())
