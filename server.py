import asyncio, json, os, re, struct, tempfile, urllib.parse, edge_tts
from aiohttp import web, WSMsgType, ClientSession
from groq import AsyncGroq

client = AsyncGroq(api_key=os.environ.get("GROQ_API_KEY", ""))

async def handle_ota(req):
    ws_url = "wss://" + req.headers.get("Host", "") + "/ws"
    return web.json_response({"server_time": {"timestamp": 1796490947000, "timezone_offset": 330}, "websocket": {"url": ws_url, "token": "render-free-token"}})

def ogg_crc(data):
    crc = 0
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if (crc & 0x80000000) else (crc << 1)
            crc &= 0xFFFFFFFF
    return crc

def build_ogg(frames, offset=0):
    serial, granule, pages = 12345678, 0, bytearray()
    def page(htype, gpos, seq, segs):
        st = bytes([len(s) for s in segs])
        body = b"".join(segs)
        hdr = struct.pack("<4sBBqIIIB", b"OggS", 0, htype, gpos, serial, seq, 0, len(segs)) + st
        crc = ogg_crc(hdr + body)
        return struct.pack("<4sBBqIIIB", b"OggS", 0, htype, gpos, serial, seq, crc, len(segs)) + st + body
    pages.extend(page(2, 0, 0, [struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, 312, 16000, 0, 0)]))
    pages.extend(page(0, 0, 1, [struct.pack("<8sI", b"OpusTags", 6) + b"Python" + struct.pack("<I", 0)]))
    seq = 2
    for i, f in enumerate(frames):
        payload = f[offset:] if len(f) > offset else b""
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

async def set_esp_volume(ws, vol):
    vol = max(10, min(100, int(vol)))
    print("Setting volume:", vol, flush=True)
    # XiaoZhi Device MCP वॉल्यूम कमांड
    await ws.send_json({
        "type": "mcp",
        "payload": {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "self.audio_speaker.set_volume", "arguments": {"volume": vol}}
        }
    })
    await send_tts(ws, f"वॉल्यूम {vol} प्रतिशत कर दिया है।")

async def send_tts(ws, text, keep_open=False):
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
    if not keep_open and not ws.closed:
        await ws.send_json({"type": "tts", "state": "stop"})

async def search_saavn(query):
    for w in ["गाना", "चलाओ", "सुनाओ", "song", "play", "music", "का", "की", "के", "कोई", "बजाओ", "लगाओ", "कर दो", "सॉन्ग"]:
        query = query.replace(w, " ")
    clean_q = " ".join(query.split())
    if not clean_q: return None, None
    q = urllib.parse.quote(clean_q)
    print("Saavn Searching:", clean_q, flush=True)
    u1 = "https://saavn.sumit" + ".co/api/search/songs?query=" + q
    u2 = "https://jiosaavn-api-privatecvc2" + ".vercel.app/search/songs?query=" + q
    async with ClientSession() as s:
        for api in (u1, u2):
            try:
                async with s.get(api, timeout=8) as r:
                    if r.status == 200:
                        data = await r.json()
                        res = data.get("data", {}).get("results", [])
                        if res:
                            song = res[0]
                            title = song.get("name", clean_q)
                            dl = song.get("downloadUrl", [])
                            if dl:
                                audio_url = dl[1]["url"] if len(dl) > 1 else dl[0]["url"]
                                return title, audio_url
            except Exception as e:
                print("API err:", e, flush=True)
    return None, None

async def stream_song(ws, query, state_dict):
    state_dict["playing"] = True
    proc = None
    try:
        title, audio_url = await search_saavn(query)
        if not audio_url:
            await send_tts(ws, "माफ़ कीजिये, यह गाना नहीं मिला।")
            return
        await send_tts(ws, "अब बज रहा है " + title, keep_open=True)
        # लाइव स्ट्रीमिंग (RAM बचाते हुए पूरा गाना बजाएं)
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
            "-i", audio_url, "-acodec", "libopus", "-ar", "16000", "-ac", "1",
            "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        buf = bytearray()
        while True:
            if ws.closed or not state_dict["playing"]:
                break
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            buf.extend(chunk)
            # जब भी पर्याप्त Ogg पेज जमा हों, तुरंत डिकोड करके भेजें
            last_ogg = buf.rfind(b"OggS")
            if last_ogg > 1024:
                ready_part = bytes(buf[:last_ogg])
                del buf[:last_ogg]
                for pkt in extract_opus(ready_part):
                    if ws.closed or not state_dict["playing"]: break
                    await ws.send_bytes(pkt)
                    await asyncio.sleep(0.056)
        if buf and not ws.closed and state_dict["playing"]:
            for pkt in extract_opus(bytes(buf)):
                if ws.closed or not state_dict["playing"]: break
                await ws.send_bytes(pkt)
                await asyncio.sleep(0.056)
        if not ws.closed:
            await ws.send_json({"type": "tts", "state": "stop"})
    finally:
        state_dict["playing"] = False
        if proc and proc.returncode is None:
            proc.terminate()

async def process_voice(ws, frames, state_dict):
    frames = frames[6:]
    if len(frames) < 10: return
    offset = 16 if (len(frames[0]) > 20 and frames[0][0] == 0 and frames[0][1] == 0) else (4 if len(frames[0]) > 64 else 0)
    ogg_data = build_ogg(frames, offset)
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    wav_data, _ = await proc.communicate(input=ogg_data)
    if len(wav_data) < 1000: return

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(wav_data)
        tpath = tmp.name
    try:
        with open(tpath, "rb") as f:
            tr = await client.audio.transcriptions.create(file=("audio.wav", f.read()), model="whisper-large-v3-turbo", language="hi")
        txt = tr.text.strip()
        print("User said:", txt, flush=True)

        # Whisper की खाली शोर वाली झूठी आवाज़ों (Hallucinations) को रोकें
        bad_phrases = ["कर दो", "प्र ", "प्रफ़", "झाल", "प्रणाब", "धन्यवाद", "सब्सक्राइब", "थैंक यू", "ओके", "हम्म"]
        if not txt or len(txt) < 4 or any(b in txt.lower() for b in bad_phrases):
            print("Ignored noise/hallucination.", flush=True)
            return

        await ws.send_json({"type": "stt", "text": txt})

        # 1. आवाज़ (Volume) कंट्रोल चेक करें
        if any(w in txt.lower() for w in ["आवाज़", "आवाज", "वॉल्यूम", "volume", "साउंड"]):
            nums = re.findall(r"\d+", txt)
            if nums:
                state_dict["vol"] = int(nums[0])
            elif any(w in txt.lower() for w in ["फुल", "तेज़", "तेज", "बढ़ा", "ज्यादा", "ज़्यादा", "high", "max"]):
                state_dict["vol"] = min(100, state_dict["vol"] + 25)
            elif any(w in txt.lower() for w in ["कम", "धीमा", "धीरे", "लो", "low", "down"]):
                state_dict["vol"] = max(15, state_dict["vol"] - 25)
            await set_esp_volume(ws, state_dict["vol"])
            return

        # 2. गाना चलाने के स्पष्ट शब्द होने पर ही गाना चलाएं
        if any(w in txt.lower() for w in ["गाना", "चलाओ", "सुनाओ", "बजाओ", "लगाओ", "song", "play", "भजन", "music", "सॉन्ग", "चालीसा"]):
            await send_tts(ws, "ठीक है, गाना ढूंढ रहा हूँ।", keep_open=True)
            await stream_song(ws, txt, state_dict)
    except Exception as e:
        print("Err:", e, flush=True)
    finally:
        if os.path.exists(tpath): os.remove(tpath)

async def handle_ws(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    print("ESP32 Connected!", flush=True)
    frames, listening = [], False
    state_dict = {"playing": False, "vol": 60}

    async def listen_window():
        nonlocal listening
        frames.clear()
        listening = True
        print("Listening for 5s...", flush=True)
        await asyncio.sleep(5.0)
        if listening:
            listening = False
            fc = list(frames); frames.clear()
            await process_voice(ws, fc, state_dict)

    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
    d = json.loads(msg.data)
msg_type = d.get("type")
if msg_type == "hello":
await ws.send_json({"type": "hello", "version": 1, "transport": "websocket", "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}})
elif msg_type == "abort":
state_dict["playing"] = False
elif msg_type == "listen" and d.get("state") == "start":
if not listening and not state_dict["playing"]:
asyncio.create_task(listen_window())
elif msg.type == WSMsgType.BINARY and listening and not state_dict["playing"]:
frames.append(msg.data)
return ws
app = web.Application()
app.router.add_get("/", handle_ota); app.router.add_post("/", handle_ota)
app.router.add_get("/ota/", handle_ota); app.router.add_post("/ota/", handle_ota)
app.router.add_get("/ws", handle_ws)
web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
