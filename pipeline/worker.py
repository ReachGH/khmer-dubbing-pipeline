"""Offline VoxPocket worker. Complete WAVs are committed per candidate."""
from pathlib import Path
from functools import lru_cache
import random
import re
import sys
from datetime import datetime

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
from files import load,save,sha,need,digest,VOICE_MODEL,model_lock

queue=Path(sys.argv[1]).resolve()
run=queue.parent
persistent=len(sys.argv)>2 and sys.argv[2]=='--persistent'
control=sys.stdout
if persistent:
    sys.stdout=sys.stderr
# Load only a user-installed model. Keep PyTorch's safe weights-only loader on.
import os
os.environ['TORCH_FORCE_WEIGHTS_ONLY_LOAD']='1'
import numpy as np
import soundfile as sf
import torch
from voxcpm.core import VoxCPM
need(torch.cuda.is_available() and torch.cuda.is_bf16_supported(), 'VoxPocket requires CUDA with bfloat16 support.')
model_lock()
try:
    model=VoxCPM(voxcpm_model_path=str(VOICE_MODEL),enable_denoiser=False,optimize=False)
except OSError as error:
    if getattr(error,'winerror',None)!=1455 and 'os error 1455' not in str(error).lower():
        raise
    print('Windows memory limit reached while loading VoxPocket (1455).',file=sys.stderr,flush=True)
    raise SystemExit(75) from error
tts=model.tts_model
samples_per_step=tts.patch_size*tts.chunk_size
need(tts.sample_rate/samples_per_step==6.25,'The selected model has an incompatible generation step rate.')


@lru_cache(maxsize=32)
def prompt_features(checksum,wav,transcript):
    return tts.build_prompt_cache(prompt_wav_path=wav,prompt_text=transcript)


def jobs():
    current=queue
    while True:
        items=load(current)
        for index,item in enumerate(items):
            yield item
            if persistent and (index%5==0 or index==len(items)-1):
                save(run/'Progress.json',dict(stage=current.stem,completed=index+1,total=len(items),
                     round=item.get('round',0),time=datetime.now().isoformat(timespec='seconds')))
        if not persistent:
            return
        print('QUEUE_DONE',file=control,flush=True)
        name=sys.stdin.readline().strip()
        if name not in ('jobs.json','clause-jobs.json','clause-retry-jobs.json'):
            return
        current=run/name


for job in jobs():
    if (run.parent/'PauseRender.requested').is_file():
        print('Pause requested. Saved takes will be reused.',flush=True)
        if persistent:
            print('PAUSED',file=control,flush=True)
        break
    target=Path(job['path'])
    reference=job['reference']
    need(sha(reference['wav'])==reference['sha256'],'Voice reference changed')
    if persistent:
        need('<' not in reference['script'] and '>' not in reference['script'],'Invalid reference markup')
    opts=job['options']
    seed=opts['seed']
    max_steps=opts.get('max_steps',63)
    audit=dict(seed=seed,reference_sha256=reference['sha256'])
    if 'max_steps' in opts:
        audit['max_steps']=max_steps
    audit['prompt_sha256']=digest(reference['script'])
    torch.manual_seed(seed)
    np.random.seed(seed)
    random.seed(seed)
    text=opts['text']
    if opts['style']:text=f'({opts["style"]}){text}'
    try:
        text=re.sub(r'\s+',' ',text)
        tokens=len(tts.text_tokenizer(text))
        # VoxCPM also computes a limit from text length. Use the duration budget
        # as the effective limit while keeping the built-in ratio floor.
        ratio=max(6.,max_steps/max(1,tokens))
        effective_steps=min(max_steps,int(tokens*ratio+10))
        with torch.inference_mode():
            options=dict(cfg_value=2.,inference_timesteps=10,max_len=max_steps,
                         retry_badcase=False,retry_badcase_ratio_threshold=ratio)
            if persistent:
                prompt=prompt_features(reference['sha256'],reference['wav'],reference['script'])
                wav,_,_=tts.generate_with_prompt_cache(target_text=text,prompt_cache=prompt,**options)
                signal=wav.squeeze(0).cpu().numpy()
            else:
                # A renderer already in memory may still submit one-shot queues.
                signal=model.generate(text=text,prompt_wav_path=reference['wav'],
                                      prompt_text=reference['script'],normalize=False,**options)
        signal=np.asarray(signal).reshape(-1)
        rate=tts.sample_rate
        if not signal.size or not np.isfinite(signal).all():
            raise ValueError('Empty or invalid waveform')
        peak=float(np.max(np.abs(signal)))
        failure=None
        if len(signal)>=effective_steps*samples_per_step:
            failure=f'Likely generation cap reached ({effective_steps} steps)'
            audit['generation_code']='generation_cap'
        if peak<.0003:
            failure=f'Silent waveform. {failure}' if failure else 'Silent waveform'
        if peak>.92:
            signal=signal*(.92/peak)
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary=target.with_suffix('.part')
        sf.write(str(temporary),signal,rate,format='WAV',subtype='FLOAT')
        temporary.replace(target)
        save(target.with_suffix('.json'),dict(audit,sha256=sha(target),generation_error=failure))
    except ValueError as error:
        save(target.with_suffix('.json'),dict(audit,generation_error=str(error)))
        print(f'{job["key"]}: {error}',flush=True)
    else:
        label=f'{failure}. Candidate saved for review' if failure else 'candidate saved'
        print(f'{job["key"]}: {label}',flush=True)
