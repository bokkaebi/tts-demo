# Terminal Chatbot: LM Studio + Chatterbox TTS with Voice Cloning

## Project goal

A terminal-based chatbot that streams responses from a locally hosted LLM and speaks
them aloud in a cloned voice using a reference audio file. All inference runs locally —
no cloud APIs.

---

## Environment

| Component | Spec |
|---|---|
| Host OS | Windows 11 |
| Runtime OS | Ubuntu 24.04 LTS in WSL2 |
| GPU | NVIDIA RTX 3070 Ti (laptop) |
| VRAM | 8 GB |
| CUDA | Yes — via Windows NVIDIA driver exposed to WSL2 |

> **Do not install the NVIDIA CUDA toolkit or GPU driver inside WSL2.**
> WSL2 forwards CUDA calls to the Windows driver automatically since driver ≥ 470.
> Installing a Linux GPU driver inside WSL2 will break this.

### VRAM budget

Both the LLM (LM Studio, running on Windows) and the TTS model (Chatterbox Turbo,
running in WSL2) share the 8 GB VRAM across the WSL2 boundary.

| Component | VRAM usage |
|---|---|
| Chatterbox Turbo (350M params, float16) | ~1.5 GB |
| LLM at Q4_K_M quantization, 7B | ~4.5 GB |
| Headroom | ~2 GB |

**Recommended LM Studio model:** any 7B GGUF at Q4_K_M quantization
(e.g. `Llama-3.1-8B-Instruct-Q4_K_M.gguf`).
Do NOT load a 13B+ model — it will OOM. If you want 13B, use Q2_K (~5 GB) and accept
lower output quality.

In LM Studio: set "GPU layers" to maximum to keep all model layers in VRAM.

---

## WSL2-specific considerations

### Audio routing

WSL2 does not expose Windows audio devices as ALSA/POSIX devices. Two solutions:

**Option A — WSLg (Windows 11, default):**
WSLg ships a PulseAudio server that bridges WSL2 audio to Windows. When WSLg is active,
a PulseAudio socket exists at `/run/user/1000/pulse/native`. PortAudio (used by
`sounddevice`) routes through this automatically once `libportaudio2` is installed.

```bash
# Verify WSLg audio is running:
ls /run/user/1000/pulse/native   # should exist
```

**Option B — PowerShell fallback (Windows 10 or WSLg not available):**
Write each audio chunk to a temp WAV file and invoke `powershell.exe` from WSL2 to play
it on the Windows side using `System.Media.SoundPlayer`. This works on all WSL2 versions
but adds ~50 ms of file-I/O overhead per chunk.

The code in `chatbot.py` detects which option to use at startup automatically.

### LM Studio URL

LM Studio runs on the Windows host, not inside WSL2. From WSL2, `localhost` does **not**
resolve to the Windows host by default — it resolves to the WSL2 VM itself.

Two ways to reach LM Studio from WSL2:

**Option A — Windows 11 mirrored networking mode (recommended):**
With WSL ≥ 2.0.0 and Windows 11 22H2+, enable mirrored mode:
```ini
# In %USERPROFILE%\.wslconfig on Windows:
[wsl2]
networkingMode=mirrored
```
Then `localhost:1234` works directly from WSL2.

**Option B — Windows host IP (works on all WSL2 versions):**
```bash
# Run this in WSL2 to get the Windows host IP:
grep nameserver /etc/resolv.conf | awk '{print $2}'
# Typical output: 172.22.48.1
```
Paste that IP into `LM_STUDIO_URL` in `chatbot.py`.

Also: in LM Studio server settings, change the bind address from `127.0.0.1` to
`0.0.0.0` so it listens on the network interface that WSL2 can reach.

### CUDA in WSL2

The Windows NVIDIA driver is forwarded automatically. Verify with:
```bash
nvidia-smi          # should show RTX 3070 Ti from inside WSL2
```
If `nvidia-smi` is not found, install the stub:
```bash
sudo apt install nvidia-utils-535   # match your Windows driver major version
```

---

## Architecture overview

Chatterbox is a **TTS (text-to-speech) model**, not an LLM. It runs as a Python library
inside WSL2. LM Studio hosts the LLM on the Windows host and exposes an OpenAI-compatible
HTTP API that WSL2 connects to over the virtual network.

```
User input (WSL2 terminal)
     │
     ▼
LM Studio — Windows host, port 1234
  OpenAI-compatible streaming API
  Model: 7B GGUF, Q4_K_M
     │
     │  token stream (streamed, not buffered)
     ▼
Sentence chunker  ─── runs in main thread (WSL2)
  Accumulates tokens into a string buffer.
  Emits a sentence when punctuation + whitespace is detected.
     │
     │  sentence strings → sentence_queue (thread-safe Queue)
     ▼
TTS worker thread (WSL2, CUDA)
  Chatterbox Turbo (350M params)
  Voice cloning via reference.wav on each call
     │
     │  (wav_tensor, sample_rate) → audio_queue (thread-safe Queue)
     ▼
Audio player thread (WSL2)
  WSLg path:  sounddevice → PulseAudio → Windows audio
  Fallback:   temp WAV file → powershell.exe → Windows audio
     │
     ▼
Speakers (Windows audio)
```

### Threading model

| Thread | Responsibility |
|---|---|
| Main | Streams tokens from LM Studio, chunks sentences, fills `sentence_queue` |
| TTS | Dequeues sentences, synthesizes audio with Chatterbox Turbo, fills `audio_queue` |
| Audio | Dequeues audio tensors, plays them sequentially |

Threads communicate via two `queue.Queue` instances. `None` is the sentinel value to
signal each worker to stop. The main thread calls `.join()` on both workers before
prompting for the next input.

### Latency design (time-to-first-audio)

1. **Chatterbox Turbo** — 1-step mel decoder vs 10 diffusion steps in the base model.
2. **Sentence-level chunking** — TTS starts after the first complete sentence, not the
   full response. LLMs typically open with short sentences so first audio arrives fast.
3. **Pipelined threads** — sentence 2 synthesizes while sentence 1 plays.
4. **Model loaded once at startup** — Chatterbox stays resident in VRAM.
5. **CUDA on RTX 3070 Ti** — `device="cuda"` is selected automatically.

### Known limitation: voice embedding not cached

The public Chatterbox API re-encodes `reference.wav` on every `tts.generate()` call.
There is no public method to pre-compute the embedding at startup. Workaround: inspect
`chatterbox/tts_turbo.py` internals and cache the embedding tensor manually (not
implemented here — see Suggested improvements).

---

## File structure

```
project/
├── chatbot.py          # Main script — complete implementation
├── requirements.txt    # Python dependencies
├── reference.wav       # Voice cloning reference audio (you provide this)
└── PROJECT_SPEC.md     # This file
```

`reference.wav` requirements:
- Format: WAV (recommended)
- Duration: 10 seconds minimum; 20–30 seconds ideal
- Content: clean speech of the target voice, minimal background noise
- Sample rate: 22050 Hz or 44100 Hz (Chatterbox will resample if needed)

---

## Tech stack

| Component | Library / Tool |
|---|---|
| LLM inference | LM Studio (Windows app) |
| LLM API client | `openai` Python SDK ≥ 1.0.0 |
| TTS | `chatterbox-tts` (PyPI) |
| Audio — WSLg path | `sounddevice` + `libportaudio2` |
| Audio — fallback path | `wave` (stdlib) + `powershell.exe` |
| GPU tensors | `torch` + `torchaudio` (CUDA 12.x wheels) |

---

## Installation

### 1. LM Studio (Windows)

1. Download from https://lmstudio.ai and install on Windows.
2. Load a 7B GGUF model at Q4_K_M quantization.
3. Open **Local Server**, change bind address to `0.0.0.0`, click **Start Server**.
4. Confirm it shows: `Listening on 0.0.0.0:1234`.

### 2. WSL2 Ubuntu — system dependencies

```bash
sudo apt update
sudo apt install -y python3-pip python3-venv libportaudio2
```

`libportaudio2` is required by `sounddevice`. Install it even if using the PowerShell
fallback — the import of `sounddevice` at the top of the file will fail without it.

### 3. Python virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 4. PyTorch with CUDA 12.x

```bash
# Install PyTorch CUDA wheels before chatterbox-tts pulls in a CPU build
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu121
```

### 5. Remaining dependencies

```bash
pip install openai chatterbox-tts sounddevice
```

### 6. Verify GPU access

```bash
python3 -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
# Expected: True  NVIDIA GeForce RTX 3070 Ti
```

### 7. Find your LM Studio URL

```bash
grep nameserver /etc/resolv.conf | awk '{print $2}'
# Example output: 172.22.48.1
```

Paste this IP into `LM_STUDIO_URL` in `chatbot.py` (or use `localhost` if you enabled
mirrored networking mode).

### 8. Place reference audio and run

```bash
cp /path/to/your/voice.wav reference.wav
python3 chatbot.py
```

---

## Configuration constants (top of chatbot.py)

```python
# WSL2: LM Studio runs on Windows host.
# Option A — mirrored networking (Windows 11 22H2+): use localhost
# Option B — standard WSL2: paste IP from: grep nameserver /etc/resolv.conf | awk '{print $2}'
LM_STUDIO_URL = "http://172.22.48.1:1234/v1"   # ← replace with your host IP

REFERENCE_WAV = "reference.wav"    # path to voice cloning audio (10s+ WAV)
SYSTEM_PROMPT = "You are a helpful assistant. Keep responses concise."
MAX_TOKENS    = 512
```

---

## Complete implementation

### chatbot.py

```python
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
import struct
import tempfile
import subprocess
import threading

import torch
import numpy as np
from openai import OpenAI
from chatterbox.tts_turbo import ChatterboxTurboTTS

# ── Config ────────────────────────────────────────────────────────────────────

# WSL2: LM Studio runs on the Windows host, not on localhost.
# Option A (mirrored networking, Windows 11 22H2+): http://localhost:1234/v1
# Option B (all WSL2): run  grep nameserver /etc/resolv.conf | awk '{print $2}'
#           then paste that IP below.
LM_STUDIO_URL = "http://172.22.48.1:1234/v1"   # ← update this

REFERENCE_WAV = "reference.wav"    # 10s+ WAV file for voice cloning
SYSTEM_PROMPT = "You are a helpful assistant. Keep responses concise."
MAX_TOKENS    = 512

# ── Audio backend detection ───────────────────────────────────────────────────

def _pulseaudio_available() -> bool:
    """Return True if WSLg PulseAudio socket exists."""
    uid = os.getuid()
    return os.path.exists(f"/run/user/{uid}/pulse/native")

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
llm = OpenAI(base_url=LM_STUDIO_URL, api_key="lm-studio")
print(f"ready on {device}.\n")

# ── Audio playback ─────────────────────────────────────────────────────────────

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
    audio_np = wav_tensor.squeeze().cpu().numpy()

    if _USE_SOUNDDEVICE:
        sd.play(audio_np, samplerate=sr)
        sd.wait()
    else:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_path = f.name
        try:
            _write_wav_16bit(tmp_path, audio_np, sr)
            # wslpath converts the Linux temp path to a Windows path
            win_path = subprocess.check_output(
                ["wslpath", "-w", tmp_path], text=True
            ).strip()
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-c",
                 f'(New-Object System.Media.SoundPlayer "{win_path}").PlaySync()'],
                capture_output=True,
            )
        finally:
            os.unlink(tmp_path)

# ── Sentence chunking ──────────────────────────────────────────────────────────

_SENTENCE_END = re.compile(r'(?<=[.!?…])\s+')

def extract_sentences(buf: str, token: str) -> tuple[list[str], str]:
    """
    Append token to buffer; return (complete sentences, remaining buffer).
    Emits a sentence only after punctuation + whitespace, so the TTS thread
    gets clean, complete sentences and starts as early as possible.
    """
    buf += token
    parts = _SENTENCE_END.split(buf)
    if len(parts) > 1:
        complete = [s.strip() for s in parts[:-1] if s.strip()]
        return complete, parts[-1]
    return [], buf

# ── Worker: TTS thread ─────────────────────────────────────────────────────────

def tts_worker(sentence_q: queue.Queue, audio_q: queue.Queue) -> None:
    """Consume sentences, synthesize audio, forward to audio_q. None = stop."""
    while True:
        text = sentence_q.get()
        if text is None:
            audio_q.put(None)
            return
        wav = tts.generate(text, audio_prompt_path=REFERENCE_WAV)
        audio_q.put((wav, tts.sr))

# ── Worker: Audio thread ───────────────────────────────────────────────────────

def audio_worker(audio_q: queue.Queue) -> None:
    """Consume audio tensors, play them sequentially. None = stop."""
    while True:
        item = audio_q.get()
        if item is None:
            return
        _play(*item)

# ── Main loop ──────────────────────────────────────────────────────────────────

conversation: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]

print("Terminal chatbot ready. Ctrl-C to quit.\n")

while True:
    try:
        user_input = input("You: ").strip()
        if not user_input:
            continue

        conversation.append({"role": "user", "content": user_input})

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
            model="local-model",    # LM Studio ignores this; model is set in the UI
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

        t_tts.join()
        t_audio.join()

        conversation.append({"role": "assistant", "content": full_reply})

    except KeyboardInterrupt:
        print("\nBye!")
        sys.exit(0)
```

### requirements.txt

```
# Install PyTorch CUDA wheels FIRST (before chatterbox-tts pulls in a CPU build):
#   pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu121
#
# Then install the rest:
#   pip install -r requirements.txt

openai>=1.0.0
chatterbox-tts
sounddevice
```

`torch` and `torchaudio` are intentionally omitted from this file to prevent pip from
downloading the CPU-only wheels. Always install them separately with the CUDA index URL.

---

## Suggested improvements (ordered by impact)

### 1. Cache the voice embedding at startup

`tts.generate(text, audio_prompt_path=REFERENCE_WAV)` re-encodes `reference.wav` on every
sentence. Inspect `chatterbox/tts_turbo.py` to find the internal embedding method, call it
once at startup, and pass the cached tensor on subsequent calls.
Expected benefit: removes ~50–100 ms latency from every TTS call after the first.

### 2. Resolve LM Studio URL automatically

Replace the hardcoded IP with runtime detection:
```python
def _get_host_ip() -> str:
    try:
        return subprocess.check_output(
            "grep nameserver /etc/resolv.conf | awk '{print $2}'",
            shell=True, text=True
        ).strip().split("\n")[0]
    except Exception:
        return "localhost"

LM_STUDIO_URL = f"http://{_get_host_ip()}:1234/v1"
```

### 3. Interrupt playback mid-response

Currently all queued audio plays before the next prompt is shown. Add a
`threading.Event` that the main thread can set to flush the sentence and audio queues,
stopping playback immediately when the user starts typing.

### 4. Chunking fallback for long sentences

The current chunker only splits on `[.!?…]`. Add a max-token-count fallback: if the
buffer exceeds ~50 words without hitting punctuation, emit it anyway to avoid TTS
starvation on run-on sentences or code blocks.

### 5. Trim conversation history

`conversation` grows unboundedly. LM Studio will error when the token count exceeds the
model's context window. Always keep the system prompt (index 0) and trim old turns from
the middle when total estimated tokens exceed a threshold (e.g. 3000 tokens).

---

## Debugging

### `torch.cuda.is_available()` returns False

CUDA is not visible to WSL2. Check:
```bash
nvidia-smi                          # must show GPU from inside WSL2
python3 -c "import torch; print(torch.__version__)"   # must end in +cu121 or similar
```
If `torch.__version__` ends in `+cpu`, you installed the CPU wheel. Reinstall:
```bash
pip uninstall torch torchaudio
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu121
```

### Connection refused to LM Studio

```
openai.APIConnectionError: Connection refused
```
- Confirm LM Studio server is running (green indicator).
- Confirm LM Studio is bound to `0.0.0.0`, not `127.0.0.1`.
- Run `grep nameserver /etc/resolv.conf | awk '{print $2}'` and update `LM_STUDIO_URL`.
- Test connectivity: `curl http://<host-ip>:1234/v1/models` from WSL2.

### No audio on PowerShell path

`System.Media.SoundPlayer` only supports 8-bit and 16-bit PCM WAV. The `_write_wav_16bit`
function in `chatbot.py` ensures this format. If still silent:
```bash
# Test PowerShell audio independently from WSL2:
powershell.exe -c '(New-Object System.Media.SoundPlayer "C:\\Windows\\Media\\chimes.wav").PlaySync()'
```
If that fails, check Windows audio device settings.

### sounddevice: no output on WSLg path

```bash
# Check PulseAudio socket:
ls /run/user/$(id -u)/pulse/native
   
# Test PulseAudio directly:
paplay /usr/share/sounds/alsa/Front_Left.wav
```
If `paplay` also fails, WSLg audio is not working. Fall back to the PowerShell path by
temporarily removing the PulseAudio socket check in `_pulseaudio_available()`.

### `libportaudio2` not found

```
OSError: libasound.so.2: cannot open shared object file
```
```bash
sudo apt install libportaudio2 libasound2-dev
```

### CUDA out of memory

LM Studio and Chatterbox Turbo are competing for VRAM. Options:
- Reduce GPU layers in LM Studio (partial CPU offload).
- Switch to a Q3_K_M or Q2_K quantized LLM (~3–4 GB).
- Close other GPU workloads on Windows.