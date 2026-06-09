#!/usr/bin/env python3
"""
Terminal chatbot: LM Studio LLM + Chatterbox Turbo TTS with voice cloning.
Designed for Ubuntu WSL2 on Windows with RTX 3070 Ti (8 GB VRAM).

Pipeline (3 threads):
  Main   → streams tokens from LM Studio (Windows host), chunks into sentences
  TTS    → consumes sentences, synthesizes audio with Chatterbox Turbo (CUDA)
  Audio  → consumes audio tensors, plays via WSLg PulseAudio or PowerShell fallback

Audio detection (automatic at startup):
  WSLg present  → sounddevice → PulseAudio → Windows audio
  WSLg absent   → temp WAV file → powershell.exe System.Media.SoundPlayer
"""

import os
import re
import sys
import wave
import queue
import tempfile
import subprocess
import threading

import torch
import numpy as np
from openai import OpenAI
from chatterbox.tts_turbo import ChatterboxTurboTTS

# ── Config ────────────────────────────────────────────────────────────────────

LM_STUDIO_URL = "http://192.168.137.1:1234/v1"

REFERENCE_WAV = "reference.wav"    # 10s+ WAV file for voice cloning
SYSTEM_PROMPT = "You are a helpful assistant. Keep responses concise."
MAX_TOKENS    = 512

# ── Audio backend detection ───────────────────────────────────────────────────

def _pulseaudio_available() -> bool:
    """Return True if WSLg PulseAudio socket exists."""
    return False

_USE_SOUNDDEVICE = _pulseaudio_available()

if _USE_SOUNDDEVICE:
    import sounddevice as sd
    print("Audio backend: sounddevice (WSLg PulseAudio)")
else:
    print("Audio backend: PowerShell fallback (no WSLg detected)")

# ── Startup: load models once (stays in VRAM) ─────────────────────────────────

print("Loading Chatterbox Turbo...", end=" ", flush=True)
device = (
    "cuda" if torch.cuda.is_available()
    else "cpu"
)
tts = ChatterboxTurboTTS.from_pretrained(device=device)
if os.path.exists(REFERENCE_WAV):
    tts.prepare_conditionals(REFERENCE_WAV)
llm = OpenAI(base_url=LM_STUDIO_URL, api_key="lm-studio")
print(f"ready on {device}.\n")

# ── Audio playback ─────────────────────────────────────────────────────────────

stop_event = threading.Event()

def _write_wav_16bit(path: str, audio_np: np.ndarray, sr: int) -> None:
    """Write float32 numpy array to a 16-bit mono PCM WAV file (stdlib only)."""
    audio_int16 = (audio_np.clip(-1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)           # 2 bytes = 16-bit
        wf.setframerate(sr)
        wf.writeframes(audio_int16.tobytes())

def _play(wav_tensor: torch.Tensor, sr: int) -> None:
    """
    Play audio synchronously.
    WSLg path:  sounddevice → PulseAudio bridge → Windows audio
    Fallback:   temp WAV → powershell.exe System.Media.SoundPlayer → Windows audio
    """
    if stop_event.is_set():
        return

    audio_np = wav_tensor.squeeze().cpu().numpy()

    if _USE_SOUNDDEVICE:
        sd.play(audio_np, samplerate=sr)
        try:
            stream = sd.get_stream()
            while stream and stream.active:
                if stop_event.is_set():
                    sd.stop()
                    break
                sd.sleep(50)
        except Exception:
            sd.wait()
    else:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_path = f.name
        try:
            _write_wav_16bit(tmp_path, audio_np, sr)
            win_path = subprocess.check_output(
                ["wslpath", "-w", tmp_path], text=True
            ).strip()
            proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-c",
                 f'(New-Object System.Media.SoundPlayer "{win_path}").PlaySync()']
            )
            while proc.poll() is None:
                if stop_event.is_set():
                    proc.kill()
                    break
                import time
                time.sleep(0.05)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

# ── Sentence chunking ──────────────────────────────────────────────────────────

_SENTENCE_END = re.compile(r'(?<=[.!?…])\s+')

def extract_sentences(buf: str, token: str) -> tuple[list[str], str]:
    """
    Append token to buffer; return (complete sentences, remaining buffer).
    Emits a sentence only after punctuation + whitespace, so the TTS thread
    gets clean, complete sentences and starts as early as possible.
    Includes a fallback to split if buffer exceeds ~50 words.
    """
    buf += token
    parts = _SENTENCE_END.split(buf)
    if len(parts) > 1:
        complete = [s.strip() for s in parts[:-1] if s.strip()]
        return complete, parts[-1]
    
    # Fallback for long run-on sentences or code blocks
    words = buf.split()
    if len(words) >= 50:
        return [buf.strip()], ""
        
    return [], buf

# ── Worker: TTS thread ─────────────────────────────────────────────────────────

def tts_worker(sentence_q: queue.Queue, audio_q: queue.Queue) -> None:
    """Consume sentences, synthesize audio, forward to audio_q. None = stop."""
    while True:
        try:
            text = sentence_q.get(timeout=0.1)
        except queue.Empty:
            if stop_event.is_set():
                audio_q.put(None)
                return
            continue

        if text is None or stop_event.is_set():
            audio_q.put(None)
            return

        import sys
        with open(os.devnull, 'w') as fnull:
            old_stdout = sys.stdout
            old_stderr = sys.stderr
            sys.stdout = fnull
            sys.stderr = fnull
            try:
                # Use cached conditionals by omitting audio_prompt_path
                wav = tts.generate(text)
            finally:
                sys.stdout = old_stdout
                sys.stderr = old_stderr
                
        audio_q.put((wav, tts.sr))

# ── Worker: Audio thread ───────────────────────────────────────────────────────

def audio_worker(audio_q: queue.Queue) -> None:
    """Consume audio tensors, play them sequentially. None = stop."""
    while True:
        try:
            item = audio_q.get(timeout=0.1)
        except queue.Empty:
            if stop_event.is_set():
                return
            continue

        if item is None or stop_event.is_set():
            return

        _play(*item)

# ── Main loop ──────────────────────────────────────────────────────────────────

conversation: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]

print("Terminal chatbot ready. Ctrl-C to quit.\n")

t_tts = None
t_audio = None

def _estimate_tokens(conv: list[dict]) -> int:
    return int(sum(len(msg.get("content", "").split()) * 1.3 for msg in conv))

while True:
    try:
        user_input = input("You: ").strip()
        if not user_input:
            continue

        # Interrupt any ongoing playback
        stop_event.set()
        if t_tts is not None and t_tts.is_alive():
            t_tts.join()
        if t_audio is not None and t_audio.is_alive():
            t_audio.join()
        stop_event.clear()

        conversation.append({"role": "user", "content": user_input})

        # Trim conversation if it gets too long (~3000 tokens)
        while _estimate_tokens(conversation) > 3000 and len(conversation) > 3:
            # Pop the oldest exchange (user + assistant) after system prompt
            conversation.pop(1)
            conversation.pop(1)

        sentence_q: queue.Queue = queue.Queue()
        audio_q:    queue.Queue = queue.Queue()

        t_tts   = threading.Thread(target=tts_worker,   args=(sentence_q, audio_q), daemon=True)
        t_audio = threading.Thread(target=audio_worker, args=(audio_q,),             daemon=True)
        t_tts.start()
        t_audio.start()

        print("Bot: ", end="", flush=True)

        full_reply = ""
        buf = ""

        stream = llm.chat.completions.create(
            model="nvidia/nemotron-3-nano-4b",
            messages=conversation,
            stream=True,
            temperature=0.7,
            max_tokens=MAX_TOKENS,
        )

        for chunk in stream:
            token = chunk.choices[0].delta.content or ""
            print(token, end="", flush=True)
            full_reply += token
            sentences, buf = extract_sentences(buf, token)
            for s in sentences:
                sentence_q.put(s)

        if buf.strip():
            sentence_q.put(buf.strip())

        sentence_q.put(None)
        print()

        conversation.append({"role": "assistant", "content": full_reply})

    except KeyboardInterrupt:
        print("\nBye!")
        sys.exit(0)
