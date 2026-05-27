"""[PoC phase 5a] Electron ↔ Python WebSocket 브리지 (스트리밍 에코 스텁).

JS(렌더러)가 ws://127.0.0.1:<port>/ws 로 {method, args} 를 보내면 처리하고,
Py→JS 는 {fn, args} 로 보내 렌더러가 window[fn](...args) 를 호출한다(chat.js 의
addUserMessage/startJarvisStreaming/appendToStreaming/finishStreaming 등).

5a 는 LLM 없이 "에코"로 스트리밍 왕복만 검증. 5b 에서 실제 JarvisApp 을 이 자리에 연결한다.
"""
import sys
import asyncio

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn

app = FastAPI()


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    await websocket.accept()

    async def call(fn, *args):
        await websocket.send_json({"fn": fn, "args": list(args)})

    try:
        while True:
            msg = await websocket.receive_json()
            method = msg.get("method")
            args = msg.get("args", []) or []

            if method == "on_send_message":
                text = args[0] if args else ""
                await call("addUserMessage", text)
                await call("setThinking", True)
                await call("startJarvisStreaming", "m1")
                reply = "에코: " + text + "  —  WebSocket 브리지 동작 중 ✓"
                for ch in reply:
                    await call("appendToStreaming", "m1", ch)
                    await asyncio.sleep(0.015)
                await call("finishStreaming", "m1")
                await call("setThinking", False)

            elif method == "on_reset":
                await call("clearConversation")

            # on_ready / on_voice_toggle / on_open_* / on_exit 등은 5a 에선 무시(stub)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print("[backend] ws error:", e, flush=True)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8137
    print(f"[backend] WS on ws://127.0.0.1:{port}/ws", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
