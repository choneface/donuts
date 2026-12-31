'''
The entry point into calibre's news engine for the service layer: list and
select news recipes, then run them to produce EPUB, Markdown, plain text,
TXTZ or HTMLZ files.

    from calibre_api import list_recipes, find_recipes, run_recipe

    recipe = find_recipes('BBC News')[0]
    run_recipe(recipe.id, '/tmp/bbc.md')

A recipe can be given as a recipe id (``builtin:bbc``, or just ``bbc``), as an
exact recipe title, or as the path to a ``.recipe`` file.
'''

import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal


__all__ = ['OutputFormat', 'RecipeInfo', 'RecipeNotFound', 'find_recipes', 'get_recipe', 'list_recipes', 'recipe_source', 'run_recipe']

#: The output formats. markdown and txt both write .txt files, with markdown
#: or plain text formatting. txtz is Markdown text zipped with its images.
OutputFormat = Literal['epub', 'markdown', 'txt', 'txtz', 'htmlz']
_EXTENSIONS: dict[str, str] = {'epub': 'epub', 'markdown': 'txt', 'txt': 'txt', 'txtz': 'txtz', 'htmlz': 'htmlz'}
_FORMAT_FOR_EXTENSION = {'epub': 'epub', 'md': 'markdown', 'markdown': 'markdown', 'txt': 'txt', 'txtz': 'txtz', 'htmlz': 'htmlz'}

#: Called with (fraction done from 0 to 1, message) while a recipe runs
ProgressCallback = Callable[[float, str], object]


class RecipeNotFound(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class RecipeInfo:
    '''A built-in news recipe.'''

    id: str  # for example builtin:bbc
    title: str
    description: str
    language: str
    author: str
    #: 'no', 'yes' or 'optional': whether a username and password are needed
    needs_subscription: str
    #: mechanize (plain HTTP), or a full browser: camoufox, qt or webengine
    browser_type: str

    @property
    def name(self) -> str:
        '''The id without the builtin: prefix, which is also the file name in recipes/.'''
        return self.id.partition(':')[2] or self.id


@lru_cache(maxsize=1)
def _catalog() -> tuple[RecipeInfo, ...]:
    from calibre.web.feeds.recipes.collection import get_builtin_recipe_collection

    ans = []
    for r in get_builtin_recipe_collection():
        a = r.attrib
        ans.append(
            RecipeInfo(
                id=a['id'],
                title=a.get('title', '').strip(),
                description=a.get('description', '').strip(),
                language=a.get('language', 'und'),
                author=a.get('author', ''),
                needs_subscription=a.get('needs_subscription', 'no'),
                browser_type=a.get('browser_type', 'mechanize'),
            )
        )
    return tuple(sorted(ans, key=lambda r: r.title.lower()))


def list_recipes(language: str | None = None) -> list[RecipeInfo]:
    '''All built-in recipes, sorted by title, optionally only those in the given
    language (an ISO 639 code such as en or de).'''
    recipes = _catalog()
    if language:
        language = language.lower()
        recipes = tuple(r for r in recipes if r.language.lower().split('_')[0] == language)
    return list(recipes)


def find_recipes(query: str, language: str | None = None) -> list[RecipeInfo]:
    '''Recipes whose title, id or description contains query, case
    insensitively. Title matches come first.'''
    q = query.strip().lower()
    by_title, others = [], []
    for r in list_recipes(language):
        if q in r.title.lower() or q == r.name.lower():
            by_title.append(r)
        elif q in r.description.lower() or q in r.name.lower():
            others.append(r)
    return by_title + others


def get_recipe(recipe: str) -> RecipeInfo:
    '''The built-in recipe with the given id (builtin:bbc or bbc) or exact title.'''
    key = recipe.strip()
    lkey = key.lower()
    for r in _catalog():
        if r.id == key or r.name == key or r.title.lower() == lkey:
            return r
    raise RecipeNotFound(f'No built-in recipe named {recipe!r}')


def recipe_source(recipe: str) -> str:
    '''The Python source of a built-in recipe or a .recipe file.'''
    if recipe.endswith('.recipe') and os.path.exists(recipe):
        with open(recipe, encoding='utf-8') as f:
            return f.read()
    from calibre.web.feeds.recipes.collection import get_builtin_recipe

    return get_builtin_recipe(get_recipe(recipe).name)


def _resolve_format(output_path: str, fmt: OutputFormat | None) -> tuple[str, OutputFormat]:
    '''The path calibre should write to and the output format.'''
    base, ext = os.path.splitext(output_path)
    ext = ext.lstrip('.').lower()
    if fmt is None:
        if ext not in _FORMAT_FOR_EXTENSION:
            raise ValueError(f'Cannot tell the output format from {output_path!r}, pass fmt as one of: {", ".join(_EXTENSIONS)}')
        fmt = _FORMAT_FOR_EXTENSION[ext]  # type: ignore[assignment]
    if fmt not in _EXTENSIONS:
        raise ValueError(f'Unsupported output format {fmt!r}, choose from: {", ".join(_EXTENSIONS)}')
    # calibre picks the output plugin from the extension, so .md is written as .txt and renamed
    return base + '.' + _EXTENSIONS[fmt], fmt  # type: ignore[return-value]


def run_recipe(
    recipe: str,
    output_path: str | os.PathLike[str],
    fmt: OutputFormat | None = None,
    *,
    test: bool | tuple[int, int] = False,
    username: str | None = None,
    password: str | None = None,
    recipe_options: Mapping[str, str] | None = None,
    conversion_options: Mapping[str, object] | None = None,
    progress: ProgressCallback | None = None,
    verbose: bool = False,
) -> str:
    '''Download the news for a recipe and write it to output_path.

    recipe: a built-in recipe id or title, or the path to a .recipe file. The
        local copy of built-in recipes is always used, never a newer one from
        calibre's servers.
    output_path: where to write. The format comes from fmt, or else from the
        extension (.epub, .md, .txt, .txtz, .htmlz).
    test: download only a few articles: True means 2 feeds of 2 articles, or
        pass (max_feeds, max_articles_per_feed).
    username, password: for recipes that need a subscription.
    recipe_options: values for the recipe's own recipe_specific_options.
    conversion_options: any other calibre conversion option, by name, for
        example {'txt_output_formatting': 'textile'} or {'no_default_epub_cover': True}.
    progress: called with (fraction, message) as the download and conversion run.

    Returns the path written. Raises RecipeNotFound for unknown recipes, and
    the underlying exception if the download or conversion fails.
    '''
    from calibre.customize.conversion import OptionRecommendation
    from calibre.ebooks.conversion.plumber import Plumber
    from calibre.utils.logging import DEBUG, INFO, Log

    output_path = os.fspath(output_path)
    calibre_output, fmt = _resolve_format(output_path, fmt)
    if os.path.dirname(output_path):
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    options: dict[str, object] = {'dont_download_recipe': True}
    if fmt in ('markdown', 'txtz'):
        options['txt_output_formatting'] = 'markdown'
    elif fmt == 'txt':
        options['txt_output_formatting'] = 'plain'
    if test:
        options['test'] = (2, 2) if test is True else tuple(test)
    if username is not None:
        options['username'] = username
    if password is not None:
        options['password'] = password
    if recipe_options:
        options['recipe_specific_option'] = [f'{k}:{v}' for k, v in recipe_options.items()]
    if conversion_options:
        options.update(conversion_options)

    class Reporter:
        cancel_requested = False

        def __call__(self, fraction: float, msg: str = '') -> None:
            if progress is not None:
                progress(fraction, msg)

    log = Log(level=DEBUG if verbose else INFO)
    with tempfile.TemporaryDirectory(prefix='donuts-recipe-') as tdir:
        # The recipe input reads the recipe from a .recipe file
        if recipe.endswith('.recipe') and os.path.exists(recipe):
            recipe_path = os.path.abspath(recipe)
        else:
            recipe_path = os.path.join(tdir, get_recipe(recipe).name + '.recipe')
            with open(recipe_path, 'w', encoding='utf-8') as f:
                f.write(recipe_source(recipe))
        plumber = Plumber(recipe_path, os.path.abspath(calibre_output), log, Reporter())
        unknown = [k for k in options if plumber.get_option_by_name(k) is None]
        if unknown:
            raise ValueError(f'Unknown conversion options: {", ".join(unknown)}')
        plumber.merge_ui_recommendations([(k, v, OptionRecommendation.HIGH) for k, v in options.items()])
        plumber.run()
    if os.path.abspath(calibre_output) != os.path.abspath(output_path):
        os.replace(calibre_output, output_path)
    return output_path
