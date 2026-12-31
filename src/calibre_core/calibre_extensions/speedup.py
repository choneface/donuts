'''Pure-Python port of the parts of calibre's speedup extension (speedup.c) used by this project.'''

import copy
import ctypes
import ctypes.util
import math
import os
import re
import sys
from datetime import datetime
from typing import Any, Protocol

if hasattr(os, 'O_CLOEXEC'):
    O_CLOEXEC = os.O_CLOEXEC


def barename(tag: str) -> str:
    '''Tag name without its {namespace} prefix.'''
    if not isinstance(tag, str):
        raise TypeError(f'{tag!r} is not a unicode string')
    pos = tag.find('}')
    return tag if pos < 0 else tag[pos + 1 :]


def namespace(tag: str) -> str:
    '''Namespace of a {namespace}tag name, or '' if it has none.'''
    if not isinstance(tag, str):
        raise TypeError(f'{tag!r} is not a unicode string')
    pos = tag.find('}')
    return '' if pos < 0 else tag[1:pos]




def _strtol_exact(s: str, pos: int, width: int) -> int | None:
    # Mimic strtol() followed by a check that exactly width characters were consumed
    m = re.match(r'[ \t\n\r\f\v]*[+-]?\d+', s[pos:])
    if m is None or m.end() != width:
        return None
    return int(m.group())


def parse_date(raw: str) -> tuple[int, int, int, int, int, int, int] | None:
    '''Parse a 'YYYY-MM-DD HH:MM:SS[+HH:MM]' timestamp as stored in calibre's
    database. Returns (year, month, day, hour, minute, second, tz_offset_seconds)
    or None if the string is not in that format.'''
    raw = raw.lstrip(' \t\n\r\f\v')
    if len(raw) < 19:
        return None
    fields: list[int] = []
    for pos, width in ((0, 4), (5, 2), (8, 2), (11, 2), (14, 2), (17, 2)):
        v = _strtol_exact(raw, pos, width)
        if v is None:
            return None
        fields.append(v)
    tz = raw[-6:]
    sign = 1 if tz[0] == '+' else -1 if tz[0] == '-' else 0
    tzh = tzm = 0
    if sign:
        a, b = _strtol_exact(tz, 1, 2), _strtol_exact(tz, 4, 2)
        if a is None or b is None:
            return None
        tzh, tzm = a, b
    year, month, day, hour, minute, second = fields
    return year, month, day, hour, minute, second, (tzh * 60 + tzm) * sign * 60


def _read_digits(s: str, pos: int, max_digits: int) -> tuple[int, int, int]:
    '''Read up to max_digits ASCII digits. Returns (value, new_pos, count).'''
    val = count = 0
    while count < max_digits and pos < len(s) and '0' <= s[pos] <= '9':
        val = val * 10 + ord(s[pos]) - 48
        pos += 1
        count += 1
    return val, pos, count


def parse_iso8601(date_string: str) -> tuple[datetime, bool, int]:
    '''Parse an ISO 8601 date string. Returns (naive datetime, has_timezone,
    tz_offset_seconds). Raises ValueError for invalid strings.'''
    s = date_string

    def fail(msg: str) -> ValueError:
        return ValueError(f'{date_string} is not a valid ISO 8601 datestring: {msg}')

    c = len(s) - len(s.lstrip(' \n\r\t\v\f'))
    year, c, n = _read_digits(s, c, 4)
    if n < 4:
        raise fail('No year specified')
    if s[c : c + 1] == '-':
        c += 1
    month, c, _ = _read_digits(s, c, 2)
    day = 0
    if month == 0:
        month = 1
    else:
        if s[c : c + 1] == '-':
            c += 1
        day, c, _ = _read_digits(s, c, 2)
    if day == 0:
        day = 1
    if month > 12:
        raise fail('month greater than 12')
    hour = minute = second = usecond = 0
    if s[c : c + 1] in ('T', ' '):
        c += 1
        hour, c, n = _read_digits(s, c, 2)
        if n < 2:
            raise fail('No hour specified')
        if s[c : c + 1] == ':':
            c += 1
        minute, c, _ = _read_digits(s, c, 2)
        if s[c : c + 1] == ':':
            c += 1
        second, c, _ = _read_digits(s, c, 2)
        if s[c : c + 1] in ('.', ','):
            c += 1
            usecond, c, n = _read_digits(s, c, 6)
            while c < len(s) and '0' <= s[c] <= '9':
                c += 1
            usecond *= 10 ** (6 - n)
    tzhour, tzminute, tzsign = None, 0, 0
    ch = s[c : c + 1]
    if ch == 'Z':
        tzhour = 0
        c += 1
    elif ch in ('+', '-'):
        tzsign = 1 if ch == '+' else -1
        c += 1
    if tzsign:
        tzhour, c, _ = _read_digits(s, c, 2)
        if s[c : c + 1] == ':':
            c += 1
        tzminute, c, _ = _read_digits(s, c, 2)
    dt = datetime(year, month, day, hour, minute, second, usecond)  # noqa: DTZ001
    return dt, tzhour is not None, tzsign * 60 * ((tzhour or 0) * 60 + tzminute)


def pdf_float(f: float) -> str:
    '''Format a float compactly, as PDF content streams expect.'''
    a = abs(f)
    if a <= 1.0e-7:
        return '0'
    precision = 6
    if a > 1:
        precision = min(max(0, 6 - int(math.log10(a))), 6)
    ans = f'{f:.{precision}f}'
    if precision > 0:
        ans = ans.rstrip('0').rstrip('.')
    return ans


_invalid_xml_chars = re.compile('[^\x09\x0a\x0d\x20-\x7e\x85\xa0-\ud7ff\ue000-\ufdcf\ufdf0-\ufffd\U00010000-\U0010ffff]')


def clean_xml_chars(text: str) -> str:
    '''Remove code points that are not allowed in XML.'''
    if not isinstance(text, str):
        raise TypeError('A unicode string is required')
    return _invalid_xml_chars.sub('', text)


_ignored_tags = frozenset(('script', 'style', 'noscript', 'title'))
_weighted_tags = {'svg': 1000, 'img': 1000, 'video': 2000}


class _Element(Protocol):
    tag: object
    text: object
    tail: object


def _count_significant(text: object) -> int:
    # Characters <= 32 (whitespace and controls) do not count
    if not isinstance(text, str):
        return 0
    return sum(1 for ch in text if ord(ch) > 32)


def get_num_of_significant_chars(elem: _Element) -> int:
    '''Number of significant characters in elem's text and tail, with images,
    SVG and video counted as fixed amounts and script/style/title ignored.'''
    tag = getattr(elem, 'tag', None)
    ans = 0
    is_ignored = False
    if isinstance(tag, str):
        name = barename(tag).lower()
        is_ignored = name in _ignored_tags
        ans += _weighted_tags.get(name, 0)
        if not is_ignored:
            ans += _count_significant(getattr(elem, 'text', None))
    ans += _count_significant(getattr(elem, 'tail', None))
    return ans


def pread_all(fd: int, n: int, offset: int = 0) -> bytes:
    '''Read up to n bytes from fd at offset, retrying short reads.'''
    if sys.platform == 'win32':
        cur = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, offset, os.SEEK_SET)
            chunks: list[bytes] = []
            remaining = n
            while remaining > 0:
                b = os.read(fd, remaining)
                if not b:
                    break
                chunks.append(b)
                remaining -= len(b)
            return b''.join(chunks)
        finally:
            os.lseek(fd, cur, os.SEEK_SET)
    chunks = []
    remaining = n
    while remaining > 0:
        try:
            b = os.pread(fd, remaining, offset)
        except InterruptedError:
            continue
        if not b:
            break
        chunks.append(b)
        remaining -= len(b)
        offset += len(b)
    return b''.join(chunks)


def deepcopy(obj: Any) -> Any:  # ruff: ignore[any-type]
    return copy.deepcopy(obj)


def detach(devnull: str) -> None:
    '''Redirect the standard streams to devnull.'''
    for fd, mode in ((0, os.O_RDONLY), (1, os.O_WRONLY), (2, os.O_WRONLY)):
        nfd = os.open(devnull, mode)
        try:
            os.dup2(nfd, fd)
        finally:
            os.close(nfd)


_pthread_setname: Any = None  # ruff: ignore[any-type]


def set_thread_name(name: str) -> None:
    '''Set the OS level name of the calling thread, where supported.'''
    global _pthread_setname
    if sys.platform == 'win32':
        raise RuntimeError('Setting thread names not supported on this platform')
    if _pthread_setname is None:
        lib = ctypes.CDLL(ctypes.util.find_library('pthread') or ctypes.util.find_library('c') or None)
        if sys.platform == 'darwin':
            fn = lib.pthread_setname_np
            fn.argtypes = [ctypes.c_char_p]
            _pthread_setname = lambda n: fn(n)  # noqa: E731
        else:
            fn = getattr(lib, 'pthread_setname_np', None)
            if fn is None:
                raise RuntimeError('Setting thread names not supported on this platform')
            fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            self_fn = lib.pthread_self
            self_fn.restype = ctypes.c_void_p
            _pthread_setname = lambda n: fn(self_fn(), n)  # noqa: E731
    ret = _pthread_setname(name.encode('utf-8'))
    if ret:
        raise OSError(ret, os.strerror(ret))
