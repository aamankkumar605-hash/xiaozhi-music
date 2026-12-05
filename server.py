import asyncio
import json
import os
import struct
import tempfile
import yt_dlp
import edge_tts
from aiohttp import web, WSMsgType
from groq import AsyncGroq

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
client = AsyncGroq(api_key=GROQ_API_KEY)

# 1. OTA Endpoint
async def handle_ota(request):
    print("OTA Request received from ESP32!", flush=True)
    host = request.headers.get("Host", "")
    ws_url = f"wss://{host}/ws"
    return web.json_response({
        "server_time": {"timestamp": 1796490947000, "timezone_offset": 330},
        "websocket": {"url": ws_url, "token": "render-free-token"}
    })

# Ogg कंटेनर से शुद्ध Opus पैकेट्स निकालने का फंक्शन (ESP32 के लिए)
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
                # पहले 2 पैकेट (OpusHead और OpusTags) को छोड़कर बाकी ऑडियो भेजें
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
    print(f"Sending TTS: {text}", flush=True)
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

    packets = extract_opus_packets(ogg_data)
    for pkt in packets:
        if ws.closed:
            break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
        
    await ws.send_json({"type": "tts", "state": "stop"})

# 3. YouTube से गाना ढूंढकर स्ट्रीम करना
async def stream_song_to_ws(ws, song_query):
    ydl_opts = {
        'format': 'bestaudio[abr<=64]/bestaudio/best',
        'noplaylist': True,
        'quiet': True,
        'default_search': 'ytsearch1',
    }
    loop = asyncio.get_event_loop()
    info = await loop.run_in_executor(None, lambda: yt_dlp.YoutubeDL(ydl_opts).extract_info(f"ytsearch1:{song_query} audio", download=False))
    if not info or 'entries' not in info or not info['entries']:
        await send_tts(ws, "माफ़ कीजिये, यह गाना नहीं मिला।")
        return

    video = info['entries'][0]
    audio_url = video['url']
    title = video.get('title', song_query)

    await send_tts(ws, f"अब बज रहा है {title}")

    cmd = [
        "ffmpeg", "-i", audio_url,
        "-acodec", "libopus", "-ar", "16000", "-ac", "1",
        "-frame_duration", "60", "-b:a", "24k", "-f", "ogg", "pipe:1"
    ]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg_data, _ = await proc.communicate()

    await ws.send_json({"type": "tts", "state": "start"})
    packets = extract_opus_packets(ogg_data)
    for pkt in packets:
        if ws.closed:
            break
        await ws.send_bytes(pkt)
        await asyncio.sleep(0.055)
    await ws.send_json({"type": "tts", "state": "stop"})

# 4. माइक की आवाज़ को समझना (Raw Opus फ्रेम्स से)
async def process_voice(ws, opus_frames):
    if len(opus_frames) < 5:
        return
    # Raw Opus फ्रेम्स को Whisper के लिए WebM/Ogg में बदलने हेतु सीधा Groq भेजने से पहले पैक करना
    print(f"Processing {len(opus_frames)} voice frames...", flush=True)
    # सरल परीक्षण उत्तर (जब तक हम ऑडियो पैकिंग जोड़ें)
    await send_tts(ws, "नमस्ते! मैं आपकी आवाज़ सुन सकता हूँ। कौन सा गाना सुनना चाहेंगे?")

# 5. WebSocket Handler
async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    print("ESP32 WebSocket Connected!", flush=True)
    opus_frames = []

    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
            print(f"ESP32 JSON: {data}", flush=True)
            msg_type = data.get("type")
            if msg_type == "hello":
                await ws.send_json({
                    "type": "hello",
                    "transport": "websocket",
                    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}
                })
                # जुड़ते ही स्वागत संदेश बोलें ताकि पक्का हो जाए कि स्पीकर बज रहा है
                asyncio.create_task(send_tts(ws, "नमस्ते अमन! आपका म्यूजिक सर्वर जुड़ गया है।"))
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
