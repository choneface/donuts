'''Pure-Python replacement for calibre's uchardet extension, using the chardet package.'''

import chardet


def detect(data: bytes) -> str:
    '''Return the detected character encoding of data, or '' if unknown.'''
    if not isinstance(data, bytes):
        raise TypeError('a byte string is required')
    return chardet.detect(data).get('encoding') or ''
