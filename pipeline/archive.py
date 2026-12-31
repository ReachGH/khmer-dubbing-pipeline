"""Build and verify an audio-only archive inside a project."""
import hashlib
import shutil
import struct
import tempfile
from pathlib import Path
from files import WK,call,decode,media_info,need,load,save,sha,digest

def riff(data):
    need(data[:4]==b'RIFF' and data[8:12]==b'WAVE' and len(data)==struct.unpack_from('<I',data,4)[0]+8,
         'Unsupported WEM container')
    parts={}
    position=12
    while position<len(data):
        tag,size=struct.unpack_from('<4sI',data,position)
        position+=8
        need(tag not in parts and position+size<=len(data),'Corrupt or unsupported WEM chunks')
        parts[tag]=data[position:position+size]
        position+=size
    return parts

def fnv(path):
    value=14695981039346656037
    for byte in path.lower().encode():
        value=((value^byte)*1099511628211)&0xffffffffffffffff
    return value


def match_vorbis_buffers(data, original_fmt):
    """Keep stock decoder allocations for the matching Cyberpunk Vorbis profile."""
    fmt=riff(data)[b'fmt ']
    need(len(fmt)==len(original_fmt)==66 and fmt[:8]==original_fmt[:8] and
         fmt[64:]==original_fmt[64:], 'Replacement Vorbis profile differs from source')
    stock=original_fmt[52:60]
    if fmt[52:60]==stock:
        return data
    need(all(a>=b for a,b in zip(struct.unpack('<II',stock),struct.unpack('<II',fmt[52:60]))),
         'Stock Vorbis decoder allocation is smaller than the replacement allocation')
    position=12
    while data[position:position+4]!=b'fmt ':
        position+=8+struct.unpack_from('<I',data,position+4)[0]
    field=position+8+52
    return data[:field]+stock+data[field+8:]


def build(project,clips,diagnostic=False):
    from sources import COMMON_DEPOT, DEPOT
    need(clips,'Approve at least one rendered line')
    entries={}
    payloads={}
    from source_language import preserves_phrase, short_source
    for row,take in clips:
        need(not short_source(row),f"Source clip under one second cannot be replaced: {row['depot']}")
        need(not row.get('source_language_action') and preserves_phrase(row,take.get('expected_khmer','')),
             'Blocked an original-language replacement or changed native phrase.')
        key=row['depot']
        need(DEPOT.fullmatch(key) or COMMON_DEPOT.fullmatch(key),'Unexpected audio depot path')
        source=Path(take['encoded'])
        need(source.resolve().is_relative_to((project/'Renders').resolve()),'Encoded audio outside project')
        need(sha(source)==take['wem_sha256'] and sha(row['wem'])==row['src_wem_hash'],'Audio hash mismatch')
        a=riff(Path(row['wem']).read_bytes())
        data=match_vorbis_buffers(source.read_bytes(),a[b'fmt '])
        b=riff(data)
        for tag in (b'cue ',b'smpl',b'LIST'):
            need(a.get(tag)==b.get(tag),f'{key} metadata changed')
        need(struct.unpack_from('<I',b[b'fmt '],24)[0]==row['frames'],'WEM frame count changed')
        checksum=hashlib.sha256(data).hexdigest()
        if key in entries:
            need(entries[key][1]['wem_sha256']==checksum,f'Shared target has competing takes: {key}')
        entries[key]=(row,{**take,'wem_sha256':checksum})
        payloads[key]=data
    identity=digest({k:v[1]['wem_sha256'] for k,v in entries.items()})
    release=project/('Diagnostics' if diagnostic else 'Packages')/identity[:16]
    prefix='DiagnosticOnly' if diagnostic else 'KhmerDub'
    name=f'{prefix}_{project.name}_{identity[:12]}'
    out=release/(name+'.archive')
    report=release/'Audit.json'
    if report.is_file() and out.is_file():
        need(sha(out)==load(report)['archive_sha256'],'Saved package hash mismatch')
        return out
    release.mkdir(parents=True,exist_ok=True)
    staging=project.parent.parent/'Staging'
    staging.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging,prefix='pack-',ignore_cleanup_errors=True) as temp:
        temp=Path(temp)
        stage,dest,unpack=[temp/x for x in (name,'packed','unpacked')]
        for folder in (stage,dest,unpack):folder.mkdir()
        for path,data in payloads.items():
            target=stage/path
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_bytes(data)
        call([WK,'pack',stage,'-o',dest],temp)
        bundle,=dest.glob('*.archive')
        with bundle.open('rb') as f:
            magic,_,offset=struct.unpack('<4sIQ',f.read(16))
            need(magic==b'RDAR','Unexpected archive format')
            f.seek(offset)
            count=struct.unpack('<IIQIII',f.read(28))[3]
            need(count==len(entries),'Unexpected archive entry count')
            actual=[struct.unpack_from('<Q',f.read(56))[0] for _ in range(count)]
            need(sorted(actual)==sorted(map(fnv,entries)),'Unexpected archive index')
        call([WK,'unbundle',bundle,'-o',unpack],temp)
        need({str(p.relative_to(unpack)) for p in unpack.rglob('*') if p.is_file()}==set(entries),'Unexpected archive contents')
        for index,(path,(row,take)) in enumerate(entries.items()):
            wav=temp/f'{index}.wav'
            need(sha(unpack/path)==take['wem_sha256'],'Unpacked WEM changed')
            decode(unpack/path,wav,temp)
            need(media_info(wav,row.get('channels',1))==row['frames'] and
                 sha(wav)==take['decoded_sha256'],'Decoded WAV changed')
        checksum=sha(bundle)
        pending=release/(name+'.part')
        shutil.copyfile(bundle,pending)
        pending.replace(out)
        save(report,dict(archive_sha256=checksum,installed=False,game_tested=False,diagnostic=diagnostic,
                         entries={k:v[1]['wem_sha256'] for k,v in entries.items()}))
    return out
