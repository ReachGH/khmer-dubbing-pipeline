"""Reuse Act 1 dialogue and final audio by the exact source recording."""
from collections import defaultdict
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from wave import Error as WaveError

from files import check_spoken_khmer, digest, load, media_info, read, sha
from review import SpeechReview, choose_take, selection_fingerprint
from translate import parse, sections
from source_language import preserves_phrase


def source_key(row):
    return (row['depot'].casefold(), row['src_wem_hash'], row['src_wav_hash'], row['frames'])


def valid_take(project, row, take, gain):
    from render import MAX_SPEECH_DIFFERENCE

    try:
        if not isinstance(take,dict) or not all(
            type(take[field]) is int and 0 < take[field] <= row['frames']
            for field in ('source_speech_frames','fitted_speech_frames')
        ):
            return False
        if take.get('voice_gain', 1) != gain or abs(
            take['source_speech_frames'] - take['fitted_speech_frames']
        ) > MAX_SPEECH_DIFFERENCE:
            return False
        text = take['expected_khmer']
        if row.get('source_language_action') or not preserves_phrase(row,text):
            return False
        parse('line|' + text, ['line'])
        check_spoken_khmer(text, row['key'])
        encoded, decoded = Path(take['encoded']), Path(take['decoded'])
        root = (project/'Renders').resolve()
        return (all(path.resolve().is_relative_to(root) for path in (encoded, decoded))
                and media_info(decoded, row.get('channels', 1)) == row['frames']
                and sha(encoded) == take['wem_sha256']
                and sha(decoded) == take['decoded_sha256'])
    except (OSError, ValueError, KeyError, TypeError, WaveError, EOFError):
        return False


def peer_work(project, rows, plan, include_drafts=False):
    if not plan.get('reuse_across_projects',False):
        return {},{}
    gain = plan.get('voice_gain', 1.25)
    keep_source = set(plan.get('keep_source', []))
    wanted = {source_key(row) for row in rows if row['key'] not in keep_source}
    if not wanted:
        return {}, {}
    drafts, selected = {}, {}
    for peer in sorted(project.parent.glob('*')):
        try:
            other_rows = load(peer/'Manifest.json')['lines']
        except FileNotFoundError:
            continue
        matches = {row['key']: row for row in other_rows if source_key(row) in wanted}
        if not matches:
            continue
        try:
            index = load(peer/'Rendered.json')
            report = load(peer/'AutoReview.json')
        except FileNotFoundError:
            pass
        else:
            if report.get('input_sha256') == selection_fingerprint(other_rows, index):
                for path, choice in report['selected'].items():
                    row = matches.get(choice['line'])
                    take = index.get(choice['line'])
                    if not row or row['depot'] != path or not take or take.get('shared_audio'):
                        continue
                    source = source_key(row)
                    if (source not in selected and take['wem_sha256'] == choice['wem_sha256']
                            and valid_take(peer, row, take, gain)):
                        selected[source] = (peer, row, take)
        if include_drafts:
            for section, group in sections(other_rows).items():
                missing = [row for row in group if row['key'] in matches
                           and source_key(row) not in selected and source_key(row) not in drafts]
                edit = peer/'Dialogue'/f'{section}.txt'
                if not missing or not edit.is_file():
                    continue
                try:
                    words = parse(read(edit), [row['key'] for row in group])
                except ValueError:
                    continue
                for row in missing:
                    if row['key'] in words:
                        text = words[row['key']]
                        try:
                            check_spoken_khmer(text, row['key'])
                        except ValueError:
                            continue
                        drafts.setdefault(source_key(row), text)
    return drafts, selected


def shared_text(project, rows, plan):
    drafts, selected = peer_work(project, rows, plan, include_drafts=True)
    if not drafts and not selected:
        return {}
    keep_source = set(plan.get('keep_source', []))
    for source, (peer, _, take) in selected.items():
        if peer != project:
            drafts[source] = take['expected_khmer']
    return {row['key']: drafts[source_key(row)] for row in rows
            if source_key(row) in drafts and row['key'] not in keep_source and preserves_phrase(row,drafts[source_key(row)])}


def identity(row, take):
    return digest(['act1-shared-v1', row['key'], source_key(row), take['wem_sha256'],
                   take['decoded_sha256'], take['expected_khmer'], take.get('voice_gain', 1)])


def compatible(row, take, gain):
    return (take.get('voice_gain', 1) == gain and
            take.get('identity') == identity(row, take))


def import_take(project, row, donor):
    peer, source, take = donor
    binding = identity(row, take)
    media_id = digest([source_key(row), take['wem_sha256'], take['decoded_sha256']])
    folder = project/'Renders'/'Shared'/media_id
    folder.mkdir(parents=True, exist_ok=True)
    files = [('encoded', 'wem_sha256', 'voice.wem'), ('decoded', 'decoded_sha256', 'voice.wav')]
    with TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as scratch:
        reused = dict(take, identity=binding, shared_audio=dict(project=peer.name, line=source['key']))
        for field, checksum, name in files:
            target = folder/name
            if not target.is_file() or sha(target) != take[checksum]:
                tmp = Path(scratch)/name
                shutil.copyfile(take[field], tmp)
                if sha(tmp) != take[checksum]:
                    raise ValueError(f'{row["key"]}: shared audio changed while copying')
                tmp.replace(target)
            reused[field] = str(target)
    return reused


def local_groups(project, rows, plan):
    groups=defaultdict(list)
    excluded=set(plan.get('keep_source', []))
    overrides={path.stem for path in (project/'Overrides').glob('*.wav')}
    for row in rows:
        groups[source_key(row)].append(row)
    return [uses for uses in groups.values() if len(uses)>1
            and not any(row['key'] in excluded or row['key'] in overrides for row in uses)]


def reuse_local(project, groups, takes, results, gain):
    review=SpeechReview(project)
    pause=project/'PauseRender.requested'
    reused=0
    for uses in groups:
        if pause.is_file():
            break
        missing=[row for row in uses if row['key'] not in results]
        if not missing:
            continue
        donors={}
        for row in uses:
            key=row['key']
            take=takes.get(key)
            if take and valid_take(project,row,take,gain):
                results[key]=take
                donors.setdefault(take['wem_sha256'],row)
        if donors:
            candidates=list(donors.values())
            source=candidates[0]
            if len(candidates)>1 and any(row['key'] not in results for row in missing):
                source,_,_=choose_take(review,candidates,takes)
            for row in missing:
                key=row['key']
                if key not in results:
                    results[key]=import_take(project,row,(project,source,takes[source['key']]))
                    reused+=1
    if reused:
        print(f'Reused passing audio for {reused} repeated dialogue events.',flush=True)
