"""Paths and durable local artifacts for the dub runner."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
from functools import lru_cache
import wave

ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent
ASSETS = WORKSPACE / 'local-assets'
WK = Path(os.environ.get('DUB_WOLVENKIT', str(ASSETS/'WolvenKit'/'WolvenKit.CLI.exe'))).resolve()
DECODER = Path(os.environ.get('DUB_VGMSTREAM', str(ASSETS/'vgmstream'/'vgmstream-cli.exe'))).resolve()
WEM_TOOLS = Path(os.environ.get('DUB_WEM_TOOLS', str(ASSETS/'wem-encoder'))).resolve()
VOICE_MODEL = (ASSETS/'models'/'voice').resolve()
VOICE_PY = Path(sys.executable)


@lru_cache(maxsize=1)
def model_lock():
    files = ('config.json','audiovae.pth','model.safetensors','tokenizer.json')
    missing = [name for name in files if not (VOICE_MODEL/name).is_file()]
    need(not missing, f'Install the local VoxPocket snapshot in {VOICE_MODEL}. Missing {", ".join(missing)}.')
    cached = {name: sha(VOICE_MODEL/name) for name in files}
    return cached


def need(condition, message):
    if not condition:
        raise ValueError(message)


def check_spoken_khmer(text, key):
    need(not any(character in text for character in '<>[]()'),
         f'{key}: use speakable Khmer without subtitle markup or stage directions.')


def read(path):
    return Path(path).read_bytes().decode('utf-8-sig')


def load(path):
    return json.loads(read(path))


def put(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.pending-')
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save(path, data):
    put(path, json.dumps(data, indent=2, ensure_ascii=False) + '\n')


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def sha(path):
    result=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):
            result.update(block)
    return result.hexdigest()


def media_info(path, channels=1):
    with wave.open(str(path),'rb') as w:
        need(w.getparams()[:3] == (channels,2,48000), f'Unsupported PCM profile: {path}')
        need(w.getnframes() > 0, f'Empty PCM file: {path}')
        w.setpos(w.getnframes()-1)
        need(len(w.readframes(1)) == channels*2, f'Truncated PCM file: {path}')
        return w.getnframes()


def offline_env(run):
    return {**os.environ,'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','HF_DATASETS_OFFLINE':'1',
            'HF_HUB_DISABLE_TELEMETRY':'1','TEMP':str(run),'TMP':str(run)}


def call(args, cwd, timeout=600):
    if args[0]==WK:
        need(WK.is_file(), f'Install WolvenKit CLI at {WK} or set DUB_WOLVENKIT.')
    result=subprocess.run([str(a) for a in args],cwd=cwd,env=offline_env(cwd),capture_output=True,timeout=timeout)
    if result.returncode:
        raise RuntimeError((result.stderr+result.stdout).decode('utf8',errors='replace')[-2000:])
    return result.stdout.decode('utf8',errors='replace')


def decode(source, target, cwd):
    need(DECODER.is_file(), f'Install vgmstream CLI at {DECODER} or set DUB_VGMSTREAM.')
    call([DECODER,'-i','-o',target,source],cwd)
