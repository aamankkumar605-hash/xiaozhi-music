import asyncio
import json
import os
import struct
import tempfile
import urllib.parse
import zlib
import yt_dlp
import edge_tts
from aiohttp import web, WSMsgType, ClientSession
from groq import AsyncGroq

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
client = AsyncGroq(api_key=GROQ_API_KEY)

async def handle_ota(request):
    host = request.headers.get("Host", "")
    ws_url = "wss://" + host + "/ws"
    return web.json_response({
        "server_time": {"timestamp": 1796490947000, "timezone_offset": 330},
        "websocket": {"url": ws_url, "token": "render-free-token"}
    })

def build_ogg_from_opus(opus_frames, sample_rate=16000):
    serial = 12345678
    granule = 0
    pages = bytearray()

    def make_page(header_type, granule_pos, page_seq, segments):
        seg_table = bytes([len(s) for s in segments])
        body = b"".join(segments)
        header = struct.pack("<4sBBqIIIB", b"OggS", 0, header_type, granule_pos, serial, page_seq, 0, len(segments)) + seg_table
        crc = zlib.crc32(header + body) & 0xFFFFFFFF
        header = struct.pack("<4sBBqIIIB", b"OggS", 0, header_type, granule_pos, serial, page_seq, crc, len(segments)) + seg_table
        return header + body

    opus_head = struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, 312, sample_rate, 0, 0)
    opus_tags = struct.pack("<8sI", b"OpusTags", 6) + b"Python" + struct.pack("<I", 0)
    pages.extend(make_page(2, 0, 0, [opus_head]))
    pages.extend(make_page(0, 0, 1, [opus_tags]))

    seq = 2
    for i, frame in enumerate(opus_frames):
        if len(frame) > 250:
            continue
        granule += 960
        htype = 4 if i == len(opus_frames) - 1 else 0
        pages.extend(make_page(htype, granule, seq, [frame]))
        seq += 1
    return bytes(pages)

def extract_opus_packets(ogg_bytes):
    packets = []
    pos = 0
    page_num = 0
    while pos + 27 <= len(ogg_bytes):
        if ogg_bytes[pos:pos+4] != b'OggS':
            break
        num_segments = ogg_bytes[pos + 26]
        if pos + 27 + num_segments > len(ogg_bytes):
            break
        seg_table = ogg_bytes[pos + 27 : pos + 27 + num_segments]
        data_pos = pos + 27 + num_segments
        packet = bytearray()
        for seg_len in seg_table:
            packet.extend(ogg_bytes[data_pos : data_pos + seg_len])
            data_pos += seg_len
            if seg_len < 255:
                if page_num >= 2 and len(packet) > 0:
                    packets.append(bytes(packet))
                packet.clear()
        pos = data_pos
        page_num += 1
    return packets

async def send_tts(ws, text):
    if ws.closed:
        return
    print("TTS:", text, flush=True)
    await ws.send_json({"type": "tts", "state": "start"})
    await ws.send_json({"type": "tts", "state": "sentence_start", "text": text})
    
    communicate = edge_tts.Communicate(text, "hi-IN-SwaraNeural")
    mp3_data = b""
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            mp3_data += chunk["data"]

    cmd = ["ffmpeg", "-i", "pipe:0", "-acodec", "libopus", "-ar", "16000", "-ac", "1", "-frame_duration", "60", "-f", "ogg", "pipe:1"]
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg_data, _ = await proc.communicate(input=mp3_data)

    for pkt in extract_opus_packets(ogg_data):
        if ws.closed:
            break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
        
    await ws.send_json({"type": "tts", "state": "stop"})

async def get_jiosaavn_url(query):
    try:
        q = urllib.parse.quote(query)
        api_url = "https://saavn.dev" + q
        async with ClientSession() as session:
            async with session.get(api_url, timeout=8) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    results = data.get("data", {}).get("results", [])
                    if results:
                        song = results[0]
                        title = song.get("name", query)
                        dl_urls = song.get("downloadUrl", [])
                        if dl_urls:
                            audio_url = dl_urls[1]["url"] if len(dl_urls) > 1 else dl_urls[0]["url"]
                            return title, audio_url
    except Exception as e:
        print("JioSaavn error:", e, flush=True)
    return None, None

async def stream_song_to_ws(ws, song_query):
    clean_query = song_query
    for word in ["गाना", "चलाओ", "सुनाओ", "song", "play", "music", "का", "की", "के", "कोई", "बजाओ"]:
        clean_query = clean_query.replace(word, " ")
    clean_query = " ".join(clean_query.split()) or song_query
    print("Searching:", clean_query, flush=True)

    title, audio_url = await get_jiosaavn_url(clean_query)

    if not audio_url:
        try:
            ydl_opts = {'format': 'bestaudio[abr<=64]/bestaudio/best', 'noplaylist': True, 'quiet': True, 'default_search': 'ytsearch1'}
            loop = asyncio.get_event_loop()
            info = await loop.run_in_executor(None, lambda: yt_dlp.YoutubeDL(ydl_opts).extract_info("ytsearch1:" + clean_query + " audio", download=False))
            if info and 'entries' in info and info['entries']:
                audio_url = info['entries'][0]['url']
                title = info['entries'][0].get('title', clean_query)[:35]
        except Exception as e:
            print("YouTube error:", e, flush=True)

    if not audio_url:
        await send_tts(ws, "माफ़ कीजिये, यह गाना नहीं मिला।")
        return

    await send_tts(ws, "अब बज रहा है " + title)

    cmd = [
        "ffmpeg", "-t", "90", "-i", audio_url,
        "-acodec", "libopus", "-ar", "16000", "-ac", "1",
        "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1"
    ]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg_data, _ = await proc.communicate()

    packets = extract_opus_packets(ogg_data)
    print("Streaming packets:", len(packets), flush=True)
    await ws.send_json({"type": "tts", "state": "start"})
    for pkt in packets:
        if ws.closed:
            break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
    await ws.send_json({"type": "tts", "state": "stop"})

async def process_voice(ws, opus_frames):
    print("Processing frames:", len(opus_frames), flush=True)
    if len(opus_frames) < 8:
        return
    ogg_bytes = build_ogg_from_opus(opus_frames)
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp.write(ogg_bytes)
        tmp_path = tmp.name

    try:
        with open(tmp_path, "rb") as f:
            transcription = await client.audio.transcriptions.create(
                file=(tmp_path, f.read()),
                model="whisper-large-v3-turbo",
                language="hi"
            )
        user_text = transcription.text.strip()
        print("User said:", user_text, flush=True)
        if not user_text:
            return

        await ws.send_json({"type": "stt", "text": user_text})

        if any(word in user_text.lower() for word in ["गाना", "चलाओ", "सुनाओ", "बजाओ", "song", "play", "भजन", "music", "संगीत"]):
            await send_tts(ws, "ठीक है, गाना ढूंढ रहा हूँ।")
            await stream_song_to_ws(ws, user_text)
        else:
            chat = await client.chat.completions.create(
                messages=[
                    {"role": "system", "content": "तुम अमन के मददगार हिंदी AI असिस्टेंट हो। छोटे जवाब दो।"},
                    {"role": "user", "content": user_text}
                ],
                model="llama-3.1-8b-instant"
            )
            await send_tts(ws, chat.choices[0].message.content)
    except Exception as e:
        print("Voice Error:", e, flush=True)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    print("ESP32 WebSocket Connected!", flush=True)
    opus_frames = []
    is_listening = False
    is_speaking = False

    async def auto_stop_listener():
        nonlocal is_listening
        await asyncio.sleep(4.5)
        if is_listening and len(opus_frames) > 0:
            is_listening = False
            frames_copy = list(opus_frames)
            opus_frames.clear()
            await process_voice(ws, frames_copy)

    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
            msg_type = data.get("type")
            if msg_type == "hello":
                await ws.send_json({
                    "type": "hello",
                    "transport": "websocket",
                    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}
                })
                is_speaking = True
                await send_tts(ws, "नमस्ते अमन! अब बोलिए कौन सा गाना सुनना है?")
                is_speaking = False
            elif msg_type == "listen":
                state = data.get("state")
                if state == "start":
                    opus_frames.clear()
                    is_listening = True
                    print("ESP32 started listening...", flush=True)
                    asyncio.create_task(auto_stop_listener())
                elif state == "stop":
                    if is_listening:
                        is_listening = False
                        frames_copy = list(opus_frames)
                        opus_frames.clear()
                        asyncio.create_task(process_voice(ws, frames_copy))
        elif msg.type == WSMsgType.BINARY:
            if is_listening and not is_speaking:
                opus_frames.append(msg.data)

    print("ESP32 WebSocket Disconnected.", flush=True)
    return ws
app = web.Application()
app.router.add_get("/", handle_ota)
app.router.add_post("/", handle_ota)
app.router.add_get("/ota/", handle_ota)
app.router.add_post("/ota/", handle_ota)
app.router.add_get("/ws", handle_ws)
port = int(os.environ.get("PORT", 10000))
web.run_app(app, host="0.0.0.0", port=port)
