#!/usr/bin/env python
# License: GPLv3

"""
A pure-Python approximation of calibre's ICU wrapper (the calibre_extensions.icu
C extension built from src/calibre/utils/icu.c), using only the standard library.

It provides the same names, signatures and return types, but the algorithms are
simplified stand-ins for ICU's: collation is a small multi-level scheme built on
NFKD decomposition and case folding (with a handful of per-language tailorings),
word and sentence breaking are rule-based scanners that follow the main rules of
UAX #29, and bidi reordering is a single paragraph implementation of UAX #9
without explicit embeddings or bracket pairs. All string positions are counted in
code points, as in the C extension.
"""

import builtins
import unicodedata
from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Any, NamedTuple

# Module constants, with the values ICU uses {{{
ok = 1
icu_version = '0.0'
unicode_version = unicodedata.unidata_version

USET_SPAN_NOT_CONTAINED, USET_SPAN_CONTAINED, USET_SPAN_SIMPLE = 0, 1, 2

UCOL_DEFAULT = -1
UCOL_PRIMARY, UCOL_SECONDARY, UCOL_TERTIARY, UCOL_QUATERNARY, UCOL_IDENTICAL = 0, 1, 2, 3, 15
UCOL_DEFAULT_STRENGTH = UCOL_TERTIARY
UCOL_OFF, UCOL_ON = 16, 17
UCOL_SHIFTED, UCOL_NON_IGNORABLE = 20, 21
UCOL_LOWER_FIRST, UCOL_UPPER_FIRST = 24, 25
# Attributes
UCOL_FRENCH_COLLATION = 0
UCOL_ALTERNATE_HANDLING = 1
UCOL_CASE_FIRST = 2
UCOL_CASE_LEVEL = 3
UCOL_NORMALIZATION_MODE = UCOL_DECOMPOSITION_MODE = 4
UCOL_STRENGTH = 5
UCOL_NUMERIC_COLLATION = 7
# Reorder codes, used for max_variable
UCOL_REORDER_CODE_DEFAULT = -1
UCOL_REORDER_CODE_SPACE = 0x1000
UCOL_REORDER_CODE_PUNCTUATION = 0x1001
UCOL_REORDER_CODE_SYMBOL = 0x1002
UCOL_REORDER_CODE_CURRENCY = 0x1003

NFC, NFKC, NFD, NFKD = 0, 1, 2, 3
UPPER_CASE, LOWER_CASE, TITLE_CASE = 0, 1, 2
UBRK_CHARACTER, UBRK_WORD, UBRK_LINE, UBRK_SENTENCE = 0, 1, 2, 3

_NORM_NAMES = {NFC: 'NFC', NFKC: 'NFKC', NFD: 'NFD', NFKD: 'NFKD'}
# }}}


# Helpers {{{
def _check_str(x: object) -> str:
    # The C code only accepts exact str instances, callers rely on the TypeError
    if type(x) is not str:
        raise TypeError(f'{x!r} is not a unicode string')
    return x


def _lang(locale: str | None) -> str:
    return (locale or '').replace('-', '_').partition('_')[0].partition('@')[0].lower()


def _utf16_len(s: str) -> int:
    return len(s) + sum(1 for c in s if ord(c) > 0xFFFF)


def _is_mark(c: str) -> bool:
    return unicodedata.category(c) in ('Mn', 'Mc', 'Me')


def _is_hyphen(text: str, i: int) -> bool:
    return 0 <= i < len(text) and text[i] in '-\u2010'


# }}}

# Collation {{{
# Collation groups in ICU's default order. Spaces and punctuation (and
# optionally symbols and currency) are "variable", ignored when alternate
# handling is shifted.
_IGNORABLE, _SPACE, _PUNCT, _SYMBOL, _CURRENCY, _DIGIT, _LETTER = range(7)
_VARIABLE_GROUP = {
    UCOL_REORDER_CODE_SPACE: _SPACE,
    UCOL_REORDER_CODE_PUNCTUATION: _PUNCT,
    UCOL_REORDER_CODE_SYMBOL: _SYMBOL,
    UCOL_REORDER_CODE_CURRENCY: _CURRENCY,
}
# Letters that are not decomposable but sort just after a base letter in the root collation
_ROOT_VARIANTS = {'æ': ('a', 1), 'œ': ('o', 1), 'ø': ('o', 2), 'đ': ('d', 1), 'ð': ('d', 2), 'ł': ('l', 1), 'ħ': ('h', 1), 'ŧ': ('t', 1), 'ı': ('i', 1)}
# Combining marks in these ranges are accents, which only matter at secondary
# strength. Other marks (mostly vowel signs in Indic scripts) are letters.
_ACCENT_RANGES = ((0x300, 0x36F), (0x591, 0x5C7), (0x64B, 0x65F), (0x670, 0x670), (0x1AB0, 0x1AFF), (0x1DC0, 0x1DFF), (0x20D0, 0x20FF), (0xFE20, 0xFE2F))


class _Tailoring(NamedTuple):
    letters: dict[str, tuple[str, int]]  # lower case NFC letter -> sorts just after (base letter, variant)
    contractions: dict[str, tuple[str, int]] = {}  # two letter sequences that sort as a single letter
    fold: dict[str, str] = {}  # upper case letter -> lower case letter it sorts as


_cs = _Tailoring({'č': ('c', 1), 'ř': ('r', 1), 'š': ('s', 1), 'ž': ('z', 1)}, {'ch': ('h', 1)})
_tr = _Tailoring({'ç': ('c', 1), 'ğ': ('g', 1), 'ı': ('h', 7), 'ö': ('o', 1), 'ş': ('s', 1), 'ü': ('u', 1)}, fold={'I': 'ı', 'İ': 'i'})
_sv = _Tailoring({'å': ('z', 1), 'ä': ('z', 2), 'æ': ('z', 2), 'ö': ('z', 3), 'ø': ('z', 3)})
_da = _Tailoring({'æ': ('z', 1), 'ä': ('z', 1), 'ø': ('z', 2), 'ö': ('z', 2), 'å': ('z', 3)})
_TAILORINGS: dict[str, _Tailoring] = {
    'es': _Tailoring({'ñ': ('n', 1)}),
    'cs': _cs,
    'sk': _cs,
    'tr': _tr,
    'az': _tr,
    'sv': _sv,
    'fi': _sv,
    'da': _da,
    'nb': _da,
    'nn': _da,
    'no': _da,
    'pl': _Tailoring({x: (unicodedata.normalize('NFD', x)[0], 1) for x in 'ąćęńóśźż'} | {'ł': ('l', 1)}),
}
_EMPTY_TAILORING = _Tailoring({})


def _enc(v: int, width: int = 4) -> bytes:
    # Order preserving fixed width encoding that never uses the bytes 0-2
    out = bytearray(width)
    for i in range(width - 1, -1, -1):
        v, r = divmod(v, 253)
        out[i] = r + 3
    return bytes(out)


def _weight(group: int, cp: int, variant: int = 0) -> bytes:
    return _enc((group << 24) | (cp << 3) | variant)


_EXPANSION_MARK = _enc(0x3FFFFF, 3)  # secondary difference of ß from ss and so on


def _char_group(c: str) -> int:
    cat = unicodedata.category(c)
    if cat == 'Cc':
        return _SPACE if c in '\t\n\x0b\x0c\r\x85' else _IGNORABLE
    if cat == 'Cf':
        return _IGNORABLE
    match cat[0]:
        case 'Z':
            return _SPACE
        case 'P':
            return _PUNCT
        case 'S':
            return _CURRENCY if cat == 'Sc' else _SYMBOL
    return _DIGIT if cat == 'Nd' else _LETTER


def _is_accent(c: str) -> bool:
    cp = ord(c)
    return unicodedata.category(c) in ('Mn', 'Me') and any(a <= cp <= b for a, b in _ACCENT_RANGES)


# A raw collation element: (group, primary bytes, digit value or -1, accent bytes, is upper case, is compatibility variant)
type _Raw = tuple[int, bytes, int, bytes, bool, bool]


@lru_cache(maxsize=16384)
def _cluster_elements(cluster: str, lang: str) -> tuple[_Raw, ...]:
    "Collation elements for a base character and the combining marks that follow it"
    tailoring = _TAILORINGS.get(lang, _EMPTY_TAILORING)
    nfc = unicodedata.normalize('NFC', cluster)
    forced_upper = nfc in tailoring.fold
    if forced_upper:
        nfc = tailoring.fold[nfc]
    low = nfc.lower()
    if (t := tailoring.letters.get(low)) is not None:
        return ((_LETTER, _weight(_LETTER, ord(t[0]), t[1]), -1, b'', forced_upper or low != nfc, False),)
    decomposed = unicodedata.normalize('NFKD', nfc)
    compat = decomposed != unicodedata.normalize('NFD', nfc)
    units: list[list[Any]] = []
    for c in decomposed:
        if _is_accent(c):
            if units:
                units[-1][3] += _enc(ord(c), 3)
            continue
        group = _char_group(c)
        if group == _IGNORABLE:
            continue
        upper = forced_upper or c != c.lower()
        if group == _DIGIT:
            d = unicodedata.decimal(c, 0)
            units.append([group, _weight(group, d), d, b'', upper, compat])
            continue
        folded = c.casefold() if group == _LETTER else c
        for i, ch in enumerate(folded):
            base, variant = _ROOT_VARIANTS.get(ch, (ch, 0))
            units.append([group, _weight(group, ord(base), variant), -1, _EXPANSION_MARK if i == 0 and len(folded) > 1 else b'', upper, compat])
    return tuple(tuple(u) for u in units)  # ty: ignore[invalid-return-type]


class _Unit(NamedTuple):
    start: int  # code point offsets into the source string
    end: int
    first: bool  # first element of the source characters it comes from
    last: bool
    group: int
    primary: bytes
    secondary: bytes
    tertiary: bytes


class Collator:
    "Collator(locale) -> A collator that approximates ICU's collation for the given locale"

    def __init__(self, locale: str) -> None:
        if not isinstance(locale, str):
            raise TypeError('locale must be a string')
        self._locale = locale
        self._lang = _lang(locale)
        self._attrs = {
            UCOL_FRENCH_COLLATION: UCOL_OFF,
            UCOL_ALTERNATE_HANDLING: UCOL_NON_IGNORABLE,
            UCOL_CASE_FIRST: UCOL_OFF,
            UCOL_CASE_LEVEL: UCOL_OFF,
            UCOL_NORMALIZATION_MODE: UCOL_OFF,
            UCOL_STRENGTH: UCOL_TERTIARY,
            UCOL_NUMERIC_COLLATION: UCOL_OFF,
        }
        self._defaults = dict(self._attrs)
        self._max_variable = UCOL_REORDER_CODE_PUNCTUATION

    # Attributes {{{
    def get_attribute(self, key: int) -> int:
        try:
            return self._attrs[int(key)]
        except KeyError:
            raise ValueError('U_ILLEGAL_ARGUMENT_ERROR') from None

    def set_attribute(self, key: int, val: int) -> None:
        key, val = int(key), int(val)
        if key not in self._attrs:
            raise ValueError('U_ILLEGAL_ARGUMENT_ERROR')
        self._attrs[key] = self._defaults[key] if val == UCOL_DEFAULT else val

    @property
    def strength(self) -> int:
        return self._attrs[UCOL_STRENGTH]

    @strength.setter
    def strength(self, val: int) -> None:
        if not isinstance(val, int):
            raise TypeError('Strength must be an integer.')
        self._attrs[UCOL_STRENGTH] = val

    @property
    def numeric(self) -> bool:
        return self._attrs[UCOL_NUMERIC_COLLATION] == UCOL_ON

    @numeric.setter
    def numeric(self, val: object) -> None:
        self._attrs[UCOL_NUMERIC_COLLATION] = UCOL_ON if val else UCOL_OFF

    @property
    def upper_first(self) -> bool | None:
        v = self._attrs[UCOL_CASE_FIRST]
        return None if v == UCOL_OFF else v == UCOL_UPPER_FIRST

    @upper_first.setter
    def upper_first(self, val: object) -> None:
        self._attrs[UCOL_CASE_FIRST] = UCOL_OFF if val is None else (UCOL_UPPER_FIRST if val else UCOL_LOWER_FIRST)

    @property
    def max_variable(self) -> int:
        return self._max_variable

    @max_variable.setter
    def max_variable(self, val: int) -> None:
        val = UCOL_REORDER_CODE_PUNCTUATION if val == UCOL_DEFAULT else int(val)
        if val not in _VARIABLE_GROUP:
            raise ValueError('U_ILLEGAL_ARGUMENT_ERROR')
        self._max_variable = val

    @property
    def actual_locale(self) -> str:
        return self._lang if self._lang and self._lang not in ('c', 'posix', 'root') else 'root'

    @property
    def display_name(self) -> str:
        return 'Root' if self.actual_locale == 'root' else self.actual_locale

    def clone(self) -> 'Collator':
        ans = Collator(self._locale)
        ans._attrs = dict(self._attrs)
        ans._max_variable = self._max_variable
        return ans

    def contractions(self) -> tuple[str, ...]:
        t = _TAILORINGS.get(self._lang, _EMPTY_TAILORING)
        ans = {v for c in t.contractions for v in (c, c.upper(), c.capitalize(), c[0] + c[1:].upper())}
        for x in t.letters:
            ans |= {d for d in (unicodedata.normalize('NFD', x), unicodedata.normalize('NFD', x.upper())) if len(d) > 1}
        return tuple(sorted(ans))

    # }}}

    def _units(self, text: str, apply_alternate: bool = True) -> list[_Unit]:
        tailoring = _TAILORINGS.get(self._lang, _EMPTY_TAILORING)
        upper_first = self._attrs[UCOL_CASE_FIRST] == UCOL_UPPER_FIRST
        raw: list[tuple[int, int, bool, bool, _Raw]] = []
        n, i = len(text), 0
        while i < n:
            j = i + 1
            while j < n and _is_mark(text[j]):
                j += 1
            if tailoring.contractions and j == i + 1 and j < n and (j + 1 >= n or not _is_mark(text[j + 1])):
                pair = text[i : i + 2]
                if (t := tailoring.contractions.get(pair.lower())) is not None:
                    raw.append((i, i + 2, True, True, (_LETTER, _weight(_LETTER, ord(t[0]), t[1]), -1, b'', pair[0].isupper(), False)))
                    i += 2
                    continue
            elements = _cluster_elements(text[i:j], self._lang)
            last = len(elements) - 1
            raw.extend((i, j, k == 0, k == last, e) for k, e in enumerate(elements))
            i = j
        if self._attrs[UCOL_NUMERIC_COLLATION] == UCOL_ON:
            raw = self._merge_numbers(raw)
        max_var = _VARIABLE_GROUP[self._max_variable] if apply_alternate and self._attrs[UCOL_ALTERNATE_HANDLING] == UCOL_SHIFTED else _IGNORABLE
        ans = []
        for start, end, first, last, (group, primary, _, accents, upper, compat) in raw:
            if group <= max_var:
                continue
            case = (not upper) if upper_first else upper
            ans.append(_Unit(start, end, first, last, group, primary, b'\x06' + accents if accents else b'\x05', bytes((5 + case + 2 * compat,))))
        return ans

    @staticmethod
    def _merge_numbers(raw: list[tuple[int, int, bool, bool, _Raw]]) -> list[tuple[int, int, bool, bool, _Raw]]:
        # Runs of digits become a single element that sorts by numeric value
        ans: list[tuple[int, int, bool, bool, _Raw]] = []
        i = 0
        while i < len(raw):
            if raw[i][4][2] < 0 or not raw[i][2]:
                ans.append(raw[i])
                i += 1
                continue
            j = i
            while j < len(raw) and raw[j][4][2] >= 0 and raw[j][2] == raw[j][3]:
                j += 1
            if j == i:
                ans.append(raw[i])
                i += 1
                continue
            digits = ''.join(str(r[4][2]) for r in raw[i:j]).lstrip('0') or '0'
            primary = _enc((_DIGIT << 24) | ((16 + len(digits)) << 3)) + bytes(int(d) + 3 for d in digits)
            ans.append((raw[i][0], raw[j - 1][1], True, True, (_DIGIT, primary, 0, b'', False, False)))
            i = j
        return ans

    def _key(self, u: _Unit) -> bytes | tuple[bytes, ...]:
        s = self._attrs[UCOL_STRENGTH]
        return u.primary if s <= UCOL_PRIMARY else (u.primary, u.secondary) if s == UCOL_SECONDARY else (u.primary, u.secondary, u.tertiary)

    def sort_key(self, text: str) -> bytes:
        """sort_key(unicode object) -> Return a sort key for the given object as a bytestring. The idea is that these
        bytestring will sort using the builtin cmp function, just like the original unicode strings would sort."""
        units = self._units(_check_str(text))
        strength = self._attrs[UCOL_STRENGTH]
        levels = [b''.join(u.primary for u in units)]
        if strength >= UCOL_SECONDARY:
            levels.append(b''.join(u.secondary for u in units))
        if strength >= UCOL_TERTIARY:
            levels.append(b''.join(u.tertiary for u in units))
        if strength >= UCOL_QUATERNARY:
            levels.append(unicodedata.normalize('NFD', text).encode('utf-32-be'))
        return b'\x01'.join(levels)

    def strcmp(self, a: str, b: str) -> int:
        "strcmp(unicode object, unicode object) -> strcmp(a, b) <=> cmp(sort_key(a), sort_key(b))"
        ka, kb = self.sort_key(a), self.sort_key(b)
        return (ka > kb) - (ka < kb)

    def _equal(self, a: str, b: str) -> bool:
        return self.sort_key(a) == self.sort_key(b)

    # Searching {{{
    def _search(self, pattern: str, source: str, whole_words: bool = False) -> Iterator[tuple[int, int]]:
        "Yield the (start, length) in code points of all non-overlapping matches of pattern in source"
        pat = [self._key(u) for u in self._units(pattern)]
        if not pat:
            return
        units = self._units(source)
        keys = [self._key(u) for u in units]
        boundaries = _boundaries(_word_segments(source), len(source)) if whole_words else None
        m, i = len(pat), 0
        while i <= len(units) - m:
            first, last = units[i], units[i + m - 1]
            if first.first and last.last and keys[i : i + m] == pat and (boundaries is None or (first.start in boundaries and last.end in boundaries)):
                yield first.start, last.end - first.start
                i += m
            else:
                i += 1

    def find(self, pattern: str, source: str, whole_words: bool = False) -> tuple[int, int]:
        "find(pattern, source, whole_words=False) -> returns the position and length of the first occurrence of pattern in source. Returns (-1, -1) if not found."
        for ans in self._search(_check_str(pattern), _check_str(source), bool(whole_words)):
            return ans
        return -1, -1

    def find_all(self, pattern: str, source: str, callback: Callable[[int, int], Any], whole_words: bool = False) -> None:
        """find_all(pattern, source, callback, whole_words=False) -> reports the position and length of all occurrences of pattern in
        source to callback. Aborts if callback returns anything other than None."""
        if not _check_str(pattern):
            raise ValueError('U_ILLEGAL_ARGUMENT_ERROR')
        for pos, length in self._search(pattern, _check_str(source), bool(whole_words)):
            try:
                if callback(pos, length) is not None:
                    break
            except Exception:
                break

    def contains(self, pattern: str, source: str) -> bool:
        "contains(pattern, source) -> return True iff the pattern was found in the source."
        if not _check_str(pattern):
            return True
        return self.find(pattern, source) != (-1, -1)

    def startswith(self, a: str, b: str, offset: int = 0) -> bool:
        "startswith(a, b, offset=0) -> returns True iff a startswith b at the given codepoint offset, following the current collation rules."
        _check_str(a), _check_str(b)
        if offset < 0:
            raise OverflowError("can't convert negative int to unsigned")
        if offset > 0 and offset >= len(a):
            return not b
        # Like the C code, compare b with exactly as many UTF-16 code units of a as b has
        bsz, sz, end = _utf16_len(b), 0, offset
        while end < len(a) and sz < bsz:
            sz += 2 if ord(a[end]) > 0xFFFF else 1
            end += 1
        if sz < bsz:
            return False
        return bsz == 0 or self._equal(a[offset:end], b)

    # }}}

    def collation_order(self, text: str) -> tuple[int, int]:
        """collation_order(string) -> returns (order, length) where order is an integer that gives the position of string in a list.
        length gives the number of UTF-16 code units used for order."""
        units = self._units(_check_str(text), apply_alternate=False)
        if not units:
            return -1, _utf16_len(text)
        u = units[0]
        return int.from_bytes(u.primary + u.tertiary), _utf16_len(text[: u.end])


# }}}


# Break iteration {{{
type _Segment = tuple[int, int, bool]  # start, end, is a word (rule status is not UBRK_WORD_NONE)

_MID_LETTER = frozenset(':\u00b7\u0387\u055f\u05f4\u2027\ufe13\ufe55\uff1a')
_MID_NUM_LET = frozenset(".'\u2018\u2019\u2024\ufe52\uff07\uff0e")
_MID_NUM = frozenset(',;\u037e\u0589\u060c\u060d\u066c\u07f8\u2044\ufe10\ufe14\ufe50\ufe54\uff0c\uff1b')
_NEWLINES = frozenset('\n\r\x0b\x0c\x85\u2028\u2029')
_IDEOGRAPHIC_RANGES = ((0x2E80, 0x2FDF), (0x3005, 0x3007), (0x3021, 0x3029), (0x3038, 0x303B), (0x3040, 0x309F), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x3FFFF))
_KATAKANA_RANGES = ((0x30A0, 0x30FF), (0x31F0, 0x31FF), (0xFF66, 0xFF9F))


def _in_ranges(c: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    cp = ord(c)
    return any(a <= cp <= b for a, b in ranges)


@lru_cache(maxsize=4096)
def _wb_class(c: str) -> str:
    "Simplified word break property: A letter, N number, E ExtendNumLet, K katakana, I ideograph, X extend, S space, O other"
    cat = unicodedata.category(c)
    if c in _NEWLINES:
        return 'O'
    if cat in ('Mn', 'Mc', 'Me', 'Cf') or 0x1F3FB <= ord(c) <= 0x1F3FF:
        return 'X'
    if _in_ranges(c, _KATAKANA_RANGES):
        return 'K'
    if (cat[0] == 'L' or cat == 'Nl') and _in_ranges(c, _IDEOGRAPHIC_RANGES):
        return 'I'
    if cat[0] == 'L':
        return 'A'
    if cat == 'Nd':
        return 'N'
    if cat == 'Pc':
        return 'E'
    if cat == 'Zs':
        return 'S'
    return 'O'


_JOINS = frozenset(('AA', 'AN', 'NA', 'NN', 'KK', 'AE', 'NE', 'KE', 'EE', 'EA', 'EN', 'EK'))


def _word_segments(text: str) -> list[_Segment]:
    "An approximation of ICU's word break iterator, following the main rules of UAX #29"
    n, i, ans = len(text), 0, []

    def skip_extend(j: int) -> int:
        while j < n and _wb_class(text[j]) == 'X':
            j += 1
        return j

    while i < n:
        c = text[i]
        k = _wb_class(c)
        is_word = k in 'ANEKI'
        j = i + 1
        if k in 'ANEK':
            prev = k
            while (j := skip_extend(j)) < n:
                k2 = _wb_class(text[j])
                if prev + k2 in _JOINS:
                    prev, j = k2, j + 1
                    continue
                mid = text[j]
                m = skip_extend(j + 1)
                k3 = _wb_class(text[m]) if m < n else ''
                if prev == k3 == 'A' and (mid in _MID_LETTER or mid in _MID_NUM_LET):
                    j = m + 1
                    continue
                if prev == k3 == 'N' and (mid in _MID_NUM or mid in _MID_NUM_LET):
                    j = m + 1
                    continue
                break
        elif k == 'S':
            while (j := skip_extend(j)) < n and _wb_class(text[j]) == 'S':
                j += 1
        elif c == '\r':
            j += j < n and text[j] == '\n'
        elif c not in _NEWLINES:
            j = skip_extend(j)
            # Keep emoji ZWJ sequences together
            while j < n and text[j - 1] == '\u200d' and unicodedata.category(text[j]) == 'So':
                j = skip_extend(j + 1)
        ans.append((i, j, is_word))
        i = j
    return ans


_STERM = frozenset('!?\u0589\u061f\u06d4\u0700\u0701\u0702\u0964\u0965\u203c\u203d\u2047\u2048\u2049\u3002\ufe56\ufe57\uff01\uff1f\uff61')
_ATERM = frozenset('.\u2024\ufe52\uff0e')
_SCONTINUE = frozenset(',-:;\u055d\u060c\u060d\u07f8\u1802\u1808\u2013\u2014\u3001\ufe10\ufe11\ufe13\ufe31\ufe32\ufe50\ufe51\ufe55\ufe58\ufe63\uff0c\uff0d\uff1a\uff1b\uff64')


def _is_close(c: str) -> bool:
    return c in '"\'' or unicodedata.category(c) in ('Ps', 'Pe', 'Pi', 'Pf')


def _sentence_segments(text: str) -> list[_Segment]:
    "An approximation of ICU's sentence break iterator, following the main rules of UAX #29"
    n, start, i, ans = len(text), 0, 0, []
    while i < n:
        c = text[i]
        if c in _NEWLINES:
            j = i + 1 + (c == '\r' and i + 1 < n and text[i + 1] == '\n')
            ans.append((start, j, True))
            start = i = j
            continue
        if c not in _STERM and c not in _ATERM:
            i += 1
            continue
        j = i + 1
        while j < n and (text[j] in _STERM or text[j] in _ATERM):
            j += 1
        aterm = all(x in _ATERM for x in text[i:j])
        if aterm and j < n and (unicodedata.category(text[j]) == 'Nd' or (text[j].isupper() and i > 0 and text[i - 1].isalpha())):
            i = j  # 3.14 or U.S.A
            continue
        k = j
        while k < n and _is_close(text[k]):
            k += 1
        while k < n and (text[k] == '\t' or unicodedata.category(text[k]) == 'Zs'):
            k += 1
        if k < n and text[k] in _NEWLINES:
            k += 1 + (text[k] == '\r' and k + 1 < n and text[k + 1] == '\n')
        elif k < n:
            if text[k] in _SCONTINUE:
                i = k
                continue
            if aterm:
                m = k
                while m < n and not (text[m].isalpha() or text[m] in _NEWLINES or text[m] in _STERM or text[m] in _ATERM):
                    m += 1
                if m < n and text[m].islower():
                    i = m  # e.g. the next word is lower case
                    continue
        ans.append((start, k, True))
        start = i = k
    if start < n:
        ans.append((start, n, True))
    return ans


def _character_segments(text: str) -> list[_Segment]:
    ans, i, n = [], 0, len(text)
    while i < n:
        j = i + 1
        if text[i] == '\r' and j < n and text[j] == '\n':
            j += 1
        elif text[i] not in _NEWLINES:
            while j < n and (_wb_class(text[j]) == 'X' or (text[j - 1] == '\u200d' and unicodedata.category(text[j]) == 'So')):
                j += 1
        ans.append((i, j, True))
        i = j
    return ans


def _line_segments(text: str) -> list[_Segment]:
    import re

    return [(m.start(), m.end(), True) for m in re.finditer(r'[^\s\u2010-]*[\u2010-]+|\S+\s*|\s+', text)]


_SEGMENTERS: dict[int, Callable[[str], list[_Segment]]] = {
    UBRK_CHARACTER: _character_segments,
    UBRK_WORD: _word_segments,
    UBRK_LINE: _line_segments,
    UBRK_SENTENCE: _sentence_segments,
}


def _boundaries(segments: list[_Segment], length: int) -> frozenset[int]:
    return frozenset((0, length, *(s[1] for s in segments)))


class _BreakIteratorIter:
    def __init__(self, parent: 'BreakIterator', positions_only: bool) -> None:
        if not parent._text:
            raise ValueError('No text has been set on this BreakIterator')
        parent._counter += 1
        self.parent, self.counter = parent, parent._counter
        self.tokens = parent._tokens()
        self.positions_only = positions_only

    def __iter__(self) -> '_BreakIteratorIter':
        return self

    def __next__(self) -> int | tuple[int, int]:
        if self.parent._counter != self.counter:
            raise RuntimeError('BreakIterator was modified while iterating over it')
        pos, sz = next(self.tokens)
        return pos if self.positions_only else (pos, sz)


class BreakIterator:
    "BreakIterator(type, locale, extra_word_break_chars=None) -> Break text into words or sentences"

    def __init__(self, break_iterator_type: int, locale: str, extra_word_break_chars: str | None = None) -> None:
        if not isinstance(break_iterator_type, int) or not isinstance(locale, str):
            raise TypeError('BreakIterator requires an integer type and a string locale')
        if break_iterator_type not in _SEGMENTERS:
            raise ValueError('U_ILLEGAL_ARGUMENT_ERROR')
        self._type = break_iterator_type
        self._locale = locale
        self._text = ''
        self._segments: list[_Segment] = []
        self._counter = 0
        self._extra: frozenset[str] = frozenset()
        if extra_word_break_chars is not None and break_iterator_type == UBRK_WORD:
            self._extra = frozenset(_check_str(extra_word_break_chars))
        self._hyphen_is_extra_break = bool(self._extra & {'-', '\u2010'})

    def set_text(self, text: str) -> None:
        "set_text(unicode object) -> Set the text this iterator will operate on"
        self._counter += 1
        self._text = _check_str(text)
        self._segments = _SEGMENTERS[self._type](text)

    def _find_extra(self, start: int, end: int) -> int:
        for i in range(start, end):
            if self._text[i] in self._extra:
                return i
        return -1

    def _tokens(self) -> Iterator[tuple[int, int]]:
        "A port of break_iter_state_next() from icu.c, joining hyphenated words and splitting at the extra break chars"
        text, n = self._text, len(self._text)
        check_hyphens = not self._hyphen_is_extra_break
        last_pos, last_sz, found_one = 0, 0, False
        pending: tuple[int, int] | None = None
        for seg_start, seg_end, is_word in self._segments:
            if self._type == UBRK_WORD and not is_word:
                continue
            word_start, sz, tail = seg_start, seg_end - seg_start, None
            if self._extra and (q := self._find_extra(word_start, seg_end)) >= 0:
                tail, sz = (q + 1, seg_end), q - word_start
            if sz > 0:
                leading = trailing = is_hyphen_sep = False
                if check_hyphens:
                    if _is_hyphen(text, word_start - 1):
                        leading = True
                        is_hyphen_sep = last_pos > 0 and word_start - last_pos == 1
                    trailing = _is_hyphen(text, word_start + sz)
                last_pos = seg_end
                if is_hyphen_sep and found_one and pending is not None:
                    last_sz = last_sz + sz + trailing
                    pending = pending[0], last_sz
                else:
                    if pending is not None:
                        yield pending
                    found_one = True
                    last_sz = sz + leading + trailing
                    pending = word_start - leading, last_sz
            while tail is not None:
                start, end = tail
                if (q := self._find_extra(start, end)) >= 0:
                    sz, tail = q - start, (q + 1, end)
                else:
                    sz, tail = end - start, None
                if sz == 0:
                    continue
                sz += check_hyphens and start + sz < n and _is_hyphen(text, start + sz)
                if pending is not None:
                    yield pending
                found_one, last_sz, pending = True, sz, (start, sz)
        if pending is not None:
            yield pending

    def split2(self) -> list[tuple[int, int]]:
        "split2() -> Split the current text into tokens, returning a list of 2-tuples of the form (position of token, length of token)."
        self._counter += 1
        return list(self._tokens())

    def count_words(self) -> int:
        "count_words() -> Return the number of words in the current text."
        self._counter += 1
        return sum(1 for _ in self._tokens())

    def iter_breaks(self) -> Iterator[tuple[int, int]]:
        "iter_breaks() -> Lazily iterate over (position, length) of each token in the current text."
        return _BreakIteratorIter(self, False)  # ty: ignore[invalid-return-type]

    def iter_positions(self) -> Iterator[int]:
        "iter_positions() -> Lazily iterate over the starting position of each token in the current text."
        return _BreakIteratorIter(self, True)  # ty: ignore[invalid-return-type]

    def index(self, token: str) -> int:
        "index(token) -> Find the index of the first match for token. Useful to find, for example, words that could also be a part of a larger word."
        self._counter += 1
        _check_str(token)
        text, n = self._text, len(self._text)
        if not token:
            return -1
        needle, leading = token, False
        if len(token) > 1 and _is_hyphen(token, 0):
            needle, leading = token[1:], True
        sz = len(needle)
        # Note that, as in the C code, this checks the original token at the shortened length
        trailing = sz > 1 and _is_hyphen(token, sz - 1)
        boundaries = _boundaries(self._segments, n)
        ends = {s[1]: s[2] for s in self._segments}
        ans = -1
        for word_start, _, is_word in self._segments:
            if self._type == UBRK_WORD and not is_word:
                continue
            if n < word_start + sz or text[word_start : word_start + sz] != needle:
                continue
            if word_start > 0 and leading != _is_hyphen(text, word_start - 1):
                continue
            if not trailing and _is_hyphen(text, word_start + sz):
                continue
            if n <= word_start + sz:
                ans = word_start
                break
            if word_start + sz in boundaries and (not leading or (word_start > 1 and word_start - 2 in boundaries)):
                following = min((b for b in boundaries if b > word_start + sz), default=None)
                if not trailing or following is None or not ends.get(following, False) or self._type != UBRK_WORD:
                    ans = word_start
                    break
        if leading and ans > -1:
            ans -= 1
        return ans


def available_locales_for_break_iterator() -> tuple[bytes, ...]:
    "available_locales_for_break_iterator() -> Return tuple of all available locales for the BreakIterator"
    return tuple(x.encode() for x in ('ar', 'cs', 'da', 'de', 'el', 'en', 'en_GB', 'en_US', 'es', 'fi', 'fr', 'he', 'hi', 'it', 'ja', 'ko', 'nl', 'pl', 'pt', 'ru', 'sv', 'th', 'tr', 'uk', 'zh'))


def word_prefix_find(collator: Collator, it: BreakIterator, x: str, prefix: str) -> int:
    "word_prefix_find(collator, break_iterator, string, prefix) -> Return the codepoint offset of the first word in string that starts with prefix according to collator, or -1 if none."
    if not isinstance(collator, Collator):
        raise TypeError('first argument must be a Collator')
    if not isinstance(it, BreakIterator):
        raise TypeError('second argument must be a BreakIterator')
    it.set_text(x)
    _check_str(prefix)
    for pos, _ in it._tokens():
        if pos >= len(x):
            break
        if not prefix or collator.startswith(x, prefix, pos):
            return pos
    return -1


# }}}


# Case changing {{{
_GREEK_ACCENTS = frozenset('\u0300\u0301\u0313\u0314\u0342\u0343\u0344\u0345')


def _upper(text: str, lang: str) -> str:
    if lang in ('tr', 'az'):
        text = text.replace('i', 'İ')
    ans = text.upper()
    if lang == 'el':  # Greek upper case letters do not have accents
        nfd = unicodedata.normalize('NFD', ans)
        ans = unicodedata.normalize('NFC', ''.join(c for i, c in enumerate(nfd) if c not in _GREEK_ACCENTS or not (i and '\u0370' <= nfd[i - 1] <= '\u03ff')))
    return ans


def _lower(text: str, lang: str) -> str:
    if lang in ('tr', 'az'):
        text = text.replace('I\u0307', 'i').replace('İ', 'i').replace('I', 'ı')
    return text.lower()


def _title_char(c: str, lang: str) -> str:
    return 'İ' if c == 'i' and lang in ('tr', 'az') else c.title()


def _title_word(word: str, lang: str) -> str:
    "Title case the first letter like character of word and lower case the rest"
    for i, c in enumerate(word):
        if unicodedata.category(c)[0] in 'LNS' or unicodedata.category(c) == 'Co':
            if lang == 'nl' and word[i : i + 2].lower() == 'ij':
                return word[:i] + 'IJ' + _lower(word[i + 2 :], lang)
            return word[:i] + _title_char(c, lang) + _lower(word[i + 1 :], lang)
    return word


def change_case(text: str, which: int, locale: str | bytes | None) -> str:
    "change_case(unicode object, which, locale) -> change case to one of UPPER_CASE, LOWER_CASE, TITLE_CASE"
    which = int(which)
    if locale is None:
        raise NotImplementedError('You must specify a locale')
    if isinstance(locale, bytes):
        locale = locale.decode('utf-8', 'replace')
    elif not isinstance(locale, str):
        raise TypeError('locale must be a string or None')
    lang = _lang(locale)
    _check_str(text)
    if which == TITLE_CASE:
        return ''.join(_title_word(text[s:e], lang) for s, e, _ in _word_segments(text))
    return _upper(text, lang) if which == UPPER_CASE else _lower(text, lang)


def capitalize(text: str, locale: str | None) -> str:
    "capitalize(unicode object, locale) -> title case the first character and lower case the rest, treating the string as a single word"
    if locale is None:
        raise NotImplementedError('You must specify a locale')
    if not isinstance(locale, str):
        raise TypeError('locale must be a string')
    lang = _lang(locale)
    if not _check_str(text):
        return ''
    ch = text[0]
    low = _lower(ch, lang)
    if ch == 'I' and text[1:2] == '\u0307' and low == 'ı':
        # In Turkic languages compose a decomposed İ so its dot is not lost
        text = 'İ' + text[2:]
    elif ord(ch) >= 128 and _utf16_len(low) == _utf16_len(ch) and _title_char(low, lang) == low:
        # Letters such as the Georgian ones used only in all caps text have no title case form
        text = low + text[1:]
    first = text[:2] if lang == 'nl' and text[:2].lower() == 'ij' else text[0]
    title = 'IJ' if len(first) == 2 else _title_char(first, lang)
    # Lower case the rest with the full string as context, for the Greek final sigma
    return title + _lower(text, lang)[len(_lower(first, lang)) :]


def _simple_case(c: str, mapped: str) -> str:
    if len(mapped) == 1:
        return mapped
    if mapped and all(unicodedata.combining(x) for x in mapped[1:]):
        return mapped[0]
    return c


def swap_case(text: str) -> str:
    "swap_case(unicode object) -> swaps the case using the simple, locale independent unicode algorithm"
    return ''.join(_simple_case(c, c.upper()) if c.islower() else _simple_case(c, c.lower()) if c.isupper() else c for c in _check_str(text))


# }}}


# Misc. string functions {{{
def set_default_encoding(*args: object) -> None:
    "set_default_encoding(encoding) -> Set the default encoding for the python unicode implementation. In Py3, this operation is a no-op"


def set_filesystem_encoding(encoding: str | bytes) -> None:
    "set_filesystem_encoding(encoding) -> Set the filesystem encoding for python. A no-op on all supported python versions."
    if not isinstance(encoding, (str, bytes)):
        raise TypeError('encoding must be a string')


def roundtrip(text: str) -> str:
    "roundtrip(string) -> Roundtrip a unicode object through UTF-16, replacing lone surrogates (useful for testing)"
    return _check_str(text).encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


def string_length(text: str) -> int:
    "string_length(string) -> Return the length of a string (number of unicode code points in the string)."
    return len(roundtrip(text))


def utf16_length(text: str) -> int:
    "utf16_length(string) -> Return the length of a string (number of UTF-16 code units in the string)."
    if not isinstance(text, str):
        raise TypeError(f'{text!r} is not a unicode string')
    return _utf16_len(text)


def chr(code: int) -> str:  # noqa: A001
    "chr(code) -> Return a python unicode string corresponding to the specified character code."
    if code < 0:
        raise OverflowError("can't convert negative int to unsigned")
    if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
        raise ValueError('arg not in range(0x110000)')
    return builtins.chr(code)


def ord_string(text: str) -> tuple[int, ...]:
    "ord_string(code) -> Convert a python unicode string to a tuple of unicode codepoints."
    return tuple(map(ord, _check_str(text)))


def normalize(mode: int, text: str) -> str:
    "normalize(mode, unicode_text) -> Return a python unicode string which is normalized in the specified mode."
    try:
        form = _NORM_NAMES[int(mode)]
    except KeyError:
        raise ValueError('U_ILLEGAL_ARGUMENT_ERROR') from None
    return unicodedata.normalize(form, roundtrip(text))


def character_name(char: str, alias: bool = False) -> str:
    "character_name(char, alias=False) -> Return name for the first character in char, which must be a unicode string."
    text = roundtrip(char)
    return '' if alias or not text else unicodedata.name(text[0], '')


def character_name_from_code(code: int, alias: bool = False) -> str:
    "character_name_from_code(code, alias=False) -> Return the name for the specified unicode code point"
    if code < 0:
        raise OverflowError("can't convert negative int to unsigned")
    if code > 0x10FFFF:
        raise ValueError('code point out of range(0x110000)')
    return '' if alias or 0xD800 <= code <= 0xDFFF else unicodedata.name(chr(code), '')


# }}}


# Transliterator {{{
def _remove_marks(text: str) -> str:
    return ''.join(c for c in text if unicodedata.category(c) != 'Mn')


_TRANSFORMS: dict[str, Callable[[str], str]] = {
    'any-nfc': lambda t: unicodedata.normalize('NFC', t),
    'any-nfd': lambda t: unicodedata.normalize('NFD', t),
    'any-nfkc': lambda t: unicodedata.normalize('NFKC', t),
    'any-nfkd': lambda t: unicodedata.normalize('NFKD', t),
    'any-lower': str.lower,
    'any-upper': str.upper,
    'any-title': lambda t: change_case(t, TITLE_CASE, 'en'),
    'any-null': lambda t: t,
    'any-remove': lambda t: '',
    'remove-marks': _remove_marks,
    'latin-ascii': lambda t: unicodedata.normalize('NFC', _remove_marks(unicodedata.normalize('NFKD', t))),
}
_REVERSE = {'any-nfc': 'any-nfd', 'any-nfd': 'any-nfc', 'any-nfkc': 'any-nfkd', 'any-nfkd': 'any-nfkc', 'any-lower': 'any-upper', 'any-upper': 'any-lower'}
_MARK_FILTERS = frozenset(('[:nonspacing mark:]', '[:mn:]', '[:m:]', '[:mark:]'))


def _parse_transform(spec: str, forward: bool) -> str:
    "Parse a single '::' rule such as 'NFD (NFC)' or '[:Nonspacing Mark:] Remove' into a transform name"
    spec = ' '.join(spec.split()).lower()
    if spec.startswith('[') and spec.endswith(' remove'):
        if spec[: -len(' remove')] in _MARK_FILTERS:
            return 'remove-marks' if forward else 'any-null'
        raise ValueError(f'Failed to compile Transliterator, unsupported filter in: {spec}')
    fwd, _, rev = spec.partition('(')
    name = (fwd if forward else rev.rstrip(')')).strip() or 'null'
    if '-' not in name:
        name = 'any-' + name
    if name not in _TRANSFORMS:
        raise ValueError(f'Failed to compile Transliterator, unsupported transform: {name}')
    return name if forward or rev else _REVERSE.get(name, name)


class Transliterator:
    """Transliterator(id, rules, forward=True) -> A transliterator. Only a small subset of ICU transliteration is supported:
    compound rules made of '::' items using NFC, NFD, NFKC, NFKD, Lower, Upper, Title, Null, Latin-ASCII and
    '[:Nonspacing Mark:] Remove'."""

    def __init__(self, id: str, rules: str, forward: bool = True) -> None:  # noqa: A002
        _check_str(id), _check_str(rules)
        self.id = id
        items = [x.strip() for x in rules.split(';') if x.strip()] if rules else ['::' + id]
        names = []
        for item in items:
            if not item.startswith('::'):
                raise ValueError(f'Failed to compile Transliterator, only "::" rules are supported: {item}')
            names.append(_parse_transform(item[2:], bool(forward)))
        self._steps = [_TRANSFORMS[n] for n in (names if forward else reversed(names))]

    def transliterate(self, text: str) -> str:
        "transliterate(text) -> Run the transliterator on the specified text"
        for step in self._steps:
            text = step(_check_str(text))
        return text


def get_available_transliterators() -> list[str]:
    "get_available_transliterators() -> Return list of available transliterators."
    return ['Any-NFC', 'Any-NFD', 'Any-NFKC', 'Any-NFKD', 'Any-Lower', 'Any-Upper', 'Any-Title', 'Any-Null', 'Any-Remove', 'Latin-ASCII']


# }}}


# Bidi {{{
_MIRROR_PAIRS = '()[]{}<>«»‹›⁅⁆⁽⁾₍₎⌈⌉⌊⌋〈〉❨❩❪❫❬❭❮❯❰❱❲❳❴❵⟅⟆⟦⟧⟨⟩⟪⟫⦃⦄⦅⦆⦇⦈⦉⦊⦋⦌⦑⦒⦗⦘⧼⧽〈〉《》「」『』【】〔〕〖〗〘〙〚〛﹙﹚﹛﹜﹝﹞（）［］｛｝｟｠｢｣≤≥≪≫⊂⊃⊆⊇∈∋'
_MIRROR = {a: b for i in range(0, len(_MIRROR_PAIRS), 2) for a, b in ((_MIRROR_PAIRS[i], _MIRROR_PAIRS[i + 1]), (_MIRROR_PAIRS[i + 1], _MIRROR_PAIRS[i]))}
_NEUTRAL = frozenset(('B', 'S', 'WS', 'ON', 'BN', 'LRE', 'LRO', 'RLE', 'RLO', 'PDF', 'LRI', 'RLI', 'FSI', 'PDI'))


def _bidi_levels(text: str) -> list[int]:
    "Resolve embedding levels for a single paragraph per UAX #9, ignoring explicit embeddings and bracket pairs"
    types = [unicodedata.bidirectional(c) or 'L' for c in text]
    base = next((0 if t == 'L' else 1 for t in types if t in ('L', 'R', 'AL')), 0)
    sor = 'L' if base == 0 else 'R'
    n = len(types)
    for i, t in enumerate(types):  # W1
        if t == 'NSM':
            types[i] = sor if i == 0 else ('ON' if types[i - 1] in _NEUTRAL else types[i - 1])
    strong = sor
    for i, t in enumerate(types):  # W2, W3
        if t in ('L', 'R', 'AL'):
            strong = t
        if t == 'EN' and strong == 'AL':
            types[i] = 'AN'
    types = ['R' if t == 'AL' else t for t in types]
    for i in range(1, n - 1):  # W4
        if types[i - 1] == types[i + 1] and ((types[i] == 'ES' and types[i - 1] == 'EN') or (types[i] == 'CS' and types[i - 1] in ('EN', 'AN'))):
            types[i] = types[i - 1]
    i = 0
    while i < n:  # W5
        if types[i] == 'ET':
            j = i
            while j < n and types[j] == 'ET':
                j += 1
            if (i > 0 and types[i - 1] == 'EN') or (j < n and types[j] == 'EN'):
                types[i:j] = ['EN'] * (j - i)
            i = j
        else:
            i += 1
    types = ['ON' if t in ('ES', 'ET', 'CS') else t for t in types]  # W6
    strong = sor
    for i, t in enumerate(types):  # W7
        if t in ('L', 'R'):
            strong = t
        elif t == 'EN' and strong == 'L':
            types[i] = 'L'
    i = 0
    while i < n:  # N1, N2
        if types[i] in _NEUTRAL:
            j = i
            while j < n and types[j] in _NEUTRAL:
                j += 1
            before = sor if i == 0 else ('L' if types[i - 1] == 'L' else 'R')
            after = sor if j == n else ('L' if types[j] == 'L' else 'R')
            types[i:j] = [before if before == after else sor] * (j - i)
            i = j
        else:
            i += 1
    levels = []
    for t in types:  # I1, I2
        if base == 0:
            levels.append(1 if t == 'R' else 2 if t in ('AN', 'EN') else 0)
        else:
            levels.append(2 if t == 'L' or t in ('AN', 'EN') else 1)
    orig = [unicodedata.bidirectional(c) for c in text]
    trailing = True
    for i in range(n - 1, -1, -1):  # L1
        if orig[i] in ('S', 'B'):
            levels[i], trailing = base, True
        elif trailing and orig[i] in ('WS', 'BN', 'LRI', 'RLI', 'FSI', 'PDI'):
            levels[i] = base
        else:
            trailing = False
    return levels


def bidi_reorder(text: str, to_logical: bool = True, want_map: bool = False) -> str | tuple[str, tuple[int, ...]]:
    """bidi_reorder(text, to_logical=True, want_map=False) -> Reorder text between visual and logical order running the Unicode
    bidirectional algorithm, mirroring characters such as brackets as needed. Returns the reordered text, or (text, index_map) if
    want_map is True, where index_map[i] is the index in the input of the character at index i of the output.

    Visual to logical conversion runs the same algorithm over the visual text, which is its exact inverse for single runs of
    embedded text, as in ICU's UBIDI_REORDER_INVERSE_LIKE_DIRECT mode."""
    text = roundtrip(text)
    levels = _bidi_levels(text)
    order = list(range(len(text)))
    if levels:
        lowest_odd = min((lv for lv in levels if lv % 2), default=None)
        if lowest_odd is not None:
            for level in range(max(levels), lowest_odd - 1, -1):
                i = 0
                while i < len(order):
                    if levels[order[i]] >= level:
                        j = i
                        while j < len(order) and levels[order[j]] >= level:
                            j += 1
                        order[i:j] = order[i:j][::-1]
                        i = j
                    else:
                        i += 1
    ans = ''.join(_MIRROR.get(text[i], text[i]) if levels[i] % 2 else text[i] for i in order)
    return (ans, tuple(order)) if want_map else ans


# }}}
