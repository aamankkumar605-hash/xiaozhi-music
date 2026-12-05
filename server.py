import asyncio
import json
import os
import subprocess
import yt_dlp
import edge_tts
from aiohttp import web, WSMsgType
from groq import AsyncGroq

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
client = AsyncGroq(api_key=GROQ_API_KEY)

# 1. OTA Endpoint (ESP32 कनेक्ट होने पर सबसे पहले यहीं आता है)
async def handle_ota(request):
    host = request.headers.get("Host", "")
    ws_url = f"wss://{host}/ws"
    response_data = {
        "server_time": {"timestamp": 1796490947000, "timezone_offset": 330},
        "websocket": {
            "url": ws_url,
            "token": "render-free-token"
        }
    }
    return web.json_response(response_data)

# 2. YouTube से गाना ढूंढकर FFmpeg से Opus/PCM स्ट्रीम करना
async def stream_song_to_ws(ws, song_query):
    ydl_opts = {
        'format': 'bestaudio[abr<=64]/bestaudio/best',
        'noplaylist': True,
        'quiet': True,
        'default_search': 'ytsearch1',
    }
    loop = asyncio.get_event_loop()
    info = await loop.run_in_executor(None, lambda: yt_dlp.YoutubeDL(ydl_opts).extract_info(song_query, download=False))
    if not info or 'entries' not in info or not info['entries']:
        return None
    
    video = info['entries'][0]
    audio_url = video['url']
    title = video.get('title', song_query)

    # पहले गाने का नाम बोलकर सुनाएं
    await send_tts(ws, f"अब बज रहा है {title}")

    # FFmpeg से ऑडियो को सीधे Ogg/Opus फ्रेम्स में बदलकर ESP32 पर भेजें
    cmd = [
        "ffmpeg", "-i", audio_url,
        "-acodec", "libopus", "-ar", "16000", "-ac", "1",
        "-b:a", "24k", "-f", "ogg", "pipe:1"
    ]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    
    await ws.send_json({"type": "tts", "state": "start"})
    while True:
        chunk = await proc.stdout.read(1024)
        if not chunk:
            break
        if ws.closed:
            proc.terminate()
            break
        await ws.send_bytes(chunk)
        await asyncio.sleep(0.02)
    await ws.send_json({"type": "tts", "state": "stop"})
    return title

# 3. हिंदी आवाज़ (TTS) भेजने का फंक्शन
async def send_tts(ws, text):
    await ws.send_json({"type": "tts", "state": "sentence_start", "text": text})
    communicate = edge_tts.Communicate(text, "hi-IN-SwaraNeural")
    mp3_data = b""
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            mp3_data += chunk["data"]
    
    cmd = ["ffmpeg", "-i", "pipe:0", "-acodec", "libopus", "-ar", "16000", "-ac", "1", "-f", "ogg", "pipe:1"]
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    ogg_data, _ = await proc.communicate(input=mp3_data)
    
    await ws.send_json({"type": "tts", "state": "start"})
    for i in range(0, len(ogg_data), 1024):
        await ws.send_bytes(ogg_data[i:i+1024])
        await asyncio.sleep(0.01)
    await ws.send_json({"type": "tts", "state": "stop"})

# 4. WebSocket Handler (ESP32 से बातचीत और गाने चलाना)
async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    
    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
            if data.get("type") == "hello":
                await ws.send_json({
                    "type": "hello",
                    "transport": "websocket",
                    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}
                })
            elif data.get("type") == "listen" and data.get("text"):
                user_text = data["text"]
                # अगर यूज़र गाना चलाने को कहे
                if any(word in user_text.lower() for word in ["गाना", "चलाओ", "song", "play", "भजन", "music"]):
                    await stream_song_to_ws(ws, user_text)
                else:
                    chat = await client.chat.completions.create(
                        messages=[{"role": "system", "content": "तुम एक मददगार हिंदी AI असिस्टेंट हो। छोटे जवाब दो।"},
                                  {"role": "user", "content": user_text}],
                        model="llama-3.1-8b-instant"
                    )
                    reply = chat.choices[0].message.content
                    await send_tts(ws, reply)
    return ws

app = web.Application()
app.router.add_route("*", "/ota/", handle_ota)
app.router.add_route("*", "/", handle_ota)
app.router.add_get("/ws", handle_ws)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    web.run_app(app, host="0.0.0.0", port=port)
