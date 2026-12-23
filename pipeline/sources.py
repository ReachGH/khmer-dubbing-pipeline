"""Read a selected route and extract only its voice resources."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from files import ROOT,WK,call,decode,media_info,need,load,save,sha,digest

DEPOT=re.compile(r'base\\localization\\en-us\\vo\\[a-zA-Z0-9_]+\.wem',re.I)
COMMON_DEPOT=re.compile(r'base\\localization\\common\\vo\\[a-zA-Z0-9_]+\.wem',re.I)
SCENE=re.compile(r'[A-Za-z0-9_]+')


def chunk(path):
    return load(path)['Data']['RootChunk']


def assets(project, config):
    source=config['archives']
    named={k:Path(source[k]).resolve(strict=True) for k in ('scene','text','voice')}
    need(all(p.is_file() and p.suffix.lower()=='.archive' for p in named.values()),
         'archives must name three existing game .archive files')
    selection=sorted({e['scene'] for e in config['route']})
    fingerprint=digest([selection,[(k,str(p),p.stat().st_size,p.stat().st_mtime_ns) for k,p in named.items()]])
    root=project/'Metadata'/fingerprint
    ready=root/'complete.json'
    if not ready.is_file():
        root.mkdir(parents=True,exist_ok=True)
        staging=ROOT/'Staging'
        staging.mkdir(exist_ok=True)
        for kind,pattern in (
            ('scene',r'(?:^|\\)scenes\\(?:'+ '|'.join(map(re.escape,selection)) +r')\.scene$'),
            ('text',r'(?:^|\\)(?:'+ '|'.join(map(re.escape,selection)) +r')\.json$'),
            ('voice',r'en-us\\voiceovermap(?:_\d+)?\.json$')):
            with tempfile.TemporaryDirectory(dir=staging,prefix=kind+'-',ignore_cleanup_errors=True) as tmp:
                tmp=Path(tmp)
                extracted=tmp/'extract'
                serial=tmp/'json'
                extracted.mkdir()
                serial.mkdir()
                call([WK,'unbundle',named[kind],'-o',extracted,'-r',pattern],tmp)
                if kind=='text' and not any(p.is_file() for p in extracted.rglob('*')):
                    continue
                need(any(p.is_file() for p in extracted.rglob('*')),f'No {kind} metadata matched')
                call([WK,'convert','serialize',extracted,'-o',serial],tmp)
                for p in serial.rglob('*.json'):
                    dst=root/kind/p.relative_to(serial)
                    dst.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(p,dst)
        save(ready,dict(archives={k:str(p) for k,p in named.items()}))
    return root,named['voice']


def one(root, name):
    matches=list(root.rglob(name))
    # Prefer the exact base path when the exporter retained resource directories.
    if len(matches)>1 and name.endswith('.scene.json'):
        exact=[p for p in matches if p.parent.name.lower()=='scenes']
        if len(exact)==1:return exact[0]
    need(len(matches)==1,f'Expected one {name}; found {len(matches)}')
    return matches[0]


def index(root,include_common=False):
    paths={}
    for p in root.rglob('voiceovermap*.json.json'):
        for row in chunk(p)['root']['Data']['entries']:
            for gender in ('female','male'):
                dep=row.get(gender+'ResPath',{}).get('DepotPath',{}).get('$value')
                if isinstance(dep,str) and (DEPOT.fullmatch(dep) or include_common and COMMON_DEPOT.fullmatch(dep)):
                    paths.setdefault((str(row['stringId']),gender),set()).add(dep)
    need(paths,'No supported English voice-map entries')
    return paths


def scan_scene(root, name):
    sc=chunk(one(root,name+'.scene.json'))
    return sc,{n['nodeId']['id']:n for wrapped in sc['sceneGraph']['Data']['graph']
               if (n:=wrapped.get('Data')) and 'nodeId' in n}


def rows_for(project, config):
    route=config['route']
    need(route and all(SCENE.fullmatch(e['scene']) for e in route),'Invalid scene names')
    gender=config.get('variant','female')
    need(gender in ('female','male'),'Choose female or male V')
    root,archive=assets(project,config)
    paths=index(root)
    limit=round(1000*config.get('limit_seconds',600))
    need(limit>0,'limit_seconds must be positive')
    blocked=[]
    rows=[]
    for position, entry in enumerate(route,1):
        label=f'S{position:04}'
        elapsed=round(entry['start_seconds']*1000)
        need(elapsed>=0,'Route start must be nonnegative')
        if elapsed>=limit:continue
        scene=entry['scene']
        try:
            sc,nodes=scan_scene(root,scene)
        except (OSError,KeyError,ValueError) as error:
            blocked.append(dict(key=label,scene=scene,reason=str(error)))
            continue
        if entry['node'] not in nodes:
            raise ValueError(f'{scene}: node {entry["node"]} not found')
        node=nodes[entry['node']]
        screen={row['itemId']['id']:row for row in sc['screenplayStore']['lines']}
        try:
            subtitle_resource=chunk(one(root,scene+'.json.json'))
            subs={str(s['stringId']):s for s in subtitle_resource['root']['Data']['entries']}
        except (OSError,KeyError,ValueError) as error:
            subs={}
            print(f'{scene}: subtitle lookup unavailable. Mapped voice clips can use Whisper. {error}')
        actors={x['actorId']['id']:x['actorName'] for x in sc['actors']}
        actors.update({x['actorId']['id']:'V' for x in sc['playerActors']})
        events=sorted((x['Data'] for x in node.get('events',[]) if x.get('Data',{}).get('$type')=='scnDialogLineEvent'),
                      key=lambda x:x['startTime'])
        for i,event in enumerate(events,1):
            key=f'{label}-{i:03}'
            if elapsed+event['startTime']>=limit:continue
            line=screen.get(event.get('screenplayLineId',{}).get('id'))
            if not line or 'ruid' not in line.get('locstringId',{}):
                blocked.append(dict(key=key,scene=scene,reason='Dialogue event has no mapped screenplay line'))
                continue
            uid=str(line['locstringId']['ruid'])
            mask=line.get('usage',{}).get('playerGenderMask',{}).get('mask',3)
            if mask and not mask & (1 if gender=='female' else 2):continue
            dep=paths.get((uid,gender),set())
            sub=subs.get(uid,{})
            other='male' if gender=='female' else 'female'
            text=sub.get(gender+'Variant') or ''
            if not text and dep and dep==paths.get((uid,other),set()):
                text=sub.get(other+'Variant') or ''
            speaker=actors.get(line.get('speaker',{}).get('id'))
            if len(dep)!=1 or not speaker:
                blocked.append(dict(key=key,ruid=uid,reason='Missing or ambiguous voice path or speaker'))
                continue
            elapsed_ms=elapsed+event['startTime']
            rows.append(dict(key=key,scene=scene,section=label,node=entry['node'],ruid=uid,variant=gender,
                event=str(event['id']['id']),speaker=speaker,listener=actors.get(line.get('addressee',{}).get('id')),
                text=text,depot=next(iter(dep)),start_ms=event['startTime'],elapsed_ms=elapsed_ms,
                window_ms=event['duration'],context=entry.get('context','')))
    return rows,blocked,archive


def extract(project, config):
    rows, blocked, archive=rows_for(project,config)
    records={}
    failures={}
    paths=list(dict.fromkeys(row['depot'] for row in rows))
    revision=[str(archive),archive.stat().st_size,archive.stat().st_mtime_ns] if archive else [str(None),None,None]
    destinations={p:project/'Sources'/digest(['source-v2',p,*revision]) for p in paths}
    pending=[]
    for path,dest in destinations.items():
        proof=dest/'source.json'
        if not proof.is_file():
            pending.append(path)
            continue
        try:
            info=load(proof)
            need(sha(dest/'English.wem')==info['src_wem_hash'] and
                 sha(dest/'English.wav')==info['src_wav_hash'],'Source cache hash mismatch')
            records[path]=info
        except (OSError,KeyError,ValueError) as error:
            failures[path]=str(error)
    staging=ROOT/'Staging'
    staging.mkdir(exist_ok=True)
    from archive import riff
    for start in range(0,len(pending),24):
        group=pending[start:start+24]
        with tempfile.TemporaryDirectory(dir=staging,prefix='voice-',ignore_cleanup_errors=True) as tmp:
            tmp=Path(tmp)
            if archive:
                pattern='^(?:'+'|'.join(map(re.escape,group))+')$'
                try:
                    call([WK,'unbundle',archive,'-o',tmp,'-r',pattern],tmp)
                except (OSError,RuntimeError,subprocess.SubprocessError) as error:
                    print(f'Bulk extraction reported an error. Checking files it wrote. {error}')
            for index,path in enumerate(group):
                source=tmp/path
                dest=destinations[path]
                audio=dest/'English.wav'
                wem=dest/'English.wem'
                try:
                    need(source.is_file(),'Voice asset not found in the selected archive')
                    profile=riff(source.read_bytes())
                    need(len(profile[b'fmt '])==66 and profile[b'fmt '][:8]==b'\xff\xff\x01\x00\x80\xbb\x00\x00',
                         'Unsupported source WEM profile')
                    wav=tmp/f'{index}.wav'
                    decode(source,wav,tmp)
                    frames=media_info(wav)
                    need(frames>0,'Empty source')
                    dest.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(source,wem)
                    shutil.copyfile(wav,audio)
                    info=dict(source=str(audio),wem=str(wem),src_wav_hash=sha(audio),src_wem_hash=sha(wem),frames=frames)
                    save(dest/'source.json',info)
                    records[path]=info
                except (OSError,KeyError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                    failures[path]=str(error)
        print(f'Checked {min(start+len(group),len(pending))}/{len(pending)} uncached voice assets.',flush=True)
    completed=[]
    for row in rows:
        path=row['depot']
        if path in records:
            completed.append({**row,**records[path]})
        else:
            blocked.append(dict(key=row['key'],depot=path,reason=failures[path]))
    save(project/'Manifest.json',dict(lines=completed,blocked=blocked))
    print(f'Extracted or reused {len(completed)} dialogue occurrences. {len(blocked)} held.')
    return completed
