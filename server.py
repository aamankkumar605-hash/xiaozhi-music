import asyncio, json, os, urllib.parse
from aiohttp import web, ClientSession
import websockets

MCP_ENDPOINT = os.environ.get("MCP_ENDPOINT", "")

async def handle_health(req):
    return web.Response(text="XiaoZhi Direct Music Player Running!")

async def search_saavn(query):
    q = urllib.parse.quote(query)
    u1 = "https://saavn.sumit" + ".co/api/search/songs?query=" + q
    u2 = "https://jiosaavn-api-privatecvc2" + ".vercel.app/search/songs?query=" + q
    async with ClientSession() as s:
        for api in (u1, u2):
            try:
                async with s.get(api, timeout=8) as r:
                    if r.status == 200:
                        res = (await r.json()).get("data", {}).get("results", [])
                        if res and res[0].get("downloadUrl"):
                            dl = res[0]["downloadUrl"]
                            return res[0].get("name", query), (dl[1]["url"] if len(dl) > 1 else dl[0]["url"])
            except Exception as e:
                print("Saavn err:", e, flush=True)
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
    title, mp3_url = await search_saavn(q)
    if not mp3_url:
        return web.Response(status=404, text="Song not found")
    print("Streaming:", title, flush=True)
    return await stream_ffmpeg(req, mp3_url)

async def handle_stream(req):
    audio_url = req.query.get("url", "")
    if not audio_url:
        return web.Response(status=400, text="Missing url")
    return await stream_ffmpeg(req, audio_url)

app = web.Application()
app.router.add_get("/", handle_health)
app.router.add_get("/play", handle_play)
app.router.add_get("/stream", handle_stream)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
