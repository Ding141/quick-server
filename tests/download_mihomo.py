"""Optional local test fixture: fetch official Windows core into ignored .test-tools."""
import hashlib
import io
import json
from pathlib import Path
import urllib.request
import zipfile

root = Path(__file__).resolve().parents[1] / '.test-tools'
root.mkdir(exist_ok=True)
with urllib.request.urlopen('https://api.github.com/repos/MetaCubeX/mihomo/releases/latest', timeout=30) as response:
    release = json.load(response)
assets = release['assets']
candidates = [a for a in assets if a['name'].startswith(('mihomo-windows-amd64-v1-', 'mihomo-windows-amd64-compatible-')) and a['name'].endswith('.zip')]
if not candidates:
    raise SystemExit('No compatible official Windows test binary')
asset = candidates[0]
assert asset['browser_download_url'].startswith('https://github.com/MetaCubeX/mihomo/releases/download/')
with urllib.request.urlopen(asset['browser_download_url'], timeout=90) as response:
    raw = response.read(128 * 1024 * 1024)
if asset.get('digest'):
    assert asset['digest'] == 'sha256:' + hashlib.sha256(raw).hexdigest()
with zipfile.ZipFile(io.BytesIO(raw)) as archive:
    names = [n for n in archive.namelist() if n.endswith('.exe') and '/' not in n and '\\' not in n]
    assert len(names) == 1
    (root / 'mihomo.exe').write_bytes(archive.read(names[0]))
print('Official test core:', release['tag_name'], asset['name'])
print('SHA256:', hashlib.sha256(raw).hexdigest())
