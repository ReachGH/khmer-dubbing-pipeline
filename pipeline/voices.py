"""Select local voice references using the project's automatic cast settings."""
import array
import math
import re
import statistics
import sys
import wave
from xml.etree.ElementTree import ParseError, fromstring

from files import digest,load,need,save,sha

def permissions(project):
    path=project/'VoicePermissions.json'
    values=load(path) if path.is_file() else []
    need(isinstance(values,list) and all(isinstance(label,str) for label in values),
         'VoicePermissions.json must be a JSON list of speaker labels.')
    return set(values)

def exclusions(project):
    path=project/'VoiceExclusions.json'
    values=load(path) if path.is_file() else []
    need(isinstance(values,list) and all(isinstance(label,str) for label in values),
         'VoiceExclusions.json must be a JSON list of speaker labels.')
    return set(values)


def eligible(project,config,rows):
    speakers={row['speaker'] for row in rows}
    return (permissions(project) & speakers)-exclusions(project)


def binding(row,text):
    return digest([row['key'],row['speaker'],row['variant'],row['src_wav_hash'],text])


def manual(config,speaker):
    choice=config.get('cast',{}).get(speaker) or {}
    return choice if choice.get('permission_confirmed') is True else None


def reference_transcript(text):
    """Use the words in the recording, including original-language Kiroshi speech."""
    if '<' not in text and '>' not in text:
        return text
    try:
        tag=fromstring(text.strip())
    except ParseError as error:
        raise ValueError('Malformed reference subtitle markup') from error
    field={'mothertongue':'m','kiroshi':'o'}.get(tag.tag)
    need(field and tag.get(field,'').strip() and not len(tag),'Missing spoken reference text')
    spoken=''.join(tag.get(key,'') for key in ('b',field,'a'))
    need('<' not in spoken and '>' not in spoken,'Nested reference markup')
    return spoken


def reference_input(entry):
    if entry.get('origin', '').startswith('local Whisper'):
        return entry.get('whisper_original', '')
    return entry.get('selected', '')


def score(row,text):
    duration=row['frames']/48000
    spoken=reference_transcript(text)
    # An unspaced Japanese transcript has no English word boundaries.
    japanese=re.findall(r'[\u3040-\u30ff\u3400-\u9fff]',spoken)
    words=re.findall(r"\b[\w'-]+\b",spoken)
    if not 1.3<=duration<=9 or (len(japanese)<5 and len(words)<3):
        return None
    path=row['source']
    need(sha(path)==row['src_wav_hash'],'Source checksum changed')
    with wave.open(path,'rb') as file:
        need(file.getparams()[:3]==(1,2,48000),'Unexpected reference WAV format')
        samples=array.array('h',file.readframes(file.getnframes()))
    if sys.byteorder!='little':
        samples.byteswap()
    if not samples or sum(abs(v)>=32700 for v in samples)/len(samples)>0.002:
        return None
    hop=960
    rms=[math.sqrt(sum(v*v for v in samples[i:i+hop])/hop) for i in range(0,len(samples),hop)]
    peak=max(rms,default=0)
    if peak<250:
        return None
    active=[i for i,v in enumerate(rms) if v>=max(100,peak*.06)]
    voiced=len(active)*.02
    if not active or voiced<1 or (not japanese and not .8<=len(words)/voiced<=7):
        return None
    fill=len(active)/(active[-1]-active[0]+1)
    if fill<.65 or voiced/duration<.48:
        return None
    # An elevated quiet-frame level can indicate a noisy recording.
    quiet=[v for v in rms if v<peak*.06]
    noise=statistics.median(quiet)/peak if quiet else 0
    rank=2*fill + voiced/duration + min(voiced,4)/4 - 4*noise
    return dict(score=round(rank,4),seconds=round(duration,3),
                active_seconds=round(voiced,3),speech_fill=round(fill,3))


def ranked_clips(rows,english,excluded=()):
    scored=[]
    bad=[]
    used=set(excluded)
    for row in rows:
        key=row['key']
        text=reference_input(english.get(key,{}))
        if not text or row['src_wav_hash'] in used:
            continue
        try:
            quality=score(row,text)
        except (OSError,ValueError,wave.Error) as error:
            bad.append(dict(key=key,error=str(error)))
            continue
        if quality:
            used.add(row['src_wav_hash'])
            scored.append(dict(key=key,tagged='<' in text,**quality))
    scored.sort(key=lambda x:(x['tagged'],-x['score'],x['key']))
    chosen=[]
    length=0.0
    for candidate in scored:
        if candidate['tagged'] and length>=2.5:
            break
        if length+candidate['seconds']>9:
            continue
        chosen.append(candidate)
        length+=candidate['seconds']
        if length>=4 or len(chosen)>=3:
            break
    return chosen, length, bad


def select(project,config,rows,english,refresh=False):
    approved=eligible(project,config,rows)
    by_key={row['key']:row for row in rows}
    path=project/'AutoCast.json'
    old=load(path) if path.is_file() else {}
    report={}
    for speaker in sorted(approved):
        if manual(config,speaker):
            report[speaker]=dict(status='manual cast in Plan.json')
            continue
        candidates={}
        for row in rows:
            if row['speaker']!=speaker:
                continue
            text=reference_input(english.get(row['key'],{}))
            if text:
                candidates[row['key']]=binding(row,text)
        previous=old.get(speaker,{})
        locked=previous.get('bindings',{})
        try:
            reusable=(not refresh and previous.get('status')=='selected' and locked
                      and set(locked)==set(previous.get('line_ids',[]))
                      and all(candidates.get(k)==v and sha(by_key[k]['source'])==by_key[k]['src_wav_hash']
                              for k,v in locked.items()))
        except OSError:
            reusable=False
        if reusable:
            report[speaker]=previous
            continue
        chosen,length,bad=ranked_clips((by_key[key] for key in candidates),english)
        if length>=2.5:
            keys=[x['key'] for x in chosen]
            report[speaker]=dict(status='selected',line_ids=keys,seconds=round(length,3),
                                 bindings={k:candidates[k] for k in keys},picks=chosen)
        else:
            report[speaker]=dict(status='held',reason='Insufficient usable reference audio',
                                 usable_candidates=len(chosen),read_errors=bad)
    if report!=old or not path.is_file():
        save(path,report)
    return report
