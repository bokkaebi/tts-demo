import asyncio
import websockets
import json

async def test():
    uri = "ws://localhost:8000/ws/chat"
    async with websockets.connect(uri) as websocket:
        await websocket.send(json.dumps({"text": "Hello!"}))
        print("Sent Hello!")
        while True:
            response = await websocket.recv()
            data = json.loads(response)
            if data["type"] == "text":
                print(data["text"], end="", flush=True)
            elif data["type"] == "audio":
                print("\n[Received Audio Chunk]")
            elif data["type"] == "done":
                print("\n[Done]")
                break

asyncio.run(test())
