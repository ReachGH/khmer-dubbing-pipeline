"""Independent comparison of media boundaries, actual activity and scene cues. 48 kHz PCM."""
import array, wave, sys, math
from pathlib import Path
def pcm(path):
    with wave.open(str(path)) as f:
        channels=f.getnchannels()
        if channels not in (1,2) or f.getparams()[1:3]!=(2,48000):
            raise ValueError('Expected mono or stereo 48 kHz PCM16')
        data=array.array('h',f.readframes(f.getnframes()))
        if len(data)!=f.getnframes()*channels:raise ValueError('partial audio')
    if sys.byteorder!='little':data.byteswap()
    if channels==2:
        data=array.array('h',((left+right)//2 for left,right in zip(data[::2],data[1::2])))
    return data
def spans(a):
    # Match the prior energy estimator. Join syllables across sub-140 ms dips.
    p=[sum(x*x for x in a[i:i+480])/480 for i in range(0,len(a),480)]
    limit=max(1e-7*32768**2,max(p)*.001)
    pieces=[]
    for n,q in enumerate(p):
        if q<=limit:continue
        pos=n*480
        if not pieces or pos-pieces[-1][1]>=6720:pieces.append([pos,0])
        pieces[-1][1]=min(len(a),pos+480)
    if not pieces:raise ValueError('silent clip')
    return pieces
def ms(n):return round(n/48,3)
def check(events,ref,trial,tolerance=80):
    if set(ref)!=set(trial) or set(ref)!={x['key'] for x in events} or len(events)!=len(ref):
        raise ValueError('missing or duplicate occurrence')
    events=sorted(events,key=lambda x:x['start_ms'])
    issues=[];lines={};edges=[]
    for x in events:
        k=x['key']
        if x['rate']!=48000 or x['channels']!=1 or len(ref[k])!=x['frames']:raise ValueError('source profile')
        if len(trial[k])!=x['frames']:issues.append(k+' length')
        if x['start_ms']<0:raise ValueError('negative event')
        a,b=spans(ref[k]),spans(trial[k])
        def bounds(s):return [ms(s[0][0]),ms(s[-1][1])]
        def pauses(s):return [[ms(v),ms(w)] for (_,v),(w,_) in zip(s,s[1:])]
        before,after=bounds(a),bounds(b)
        for name,u,v in zip(['onset','end'],before,after):
            if abs(u-v)>tolerance:issues.append(k+' '+name)
        # Compare major phrase pauses. Smaller dips are logged as possible articulation.
        for p,q in pauses(a):
            if q-p>=250 and not any(abs(p-r)<=tolerance and abs(q-s)<=tolerance for r,s in pauses(b)):
                issues.append(k+' missing pause '+str(p))
        for p,q in pauses(b):
            if q-p>=250 and not any(abs(p-r)<=tolerance and abs(q-s)<=tolerance for r,s in pauses(a)):
                issues.append(k+' extra pause '+str(p))
        lines[k]=dict(start_ms=x['start_ms'],frames=x['frames'],source=before,candidate=after,
                      source_pauses=pauses(a),candidate_pauses=pauses(b))
    # Compare every pair of overlapping media and every adjacent handoff.
    for i,x in enumerate(events):
        for j,y in enumerate(events[i+1:]):
            d=y['start_ms']-x['start_ms']
            if j and d*48>=x['frames']:break
            k,h=x['key'],y['key']
            def gap(v):return round(d+lines[h][v][0]-lines[k][v][1],3)
            a,b=gap('source'),gap('candidate')
            if abs(a-b)>tolerance or (a>=0 and b<0) or (a<0 and b>=0):
                issues.append(k+' to '+h+' handoff')
            edges.append(dict(pair=[k,h],media_gap_ms=ms(d*48-x['frames']),source_gap_ms=a,candidate_gap_ms=b))
    return dict(lines=lines,handoffs=edges,issues=issues,passed=not issues)
def mix(events,stems,duration_ms):
    extent=max(x['start_ms']*48+len(stems[x['key']]) for x in events)
    out=[0]*max(duration_ms*48,extent)
    for x in events:
        for n,v in enumerate(stems[x['key']],x['start_ms']*48):out[n]+=v
    return out
def write_mix(path,signal,gain):
    buf=array.array('h',(round(gain*x) for x in signal))
    if sys.byteorder!='little':buf.byteswap()
    with wave.open(str(path),'wb') as w:
        w.setparams((1,2,48000,0,'NONE','not compressed'))
        w.writeframes(buf.tobytes())
