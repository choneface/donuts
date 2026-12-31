'''
Pure-Python implementations of the calibre C extensions that the RSS/news
pipeline needs. Upstream calibre compiles these from C/C++; this fork ships
Python versions so the project installs with a plain ``uv sync``.

Extensions that are not implemented here (PDF, MOBI/LIT/CHM compression,
DjVu, spell checking, TTS, GUI widgets, ...) simply fail to import.
'''
