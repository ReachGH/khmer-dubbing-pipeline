"""Use matched game text first and transcribe only missing or flagged lines."""
import difflib
import re
import sys
from files import ASSETS,load,save,sha,digest,need

class Whisper:
    def __init__(self):
        self.path=ASSETS/'models/en'
        self.model_id=sha(self.path/'model.bin')
        self.model=None

    def transcribe(self,project,row):
        need(sha(row['source'])==row['src_wav_hash'],'English source checksum mismatch')
        key=digest([self.model_id,row['src_wav_hash'],'tiny-en-v1'])
        cache=project/'EnglishCache'/(key+'.json')
        if cache.is_file():
            return load(cache)['whisper']
        from faster_whisper import WhisperModel
        from scipy.signal import resample_poly
        import soundfile as sf
        if self.model is None:
            self.model=WhisperModel(str(self.path),device='cpu',compute_type='int8',local_files_only=True,cpu_threads=5)
        audio,rate=sf.read(row['source'],dtype='float32')
        need(rate==48000 and audio.ndim==1,'Unexpected English transcription input')
        segments,_=self.model.transcribe(resample_poly(audio,1,3),language='en',beam_size=4,
                                         condition_on_previous_text=False,vad_filter=False)
        heard=' '.join(s.text.strip() for s in segments if s.text.strip())
        save(cache,dict(whisper=heard))
        return heard

def english(project,rows,check=(),quiet=False):
    path=project/'English.json'
    previous=load(path) if path.is_file() else {}
    existing={r['key']:r for r in previous.get('lines',[])}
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
        heard=None
        agreement=None
        if not text or flagged:
            fallback_count+=1
            if same_source and cached.get('whisper_attempted') is True:
                heard=cached['whisper']
            else:
                if worker is None:
                    worker=Whisper()
                heard=worker.transcribe(project,row)
            if heard and text:
                agreement=round(difflib.SequenceMatcher(None,norm(heard),norm(text),autojunk=False).ratio(),3)
        if heard and (not text or (flagged and norm(heard)!=norm(text))):
            selected=heard
            origin='local Whisper for flagged mismatch' if text else 'local Whisper for missing subtitle'
        else:
            selected=text
            origin='game subtitle' if text else 'unresolved English text'
        output.append(dict(key=key,source_sha256=row['src_wav_hash'],game_text_sha256=row_hash,
                           whisper=heard,game_text=text,selected=selected,origin=origin,
                           audio_check_requested=flagged,whisper_attempted=not text or flagged,word_agreement=agreement))
    save(path,dict(policy='game subtitle first',whisper_model='faster-whisper tiny.en local',
                   lines=output))
    if not quiet:
        print(f'Prepared {len(output)} English lines. {fallback_count} needed a Whisper fallback or check.')
    return output
