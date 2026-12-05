import asyncio
import json
import os
import subprocess
import sys
import websockets

MCP_ENDPOINT = os.environ.get("MCP_ENDPOINT")

async def bridge():
    if not MCP_ENDPOINT:
        print("Error: MCP_ENDPOINT not set!")
        return

    process = await asyncio.create_subprocess_exec(
        sys.executable, "music_server.py",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=sys.stderr
    )

    while True:
        try:
            async with websockets.connect(MCP_ENDPOINT, ping_interval=20, ping_timeout=20) as ws:
                print("Connected to XiaoZhi MCP!")
                
                async def ws_to_proc():
                    async for message in ws:
                        process.stdin.write((message + "\n").encode())
                        await process.stdin.drain()

                async def proc_to_ws():
                    while True:
                        line = await process.stdout.readline()
                        if not line:
                            break
                        await ws.send(line.decode().strip())

                await asyncio.gather(ws_to_proc(), proc_to_ws())
        except Exception as e:
            print(f"Reconnecting in 5s... ({e})")
            await asyncio.sleep(5)

if __name__ == "__main__":
    asyncio.run(bridge())
