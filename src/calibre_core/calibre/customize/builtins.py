# License: GPLv3 Copyright: 2008, Kovid Goyal <kovid at kovidgoyal.net>

'''
The plugins built into this project: news recipes as the only input, and the
readable output formats (EPUB, plain text or Markdown, TXTZ and HTMLZ).
'''

from calibre.customize import Plugin
from calibre.customize.profiles import input_profiles, output_profiles
from calibre.ebooks.conversion.plugins.epub_output import EPUBOutput
from calibre.ebooks.conversion.plugins.htmlz_output import HTMLZOutput
from calibre.ebooks.conversion.plugins.oeb_output import OEBOutput
from calibre.ebooks.conversion.plugins.recipe_input import RecipeInput
from calibre.ebooks.conversion.plugins.txt_output import TXTOutput, TXTZOutput

plugins: list[type[Plugin]] = [
    RecipeInput,
    EPUBOutput,
    TXTOutput,
    TXTZOutput,
    HTMLZOutput,
    OEBOutput,  # used internally by EPUB output
]
plugins += input_profiles + output_profiles
