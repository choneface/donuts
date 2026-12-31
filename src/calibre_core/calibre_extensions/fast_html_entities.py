'''Pure-Python port of calibre's fast_html_entities extension (html_entities.c).'''

from html.entities import html5 as _html5
from typing import overload

_CODEPOINT_LIMIT = 0x110000
_XML_UNSAFE = frozenset('<>&"\'')
_ENTITY_CHARS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')
# HTML5 maps numeric references to C1 controls through windows-1252,
# except for the code points windows-1252 leaves undefined
_WINDOWS_1252 = (
    0x20AC, 0x0081, 0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021,
    0x02C6, 0x2030, 0x0160, 0x2039, 0x0152, 0x008D, 0x017D, 0x008F,
    0x0090, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2013, 0x2014,
    0x02DC, 0x2122, 0x0161, 0x203A, 0x0153, 0x009D, 0x017E, 0x0178,
)  # fmt: skip


def _numeric_codepoint(digits: str, base: int) -> int | None:
    if not digits:
        return None
    try:
        cp = int(digits, base)
    except ValueError:
        return None
    if digits[0] in '+-' or not digits.isascii():
        return None
    if not cp or cp >= _CODEPOINT_LIMIT or 0xD800 <= cp <= 0xDFFF:
        return 0xFFFD
    if 0x80 <= cp <= 0x9F:
        return _WINDOWS_1252[cp - 0x80]
    return cp


def _convert(name: str, keep_xml_entities: bool) -> str | None:
    # name is the text between & and ;
    if name[0] == '#':
        if len(name) > 1 and name[1] in 'xX':
            cp = _numeric_codepoint(name[2:], 16)
        else:
            cp = _numeric_codepoint(name[1:], 10)
        if cp is None:
            return None
        val = chr(cp)
        if keep_xml_entities and val in _XML_UNSAFE:
            return None
        return val
    val = _html5.get(name + ';')
    if val is None:
        return None
    if keep_xml_entities and val in _XML_UNSAFE:
        return None
    return val


def _replace(text: str, keep_xml_entities: bool) -> str:
    out: list[str] = []
    pos, n = 0, len(text)
    while pos < n:
        amp = text.find('&', pos)
        if amp < 0:
            out.append(text[pos:])
            break
        out.append(text[pos:amp])
        # Scan the entity the same way the C code does: the character that
        # ends the scan is consumed and written verbatim.
        i = amp + 1
        while i < n:
            ch = text[i]
            i += 1
            if ch in _ENTITY_CHARS or (ch == '#' and i == amp + 2):
                continue
            if ch == ';':
                entity = text[amp:i]
                val = _convert(entity[1:-1], keep_xml_entities) if 3 <= len(entity) <= 64 else None
                out.append(entity if val is None else val)
            else:
                out.append(text[amp:i])
            break
        else:
            out.append(text[amp:i])
        pos = i
    return ''.join(out)


@overload
def replace_all_entities(text: str, keep_xml_entities: bool = False) -> str: ...
@overload
def replace_all_entities(text: bytes, keep_xml_entities: bool = False) -> bytes: ...
def replace_all_entities(text: str | bytes, keep_xml_entities: bool = False) -> str | bytes:
    '''Replace all HTML5 named and numeric character references in text.
    With keep_xml_entities, references to <, >, &, " and ' are left alone.'''
    if isinstance(text, bytes):
        if b'&' not in text:
            return text
        return _replace(text.decode('utf-8', 'surrogateescape'), bool(keep_xml_entities)).encode('utf-8', 'surrogateescape')
    if not isinstance(text, str):
        raise TypeError('string must be unicode object or UTF-8 encoded bytes')
    if '&' not in text:
        return text
    return _replace(text, bool(keep_xml_entities))
