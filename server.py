import asyncio, json, os, urllib.parse
from aiohttp import web, ClientSession

UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept": "*/*", "Referer": "https://jiosaavn.com"}

async def handle_health(req):
    return web.Response(text="XiaoZhi Official Saavn Player Running!")

async def find_audio(query):
    q = urllib.parse.quote(query)
    official_search = "https://www.jiosaavn" + f".com/api.php?__call=autocomplete.get&_format=json&_marker=0&cc=in&includeMetaTags=1&query={q}"
    mirror1 = "https://saavn.sumit" + ".co/api/search/songs?query=" + q
    mirror2 = "https://jiosaavn-api-privatecvc2" + ".vercel.app/search/songs?query=" + q

    async with ClientSession(headers=HEADERS) as s:
        for url in (mirror1, mirror2):
            try:
                async with s.get(url, timeout=8) as r:
                    if r.status == 200:
                        data = await r.json(content_type=None)
                        res = data.get("data", {}).get("results", [])
                        if res and res[0].get("downloadUrl"):
                            dl = res[0]["downloadUrl"]
                            return res[0].get("name", query), (dl[1]["url"] if len(dl) > 1 else dl[0]["url"])
            except Exception as e:
                print("Mirror err:", e, flush=True)

        try:
            async with s.get(official_search, timeout=8) as r:
                data = json.loads(await r.text())
                songs = data.get("songs", {}).get("data", [])
                if songs:
                    song_id = songs[0].get("id")
                    title = songs[0].get("title", query)
                    detail_url = "https://www.jiosaavn" + f".com/api.php?__call=song.getDetails&cc=in&_marker=0%3F_marker%3D0&_format=json&pids={song_id}"
                    async with s.get(detail_url, timeout=8) as r2:
                        d2 = json.loads(await r2.text())
                        sdata = d2.get(song_id, {})
                        media_url = sdata.get("media_preview_url", "")
                        if media_url:
                            full_url = media_url.replace("https://saavncdn.com", "https://saavncdn.com").replace("_96_p.mp4", "_96.mp4")
                            return title, full_url
        except Exception as e:
            print("Official API err:", e, flush=True)
    return None, None

async def stream_via_aiohttp(req, audio_url):
    resp = web.StreamResponse(status=200, headers={"Content-Type": "audio/ogg"})
    await resp.prepare(req)
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-i", "pipe:0", "-acodec", "libopus", "-ar", "16000", "-ac", "1",
        "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )

    async def feed_input():
        try:
            async with ClientSession(headers=HEADERS) as s:
                async with s.get(audio_url, timeout=30) as r:
                    print("Audio HTTP status:", r.status, flush=True)
                    async for chunk in r.content.iter_chunked(8192):
                        if proc.stdin.is_closing():
                            break
                        proc.stdin.write(chunk)
                        await proc.stdin.drain()
        except Exception as e:
            print("Feed err:", e, flush=True)
        finally:
            if not proc.stdin.is_closing():
                proc.stdin.close()

    feeder = asyncio.create_task(feed_input())
    try:
        while True:
            out = await proc.stdout.read(4096)
            if not out:
                break
            await resp.write(out)
    except Exception:
        pass
    finally:
        feeder.cancel()
        if proc.returncode is None:
            proc.terminate()
    return resp

async def handle_play(req):
    q = req.query.get("q", "hanuman chalisa")
    print("Playing query:", q, flush=True)
    title, mp3_url = await find_audio(q)
    if not mp3_url:
        return web.Response(status=404, text="Song not found")
    print("Streaming:", title, mp3_url, flush=True)
    return await stream_via_aiohttp(req, mp3_url)

app = web.Application()
app.router.add_get("/", handle_health)
app.router.add_get("/play", handle_play)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
