"""Discover opening scenes and authored dialogue sections from the game archives."""
from collections import deque
from pathlib import Path
import re

from files import WK, ROOT, call, need, save
from sources import assets, scan_scene

OPENINGS = {
    'nomad': r'q000_nomad_[a-zA-Z0-9_]+',
    'streetkid': r'q000_kid_[a-zA-Z0-9_]+',
    'corpo': r'q000_corpo_[a-zA-Z0-9_]+',
}


def archive_config(game):
    folder = Path(game).resolve() / 'archive' / 'pc' / 'content'
    names = dict(scene='basegame_4_gamedata.archive',
                 text='lang_en_text.archive', voice='lang_en_voice.archive')
    archives = {k:str(folder/name) for k,name in names.items()}
    need(all(Path(p).is_file() for p in archives.values()),
         'The selected game folder is missing one of the three expected base archives.')
    return archives


def opening_scenes(archives, opening):
    pattern = r'(?:^|\\)scenes\\(' + OPENINGS[opening] + r')\.scene$'
    captured = call([WK, 'archive', archives['scene'], '-l', '-r', pattern], ROOT)
    rx = re.compile(pattern, re.IGNORECASE)
    names = {match[1] for line in captured.splitlines() if (match:=rx.search(line.strip()))}
    need(names, f'No {opening} opening scenes found in the selected archive.')
    def order(name):
        # An optional suffix follows its numbered main scene.
        match = re.search(r'_(\d+)([a-z]*)_',name,re.I)
        return (int(match[1]),match[2],name) if match else (999,'',name)
    return sorted(names,key=order)


def dialogue_order(nodes):
    neighbors={}
    for key, node in nodes.items():
        neighbors[key]=[d['nodeId']['id'] for s in node.get('outputSockets',[])
                        for d in s.get('destinations',[]) if d.get('nodeId',{}).get('id') in nodes]
    roots=[key for key,n in nodes.items() if n.get('$type')=='scnStartNode']
    pending=deque(roots)
    seen=set()
    order=[]
    while pending:
        key=pending.popleft()
        if key in seen:continue
        seen.add(key)
        order.append(key)
        pending.extend(neighbors[key])
    # Some dialogue sections are entered through external quest connections.
    order.extend(sorted(set(nodes)-seen))
    for key in order:
        node=nodes[key]
        events=[event['Data'] for event in node.get('events',[])
                if event.get('Data',{}).get('$type')=='scnDialogLineEvent']
        if events:
            authored=node.get('sectionDuration',{}).get('stu') or 0
            speech_end=max((e.get('startTime',0)+e.get('duration',0) for e in events),default=0)
            yield key,max(authored,speech_end,1),len(events),key in seen


def discover(project,plan,archives,opening,seconds):
    need(seconds>0,'Choose a positive time budget')
    names=opening_scenes(archives,opening)
    probe={**plan,'archives':archives,
           'route':[dict(scene=name) for name in names]}
    source,_=assets(project,probe)
    report=[]
    route=[]
    clock=0
    for name in names:
        _,nodes=scan_scene(source,name)
        for key,duration,count,reachable in dialogue_order(nodes):
            start=clock
            clock+=duration
            row=dict(scene=name,node=key,start_seconds=start/1000,
                     context='Opening lifepath dialogue. Other sections may be alternate branches.')
            report.append(dict(**row,duration_ms=duration,dialogue_events=count,
                               reachable_from_scene_start=reachable,inside_budget=start<seconds*1000))
            route.append(row)
    need(route,'The discovered scenes did not contain dialogue sections.')
    previous=plan.get('discovery')
    if (project/'Manifest.json').is_file():
        # Project IDs refer to route positions. Extend the existing ordering, never reassign IDs.
        need(previous and plan['route']==route[:len(plan['route'])],
             'This project already has a different route. Choose a new project name.')
    revised={**plan,'archives':archives,'route':route,'limit_seconds':seconds,
             'cast':plan.get('cast',{}) if previous else {},
             'discovery':dict(opening=opening,clock='authored dialogue sections, including alternate branches')}
    save(project/'Discovery.json',dict(opening=opening,limit_seconds=seconds,scenes=names,
                                      authored_duration_ms=clock,sections=report,save_required=False))
    save(project/'Plan.json',revised)
    print(f'Found {len(names)} {opening} opening scenes with {len(route)} dialogue sections.')
    print(f'Using a {seconds:g}-second authored dialogue budget. Branch alternatives can count toward it.')
    return revised
