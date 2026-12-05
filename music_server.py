import sys
import yt_dlp
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("MusicPlayer")

@mcp.tool()
def play_music(song_name: str) -> str:
    """
    गाने का नाम या कलाकार के नाम से ऑनलाइन गाना ढूंढता है और कम डेटा वाला ऑडियो स्ट्रीमिंग URL देता है।
    """
    ydl_opts = {
        'format': 'bestaudio[abr<=64]/bestaudio/best',
        'noplaylist': True,
        'quiet': True,
        'default_search': 'ytsearch1',
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(song_name, download=False)
            if 'entries' in info and len(info['entries']) > 0:
                video = info['entries'][0]
                return f"Playing: {video.get('title', song_name)} | URL: {video['url']}"
            return "गाना नहीं मिला।"
    except Exception as e:
        return f"Error: {str(e)}"

if __name__ == "__main__":
    mcp.run(transport="stdio")
