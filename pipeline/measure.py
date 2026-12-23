from files import ASSETS
import math
import numpy as np,soundfile as sf
from scipy.signal import resample_poly

def to_sr(a,old,new):
    if old==new:return a
    g=math.gcd(old,new)
    return resample_poly(a,new//g,old//g)
def load_audio(path,sr):
    a,rate=sf.read(str(path),dtype='float32')
    assert a.ndim==1 or a.ndim==2 and a.shape[1]==2
    assert np.isfinite(a).all()
    if a.ndim==2:
        a=a.mean(axis=1)
    return to_sr(a,rate,sr)
def timing(a,sr=48000):
    size=sr//100
    x=np.pad(a,(0,(-len(a))%size)).reshape(-1,size)
    power=(x**2).mean(axis=1)
    good=np.where(power>max(1e-7,power.max()*.001))[0]
    if len(good)==0:raise ValueError('No speech detected')
    return int(good[0]*size),int(min(len(a),(good[-1]+1)*size)),float(10*np.log10(power[good].mean()))
def recognizer():
    from faster_whisper import WhisperModel
    model=ASSETS/'models/km'
    if not (model/'model.bin').is_file():
        raise ValueError(f'Install the local Khmer Whisper model in {model}.')
    return WhisperModel(str(model),device='cpu',compute_type='int8',cpu_threads=5,local_files_only=True)
def transcribe(a,m):
    segments,_=m.transcribe(a,language='km',task='transcribe',beam_size=4,condition_on_previous_text=False,
        vad_filter=False,temperature=0.,no_speech_threshold=None,without_timestamps=True)
    return ''.join(s.text for s in segments).strip()
def clean_km(text):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFC',text) if '\u1780'<=c<='\u17d3' or c.isdigit() or c.isalpha())
def cer(reference,hyp):
    a,b=clean_km(reference),clean_km(hyp)
    row=list(range(len(b)+1))
    for i,u in enumerate(a,1):
        cur=[i]
        for j,v in enumerate(b,1):
            cur.append(min(row[j-1]+int(u!=v),row[j]+1,cur[-1]+1))
        row=cur
    return round(row[-1]/max(len(a),1),4)
