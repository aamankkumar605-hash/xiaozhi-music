import asyncio
import json
import os
import struct
import tempfile
import zlib
import yt_dlp
import edge_tts
from aiohttp import web, WSMsgType
from groq import AsyncGroq

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
client = AsyncGroq(api_key=GROQ_API_KEY)

# 1. OTA Endpoint
async def handle_ota(request):
    host = request.headers.get("Host", "")
    ws_url = f"wss://{host}/ws"
    return web.json_response({
        "server_time": {"timestamp": 1796490947000, "timezone_offset": 330},
        "websocket": {"url": ws_url, "token": "render-free-token"}
    })

# Raw Opus पैकेट्स को Ogg फाइल में पैक करना (ताकि Groq Whisper सुन सके)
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

    # OpusHead & OpusTags
    opus_head = struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, 312, sample_rate, 0, 0)
    opus_tags = struct.pack("<8sI", b"OpusTags", 6) + b"Python" + struct.pack("<I", 0)
    pages.extend(make_page(2, 0, 0, [opus_head]))
    pages.extend(make_page(0, 0, 1, [opus_tags]))

    seq = 2
    for i, frame in enumerate(opus_frames):
        if len(frame) > 250:
            continue
        granule += 960  # 60ms @ 16kHz
        htype = 4 if i == len(opus_frames) - 1 else 0
        pages.extend(make_page(htype, granule, seq, [frame]))
        seq += 1
    return bytes(pages)

# Ogg कंटेनर से शुद्ध Opus पैकेट्स निकालना (ESP32 स्पीकर के लिए)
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

# 2. हिंदी आवाज़ (TTS) भेजना
async def send_tts(ws, text):
    if ws.closed:
        return
    print(f"TTS: {text}", flush=True)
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

# 3. YouTube से गाना ढूंढकर सीधे स्पीकर पर बजाना
async def stream_song_to_ws(ws, song_query):
    clean_query = song_query
    for word in ["गाना", "चलाओ", "सुनाओ", "song", "play", "music", "का", "की", "के", "कोई"]:
        clean_query = clean_query.replace(word, " ")
    clean_query = " ".join(clean_query.split()) or song_query

    ydl_opts = {
        'format': 'bestaudio[abr<=64]/bestaudio/best',
        'noplaylist': True,
        'quiet': True,
        'default_search': 'ytsearch1',
    }
    loop = asyncio.get_event_loop()
    info = await loop.run_in_executor(None, lambda: yt_dlp.YoutubeDL(ydl_opts).extract_info(f"ytsearch1:{clean_query} audio", download=False))
    if not info or 'entries' not in info or not info['entries']:
        await send_tts(ws, "माफ़ कीजिये, यह गाना नहीं मिला।")
        return

    video = info['entries'][0]
    audio_url = video['url']
    title = video.get('title', clean_query)[:40]

    await send_tts(ws, f"अब बज रहा है {title}")

    # गाने के पहले 90 सेकंड स्ट्रीम करें (ताकि Render की 512MB RAM सुरक्षित रहे)
    cmd = [
        "ffmpeg", "-t", "90", "-i", audio_url,
        "-acodec", "libopus", "-ar", "16000", "-ac", "1",
        "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1"
    ]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg_data, _ = await proc.communicate()

    await ws.send_json({"type": "tts", "state": "start"})
    for pkt in extract_opus_packets(ogg_data):
        if ws.closed:
            break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
    await ws.send_json({"type": "tts", "state": "stop"})

# 4. माइक की आवाज़ को टेक्स्ट में बदलकर जवाब या गाना चलाना
async def process_voice(ws, opus_frames):
    if len(opus_frames) < 5:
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
        print(f"User said: {user_text}", flush=True)
        if not user_text:
            return

        await ws.send_json({"type": "stt", "text": user_text})

        if any(word in user_text.lower() for word in ["गाना", "चलाओ", "सुनाओ", "song", "play", "भजन", "music", "संगीत"]):
            await stream_song_to_ws(ws, user_text)
        else:
            chat = await client.chat.completions.create(
                messages=[
                    {"role": "system", "content": "तुम अमन के मददगार हिंदी AI असिस्टेंट हो। छोटे और प्यारे जवाब दो।"},
                    {"role": "user", "content": user_text}
                ],
                model="llama-3.1-8b-instant"
            )
            await send_tts(ws, chat.choices[0].message.content)
    except Exception as e:
        print(f"Voice Error: {e}", flush=True)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

# 5. WebSocket Handler
async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    opus_frames = []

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
                asyncio.create_task(send_tts(ws, "नमस्ते अमन! अब आप कोई भी हिंदी गाना बोलकर चला सकते हैं।"))
            elif msg_type == "listen":
                state = data.get("state")
                if state == "start":
                    opus_frames.clear()
                elif state == "stop":
                    asyncio.create_task(process_voice(ws, list(opus_frames)))
                    opus_frames.clear()
        elif msg.type == WSMsgType.BINARY:
            opus_frames.append(msg.data)

    return ws

app = web.Application()
app.router.add_route("*", "/ota/", handle_ota)
app.router.add_route("*", "/", handle_ota)
app.router.add_get("/ws", handle_ws)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    web.run_app(app, host="0.0.0.0", port=port)
