"""Classify game audio paths before translating or reusing any take."""
import re
from xml.etree.ElementTree import ParseError, fromstring


def short_source(row):
    """Source audio is 48 kHz. Frame counts measure the entire clip."""
    return row['frames'] < 48000


def native_parts(text):
    """Return the authored native phrase and its English surroundings."""
    text = (text or '').strip()
    if not text.startswith('<mothertongue '):
        return None
    try:
        tag = fromstring(text.replace(r'\"', '&quot;'))
    except ParseError:
        return None
    if len(tag) or not tag.get('m','').strip() or not tag.get('l','').strip():
        return None
    return tuple(tag.get(field,'').strip() for field in ('b','m','a'))


def preserves_phrase(row, words):
    phrase = row.get('preserve_phrase')
    if not phrase:
        return True
    pattern = r'(?<![a-zA-Z])' + re.escape(phrase) + r'(?![a-zA-Z])'
    return len(re.findall(pattern, words)) == 1


def english_only(uses):
    actions, phrases, checks = {}, {}, []
    for path, texts in uses.items():
        mixed = set()
        for text in texts:
            text = text.strip()
            parts = native_parts(text)
            if parts and re.search('[A-Za-z]', parts[0] + parts[2]):
                mixed.add(parts[1])
            elif re.search(r'<\s*(?:kiroshi|mothertongue)\b',text,re.I) or re.search(
                    r'[\u0400-\u052f\u0600-\u06ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]',text):
                actions[path]='keep'
        if path in actions:
            continue
        if mixed:
            if len(mixed)==1 and all(native_parts(t) for t in texts if t.strip()):
                phrases[path]=mixed.pop()
            else:
                actions[path]='keep'
        elif '_mt_' in path:
            actions[path]='keep'
        elif not any(t.strip() for t in texts) or '\\common\\' in path:
            checks.append(path)
    return actions, phrases, sorted(checks)


