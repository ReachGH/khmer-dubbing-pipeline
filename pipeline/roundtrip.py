"""Round-trip WEM audio using an independently installed encoder and decoder."""
import struct
import sys
from pathlib import Path
from files import call, decode as decode_file, need, WEM_TOOLS


def decode(src,dest):
    decode_file(src,dest,dest.parent)


def chunks(b):
    assert b[:4]==b'RIFF' and b[8:12]==b'WAVE' and len(b)==struct.unpack_from('<I',b,4)[0]+8
    c={}; i=12
    while i+8<=len(b):
        k,n=struct.unpack_from('<4sI',b,i)
        assert k not in c and i+8+n<=len(b)
        c[k]=b[i+8:i+8+n]
        i+=8+n
    assert i==len(b)
    return c
def rebuild(d):
    s=b'WAVE'+b''.join(struct.pack('<4sI',k,len(v))+v for k,v in d.items())
    return b'RIFF'+struct.pack('<I',len(s))+s
def encode(p,dst,source=None):
    script=WEM_TOOLS/'wav2wem.py'
    need(script.is_file() and (WEM_TOOLS/'build'/'encode.exe').is_file(),
         f'Install wav2wem.py and its Windows build in {WEM_TOOLS}.')
    scratch=dst.with_suffix('.conversion.wem')
    orig=chunks(source.read_bytes()) if source else None
    channels=struct.unpack_from('<H',orig[b'fmt '],2)[0] if orig else 1
    assert channels in (1,2)
    pcm=p
    if channels==2:
        from measure import load_audio, np, sf
        samples=load_audio(p,48000)
        pcm=dst.with_suffix('.stereo.wav')
        sf.write(str(pcm),np.column_stack((samples,samples)),48000,subtype='PCM_16')
    try:
        call([sys.executable,'-I','-B',script,pcm,scratch,'--quality','4'],dst.parent)
        new=chunks(scratch.read_bytes())
    finally:
        scratch.unlink(missing_ok=True)
        if pcm!=p:
            pcm.unlink(missing_ok=True)
    assert struct.unpack_from('<HHI',new[b'fmt '])==(65535,channels,48000)
    if orig:
        assert orig.keys()<=set((b'fmt ',b'hash',b'smpl',b'cue ',b'LIST',b'data'))
        a,b=orig[b'fmt '],new[b'fmt ']
        assert a[:8]==b[:8] and a[24:28]==b[24:28] and len(a)==len(b)==66
        # Keep the source channel layout flags.
        new[b'fmt ']=b[:20]+a[20:24]+b[24:]
        # Existing timing/cue metadata only when original lengths match. Never reuse the old content hash.
        if b'smpl' in orig:
            sample=orig[b'smpl']
            frames=struct.unpack_from('<I',b,24)[0]
            if len(sample)<36:
                raise ValueError('Truncated WEM sampler metadata')
            loops=struct.unpack_from('<I',sample,28)[0]
            if len(sample)<36+24*loops:
                raise ValueError('Truncated WEM loop table')
            for index in range(loops):
                start,end=struct.unpack_from('<II',sample,44+24*index)
                if not 0<=start<=end<frames:
                    raise ValueError('WEM loop extends outside the original clip')
        new={k:new[k] if k in new else v for k,v in orig.items() if k!=b'hash'}
    dst.write_bytes(rebuild(new))
