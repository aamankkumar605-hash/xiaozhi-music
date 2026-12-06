import asyncio, os, urllib.parse
from aiohttp import web, ClientSession

async def handle_health(req):
    return web.Response(text="XiaoZhi Direct Music Player Running!")

async def find_audio(query):
    q = urllib.parse.quote(query)
    apis = [
        ("saavn", "https://saavn.sumit" + ".co/api/search/songs?query=" + q),
        ("saavn", "https://jiosaavn-api-privatecvc2" + ".vercel.app/search/songs?query=" + q),
        ("saavn", "https://saavn-api-two" + ".vercel.app/api/search/songs?query=" + q),
        ("itunes", f"https://apple.com{q}&country=IN&media=music&limit=1")
    ]
    async with ClientSession() as s:
        for kind, url in apis:
            try:
                async with s.get(url, timeout=8) as r:
                    print("Trying:", kind, r.status, flush=True)
                    if r.status != 200:
                        continue
                    data = await r.json(content_type=None)
                    if kind == "saavn":
                        res = data.get("data", {}).get("results", [])
                        if res and res[0].get("downloadUrl"):
                            dl = res[0]["downloadUrl"]
                            return res[0].get("name", query), (dl[1]["url"] if len(dl) > 1 else dl[0]["url"])
                    elif kind == "itunes":
                        res = data.get("results", [])
                        if res and res[0].get("previewUrl"):
                            return res[0].get("trackName", query), res[0]["previewUrl"]
            except Exception as e:
                print("API err:", kind, e, flush=True)
    return None, None

async def stream_ffmpeg(req, audio_url):
    resp = web.StreamResponse(status=200, headers={"Content-Type": "audio/ogg"})
    await resp.prepare(req)
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
        "-i", audio_url, "-acodec", "libopus", "-ar", "16000", "-ac", "1",
        "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            await resp.write(chunk)
    except Exception:
        pass
    finally:
        if proc.returncode is None:
            proc.terminate()
    return resp

async def handle_play(req):
    q = req.query.get("q", "hanuman chalisa")
    print("Playing query:", q, flush=True)
    title, mp3_url = await find_audio(q)
    if not mp3_url:
        print("No audio found for:", q, flush=True)
        return web.Response(status=404, text="Song not found")
    print("Streaming:", title, flush=True)
    return await stream_ffmpeg(req, mp3_url)

app = web.Application()
app.router.add_get("/", handle_health)
app.router.add_get("/play", handle_play)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
