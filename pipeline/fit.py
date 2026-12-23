"""Fit a voice phrase to its cue. Never shorten low-energy consonants to force a fit."""
import numpy as np
from scipy.signal import correlate

def tempo(x,length):
    # WSOLA, 20 ms hop. Anchor both ends. Choose a nearby phase match for each overlap.
    hop,search=960,520
    if length==len(x):return x
    if not .80<=length/len(x)<=1.20 or min(length,len(x))<6*hop:raise ValueError('retry delivery')
    ramp=(.5-.5*np.cos(np.linspace(0,np.pi,hop))).astype('float32')
    out=np.zeros(length,dtype=np.float32)
    out[:2*hop]=x[:2*hop]
    prev=0
    for p in range(hop,length-2*hop,hop):
        target=round(p*(len(x)-2*hop)/(length-2*hop))
        lo=max(0,prev+96,target-search)
        hi=min(len(x)-2*hop,target+search)
        if hi<lo:lo=hi
        region=x[lo:hi+hop].astype(float)
        dots=correlate(region,out[p:p+hop].astype(float),mode='valid',method='fft')
        energy=np.cumsum(np.r_[0.,region*region])
        match=dots/np.sqrt(np.maximum(energy[hop:]-energy[:-hop],1e-12))
        idx=lo+int(np.argmax(match))
        out[p:p+hop]=out[p:p+hop]*(1-ramp)+x[idx:idx+hop]*ramp
        out[p+hop:p+2*hop]=x[idx+hop:idx+2*hop]
        prev=idx
    # Crossfade into a complete unmodified end including quiet final consonants.
    n=length-(p+hop)
    out[-n-hop:-n]=out[-n-hop:-n]*(1-ramp)+x[-n-hop:-n]*ramp
    out[-n:]=x[-n:]
    return out
