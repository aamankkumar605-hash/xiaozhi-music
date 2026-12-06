import asyncio, os, tempfile, urllib.parse
from aiohttp import web, ClientSession

async def handle_health(req):
    return web.Response(text="XiaoZhi Global Music Player Running!")

async def find_itunes_audio(query):
    q = urllib.parse.quote(query)
    domain = "https://itunes." + "apple.com"
    url = f"{domain}/search?term={q}&country=IN&media=music&limit=1"
    async with ClientSession() as s:
        async with s.get(url, timeout=10) as r:
            print("iTunes status:", r.status, flush=True)
            if r.status == 200:
                data = await r.json(content_type=None)
                res = data.get("results", [])
                if res and res[0].get("previewUrl"):
                    return res[0].get("trackName", query), res[0]["previewUrl"]
    return None, None

async def handle_play(req):
    q = req.query.get("q", "hanuman chalisa")
    print("Searching:", q, flush=True)
    title, m4a_url = await find_itunes_audio(q)
    if not m4a_url:
        return web.Response(status=404, text="Song not found")

    print("Downloading:", title, m4a_url, flush=True)
    async with ClientSession() as s:
        async with s.get(m4a_url, timeout=15) as r:
            raw_bytes = await r.read()

    with tempfile.NamedTemporaryFile(suffix=".m4a", delete=False) as tmp:
        tmp.write(raw_bytes)
        in_path = tmp.name

    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-i", in_path, "-acodec", "libopus", "-ar", "16000", "-ac", "1",
            "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        ogg_data, _ = await proc.communicate()
        print("Ready OGG bytes:", len(ogg_data), flush=True)
        return web.Response(body=ogg_data, content_type="audio/ogg")
    finally:
        if os.path.exists(in_path):
            os.remove(in_path)

app = web.Application()
app.router.add_get("/", handle_health)
app.router.add_get("/play", handle_play)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
