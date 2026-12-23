"""Review decoded Khmer speech and select one take per game audio path."""
from collections import defaultdict
import sys

from files import ROOT, digest, load, need, save, sha

class SpeechReview:
    def __init__(self, project):
        self.cache=project/'SpeechReview'/'km-whisper-v1'
        self.measure=None
        self.model=None

    def score(self,take):
        checksum=take['decoded_sha256']
        need(sha(take['decoded'])==checksum,'Decoded audio changed since render')
        if self.measure is None:
            import measure
            self.measure=measure
        cached=self.cache/f'{checksum}.json'
        heard=take.get('asr')
        if not isinstance(heard,str):
            if cached.is_file():
                heard=load(cached)['asr']
            else:
                if self.model is None:
                    self.model=self.measure.recognizer()
                heard=self.measure.transcribe(self.measure.load_audio(take['decoded'],16000),self.model)
                save(cached,dict(asr=heard))
        expected=take['expected_khmer']
        error=self.measure.cer(expected,heard)
        heard_text=bool(self.measure.clean_km(heard))
        return dict(asr=heard,character_error=error,heard_text=heard_text)


def select_clips(project,rows,takes):
    review=SpeechReview(project)
    pause=project/'PauseRender.requested'
    by_path=defaultdict(list)
    for row in rows:
        by_path[row['depot']].append(row)
    clips=[]
    selected={}
    held={}
    for path,uses in by_path.items():
        need(not pause.is_file(),'Render paused after saving takes and speech review progress. Use render --resume.')
        keys=[row['key'] for row in uses]
        if any(key not in takes for key in keys):
            if any(key in takes for key in keys):
                held[path]=dict(lines=keys,reason='A shared occurrence has no current Khmer take')
            continue
        if len({row['src_wem_hash'] for row in uses})!=1:
            held[path]=dict(lines=keys,reason='Shared occurrences disagree on the source audio')
            continue
        if len({takes[key]['wem_sha256'] for key in keys})==1:
            row=uses[0]
            take=takes[row['key']]
            clips.append((row,take))
            selected[path]=dict(line=row['key'],lines=keys,wem_sha256=take['wem_sha256'])
            continue
        row,take,scores=choose_take(review,uses,takes)
        key=row['key']
        clips.append((row,take))
        selected[path]=dict(line=key,lines=keys,wem_sha256=take['wem_sha256'],candidates=scores)
        print(f"{', '.join(keys)} share one audio file. Selected {key}.")
    save(project/'AutoReview.json',dict(input_sha256=selection_fingerprint(rows,takes),
                                       selected=selected,held=held))
    return clips,selected,held


def choose_take(review, rows, takes):
    candidates=[]
    scores={}
    for row in rows:
        key=row['key']
        take=takes[key]
        score=review.score(take)
        scores[key]=dict(score,decoded_sha256=take['decoded_sha256'],wem_sha256=take['wem_sha256'])
        factor=take['phrases'][0]['duration_factor']
        rank=(not score['heard_text'],score['character_error'],abs(1-factor),abs(take['error_LU']),key)
        candidates.append((rank,row,take))
    _,row,take=min(candidates,key=lambda item:item[0])
    return row,take,scores


def selection_fingerprint(rows,takes):
    from render import MAX_SPEECH_DIFFERENCE

    entries=[(row['key'],row['depot'],row['src_wem_hash'],
                    takes[row['key']]['identity'],takes[row['key']]['wem_sha256'],
                    takes[row['key']]['decoded_sha256']) if row['key'] in takes
             else (row['key'],row['depot'],row['src_wem_hash']) for row in rows]
    return digest([MAX_SPEECH_DIFFERENCE,entries])


def saved_selection(project,rows,takes):
    path=project/'AutoReview.json'
    need(path.is_file(),'No take selection saved. Run render before pack.')
    report=load(path)
    need(report.get('input_sha256')==selection_fingerprint(rows,takes),
         'The saved take selection is out of date. Run render before pack.')
    sources={row['key']:row for row in rows}
    clips=[]
    for path,entry in report['selected'].items():
        key=entry['line']
        take=takes[key]
        need(sources[key]['depot']==path and take['wem_sha256']==entry['wem_sha256'],
             'A saved take selection changed. Run render before pack.')
        clips.append((sources[key],take))
    return clips
