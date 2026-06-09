import tempfile
import subprocess
with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
    tmp = f.name
    f.write(b"test")
win = subprocess.check_output(["wslpath", "-w", tmp], text=True).strip()
proc = subprocess.run(["powershell.exe", "-NoProfile", "-c", f'Get-Content "{win}"'], capture_output=True, text=True)
print("stdout:", proc.stdout)
print("stderr:", proc.stderr)
