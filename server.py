import asyncio
import json
import os
import tempfile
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
    return web.json_response({
        "server_time": {"timestamp": 1796490947000, "timezone_offset": 330},
        "websocket": {"url": ws_url, "token": "render-free-token"}
    })

# 2. हिंदी आवाज़ (TTS) भेजने का फंक्शन
async def send_tts(ws, text):
    if ws.closed:
        return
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
        if ws.closed:
            break
        await ws.send_bytes(ogg_data[i:i+1024])
        await asyncio.sleep(0.01)
    await ws.send_json({"type": "tts", "state": "stop"})

# 3. YouTube से गाना ढूंढकर ESP32 पर स्ट्रीम करना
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

# 4. माइक की आवाज़ को टेक्स्ट में बदलकर जवाब या गाना चलाना
async def process_voice(ws, audio_bytes):
    if len(audio_bytes) < 500:
        return
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp.write(audio_bytes)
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

        if any(word in user_text.lower() for word in ["गाना", "चलाओ", "सुनाओ", "song", "play", "भजन", "music"]):
            await stream_song_to_ws(ws, user_text)
        else:
            chat = await client.chat.completions.create(
                messages=[
                    {"role": "system", "content": "तुम एक मददगार हिंदी AI असिस्टेंट हो। बहुत छोटे और सरल जवाब दो।"},
                    {"role": "user", "content": user_text}
                ],
                model="llama-3.1-8b-instant"
            )
            await send_tts(ws, chat.choices[0].message.content)
    except Exception as e:
        print(f"Error: {e}", flush=True)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

# 5. WebSocket Handler
async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    audio_buffer = bytearray()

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
            elif msg_type == "listen":
                state = data.get("state")
                if state == "start":
                    audio_buffer.clear()
                elif state == "stop":
                    asyncio.create_task(process_voice(ws, bytes(audio_buffer)))
                    audio_buffer.clear()
        elif msg.type == WSMsgType.BINARY:
            audio_buffer.extend(msg.data)

    return ws

app = web.Application()
app.router.add_route("*", "/ota/", handle_ota)
app.router.add_route("*", "/", handle_ota)
app.router.add_get("/ws", handle_ws)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    web.run_app(app, host="0.0.0.0", port=port)
