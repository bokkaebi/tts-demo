import os
import wave
import subprocess
tmp = os.path.abspath("test.wav")
with wave.open(tmp, "wb") as wf:
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(44100)
    import math
    import struct
    for i in range(44100):
        val = int(math.sin(i/44100.0 * 440 * 2 * math.pi) * 32767)
        wf.writeframes(struct.pack('<h', val))
win = subprocess.check_output(["wslpath", "-w", tmp], text=True).strip()
print("playing", win)
proc = subprocess.run(["powershell.exe", "-NoProfile", "-c", f'(New-Object System.Media.SoundPlayer "{win}").PlaySync()'])
print("done", proc.returncode)
