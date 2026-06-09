# TTS Demo

Web Demo for TTS

## Setup

```bash
git clone https://github.com/bokkaebi/tts-demo.git
cd tts-demo

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

## Running

```bash
uvicorn server:app --host 127.0.0.1 --port 8000
```