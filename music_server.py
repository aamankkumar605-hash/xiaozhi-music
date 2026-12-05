import sys
import json
import yt_dlp

def search_song(song_name):
    ydl_opts = {
        import sys
import json
import yt_dlp

def search_song(song_name):
    ydl_opts = {
        'format': 'bestaudio[abr<=64]/bestaudio/best',
        'noplaylist': True,
        'quiet': True,
        'default_search': 'ytsearch1',
        'extractor_args': {'youtube': {'player_client': ['android', 'web']}},
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch1:{song_name} audio", download=False)
            if 'entries' in info and len(info['entries']) > 0:
                video = info['entries'][0]
                return f" गाना मिल गया: {video.get('title', song_name)} | Audio URL: {video['url']}"
            return "गाना नहीं मिला।"
    except Exception as e:
        return f"Error: {str(e)}"
        

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method")

        if method == "initialize":
            res = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "MusicPlayer", "version": "1.0.0"}
                }
            }
            print(json.dumps(res), flush=True)

        elif method == "tools/list":
            res = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [{
                        "name": "play_music",
                        "description": "गाने का नाम या कलाकार के नाम से ऑनलाइन गाना ढूंढता है और ऑडियो स्ट्रीमिंग URL देता है।",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "song_name": {"type": "string", "description": "गाने का नाम"}
                            },
                            "required": ["song_name"]
                        }
                    }]
                }
            }
            print(json.dumps(res), flush=True)

        elif method == "tools/call":
            args = req.get("params", {}).get("arguments", {})
            song_name = args.get("song_name", "")
            result_text = search_song(song_name)
            res = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": result_text}]
                }
            }
            print(json.dumps(res), flush=True)
    except Exception as e:
        pass
