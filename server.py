import os
import sys
import uuid
import wave
import json
import base64
import asyncio
import numpy as np
from fastapi import FastAPI, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
import torch
from openai import AsyncOpenAI

# Prevent tqdm output from chatterbox
with open(os.devnull, 'w') as fnull:
    old_stdout = sys.stdout
    old_stderr = sys.stderr
    sys.stdout = fnull
    sys.stderr = fnull
    try:
        from chatterbox.tts_turbo import ChatterboxTurboTTS
    finally:
        sys.stdout = old_stdout
        sys.stderr = old_stderr

app = FastAPI()

# Mount frontend
app.mount("/web", StaticFiles(directory="web", html=True), name="web")

# --- Initialize TTS and LLM ---
device = "cuda" if torch.cuda.is_available() else "cpu"
print(f"Loading TTS on {device}...")
with open(os.devnull, 'w') as fnull:
    old_stdout = sys.stdout
    old_stderr = sys.stderr
    sys.stdout = fnull
    sys.stderr = fnull
    try:
        tts = ChatterboxTurboTTS.from_pretrained(device=device)
    finally:
        sys.stdout = old_stdout
        sys.stderr = old_stderr

# Try to load default reference.wav if it exists
if os.path.exists("reference.wav"):
    tts.prepare_conditionals("reference.wav")
    print("Loaded default reference.wav")
else:
    print("No default reference.wav found. Please upload one via the UI.")

LM_STUDIO_URL = "http://192.168.137.1:1234/v1"
llm = AsyncOpenAI(base_url=LM_STUDIO_URL, api_key="not-needed")
SYSTEM_PROMPT = "You are a helpful assistant. Keep responses concise."

conversation_history = [{"role": "system", "content": SYSTEM_PROMPT}]

def _write_wav_buffer(audio_np, sr) -> bytes:
    import io
    buf = io.BytesIO()
    audio_int16 = (audio_np.clip(-1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(audio_int16.tobytes())
    return buf.getvalue()

def extract_sentences(buf: str, new_text: str):
    import re
    buf += new_text
    sentences = []
    while True:
        match = re.search(r'(?<=[.!?])\s+', buf)
        if match:
            split_idx = match.start()
            sentence = buf[:split_idx].strip()
            if sentence:
                sentences.append(sentence)
            buf = buf[match.end():]
        else:
            break
    if len(buf) > 150:
        match = re.search(r'(?<=[,;:\-])\s+', buf)
        if match:
            split_idx = match.start()
            sentence = buf[:split_idx].strip()
            if sentence:
                sentences.append(sentence)
            buf = buf[match.end():]
    return sentences, buf

@app.post("/upload_voice")
async def upload_voice(file: UploadFile = File(...)):
    tmp_path = f"tmp_{uuid.uuid4().hex}.wav"
    try:
        content = await file.read()
        with open(tmp_path, "wb") as f:
            f.write(content)
        tts.prepare_conditionals(tmp_path)
        print("Updated reference voice!")
        return {"status": "success", "message": "Voice reference updated successfully."}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

@app.websocket("/ws/chat")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            user_text = msg.get("text", "").strip()
            sys_prompt = msg.get("system_prompt", "You are a helpful assistant. Keep responses concise.")
            tts_params = msg.get("tts_params", {})

            if not user_text:
                continue
            
            if conversation_history and conversation_history[0]["role"] == "system":
                conversation_history[0]["content"] = sys_prompt
            
            conversation_history.append({"role": "user", "content": user_text})
            
            loop = asyncio.get_event_loop()
            audio_queue: asyncio.Queue = asyncio.Queue()
            
            async def tts_worker():
                while True:
                    sentence = await audio_queue.get()
                    if sentence is None:
                        break
                    if tts.conds is not None:
                        def generate_tts():
                            with open(os.devnull, 'w') as fnull:
                                old_stdout, old_stderr = sys.stdout, sys.stderr
                                sys.stdout, sys.stderr = fnull, fnull
                                try:
                                    return tts.generate(
                                        sentence,
                                        temperature=tts_params.get("temperature", 0.8),
                                        exaggeration=tts_params.get("exaggeration", 0.0),
                                        repetition_penalty=tts_params.get("repetition_penalty", 1.2),
                                        top_p=tts_params.get("top_p", 0.95),
                                        top_k=tts_params.get("top_k", 1000),
                                        cfg_weight=tts_params.get("cfg_weight", 0.0)
                                    )
                                finally:
                                    sys.stdout, sys.stderr = old_stdout, old_stderr
                        
                        wav = await loop.run_in_executor(None, generate_tts)
                        audio_np = wav.squeeze().cpu().numpy()
                        wav_bytes = _write_wav_buffer(audio_np, tts.sr)
                        b64_audio = base64.b64encode(wav_bytes).decode('ascii')
                        await websocket.send_text(json.dumps({"type": "audio", "audio": b64_audio}))
                    audio_queue.task_done()
                    
            tts_task = asyncio.create_task(tts_worker())
            
            try:
                stream = await llm.chat.completions.create(
                    model="nvidia/nemotron-3-nano-4b",
                    messages=conversation_history,
                    stream=True,
                    temperature=0.7,
                    max_tokens=256,
                    timeout=15.0
                )
                
                full_reply = ""
                buf = ""
                
                async for chunk in stream:
                    token = chunk.choices[0].delta.content or ""
                    full_reply += token
                    if token:
                        await websocket.send_text(json.dumps({"type": "text", "text": token}))
                    
                    sentences, buf = extract_sentences(buf, token)
                    for sentence in sentences:
                        await audio_queue.put(sentence)
                        
                if buf.strip():
                    await audio_queue.put(buf.strip())
                    
                await audio_queue.put(None)
                await tts_task
                
                await websocket.send_text(json.dumps({"type": "done"}))
                conversation_history.append({"role": "assistant", "content": full_reply})
                
                # Trim history to avoid context overflow
                if len(conversation_history) > 21:
                    conversation_history.pop(1)
                    conversation_history.pop(1)
            except Exception as e:
                print(f"Error during LLM generation: {e}")
                await websocket.send_text(json.dumps({"type": "error", "message": str(e)}))
                if conversation_history and conversation_history[-1]["role"] == "user":
                    conversation_history.pop()  # Remove failed user message
                await audio_queue.put(None)
                await tts_task

    except WebSocketDisconnect:
        print("Client disconnected")
