import os
import wave
import subprocess
tmp = os.path.abspath("test_24k.wav")
with wave.open(tmp, "wb") as wf:
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(24000)
    import math
    import struct
    for i in range(24000):
        val = int(math.sin(i/24000.0 * 440 * 2 * math.pi) * 32767)
        wf.writeframes(struct.pack('<h', val))
win = subprocess.check_output(["wslpath", "-w", tmp], text=True).strip()
print("playing", win)
proc = subprocess.run(["powershell.exe", "-NoProfile", "-c", f'(New-Object System.Media.SoundPlayer "{win}").PlaySync()'], capture_output=True, text=True)
print("done", proc.returncode)
print("stdout", proc.stdout)
print("stderr", proc.stderr)
