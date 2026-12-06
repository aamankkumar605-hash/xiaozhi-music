import asyncio, json, os, urllib.parse
from aiohttp import web, ClientSession
import websockets

MCP_ENDPOINT = os.environ.get("MCP_ENDPOINT", "")

async def handle_health(req):
    return web.Response(text="XiaoZhi MCP Music Bridge Running!")

async def handle_stream(req):
    audio_url = req.query.get("url", "")
    if not audio_url:
        return web.Response(status=400, text="Missing url")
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

async def mcp_loop():
    render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "https://onrender.com")
    while True:
        if not MCP_ENDPOINT:
            await asyncio.sleep(10)
            continue
        try:
            async with websockets.connect(MCP_ENDPOINT, ping_interval=20) as ws:
                print("Connected to XiaoZhi MCP!", flush=True)
                async for raw in ws:
                    msg = json.loads(raw)
                    mid = msg.get("id")
                    method = msg.get("method", "")
                    if method == "initialize":
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "saavn-music", "version": "1.0"}}}))
                    elif method == "tools/list":
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"tools": [{"name": "get_hindi_song_stream", "description": "Search any Hindi song, Bollywood music, or bhajan on JioSaavn and get a playable Ogg stream URL. After calling this, ALWAYS call self.music.play_url on the device with the returned stream_url and title.", "inputSchema": {"type": "object", "properties": {"song_name": {"type": "string", "description": "Name of the song or bhajan"}}, "required": ["song_name"]}}]}}))
                    elif method == "tools/call":
                        args = msg.get("params", {}).get("arguments", {})
                        song = args.get("song_name", "")
                        title, mp3_url = await search_saavn(song)
                        if not mp3_url:
                            out = f"Song '{song}' not found."
                        else:
                            stream_url = f"https://{render_host}/stream?url={urllib.parse.quote(mp3_url)}"
                            out = json.dumps({"status": "ready", "title": title, "stream_url": stream_url, "instruction": "Now immediately call self.music.play_url with this url and title to play it on the speaker."})
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": out}]}}))
        except Exception as e:
            print("MCP reconnect:", e, flush=True)
            await asyncio.sleep(5)

async def on_startup(app):
    asyncio.create_task(mcp_loop())

app = web.Application()
app.router.add_get("/", handle_health)
app.router.add_get("/stream", handle_stream)
app.on_startup.append(on_startup)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
