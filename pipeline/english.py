"""Use matched game text first and transcribe only missing or flagged lines."""
import difflib
import json
import re
from collections import defaultdict
from source_language import english_only, short_source
from files import ASSETS,load,save,sha,digest,need

WHISPER_POLICY = 'english-only-small-v2'
WHISPER_PATH = ASSETS/'models/whisper-small'
MIN_LANGUAGE_CONFIDENCE = .90


def usable_cache(entry,model_id,source_hash):
    if not isinstance(entry,dict):
        return False
    probability=entry.get('whisper_language_probability')
    if (entry.get('whisper_policy')!=WHISPER_POLICY or
            entry.get('whisper_model_id')!=model_id or
            entry.get('whisper_source_hash')!=source_hash or
            not isinstance(probability,(int,float)) or not 0<=probability<=1 or
            not isinstance(entry.get('whisper_language'),str) or
            not isinstance(entry.get('whisper_original'),str) or
            not isinstance(entry.get('whisper'),str)):
        return False
    return not entry['whisper'] or (
        probability>=MIN_LANGUAGE_CONFIDENCE and bool(entry['whisper_original'].strip()))


class Whisper:
    def __init__(self):
        self.path=WHISPER_PATH
        need((self.path/'model.bin').is_file(), f'Missing local multilingual Whisper model: {self.path}')
        self.model_id=sha(self.path/'model.bin')
        self.model=None

    def transcribe(self,project,row):
        need(sha(row['source'])==row['src_wav_hash'],'English source checksum mismatch')
        key=digest([self.model_id,row['src_wav_hash'],WHISPER_POLICY])
        cache=project/'EnglishCache'/(key+'.json')
        if cache.is_file():
            try:
                result=load(cache)
            except (json.JSONDecodeError,UnicodeError):
                result=None
            if usable_cache(result,self.model_id,row['src_wav_hash']):
                return result
        from faster_whisper import WhisperModel
        from scipy.signal import resample_poly
        import soundfile as sf
        if self.model is None:
            self.model=WhisperModel(str(self.path),device='cpu',compute_type='int8',local_files_only=True,cpu_threads=5)
        audio,rate=sf.read(row['source'],dtype='float32')
        need(rate==48000 and (audio.ndim==1 or audio.ndim==2 and audio.shape[1]==2),
             'Unexpected Whisper transcription input')
        samples=resample_poly(audio.mean(axis=1) if audio.ndim==2 else audio,1,3)
        options=dict(beam_size=4,condition_on_previous_text=False,vad_filter=False)
        segments,info=self.model.transcribe(samples,task='transcribe',**options)
        language=info.language
        result=dict(whisper='',whisper_original='',whisper_language=language,
                    whisper_model_id=self.model_id,whisper_source_hash=row['src_wav_hash'],
                    whisper_language_probability=info.language_probability,whisper_policy=WHISPER_POLICY)
        if language=='en' and info.language_probability>=MIN_LANGUAGE_CONFIDENCE:
            result['whisper_original']=' '.join(s.text.strip() for s in segments if s.text.strip())
            result['whisper']=result['whisper_original']
        save(cache,result)
        return result

def english(project,rows,check=(),quiet=False,cached_only=False):
    path=project/'English.json'
    previous=load(path) if path.is_file() else {}
    existing={r['key']:r for r in previous.get('lines',[])}
    uses=defaultdict(list)
    for row in rows:
        uses[row['depot'].casefold()].append(row.get('text') or '')
    actions,phrases,checks=english_only(uses)
    checks=set(checks)
    manual=set(load(project/'Plan.json').get('keep_source',[]))
    for row in rows:
        if row['key'] in manual or short_source(row):
            actions[row['depot'].casefold()]='keep'
    initial_keeps=set(actions)
    ids={r['key'] for r in rows}
    need(set(check)<=ids,'A checked line ID does not exist in the current manifest')
    worker=None
    output=[]
    fallback_count=0
    norm=lambda x:re.findall(r"[a-z0-9']+",x.lower())
    for row in rows:
        need(not (project/'PauseRender.requested').is_file(),
             'Paused while preparing English. Completed transcriptions are cached.')
        key=row['key']
        text=(row.get('text') or '').strip()
        row_hash=digest(row.get('text'))
        cached=existing.get(key,{})
        same_source=cached.get('source_sha256')==row['src_wav_hash'] and cached.get('game_text_sha256')==row_hash
        flagged=key in check or (same_source and cached.get('audio_check_requested',False))
        speech={}
        agreement=None
        depot=row['depot'].casefold()
        attempted=(not text or flagged or depot in checks) and depot not in initial_keeps and depot not in phrases
        if attempted:
            fallback_count+=1
            if worker is None:
                worker=Whisper()
            if same_source and usable_cache(cached,worker.model_id,row['src_wav_hash']):
                speech={field:value for field,value in cached.items() if field.startswith('whisper_')
                        and field!='whisper_attempted'}
                speech['whisper']=cached['whisper']
            else:
                need(not cached_only,'Language evidence is missing or stale. Run english and render before pack.')
                speech=worker.transcribe(project,row)
            if (speech.get('whisper_language')!='en' or
                    speech.get('whisper_language_probability',0)<MIN_LANGUAGE_CONFIDENCE or
                    not speech.get('whisper','').strip()):
                actions[depot]='keep'
        heard=speech.get('whisper')
        if heard and text:
            agreement=round(difflib.SequenceMatcher(None,norm(heard),norm(text),autojunk=False).ratio(),3)
        if heard and (not text or (flagged and norm(heard)!=norm(text))):
            selected=heard
            origin='local Whisper for flagged mismatch' if text else 'local Whisper for missing subtitle'
        else:
            selected=text
            origin='game subtitle' if text else 'unresolved English text'
        entry=dict(key=key,source_sha256=row['src_wav_hash'],game_text_sha256=row_hash,
                   whisper=heard,game_text=text,selected=selected,origin=origin,
                   audio_check_requested=flagged,whisper_attempted=attempted,word_agreement=agreement)
        entry.update(speech)
        output.append(entry)
    for row,entry in zip(rows,output):
        depot=row['depot'].casefold()
        action=actions.get(depot)
        row['source_language_action']=action
        row['preserve_phrase']=phrases.get(depot)
        entry.update(source_language_action=action or 'dub',preserve_phrase=phrases.get(depot))
        if action:
            entry['selected']=''
    if not cached_only:
        save(path,dict(policy='English speech only',whisper_model=WHISPER_POLICY,lines=output))
    if not quiet:
        print(f'Checked {len(uses)} voice files. Keeping {len(actions)} originals. '
              f'{fallback_count} dialogue entries needed Whisper.')
    return output
