'''Pure-Python replacement for calibre's translator extension, using the stdlib gettext module.'''

import builtins
import gettext
import io
from collections.abc import Sequence


class Translator:
    '''Translations loaded from the bytes of a compiled .mo file. With no data,
    every lookup returns the untranslated message.'''

    def __init__(self, data: bytes | None = None) -> None:
        self._t: gettext.NullTranslations
        self._t = gettext.GNUTranslations(io.BytesIO(data)) if data else gettext.NullTranslations()
        self._loaded = bool(data)
        self._fallbacks: list[Translator] = []

    def _catalogs(self) -> list[dict[object, str]]:
        return [getattr(t._t, '_catalog', {}) for t in (self, *self._fallbacks) if t._loaded]

    def _find(self, key: str) -> str | None:
        for cat in self._catalogs():
            if (val := cat.get(key)) is not None:
                return val
        return None

    def _find_plural(self, key: str, n: int) -> str | None:
        for t in (self, *self._fallbacks):
            cat = getattr(t._t, '_catalog', {}) if t._loaded else {}
            if (key, 0) in cat:
                return cat.get((key, t.plural(n)), cat[(key, 0)])
        return None

    def gettext(self, message: str) -> str:
        ans = self._find(message)
        return message if ans is None else ans

    def pgettext(self, context: str, message: str) -> str:
        ans = self._find(f'{context}\x04{message}')
        return message if ans is None else ans

    def ngettext(self, singular: str, plural: str, n: int) -> str:
        ans = self._find_plural(singular, n)
        return (singular if n == 1 else plural) if ans is None else ans

    def npgettext(self, context: str, singular: str, plural: str, n: int) -> str:
        ans = self._find_plural(f'{context}\x04{singular}', n)
        return (singular if n == 1 else plural) if ans is None else ans

    def plural(self, n: int) -> int:
        fn = getattr(self._t, 'plural', None)
        return int(fn(n)) if fn is not None else (0 if n == 1 else 1)

    def add_fallback(self, other: 'Translator') -> None:
        if not isinstance(other, Translator):
            raise TypeError('fallback must be a Translator')
        self._fallbacks.append(other)

    def install(self, names: Sequence[str] | None = None) -> None:
        builtins.__dict__['_'] = self.gettext
        for name in names or ():
            if name in ('gettext', 'ngettext', 'pgettext', 'npgettext'):
                builtins.__dict__[name] = getattr(self, name)

    def info(self) -> dict[str, str]:
        return dict(self._t.info())

    def charset(self) -> str | None:
        return 'UTF-8' if self._loaded else None

    def set_as_qt_translator(self) -> int:
        raise NotImplementedError('Qt translation is not supported in this build')
