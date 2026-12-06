import asyncio, os, tempfile
from aiohttp import web

async def handle_health(req):
    return web.Response(text="XiaoZhi YouTube Music Player Running!")

async def handle_play(req):
    q = req.query.get("q", "hanuman chalisa")
    print("Searching YouTube for:", q, flush=True)
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        out_path = tmp.name
    os.remove(out_path)

    try:
        # yt-dlp से सीधे YouTube से पहला ऑडियो डाउनलोड करके Ogg/Opus (16kHz) बनाएं
        proc = await asyncio.create_subprocess_exec(
            "yt-dlp",
            f"ytsearch1:{q} audio",
            "-f", "bestaudio",
            "--no-playlist",
            "--max-filesize", "12M",
            "-x", "--audio-format", "opus",
            "--postprocessor-args", "ffmpeg:-ar 16000 -ac 1 -frame_duration 60 -b:a 24k",
            "-o", out_path.replace(".ogg", ".%(ext)s"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, err = await proc.communicate()
        final_file = out_path.replace(".ogg", ".opus")
        if not os.path.exists(final_file):
            print("yt-dlp err:", err.decode(errors="ignore")[-300:], flush=True)
            return web.Response(status=404, text="Song not found on YouTube")

        with open(final_file, "rb") as f:
            ogg_data = f.read()
        os.remove(final_file)
        print("Ready OGG bytes:", len(ogg_data), flush=True)
        return web.Response(body=ogg_data, content_type="audio/ogg")
    except Exception as e:
        print("Play err:", e, flush=True)
        return web.Response(status=500, text=str(e))

app = web.Application()
app.router.add_get("/", handle_health)
app.router.add_get("/play", handle_play)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
