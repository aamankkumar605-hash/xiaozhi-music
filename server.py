import asyncio, json, os, struct, tempfile, urllib.parse, zlib, edge_tts
from aiohttp import web, WSMsgType, ClientSession
from groq import AsyncGroq

client = AsyncGroq(api_key=os.environ.get("GROQ_API_KEY", ""))

async def handle_ota(req):
    ws_url = "wss://" + req.headers.get("Host", "") + "/ws"
    return web.json_response({"server_time": {"timestamp": 1796490947000, "timezone_offset": 330}, "websocket": {"url": ws_url, "token": "render-free-token"}})

def build_ogg(frames, strip_bytes=0):
    serial, granule, pages = 12345678, 0, bytearray()
    def page(htype, gpos, seq, segs):
        st = bytes([len(s) for s in segs])
        body = b"".join(segs)
        hdr = struct.pack("<4sBBqIIIB", b"OggS", 0, htype, gpos, serial, seq, 0, len(segs)) + st
        crc = zlib.crc32(hdr + body) & 0xFFFFFFFF
        return struct.pack("<4sBBqIIIB", b"OggS", 0, htype, gpos, serial, seq, crc, len(segs)) + st + body
    pages.extend(page(2, 0, 0, [struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, 312, 16000, 0, 0)]))
    pages.extend(page(0, 0, 1, [struct.pack("<8sI", b"OpusTags", 6) + b"Python" + struct.pack("<I", 0)]))
    seq = 2
    for i, f in enumerate(frames):
        payload = f[strip_bytes:] if len(f) > strip_bytes else b""
        if 0 < len(payload) < 255:
            granule += 960
            pages.extend(page(4 if i == len(frames) - 1 else 0, granule, seq, [payload]))
            seq += 1
    return bytes(pages)

def extract_opus(ogg):
    pkts, pos, pnum = [], 0, 0
    while pos + 27 <= len(ogg) and ogg[pos:pos+4] == b'OggS':
        nseg = ogg[pos + 26]
        if pos + 27 + nseg > len(ogg): break
        st = ogg[pos + 27 : pos + 27 + nseg]
        dpos, pkt = pos + 27 + nseg, bytearray()
        for sl in st:
            pkt.extend(ogg[dpos : dpos + sl])
            dpos += sl
            if sl < 255:
                if pnum >= 2 and pkt: pkts.append(bytes(pkt))
                pkt.clear()
        pos, pnum = dpos, pnum + 1
    return pkts

async def send_tts(ws, text):
    if ws.closed: return
    print("TTS:", text, flush=True)
    await ws.send_json({"type": "tts", "state": "start"})
    await ws.send_json({"type": "tts", "state": "sentence_start", "text": text})
    mp3 = b""
    async for ch in edge_tts.Communicate(text, "hi-IN-SwaraNeural").stream():
        if ch["type"] == "audio": mp3 += ch["data"]
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-i", "pipe:0", "-acodec", "libopus", "-ar", "16000", "-ac", "1", "-frame_duration", "60", "-f", "ogg", "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg, _ = await proc.communicate(input=mp3)
    for pkt in extract_opus(ogg):
        if ws.closed: break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
    await ws.send_json({"type": "tts", "state": "stop"})

async def search_saavn(query):
    for w in ["गाना", "चलाओ", "सुनाओ", "song", "play", "music", "का", "की", "के", "कोई", "बजाओ"]:
        query = query.replace(w, " ")
    q = " ".join(query.split()) or "hindi song"
    print("Saavn Searching:", q, flush=True)
    apis = [
        "https://saavn.dev" + urllib.parse.quote(q),
        "https://vercel.app" + urllib.parse.quote(q)
    ]
    async with ClientSession() as s:
        for api in apis:
            try:
                async with s.get(api, timeout=8) as r:
                    if r.status == 200:
                        data = await r.json()
                        res = data.get("data", {}).get("results", [])
                        if res:
                            song = res[0]
                            title = song.get("name", q)
                            dl = song.get("downloadUrl", [])
                            if dl:
                                audio_url = dl[1]["url"] if len(dl) > 1 else dl[0]["url"]
                                return title, audio_url
            except Exception as e:
                print("API try err:", e, flush=True)
    return None, None

async def stream_song(ws, query):
    title, audio_url = await search_saavn(query)
    if not audio_url:
        await send_tts(ws, "माफ़ कीजिये, सावन पर यह गाना नहीं मिला।")
        return
    await send_tts(ws, "अब बज रहा है " + title)
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-t", "90", "-i", audio_url, "-acodec", "libopus", "-ar", "16000", "-ac", "1", "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg, _ = await proc.communicate()
    await ws.send_json({"type": "tts", "state": "start"})
    for pkt in extract_opus(ogg):
        if ws.closed: break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
    await ws.send_json({"type": "tts", "state": "stop"})

async def process_voice(ws, frames):
    print("Frames:", len(frames), "First len:", len(frames[0]) if frames else 0, flush=True)
    if len(frames) < 5: return
    wav_data = b""
    # अलग-अलग हेडर साइज (0, 16, 12, 8) से FFmpeg डिकोड टेस्ट करें
    for strip in (0, 16, 12, 8):
        ogg_data = build_ogg(frames, strip)
        proc = await asyncio.create_subprocess_exec("ffmpeg", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate(input=ogg_data)
        if len(out) > 1000:
            wav_data = out
            print("Decoded with strip:", strip, "WAV bytes:", len(wav_data), flush=True)
            break
    if not wav_data:
        print("Could not decode audio frames", flush=True)
        return

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(wav_data)
        tpath = tmp.name
    try:
        with open(tpath, "rb") as f:
            tr = await client.audio.transcriptions.create(file=("audio.wav", f.read()), model="whisper-large-v3-turbo", language="hi")
        txt = tr.text.strip()
        print("User said:", txt, flush=True)
        if not txt: return
        await ws.send_json({"type": "stt", "text": txt})
        if any(w in txt.lower() for w in ["गाना", "चलाओ", "सुनाओ", "बजाओ", "song", "play", "भजन", "music"]):
            await send_tts(ws, "ठीक है, सावन पर गाना ढूंढ रहा हूँ।")
            await stream_song(ws, txt)
        else:
            ch = await client.chat.completions.create(messages=[{"role": "system", "content": "तुम अमन के मददगार हिंदी AI असिस्टेंट हो। छोटे जवाब दो।"}, {"role": "user", "content": txt}], model="llama-3.1-8b-instant")
            await send_tts(ws, ch.choices[0].message.content)
    except Exception as e:
        print("Err:", e, flush=True)
    finally:
        if os.path.exists(tpath): os.remove(tpath)

async def handle_ws(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    print("ESP32 Connected!", flush=True)
    frames, listening = [], False

    async def listen_window():
        nonlocal listening
        frames.clear()
        listening = True
        print("Listening for 4.5s...", flush=True)
        await asyncio.sleep(4.5)
        if listening:
            listening = False
            fc = list(frames); frames.clear()
            await process_voice(ws, fc)

    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            d = json.loads(msg.data)
            if d.get("type") == "hello":
                await ws.send_json({"type": "hello", "transport": "websocket", "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}})
            elif d.get("type") == "listen" and d.get("state") == "start" and not listening:
                asyncio.create_task(listen_window())
        elif msg.type == WSMsgType.BINARY and listening:
            frames.append(msg.data)
    return ws

app = web.Application()
app.router.add_get("/", handle_ota); app.router.add_post("/", handle_ota)
app.router.add_get("/ota/", handle_ota); app.router.add_post("/ota/", handle_ota)
app.router.add_get("/ws", handle_ws)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
