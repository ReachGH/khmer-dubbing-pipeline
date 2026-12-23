from pathlib import Path
from files import sha
from measure import load_audio, timing, to_sr, np, sf
from roundtrip import encode,decode,chunks
from scipy.signal import lfilter

def loudness(x):
    # BS.1770 mono K weighting at 48 kHz, with 400 ms blocks on 100 ms hops.
    if len(x)<19200 or not np.isfinite(x).all(): raise ValueError('Need 400 ms of finite mono audio')
    a=lfilter([1.53512485958697,-2.69169618940638,1.19839281085285],
              [1,-1.69065929318241,.73248077421585],x)
    a=lfilter([1,-2,1],[1,-1.99004745483398,.99007225036621],a)
    power=np.cumsum(np.r_[0.,a*a])
    z=(power[19200::4800]-power[:-19200:4800])/19200
    z=z[z>10**((-70+.691)/10)]
    if not len(z):raise ValueError('No measurable audio')
    z=z[z>np.mean(z)*.1]
    return float(-.691+10*np.log10(z.mean()))
def peak(x):
    return float(20*np.log10(np.max(np.abs(to_sr(x,48000,192000)))))
def redub(run,k,x,ref,schedule):
    folder=run/'media'
    y=np.zeros(x['frames'],np.float32)
    end=0
    log=[]
    for start,piece,info in schedule:
        if start<end or start+len(piece)>len(y):
            raise ValueError(f"{k}-{info['phrase']+1} exceeds its window. Shorten or rerender it. No words cut.")
        end=start+len(piece)
        y[start:end]=piece
        log.append(info)
    wav=folder/(k+'.wav')
    wem=folder/(k+'.wem')
    dst=folder/(k+'-decoded.wav')
    src=Path(x['wem'])
    if sha(src)!=x['src_wem_hash']:raise ValueError('Cached source changed')
    goal=loudness(ref)
    base=loudness(y)
    limit=-1.6-peak(y)
    gain=min(limit,goal-base,6.)
    for attempt in range(3):
        sf.write(str(wav),y*10**(gain/20),48000,subtype='PCM_16')
        encode(wav,wem,src)
        decode(wem,dst)
        z=load_audio(dst,48000)
        if len(z)!=x['frames']:raise ValueError('Sample count changed')
        delta=loudness(z)-goal
        top=peak(z)
        if attempt==0:first=delta
        if abs(delta)<=.15 and top<=-1:break
        nxt=min(gain-delta,limit,gain-1.3-top,6.)
        if abs(nxt-gain)<.015 or attempt==2:break
        gain=nxt
    a,b=chunks(src.read_bytes()),chunks(wem.read_bytes())
    for tag in (b'smpl',b'cue ',b'LIST'):
        if a.get(tag)!=b.get(tag):raise ValueError('Timing metadata changed')
    return dict(original_LUFS=round(goal,3),unadjusted_LUFS=round(base,3),gain_dB=round(gain,3),
                decoded_LUFS=round(goal+delta,3),error_LU=round(delta,3),peak_est_dB=round(top,3),
                passes=attempt+1,first_error_LU=round(first,3),frames=len(z),wem_sha256=sha(wem),
                approved=False,phrases=log)
