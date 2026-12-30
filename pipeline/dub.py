"""Run an offline-capable, checkpointed Cyberpunk dialogue project on Windows."""
import argparse
from contextlib import contextmanager
import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from files import ROOT,load,save,put,read,need,digest,sha
from sources import extract,assets,scan_scene,SCENE
from english import english
from source_language import preserves_phrase
from translate import (parse,sections,request,codex_session,paraphrase,paraphrase_root,
                       paraphrase_text,short_reaction_rewrite,credit_wait_status)
from archive import build
from voices import permissions,exclusions,eligible,select,manual

MAX_AUTOMATIC_REPAIR_ROUNDS=12

class IncompleteCoverage(ValueError):
    """A batch has checkpointed work and still lacks release coverage."""


class ProjectBusy(ValueError):
    """Another process holds the project lock."""

def init(project):
    project.mkdir(parents=True,exist_ok=True)
    plan=project/'Plan.json'
    need(not plan.exists(),'Project already exists')
    save(plan,dict(variant='female',limit_seconds=600,takes=3,reuse_across_projects=False,
                   archives={},route=[],cast={},delivery={}))
    print(plan)


def config(project):
    return load(project/'Plan.json')

def manifest(project):
    current=config(project)
    data=load(project/'Manifest.json')
    need(data['source_plan']==source_plan(current),'Source plan changed. Run extract again for the current plan.')
    return data['lines']

def render_plan(project,rows):
    plan=config(project)
    protected={row['key'] for row in rows if row.get('source_language_action')}
    plan['keep_source']=sorted(protected | set(plan.get('keep_source',[])))
    return plan


def source_plan(plan):
    return digest({k:plan.get(k) for k in ('archives','variant','route','limit_seconds')})

def extract_checked(project,plan):
    original=project/'Manifest.json'
    before=load(original) if original.exists() else None
    try:
        extract(project,plan)
        after=load(original)
        if before:
            old={r['key']:r for r in before['lines']}
            for row in after['lines']:
                if row['key'] in old:
                    need(all(old[row['key']][key]==row[key] for key in ('scene','node','event','ruid','depot','variant')),
                         'Existing IDs changed. Keep the route order or use a new project.')
        after['source_plan']=source_plan(plan)
        save(original,after)
    except BaseException:
        if before:save(original,before)
        raise

def local_english(project,rows):
    selected={r['key']:r for r in english(project,rows,quiet=True)}
    overrides={}
    override_path=project/'EnglishOverride.txt'
    ids={row['key'] for row in rows}
    if override_path.is_file():
        for line in read(override_path).splitlines():
            if not line.strip():continue
            key,sep,value=line.partition('|')
            need(sep and key in ids and key not in overrides and value.strip(),
                 'Each English override must have a unique current ID and English text')
            overrides[key]=value.strip()
    output=[]
    for row in rows:
        old=selected.get(row['key'],{})
        need(old.get('source_sha256')==row['src_wav_hash'] and old.get('game_text_sha256')==digest(row['text']),
             'Run the English transcription stage for the current sources.')
        output.append({**row,'text':'' if row.get('source_language_action') else overrides.get(row['key'],old['selected'])})
    return output

def input_words(project,rows):
    words={}
    for name,group in sections(rows).items():
        text=project/'Dialogue'/f'{name}.txt'
        if text.exists():words.update(parse(read(text),[r['key'] for r in group]))
    return words

def index_path(project):
    return project/'Rendered.json'


def timing_batch(project,batch):
    from render import synthesis_identity

    rewritten={}
    for key,(row,settings,reference,identity,override) in batch.items():
        draft=paraphrase_root(project,key,identity)/'Draft.txt'
        if draft.is_file():
            text=paraphrase_text(read(draft),key,settings['text'])
            if not preserves_phrase(row,text):
                continue
            rewritten[key]=(row,{**settings,'text':text},reference,
                            synthesis_identity(['luna-timing-v1',identity,text],text),override)
    return rewritten


def repair_path(project,key,identity):
    return paraphrase_root(project,key,identity)/'Repair.json'


def repair_batch(project,batch):
    from render import synthesis_identity

    active={}
    for key,(row,settings,reference,identity,override) in batch.items():
        path=repair_path(project,key,identity)
        if path.is_file():
            state=load(path)
            if 'reference' in state:
                reference=state['reference']
                wav=Path(reference['wav']).resolve()
                need(wav.is_relative_to((project/'References').resolve()) and sha(wav)==reference['sha256'],
                     f'{key}: saved reference changed. Check the reference before resuming.')
            text=state['text']
            if not preserves_phrase(row,text):
                continue
            seed=state.get('seed',(settings['seed']+1009*state['round'])%(2**32-1000))
            active[key]=(row,{**settings,'text':text,'seed':seed,'round':state['round']},reference,
                         synthesis_identity(['repair-v1',identity,state],text),override)
    return active


def render_state(project,rows,prepare_english=True,shared=None):
    from render import specification
    from shared_audio import compatible, valid_take

    if prepare_english:
        english(project,rows,quiet=True)
    plan=render_plan(project,rows)
    if rows and all(r['key'] in plan['keep_source'] for r in rows):
        return {},{}
    words=input_words(project,rows)
    for row in rows:
        if row['key'] in words and row['key'] not in plan['keep_source']:
            need(preserves_phrase(row,words[row['key']]),f"{row['key']}: restore preserve_phrase from English.json")
    rendered=load(index_path(project)) if index_path(project).is_file() else {}
    reused=dict(shared or {})
    skipped=set(plan.get('keep_source',[])) | {f.stem for f in (project/'Overrides').glob('*.wav')}
    gain=plan.get('voice_gain',1.25)
    for row in rows:
        key=row['key']
        take=rendered.get(key,{})
        shared_from=take.get('shared_audio',{}).get('project')
        if shared_from!=project.name and not plan.get('reuse_across_projects',False):
            continue
        if (key not in reused and key not in skipped and shared_from
                and compatible(row,take,gain) and valid_take(project,row,take,gain)):
            reused[key]=take
    need(words or reused,'Translate this project or put reviewed Khmer in Dialogue first.')
    legacy={}
    batch=specification(project,plan,rows,{k:v for k,v in words.items() if k not in reused},legacy)
    alternates=timing_batch(project,{k:v for k,v in batch.items()
                                   if k in rendered and rendered[k]['identity']!=v[3]})
    alternates.update(repair_batch(project,batch))
    current={k:v for k,v in rendered.items() if k in batch and
             (v['identity']==batch[k][3] or k in alternates and v['identity']==alternates[k][3])
             and valid_take(project,batch[k][0],v,gain)}
    old={k:v for k,v in legacy.items() if k in rendered and k not in current}
    previous={**old,**timing_batch(project,old),**repair_batch(project,old)}
    for key,spec in previous.items():
        take=rendered[key]
        if take['identity']==spec[3] and valid_take(project,spec[0],take,plan.get('voice_gain',1.25)):
            current[key]=take
            del batch[key]
    return batch,{**current,**reused}

def render_local(project,rows,luna_paraphrase=True,retry_luna=False):
    from render import VoiceWorker
    with VoiceWorker() as worker:
        return render_rounds(project,rows,luna_paraphrase,retry_luna,worker)


def failure_pattern(report):
    codes=[a.get('code') for a in report['attempts']]
    if 'silent' in codes:
        return 'silent'
    if 'generation_cap' in codes:
        return 'generation_cap'
    if 'too_short' in codes:
        return 'too_short'
    return codes[-1] if codes else 'unknown'


def render_rounds(project,rows,luna_paraphrase,retry_luna,worker):
    from render import render,previews,attempt_limit,apply_voice_gain,verify_fitted_spans,alternate_reference
    from review import select_clips
    from shared_audio import import_take, local_groups, peer_work, reuse_local, source_key
    english(project,rows,quiet=True)
    plan=render_plan(project,rows)
    pause=project/'PauseRender.requested'
    need(not pause.is_file(),'Render is paused. Use render --resume to continue.')
    _,selected=peer_work(project,rows,plan)
    reused={}
    skipped=set(plan.get('keep_source',[])) | {f.stem for f in (project/'Overrides').glob('*.wav')}
    for row in rows:
        key=row['key']
        donor=selected.get(source_key(row))
        if key not in skipped and donor and donor[0]!=project and preserves_phrase(row,donor[2]['expected_khmer']):
            need(not pause.is_file(),'Render is paused. Use render --resume to continue.')
            reused[key]=import_take(project,row,donor)
    if reused:
        print(f'Reused {len(reused)} dialogue takes by exact game audio path.',flush=True)
    batch,previous=render_state(project,rows,prepare_english=False,shared=reused)
    legacy=timing_batch(project,{k:v for k,v in batch.items()
                                if k not in previous or previous[k]['identity']!=v[3]})
    active={**batch,**legacy,**repair_batch(project,batch)}
    results={key:take for key,take in previous.items() if key not in batch}
    groups=local_groups(project,rows,plan)
    gain=plan.get('voice_gain',1.25)
    reuse_local(project,groups,previous,results,gain)
    if groups and results:
        save(index_path(project),{**previous,**results})
    need(not pause.is_file(),'Render paused after saving reusable takes. Use render --resume.')
    active={key:spec for key,spec in active.items() if key not in results}
    aliases={}
    for group in groups:
        candidates=[row['key'] for row in group if row['key'] in active]
        if candidates:
            for row in group:
                key=row['key']
                if key!=candidates[0] and key not in results:
                    aliases[key]=candidates[0]
                    active.pop(key,None)
    review_path=project/'RenderReview.json'
    saved_review=load(review_path) if review_path.is_file() else {}
    held={}
    for key,spec in list(active.items()):
        report=saved_review.get(key,{})
        if report.get('repair_limit_binding')==[spec[3],gain,MAX_AUTOMATIC_REPAIR_ROUNDS]:
            held[key]=report
            active.pop(key)
            print(f'{key}: automatic repair limit already reached. Skipping this file.',flush=True)
    english_rows=None
    reference_options={}
    sources={r['key']:r for r in rows}
    transcripts={r['key']:r for r in load(project/'English.json')['lines']}
    while active:
        fitted,rejected=render(project,plan,active,worker)
        boosted=apply_voice_gain(project,active,fitted,gain)
        passed=verify_fitted_spans(active,boosted,rejected)
        results.update(passed)
        reuse_local(project,groups,results,results,gain)
        for key in active:
            held.pop(key,None)
        held.update(rejected)
        save(project/'RenderReview.json',held)
        save(index_path(project),results)
        need(not pause.is_file(),'Render paused after saving this repair round. Use render --resume.')

        retryable={k:report for k,report in rejected.items() if active[k][4] is None and
                   (len(report['attempts'])==attempt_limit(plan) and
                    all(a.get('status')=='rejected' for a in report['attempts']) or
                    'fitted_speech_frames' in report)}
        if not retryable:
            break
        for report in retryable.values():
            if 'fitted_speech_frames' in report:
                duration=report['fitted_speech_frames']
                source=report['source_speech_frames']
                report['attempts']=[dict(code='too_short' if duration<source else 'too_long',
                                         speech_frames=duration,source_speech_frames=source)]
        states={}
        retry_states={}
        for key in list(retryable):
            path=repair_path(project,key,batch[key][3])
            last=load(path) if path.is_file() else {}
            states[key]=last.get('round',0)
            pattern=failure_pattern(retryable[key])
            repeated=last.get('repeated',0)+1 if pattern==last.get('pattern') else 1
            state=dict(round=states[key]+1,pattern=pattern,repeated=repeated)
            if 'reference' in last:
                state['reference']=last['reference']
            elif states[key]<MAX_AUTOMATIC_REPAIR_ROUNDS and (pattern in ('silent','generation_cap') or repeated>=2):
                row,_,ref,_,_=active[key]
                name=row['speaker']
                binding=(name,ref['sha256'])
                if binding not in reference_options:
                    reference_options[binding]=alternate_reference(project,plan,sources,transcripts,name,ref)
                other=reference_options[binding]
                if other:
                    state.update(reference=other,repeated=0)
                    print(f'{key}: trying a different verified {name} reference after {pattern}.',flush=True)
            retry_states[key]=state
            if states[key]>=MAX_AUTOMATIC_REPAIR_ROUNDS or state['repeated']>=3:
                report=retryable.pop(key)
                report.update(repair_rounds=states[key],pattern=pattern,
                              repair_limit_binding=[active[key][3],gain,MAX_AUTOMATIC_REPAIR_ROUNDS])
                print(f'{key}: stopping after {states[key]} repairs. Last failure was {pattern}. '
                      'Saved the failure and moving on.',flush=True)
        save(review_path,held)
        if not retryable:
            break
        rewrite={k:report for k,report in retryable.items()
                 if retry_states[k]['repeated'] and (states[k]%2==0 or retry_states[k]['repeated']==2)
                 and failure_pattern(report) in ('too_short','too_long','generation_cap','silent')}
        failures={}
        if luna_paraphrase and rewrite:
            if english_rows is None:
                english_rows=local_english(project,rows)
            failures=paraphrase(project,{k:active[k] for k in rewrite},english_rows,rewrite,retry_luna,
                                release=worker.close)
        need(not pause.is_file(),'Render paused after saving progress. Use render --resume.')
        drafts=timing_batch(project,{k:active[k] for k in rewrite if k not in failures}) if luna_paraphrase else {}
        next_keys={}
        for key in retryable:
            if key in failures:
                held[key]['luna_error']=failures[key]
                print(f'{key}: timing correction pending. {failures[key]}')
                continue
            text=drafts.get(key,active[key])[1]['text']
            state=dict(retry_states[key],text=text)
            if text==short_reaction_rewrite(batch[key][0]['text'],active[key][1]['text']):
                state['seed']=batch[key][1]['seed']
            save(repair_path(project,key,batch[key][3]),state)
            next_keys[key]=batch[key]
        save(project/'RenderReview.json',held)
        active=repair_batch(project,next_keys)
        if active:
            print(f'Repairing {len(active)} lines. {len(results)} already pass.',flush=True)
    for key,leader in aliases.items():
        if key not in results:
            held[key]=dict(reason=f'Waiting for {leader}, which uses the same audio file.',attempts=[])
    save(project/'RenderReview.json',held)
    save(index_path(project),results)
    print('Selecting one take per audio file. Speech review runs for competing takes.',flush=True)
    clips,selected,review_holds=select_clips(project,rows,results)
    chosen={key:results[entry['line']] for entry in selected.values() for key in entry['lines']}
    previews(project,rows,chosen)
    print('Scene previews:',project/'Previews')
    if not project.name.startswith('Act1-'):
        for key,result in chosen.items():
            print(f'{key} preview: {result["decoded"]}')
    source_count=len({row['key'] for row in rows}.intersection(plan.get('keep_source',[])))
    waiting=len(rows)-len(results)-source_count
    print(f'{len(results)} rendered. {source_count} kept original by choice. {waiting} held or awaiting Khmer.')
    print(f'Selected {len(clips)} audio files. {len(review_holds)} shared-path holds. See AutoReview.json.')
    if waiting or review_holds or load(project/'Manifest.json')['blocked']:
        raise IncompleteCoverage('Render paused with unresolved dialogue. See RenderReview.json, AutoReview.json and Manifest.json.')

def approval_path(project):
    return project/'Approved.json'

def approve(project,rows,keys):
    _,safe=render_state(project,rows)
    path=approval_path(project)
    decisions=load(path) if path.exists() else {}
    for key in keys:
        need(key in safe,f'{key} has no current rendered take')
        item=safe[key]
        need(sha(item['decoded'])==item['decoded_sha256'] and sha(item['encoded'])==item['wem_sha256'],
             f'{key} audio changed since render')
        decisions[key]=item['wem_sha256']
    save(path,decisions)
    print('Approved IDs:',', '.join(keys))

def pack(project,rows,diagnostic=False):
    path=approval_path(project)
    need(index_path(project).is_file(),'No render index. Run render before pack.')
    english(project,rows,quiet=True,cached_only=True)
    _,safe=render_state(project,rows,prepare_english=False)
    keep_source=set(render_plan(project,rows)['keep_source'])
    needed={row['key'] for row in rows}-keep_source
    if not diagnostic:
        missing=needed-safe.keys()
        extraction_holds=load(project/'Manifest.json')['blocked']
        need(not missing and not extraction_holds,
             f'Release needs complete Khmer coverage. {len(missing)} dialogue lines and '
             f'{len(extraction_holds)} extraction holds remain. See RenderReview.json and Manifest.json.')
    if not needed:
        print('All selected clips keep original audio. No archive needed.')
        return
    if diagnostic or not path.is_file():
        from review import saved_selection
        clips=saved_selection(project,rows,safe)
        need(clips,'The last render selected no audio files for packaging. See AutoReview.json.')
        if not diagnostic:
            selected={row['depot'] for row,_ in clips}
            need(all(row['depot'] in selected for row in rows if row['key'] in needed),
                 'Release needs a saved Khmer take for every audio path. See AutoReview.json.')
        print(build(project,clips,diagnostic=diagnostic))
        print(f'Packaged {len(clips)} audio files from the saved render selection.')
        print('Game playback is untested.')
        return
    decisions=load(path)
    need(decisions,'No manual approvals. Run approve with reviewed line IDs or use pack --diagnostic.')
    need(needed<=decisions.keys(),'Release needs complete Khmer coverage in the manual selection.')
    sources={r['key']:r for r in rows}
    clips=[]
    for key,checksum in decisions.items():
        if key in keep_source:
            continue
        need(key in safe and safe[key]['wem_sha256']==checksum,
             f'{key} approval is stale. Review the new take or use unapprove.')
        clips.append((sources[key],safe[key]))
    approved_paths={row['depot'] for row,_ in clips}
    need(not any(row['depot'] in approved_paths and row['key'] not in decisions for row in rows),
         'An approved audio path is used by another selected occurrence. Review every known use before packaging.')
    print(build(project,clips,diagnostic=diagnostic))
    print(f'Packaged {len(clips)} occurrences. Game playback is untested.')

def backup(project):
    vault=project/'Backups'
    vault.mkdir(exist_ok=True)
    path=vault/(datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.zip')
    temporary=path.with_suffix('.part')
    current_sources=set()
    if (project/'Manifest.json').exists():
        for row in load(project/'Manifest.json')['lines']:
            current_sources.update((Path(row['source']).resolve(),Path(row['wem']).resolve()))
    skipped=[]
    with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=2) as archive:
        for file in project.rglob('*'):
            local=file.relative_to(project)
            if (file.is_file() and local.parts[0]!='Backups' and file.name!='.lock'
                    and not file.name.startswith('.pending-') and file.suffix!='.part'):
                try:
                    archive.write(file,local.as_posix())
                except PermissionError:
                    if local.parts[0]!='Sources' or file.resolve() in current_sources:
                        raise
                    skipped.append(local.as_posix())
        archive.writestr('BackupNotes.json',__import__('json').dumps(dict(skipped_unreadable_obsolete_sources=skipped),indent=2))
    with zipfile.ZipFile(temporary) as archive:
        need(archive.testzip() is None,'Backup verification failed')
    temporary.replace(path)
    print(f'Private backup: {path}. Restore into the same project path while the runner is closed.')
    if skipped:print(f'{len(skipped)} unreadable obsolete source files were skipped. See BackupNotes.json.')

def inspect_route(project,plan):
    need(plan['route'] and all(SCENE.fullmatch(e['scene']) for e in plan['route']),'Invalid scene names')
    root,_=assets(project,plan)
    for name in dict.fromkeys(e['scene'] for e in plan['route']):
        _,nodes=scan_scene(root,name)
        for node_id,node in sorted(nodes.items()):
            count=sum(e.get('Data',{}).get('$type')=='scnDialogLineEvent' for e in node.get('events',[]))
            if count:
                length=node.get('sectionDuration',{}).get('stu')
                print(f'{name}  node {node_id}  {count} voice events  {length} ms authored section')

@contextmanager
def exclusive(project):
    import msvcrt
    with (project/'.lock').open('a+b') as lock:
        lock.seek(0,os.SEEK_END)
        if lock.tell()==0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as error:
            raise ProjectBusy(f'Another command is using {project.name}') from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)

def status(project,rows):
    wait=credit_wait_status(project)
    if wait:
        print(f'Waiting for Codex usage. Next check at {wait["retry_at"]} (local time).')
    print(f'Extracted lines: {len(rows)}')
    print(f'Extraction holds: {len(load(project/"Manifest.json")["blocked"])}')
    print(f'Working Khmer lines: {len(input_words(project,rows))}')
    for r in rows:
        print(f'{r["key"]}   {r["elapsed_ms"]/1000:.2f}s   {r["speaker"]}   {r["text"]}')
    for name,file in [('Rendered index',index_path(project)),('Approvals',approval_path(project))]:
        print(f'{name}: {len(load(file)) if file.exists() else 0}')
    print('Archive output folder:',project/'Packages')

def voice_status(project,rows,refresh=False):
    plan=config(project)
    allowed=eligible(project,plan,rows)
    english_rows={r['key']:r for r in english(project,rows,quiet=True)}
    picks=select(project,plan,rows,english_rows,refresh)
    for speaker in sorted({r['speaker'] for r in rows}):
        entry=picks.get(speaker,{})
        if manual(plan,speaker):
            message='manual cast in Plan.json'
        elif speaker not in allowed:
            message='automatic cloning disabled'
        elif entry.get('status')=='selected':
            message=f"{', '.join(entry['line_ids'])} ({entry['seconds']:.1f} seconds)"
        elif entry.get('status')=='synthetic fallback':
            fallback=entry['fallback']
            message=f"Synthetic preset {fallback['preset']}. {entry['reason']}."
        else:
            message=entry.get('reason','No usable reference yet')
        print(f'{speaker}: {message}')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',default='Nomad')
    cmds=parser.add_subparsers(dest='command',required=True)
    cmds.add_parser('init')
    translate=cmds.add_parser('translate')
    translate.add_argument('--send',action='store_true')
    translate.add_argument('--retry',action='store_true')
    translate.add_argument('--section')
    translate.add_argument('--missing',action='store_true',
                           help='Translate only missing IDs and append them to the working dialogue.')
    translate.add_argument('--resume',action='store_true',help='Clear a pause request and continue translation.')
    translate.add_argument('--available',action='store_true',help='With --missing, skip IDs with unresolved English.')
    translate.add_argument('--check-cli',action='store_true',help='Check Codex discovery and sign-in without sending text.')
    auto=cmds.add_parser('auto',help='Find and extract opening scenes directly from the archives.')
    auto.add_argument('--game',type=Path,help='Game installation folder. Defaults to the archive paths in Plan.json.')
    auto.add_argument('--opening',choices=('nomad','streetkid','corpo'),default='nomad')
    auto.add_argument('--seconds',type=float,default=600,help='Budget in authored dialogue seconds.')
    auto.add_argument('--english',action='store_true',help='Also prepare subtitle text with local Whisper for missing lines.')
    cmds.add_parser('pack').add_argument('--diagnostic',action='store_true')
    cmds.add_parser('voices',help='List speakers and their local cast choices.').add_argument('--refresh',action='store_true')
    cmds.add_parser('allow-voices',help='Confirm permission to auto-clone these speakers.').add_argument('names',nargs='+')
    cmds.add_parser('remove-auto-voices',help='Remove speakers from automatic cloning.').add_argument('names',nargs='+')
    check_english=cmds.add_parser('english',help='Prepare English subtitle text and check audio exceptions locally.')
    check_english.add_argument('--check',nargs='+',default=[],metavar='ID',
                               help='Use local Whisper on lines that sound different from the subtitle.')
    render_parser=cmds.add_parser('render')
    render_parser.add_argument('--luna-paraphrase',action=argparse.BooleanOptionalAction,default=False,
                               help='Send timing-held Khmer dialogue to the configured Codex model.')
    render_parser.add_argument('--retry-luna',action='store_true',
                               help='With --luna-paraphrase, resend a timing request with no usable saved draft.')
    render_parser.add_argument('--resume',action='store_true',help='Clear a pause request and resume rendering.')
    cmds.add_parser('pause-render',help='Request a checkpoint pause for rendering or translation.')
    for name in ('inspect','prepare','extract','status','backup'):
        cmds.add_parser(name)
    for name in ('approve','unapprove'):
        cmds.add_parser(name).add_argument('ids',nargs='+')
    args=parser.parse_args()
    need(re.fullmatch(r'[A-Za-z0-9_-]{1,64}',args.project),'Choose a simple project name')
    project=ROOT/'Projects'/args.project
    need(project.resolve().is_relative_to((ROOT/'Projects').resolve()),'Project location escaped the runner folder')
    if args.command=='init':
        init(project)
        return
    if args.command=='auto' and not (project/'Plan.json').exists():
        init(project)
    need((project/'Plan.json').is_file(),'Initialize the project first')
    if args.command=='pause-render':
        put(project/'PauseRender.requested','Pause at the next saved checkpoint.\n')
        print('Pause requested. The current take or Codex request will finish and save.')
        return
    with exclusive(project):
        if args.command=='translate' and args.check_cli:
            executable,_=codex_session()
            print(f'Codex CLI is signed into ChatGPT. No text sent. Found: {executable}')
            return
        if args.command=='auto':
            from discover import archive_config,discover
            prior=config(project)
            archives=archive_config(args.game) if args.game else prior['archives']
            need(archives,'Pass --game with your Cyberpunk 2077 install folder.')
            plan=discover(project,prior,archives,args.opening,args.seconds)
            extract_checked(project,plan)
            if args.english:english(project,manifest(project))
            return
        if args.command=='inspect':
            inspect_route(project,config(project))
            return
        if args.command in ('prepare','extract'):
            extract_checked(project,config(project))
            if args.command=='prepare':english(project,manifest(project))
            return
        if args.command=='backup':
            backup(project)
            return
        rows=manifest(project)
        if args.command=='voices':voice_status(project,rows,args.refresh)
        elif args.command in ('allow-voices','remove-auto-voices'):
            names=set(args.names)
            approved=permissions(project)
            excluded=exclusions(project)
            if args.command=='allow-voices':
                need(names<={r['speaker'] for r in rows},'Use exact speaker names listed by the voices command.')
                approved.update(names)
                excluded.difference_update(names)
            else:
                approved.difference_update(names)
                excluded.update(names)
            save(project/'VoicePermissions.json',sorted(approved))
            save(project/'VoiceExclusions.json',sorted(excluded))
            voice_status(project,rows)
        elif args.command=='english':english(project,rows,args.check)
        elif args.command=='translate':
            need(args.send,'Use translate --send to send selected English text to Codex Luna.')
            need(not args.available or args.missing,'Use --available with --missing.')
            if args.resume:
                (project/'PauseRender.requested').unlink(missing_ok=True)
            selected=local_english(project,rows)
            if args.section:selected=[row for row in selected if row['section']==args.section]
            need(selected,'No selected section')
            missing=[r['key'] for r in selected if not r['text'] and not r.get('source_language_action')]
            need(args.missing or not missing,'Unresolved English for '+', '.join(missing)+'. Use EnglishOverride.txt after listening.')
            shared=None
            if args.missing:
                from shared_audio import shared_text
                shared=shared_text(project,selected,render_plan(project,rows))
            request(project,selected,args.retry,args.missing,args.available,shared)
        elif args.command=='render':
            need(not args.retry_luna or args.luna_paraphrase,'Use --retry-luna with --luna-paraphrase.')
            if args.resume:
                (project/'PauseRender.requested').unlink(missing_ok=True)
            render_local(project,rows,args.luna_paraphrase,args.retry_luna)
        elif args.command=='approve':approve(project,rows,args.ids)
        elif args.command=='unapprove':
            path=approval_path(project)
            choices=load(path) if path.exists() else {}
            save(path,{k:v for k,v in choices.items() if k not in args.ids})
        elif args.command=='pack':pack(project,rows,args.diagnostic)
        elif args.command=='status':status(project,rows)

if __name__=='__main__':
    try:
        main()
    except IncompleteCoverage as error:
        print(f'Stopped: {error}',file=sys.stderr)
        raise SystemExit(3)
    except (OSError,KeyError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f'Stopped: {error}',file=sys.stderr)
        raise SystemExit(1)
