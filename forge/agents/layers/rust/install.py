"""Used while building only. The one fingerprint below fixes the list of the release, and the list fixes every file."""
import hashlib
import io
from pathlib import Path
import platform
import subprocess
import tarfile
import tempfile
import tomllib
import urllib.request

VERSION, LIST = '1.99.1', 'fb152be80975c194aa5fc684b2aec3a6e14e2b855efe2faa4e5f8ae6e590f463'
PLACE = Path('/usr/local/rust')


def fetch(url, expected):
    if not url.startswith('https://static.rust-lang.org/dist/'):
        raise SystemExit('another address: ' + url)
    data = urllib.request.urlopen(url, timeout=300).read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit(url + ' is not the expected file')
    return data


release = tomllib.loads(fetch(f'https://static.rust-lang.org/dist/channel-rust-{VERSION}.toml', LIST).decode())
for part in ('rustc', 'rust-std', 'cargo', 'rustfmt-preview', 'clippy-preview'):
    file = release['pkg'][part]['target'][platform.machine() + '-unknown-linux-gnu']
    with tempfile.TemporaryDirectory() as folder, tarfile.open(fileobj=io.BytesIO(fetch(file['xz_url'], file['xz_hash'])), mode='r:xz') as pack:
        pack.extractall(folder, filter='tar')
        inside, = Path(folder).iterdir()
        subprocess.run([inside / 'install.sh', f'--prefix={PLACE}', '--disable-ldconfig'], check=True, stdout=subprocess.DEVNULL)
subprocess.run(['rm', '-rf', PLACE / 'share/doc', PLACE / 'share/man', PLACE / 'etc'], check=True)
(PLACE / 'version').write_text(VERSION + '\n')
