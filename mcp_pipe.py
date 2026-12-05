import asyncio
import os
import sys
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import websockets

MCP_ENDPOINT = os.environ.get("MCP_ENDPOINT")

# Render Web Service के लिए एक छोटा HTTP सर्वर (ताकि Port error न आए)
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"XiaoZhi Music MCP is Running!")
    def log_message(self, format, *args):
        pass

def start_http_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()

async def bridge():
    if not MCP_ENDPOINT:
        print("Error: MCP_ENDPOINT not set!", flush=True)
        return

    while True:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "music_server.py",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=sys.stderr
        )
        try:
            async with websockets.connect(MCP_ENDPOINT, ping_interval=20, ping_timeout=20) as ws:
                print("Connected to XiaoZhi MCP successfully!", flush=True)

                async def ws_to_proc():
                    async for message in ws:
                        if process.stdin and not process.stdin.is_closing():
                            process.stdin.write((message + "\n").encode())
                            await process.stdin.drain()

                async def proc_to_ws():
                    while True:
                        line = await process.stdout.readline()
                        if not line:
                            break
                        text = line.decode().strip()
                        if text:
                            await ws.send(text)

                await asyncio.gather(ws_to_proc(), proc_to_ws())
        except Exception as e:
            print(f"Connection/Pipe error: {e}. Reconnecting in 5s...", flush=True)
        finally:
            if process.returncode is None:
                process.terminate()
            await asyncio.sleep(5)

if __name__ == "__main__":
    threading.Thread(target=start_http_server, daemon=True).start()
    asyncio.run(bridge())
