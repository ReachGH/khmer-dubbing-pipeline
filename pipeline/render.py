"""Local voice assignment, resumable rendering and post-codec checks."""
import math
import time
import os
import re
from pathlib import Path
import subprocess
import sys
from files import ROOT,VOICE_PY,model_lock,load,save,sha,digest,need,offline_env
from review import SpeechReview
from files import check_spoken_khmer, media_info
from voices import manual,select,ranked_clips,reference_input,reference_transcript,eligible


WRITTEN_LAUGH = re.compile(r'(?<![\u1780-\u17d3])(?:ហេ[\s,]*ហេ|ហា[\s,]*ហា|ហះ[\s,]*ហះ)'
                           r'(?:[\s,]*(?:ហេ|ហា|ហះ))*(?![\u1780-\u17d3])[!។.…]*')


def speech_prompt(text):
    cleaned=WRITTEN_LAUGH.sub('',text).strip()
    if cleaned==text or not re.search(r'[\u1780-\u17a2]',cleaned):
        return text
    return re.sub(r'\s+',' ',cleaned)


def synthesis_identity(inputs,text):
    spoken=speech_prompt(text)
    return digest(inputs if spoken==text else [*inputs,['spoken-prompt-v1',spoken]])


def laughter_only(row,take,review):
    text=take['expected_khmer']
    source=row['text']
    cue=re.compile(r'\b(?:heh|haha|ha)\b',re.I)
    mixed_source=bool(cue.search(source) and re.search(r'[A-Za-z]',cue.sub('',source)))
    if speech_prompt(text)==text and not mixed_source:
        return False
    spoken=review.score(take)['asr']
    return bool(WRITTEN_LAUGH.search(spoken) and
                not re.search(r'[\u1780-\u17a2]',WRITTEN_LAUGH.sub('',spoken)))


def ref_for(project,config,rows,english,speaker,automatic,legacy=False):
    choice=manual(config,speaker)
    picked=automatic.get(speaker,{})
    if not choice and picked.get('status')=='selected':
        choice=dict(line_ids=picked['line_ids'],permission_confirmed=True)
    need(choice,f'No approved voice selected for {speaker}')
    if 'reference' in choice:
        folder=(project/'References').resolve()
        wav=(folder/choice['reference']).resolve()
        need(wav.is_relative_to(folder), 'Put reference WAVs in the project References directory.')
        need(62400<=media_info(wav)<=576000, 'Use a mono 48 kHz PCM16 reference lasting 1.3 to 12 seconds.')
        script=reference_transcript(choice['transcript']).strip()
        need(script, 'Add the words spoken in the reference clip.')
        return dict(wav=str(wav),script=script,sha256=sha(wav),mode='clone',voice=speaker)
    need(choice.get('permission_confirmed') is True,f'Confirm use of the reference for {speaker}')
    refs=choice.get('line_ids',[])
    need(isinstance(refs,list) and refs and len(refs)==len(set(refs)),'Select unique reference IDs')
    import wave
    import io
    content=io.BytesIO()
    duration=0
    scripts=[]
    with wave.open(content,'wb') as out:
        out.setparams((1,2,48000,0,'NONE','not compressed'))
        for key in refs:
            row=rows[key]
            need(row['speaker']==speaker and sha(row['source'])==row['src_wav_hash'],'Reference speaker or hash mismatch')
            with wave.open(row['source'],'rb') as src:
                out.writeframes(src.readframes(src.getnframes()))
                duration+=src.getnframes()/48000
            text=reference_input(english[key])
            transcript=text if legacy and text.startswith('<kiroshi ') else reference_transcript(text)
            need(transcript,f'No spoken transcript for voice-reference line {key}')
            scripts.append(transcript)
    need(1.3<=duration<=12,'Use one or more clean reference lines totalling 1.3 to 12 seconds')
    wav=project/'References'/(digest([refs,[rows[key]['src_wav_hash'] for key in refs]])+'.wav')
    wav.parent.mkdir(exist_ok=True)
    if not wav.exists():
        temporary=wav.with_suffix('.part')
        temporary.write_bytes(content.getvalue())
        temporary.replace(wav)
    need(wav.read_bytes()==content.getvalue(),'Reference cache changed')
    return dict(wav=str(wav),script=' '.join(scripts),sha256=sha(wav),
                mode='clone',voice=speaker,line_ids=refs)

def alternate_reference(project,plan,rows,english,speaker,reference):
    if manual(plan,speaker) or reference['mode']!='clone' or speaker not in eligible(project,plan,rows.values()):
        return None
    excluded={rows[key]['src_wav_hash'] for key in reference.get('line_ids',[]) if key in rows}
    candidates=(row for row in rows.values() if row['speaker']==speaker)
    picks,length,_=ranked_clips(candidates,english,excluded)
    if length<2.5:
        return None
    choice={speaker:dict(status='selected',line_ids=[item['key'] for item in picks])}
    other=ref_for(project,plan,rows,english,speaker,choice)
    return other if other['sha256']!=reference['sha256'] else None


def specification(project,config,rows,words,legacy_batch=None):
    english={r['key']:r for r in load(project/'English.json')['lines']}
    by_key={r['key']:r for r in rows}
    keep_source=config.get('keep_source',[])
    need(isinstance(keep_source,list) and all(isinstance(key,str) for key in keep_source),
         'keep_source must list line IDs')
    for key,row in by_key.items():
        need(english.get(key,{}).get('source_sha256')==row['src_wav_hash'] and
             english[key]['game_text_sha256']==digest(row['text']),'Run English transcription for the current manifest')
    voice_binding=model_lock() if any(not (project/'Overrides'/f'{key}.wav').is_file() for key in words if key not in keep_source) else {}
    automatic=select(project,config,rows,english)
    prior_refs={}
    batch={}
    references={}
    held={}
    for key,words_text in words.items():
        if key in keep_source:
            print(f'{key} keeping the original audio (keep_source)')
            continue
        row=by_key[key]
        speaker=row['speaker']
        override=project/'Overrides'/f'{key}.wav'
        if not override.is_file() and speaker not in references:
            try:
                ref=ref_for(project,config,by_key,english,speaker,automatic)
                if any('<kiroshi' in english[k]['selected'] for k in ref.get('line_ids',[])):
                    other=alternate_reference(project,config,by_key,english,speaker,ref)
                    if other and all('<' not in english[k]['selected'] for k in other['line_ids']):
                        ref=other
                references[speaker]=ref
            except (ValueError,KeyError,OSError) as error:
                references[speaker]=None
                held[speaker]=str(error)
        ref={'voice':speaker,'mode':'override','sha256':None,'script':''} if override.is_file() else references[speaker]
        if ref is None:
            print(f'{key} left in English: {held[speaker]}')
            continue
        opts=config.get('delivery',{}).get(key,{})
        settings=dict(text=words_text,style=opts.get('style',''),seed=opts.get('seed',7700))
        need(type(settings['seed']) is int and 0<=settings['seed']<=2**32-1000,'Invalid seed')
        need(isinstance(settings['style'],str) and len(settings['style'])<=120 and
             '(' not in settings['style'] and ')' not in settings['style'],'Invalid style')
        check_spoken_khmer(words_text,key)
        override=project/'Overrides'/f'{key}.wav'
        recording=sha(override) if override.is_file() else None
        inputs=['whole-voice-v1',key,row['src_wem_hash'],row['src_wav_hash'],
                         row['depot'],ref['sha256'],ref['script'],settings,voice_binding,recording,
                         config.get('takes',3)]
        identity=digest(inputs) if override.is_file() else synthesis_identity(inputs,words_text)
        batch[key]=(row,settings,ref,identity,override if recording else None)
        # Only reconstruct obsolete prompts to validate already accepted takes.
        if legacy_batch is not None and not override.is_file():
            if speaker not in prior_refs:
                try:
                    prior_refs[speaker]=ref_for(project,config,by_key,english,speaker,automatic,legacy=True)
                except (ValueError,KeyError,OSError):
                    prior_refs[speaker]=None
            prior=prior_refs[speaker]
            if prior and (prior['sha256'],prior['script'])!=(ref['sha256'],ref['script']):
                inputs[5:7]=[prior['sha256'],prior['script']]
                old=digest(inputs) if recording else synthesis_identity(inputs,words_text)
                legacy_batch[key]=(row,settings,prior,old,override if recording else None)
    return batch

def attempt_limit(config):
    count=config.get('takes',3)
    need(type(count) is int and 1<=count<=8,'takes must be 1 to 8 in existing plans')
    return min(count,3)


def generation_limit(frames):
    # The pinned VoxPocket checkpoint produces 6.25 audio patches per second.
    return max(1,math.ceil(3*frames*6.25/48000))


def cached_candidate(path,seed):
    marker=path.with_suffix('.json')
    if not marker.is_file():
        return None
    data=load(marker)
    if data.get('seed')!=seed:
        return None
    if data.get('generation_error') and not data.get('sha256'):
        return data
    if path.is_file() and sha(path)==data.get('sha256'):
        return data
    return None


def candidate_slot(dest,attempt,seed,frames):
    steps=generation_limit(frames)
    candidate=dest/f'Take-{attempt}.wav'
    info=cached_candidate(candidate,seed)
    if info and 'max_steps' not in info and (info.get('generation_code')=='generation_cap'
                                            or info.get('generation_error')=='Likely generation cap reached'):
        # Keep legacy capped WAVs and audit reports. A new seed also helps
        # when the old fixed cap was already larger than this clip needs.
        candidate=dest/f'Take-{attempt}-adaptive.wav'
        seed+=1
        info=cached_candidate(candidate,seed)
    if info and info.get('generation_code')=='generation_cap' and 0<info.get('max_steps',0)<steps:
        candidate=candidate.with_stem(f'{candidate.stem}-limit-{steps}')
        seed+=1
        info=cached_candidate(candidate,seed)
    marker=dest/f'Attempt-{candidate.stem.removeprefix("Take-")}.json'
    return candidate,marker,seed,steps,info


MAX_SPEECH_DIFFERENCE=60000


def build_candidate(key,row,settings,reference,identity,override,candidate,output):
    from process import redub,np,load_audio,timing
    from fit import tempo

    raw=load_audio(candidate,48000)
    start,end,_=timing(raw)
    source=load_audio(row['source'],48000)
    ref_start,ref_end,db=timing(source)
    audio=raw[max(0,start-2400):end+2400].copy()
    # Remove only exterior padding before judging whether speech itself fits.
    if len(audio)>row['frames'] and end-start<=row['frames']:
        audio=raw[start:end].copy()
    ratio=min(1,row['frames']/len(audio))
    check=dict(candidate=candidate.name,speech_frames=end-start,source_frames=row['frames'],
               source_speech_frames=ref_end-ref_start,duration_factor=ratio)
    if ref_end-ref_start-(end-start)>MAX_SPEECH_DIFFERENCE:
        return None,dict(**check,status='rejected',code='too_short',
                         reason='Khmer speech is more than 1.25 seconds shorter than the English')
    if ratio<.82:
        return None,dict(**check,status='rejected',code='too_long',reason='Take exceeds the safe timing adjustment')
    try:
        if ratio<1:
            audio=tempo(audio,row['frames'])
        on,off,level=timing(audio)
        if off-on-(ref_end-ref_start)>MAX_SPEECH_DIFFERENCE:
            return None,dict(**check,status='rejected',code='too_long',
                             reason='Fitted Khmer speech is more than 1.25 seconds longer than the English')
        spare=row['frames']-len(audio)
        offset=max(0,min(ref_start-on,spare))
        audio*=10**((db-level)/20)
        fade=min(192,len(audio)//2)
        audio[:fade]*=np.linspace(0,1,fade)
        audio[-fade:]*=np.linspace(1,0,fade)
        (output/'media').mkdir(parents=True,exist_ok=True)
        (output/'temp').mkdir(exist_ok=True)
        os.chdir(output)
        marker=dict(phrase=0,candidate=candidate.name,duration_factor=ratio,
                    leading_padding_frames=offset,trailing_padding_frames=spare-offset)
        result=redub(output,key,row,source,[(offset,audio,marker)])
        encoded=output/'media'/f'{key}.wem'
        decoded=output/'media'/f'{key}-decoded.wav'
        need(media_info(decoded,row.get('channels',1))==row['frames'],'Decoded WEM length mismatch')
        decoded_start,decoded_end,_=timing(load_audio(decoded,48000))
        difference=decoded_end-decoded_start-(ref_end-ref_start)
        if abs(difference)>MAX_SPEECH_DIFFERENCE:
            code='too_short' if difference<0 else 'too_long'
            return None,dict(**check,status='rejected',code=code,
                             reason='Decoded Khmer speech differs from the English by more than 1.25 seconds')
    except (OSError,AssertionError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        return None,dict(**check,status='held',code='audio_processing',reason=str(error) or type(error).__name__)
    result.update(identity=identity,encoded=str(encoded),decoded=str(decoded),decoded_sha256=sha(decoded),
                  voice_mode='local WAV override' if override else reference['mode'],voice=reference['voice'],
                  expected_khmer=settings['text'],speech_frames=end-start,source_speech_frames=ref_end-ref_start,
                  fitted_speech_frames=decoded_end-decoded_start)
    return result,dict(**check,status='passed')


def summarize_attempts(history):
    if history and all(entry.get('code')=='too_long' for entry in history):
        return 'Shorten the Khmer phrasing while keeping the meaning and tone, then render this line again.'
    if history and all(entry.get('code')=='silent' for entry in history):
        return 'Repeated silent audio. Check the reference and spoken prompt.'
    if history and all(entry.get('code')=='generation_cap' for entry in history):
        return 'VoxPocket kept reaching the generation cap. Listen for repetition or a cutoff, or supply a local WAV.'
    if any(entry.get('code')=='too_short' for entry in history):
        return 'Check for an early ending or missing thoughts. Try a longer Khmer reading or supply a local WAV.'
    return 'Review the rejected takes. Try a different seed, adjust the Khmer wording, or supply a local WAV.'


def apply_voice_gain(project, batch, takes, gain):
    need(type(gain) in (float,int) and math.isfinite(gain) and 0<gain<=2,
         'voice_gain must be greater than 0 and at most 2')
    if gain==1 or not takes:
        return takes
    from process import load_audio, sf
    from roundtrip import encode, decode

    boosted={}
    for key,take in takes.items():
        source=Path(take['encoded']).with_suffix('.wav')
        if not source.is_file():
            source=Path(take['decoded'])
        identity=digest(['voice-gain-v2',take['wem_sha256'],sha(source),gain])
        folder=project/'Renders'/'VoiceGain'/identity[:20]
        report=folder/'Gain.json'
        if report.is_file():
            saved=load(report)
            need(sha(saved['encoded'])==saved['wem_sha256'] and
                 sha(saved['decoded'])==saved['decoded_sha256'],'Cached gain output changed')
            media={field:saved[field] for field in ('encoded','decoded','wem_sha256','decoded_sha256',
                                                     'voice_gain','voice_gain_db')}
            boosted[key]={**take,**media}
            boosted[key].pop('peak_est_dB',None)
            continue
        row=batch[key][0]
        audio=load_audio(source,48000)
        need(len(audio)==row['frames'],'Gain input has the wrong sample count')
        folder.mkdir(parents=True,exist_ok=True)
        (folder/'temp').mkdir(exist_ok=True)
        wav=folder/f'{key}.wav'
        wem=folder/f'{key}.wem'
        decoded=folder/f'{key}-decoded.wav'
        previous=os.getcwd()
        try:
            os.chdir(folder)
            sf.write(str(wav),audio*gain,48000,subtype='PCM_16')
            encode(wav,wem,Path(row['wem']))
            decode(wem,decoded)
            need(media_info(decoded,row.get('channels',1))==row['frames'],'Gain output has the wrong sample count')
        finally:
            os.chdir(previous)
        saved=dict(take,encoded=str(wem),decoded=str(decoded),wem_sha256=sha(wem),
                   decoded_sha256=sha(decoded),voice_gain=gain,voice_gain_db=round(20*math.log10(gain),4))
        saved.pop('peak_est_dB',None)
        save(report,saved)
        boosted[key]=saved
    return boosted


def verify_fitted_spans(batch,takes,held):
    if not takes:
        return takes
    from process import load_audio,timing
    verified={}
    for key,take in takes.items():
        row=batch[key][0]
        original_start,original_end,_=timing(load_audio(row['source'],48000))
        dub_start,dub_end,_=timing(load_audio(take['decoded'],48000))
        original=original_end-original_start
        dubbed=dub_end-dub_start
        if abs(original-dubbed)>MAX_SPEECH_DIFFERENCE:
            held[key]=dict(reason='Final Khmer speech differs from English by more than 1.25 seconds',
                           source_speech_frames=original,fitted_speech_frames=dubbed,attempts=[])
        else:
            take['source_speech_frames']=original
            take['fitted_speech_frames']=dubbed
            verified[key]=take
    return verified


def speech_clauses(text):
    clauses=re.split(r'(?<=[។!?…])\s*|(?<=[,;៖])\s*|\s+(?=ហើយ\S)',speech_prompt(text))
    clauses=[piece.strip() for piece in clauses if piece.strip()]
    if 2<=len(clauses)<=4 and all(re.search(r'[\u1780-\u17a2]',piece) for piece in clauses):
        return clauses
    return []


class VoiceWorker:
    """One child per render command. Only the parent submits job lists."""
    def __init__(self):
        self.child=None

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.close()

    def close(self):
        if self.child is not None:
            if self.child.poll() is None:
                self.child.stdin.close()
                try:
                    self.child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.child.terminate()
                    self.child.wait()
            self.child.stdout.close()
            self.child.stdin.close()
            self.child=None

    def submit(self,queue,jobs):
        save(queue,jobs)
        for attempt in range(2):
            code=self._submit(queue)
            if code is None:
                return
            self.close()
            if code!=75:
                raise RuntimeError(f'Voice worker exited with code {code}. Resume to reuse saved takes.')
            if attempt:
                raise RuntimeError('Windows memory limit (1455) persisted on reload. Free memory and resume.')
            print('VoxPocket hit Windows error 1455. Retrying once in 30 seconds.',flush=True)
            for _ in range(30):
                need(not (queue.parent.parent/'PauseRender.requested').is_file(),
                     'Paused before retrying VoxPocket.')
                time.sleep(1)

    def _submit(self,queue):
        if self.child is None:
            self.child=subprocess.Popen(
                [str(VOICE_PY),'-I','-B',str(ROOT/'worker.py'),str(queue),'--persistent'],
                cwd=queue.parent,env=offline_env(queue.parent),stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,text=True,encoding='utf8',errors='replace')
        else:
            self.child.stdin.write(queue.name+'\n')
            self.child.stdin.flush()
        for line in self.child.stdout:
            if line.strip() in ('QUEUE_DONE','PAUSED'):
                return
            print(line,end='',flush=True)
        return self.child.wait()


def clause_limits(clauses,steps):
    # Reserve a minimum for brief interjections, then distribute the rest
    # by spoken Khmer letters. Largest remainders keep the total exact.
    if steps<3*len(clauses):
        return []
    weights=[max(1,len(re.findall(r'[ក-អ]',part))) for part in clauses]
    spare=steps-3*len(clauses)
    shares=[divmod(spare*w,sum(weights)) for w in weights]
    limits=[3+n for n,_ in shares]
    order=sorted(range(len(shares)),key=lambda i:shares[i][1],reverse=True)
    for i in order[:steps-sum(limits)]:
        limits[i]+=1
    return limits


def repair_short_takes(run,pause,batch,pending,histories,count,review,worker,alternate_seed=False):
    groups={}
    jobs=[]
    for key,dest in pending.items():
        row,settings,ref,_,override=batch[key]
        history=histories[key]
        if override or len(history)<min(2,count) or not all(a.get('code')=='too_short' for a in history):
            continue
        clauses=speech_clauses(settings['text'])
        if not clauses:
            continue
        # Divide the generation budget across the clauses.
        limits=clause_limits(clauses,generation_limit(row['frames']))
        if not limits:
            continue
        folder=dest/('WeightedClauses-2' if alternate_seed else 'WeightedClauses')
        folder.mkdir(exist_ok=True)
        parts=[]
        for i,clause in enumerate(clauses):
            path=folder/f'Clause-{i+1}.wav'
            seed=(settings['seed']+101*(i+1)*alternate_seed)%(2**32-1000)
            parts.append((path,seed))
            if not cached_candidate(path,seed):
                jobs.append(dict(key=f'{key} clause {i+1}',path=str(path),reference=ref,round=settings.get('round',0),
                                 options={**settings,'text':clause,'seed':seed,
                                          'max_steps':limits[i]}))
        groups[key]=(folder,parts)
    if not groups:
        return {}
    from process import load_audio, np, sf, timing

    if jobs and not pause.is_file():
        queue=run/('clause-retry-jobs.json' if alternate_seed else 'clause-jobs.json')
        worker.submit(queue,jobs)
    repaired={}
    for key,(folder,parts) in groups.items():
        if pause.is_file():
            break
        row,settings,ref,identity,_=batch[key]
        metadata=[cached_candidate(path,seed) for path,seed in parts]
        marker=folder/'Result.json'
        if not all(metadata):
            continue
        fingerprints=[info.get('sha256') for info in metadata]
        if marker.is_file() and load(marker).get('parts')==fingerprints:
            continue
        failures=[info['generation_error'] for info in metadata if info.get('generation_error')]
        if failures:
            save(marker,dict(status='rejected',parts=fingerprints,errors=failures))
            print(f'{key}: clause repair rejected. {failures[0]}',flush=True)
            continue
        try:
            pieces=[]
            gap=np.zeros(5760,dtype=np.float32)
            for path,_ in parts:
                raw=load_audio(path,48000)
                start,end,_=timing(raw)
                piece=raw[max(0,start-240):end+240].copy()
                fade=min(160,len(piece)//2)
                if fade:
                    piece[:fade]*=np.linspace(0,1,fade)
                    piece[-fade:]*=np.linspace(1,0,fade)
                pieces.extend((piece,gap))
            joined=folder/'Joined.wav'
            sf.write(str(joined),np.concatenate(pieces[:-1]),48000,subtype='PCM_16')
            take,audit=build_candidate(key,row,settings,ref,identity,None,joined,folder/'Check')
            if take and laughter_only(row,take,review):
                take=None
                audit.update(status='rejected',code='laughter_only')
            if take:
                take['clause_repair']=True
                save(pending[key]/'Take.json',take)
                repaired[key]=take
        except (OSError,ValueError,RuntimeError,AssertionError) as error:
            audit=dict(status='held',reason=str(error) or type(error).__name__)
        save(marker,dict(audit,parts=fingerprints))
        print(f'{key}: clause repair {audit["status"]}.',flush=True)
    return repaired


def render(project,config,batch,worker):
    count=attempt_limit(config)
    run=project/'RenderWorker'
    pause=project/'PauseRender.requested'
    run.mkdir(exist_ok=True)
    os.environ.update(offline_env(run))
    speech_review=SpeechReview(project)

    pending={}
    results={}
    held={}
    for key,(row,_,_,identity,_) in batch.items():
        dest=project/'Renders'/identity[:20]
        proof=dest/'Take.json'
        if proof.is_file():
            stored=load(proof)
            need(sha(stored['encoded'])==stored['wem_sha256'] and sha(stored['decoded'])==stored['decoded_sha256'],
                 'Cached encoded or decoded result changed')
            if 'fitted_speech_frames' not in stored:
                from process import load_audio,timing
                original_start,original_end,_=timing(load_audio(row['source'],48000))
                dub_start,dub_end,_=timing(load_audio(stored['decoded'],48000))
                stored.update(fitted_speech_frames=dub_end-dub_start,source_speech_frames=original_end-original_start)
                save(proof,stored)
            if (abs(stored['source_speech_frames']-stored['fitted_speech_frames'])<=MAX_SPEECH_DIFFERENCE and
                    not laughter_only(row,stored,speech_review)):
                results[key]=stored
                continue
        dest.mkdir(parents=True,exist_ok=True)
        pending[key]=dest

    histories={key:[] for key in pending}
    for i in range(count):
        if not pending or pause.is_file():
            break
        jobs=[]
        slots={}
        for key,dest in pending.items():
            row,settings,reference,_,override=batch[key]
            slots[key]=candidate_slot(dest,i+1,settings['seed']+101*i,row['frames'])
            candidate,_,seed,steps,info=slots[key]
            if not override and not info:
                jobs.append(dict(key=key,path=str(candidate),reference=reference,round=settings.get('round',0),
                                 options={**settings,'text':speech_prompt(settings['text']),
                                          'seed':seed,'max_steps':steps}))
        if jobs:
            queue=run/'jobs.json'
            worker.submit(queue,jobs)
        for key,dest in list(pending.items()):
            row,settings,reference,identity,override=batch[key]
            candidate,marker,seed,steps,info=slots[key]
            candidate=override or candidate
            candidate_info={} if override else (info or cached_candidate(candidate,seed))
            if not override and not candidate_info:
                continue
            fingerprint=sha(candidate) if candidate.is_file() else None
            previous=load(marker) if marker.is_file() else {}
            output=dest/f'Check-{i+1}'
            if (previous.get('code') in ('wording','decoded_wording') or
                    previous.get('code')=='too_short' and previous.get('speech_difference_limit')!=MAX_SPEECH_DIFFERENCE):
                # Preserve the old recognition report and any encoded proof.
                marker=marker.with_stem(marker.stem+'-timing')
                output=output.with_name(output.name+'-timing')
                previous=load(marker) if marker.is_file() else {}
            result=None
            if candidate_info.get('generation_error'):
                audit=dict(status='rejected',code=candidate_info.get('generation_code','generation'),
                           reason=candidate_info['generation_error'])
                if 'Silent waveform' in audit['reason']:
                    audit['code']='silent'
            elif previous.get('candidate_sha256')==fingerprint and previous.get('status')=='rejected':
                audit=previous
            else:
                try:
                    result,audit=build_candidate(key,row,settings,reference,identity,override,candidate,output)
                    if result and laughter_only(row,result,speech_review):
                        result=None
                        audit.update(status='rejected',code='laughter_only',
                                     reason='Only laughter was recognized in a spoken line')
                except (OSError,RuntimeError,AssertionError) as error:
                    audit=dict(status='held',code='audio_check',reason=str(error))
                except ValueError as error:
                    audit=dict(status='rejected',code='unreadable_take',reason=str(error))
            audit.update(line=key,attempt=i+1,seed=seed,candidate=candidate.name,candidate_sha256=fingerprint,
                         max_steps=candidate_info.get('max_steps'),speech_difference_limit=MAX_SPEECH_DIFFERENCE)
            save(marker,audit)
            if result:
                save(dest/'Take.json',result)
                results[key]=result
            histories[key].append(audit)
            print(f'{key} attempt {i+1}: '+audit.get('reason','passed. Keeping this take.'),flush=True)
            if result:
                pending.pop(key)
            elif override or audit['status']=='held':
                held[key]=dict(reason=audit.get('reason'),attempts=histories[key])
                pending.pop(key)
        if i==1 and count>2 and not pause.is_file():
            # Try the existing splitter before a third identical short reading.
            early=repair_short_takes(run,pause,batch,pending,histories,count,speech_review,worker)
            results.update(early)
            for key in early:
                pending.pop(key)
        if pause.is_file():
            break
    if pending and not pause.is_file():
        repaired=repair_short_takes(run,pause,batch,pending,histories,count,speech_review,worker)
        if not pause.is_file():
            remaining={key:dest for key,dest in pending.items() if key not in repaired}
            repaired.update(repair_short_takes(run,pause,batch,remaining,histories,count,speech_review,worker,
                                               alternate_seed=True))
        results.update(repaired)
        for key in repaired:
            pending.pop(key)
    for key in pending:
        history=histories[key]
        reason=summarize_attempts(history) if len(history)==count else 'Interrupted before all attempts. Run render again.'
        held[key]=dict(reason=reason,attempts=history)
        if not pause.is_file():
            print(f'{key} held for repair: {reason}')
    if pause.is_file():
        print(f'Pause checkpoint saved. {len(pending)} unfinished lines can resume.',flush=True)
    return results,held

def previews(project,rows,results):
    import timeline
    from translate import sections
    for name,lines in sections(rows).items():
        folder=project/'Previews'/name
        folder.mkdir(parents=True,exist_ok=True)
        original={row['key']:timeline.pcm(row['source']) for row in lines}
        dub=original.copy()
        for row in lines:
            key=row['key']
            if key in results:
                dub[key]=timeline.pcm(results[key]['decoded'])
        duration=max(row['start_ms']+(row['frames']+47)//48 for row in lines)
        sources=[timeline.mix(lines,stems,duration) for stems in (original,dub)]
        gain=min(1,28500/max(1,*(abs(max(x,key=abs)) for x in sources)))
        for filename,signal in zip(('English','Khmer'),sources):
            temporary=folder/(filename+'.part')
            timeline.write_mix(temporary,signal,gain)
            temporary.replace(folder/(filename+'.wav'))
        timed=[dict(row,rate=48000,channels=1) for row in lines]
        handoffs=timeline.check(timed,original,dub)['handoffs']
        save(folder/'Audit.json',dict(source_fallback=[k for k in original if k not in results],
                                      handoffs=handoffs,
                                      longer_gap_review=[h for h in handoffs
                                                         if h['candidate_gap_ms']-h['source_gap_ms']>750],
                                      unexpected_overlap=[h['pair'] for h in handoffs
                                                          if h['source_gap_ms']>=0>h['candidate_gap_ms']]))
