#!/usr/bin/env python
'''
Generate the data files under resources/ that upstream calibre builds with
``setup.py``. Run with ``uv run scripts/generate_resources.py [what ...]``
where what is any of: iso, user-agents, fonts, recipes (default: all).

The ISO code tables, user agent data and fonts are committed to the
repository, so this only needs to be re-run to refresh them. The recipe index is not
committed, since it duplicates recipes/.
'''

import bz2
import io
import json
import os
import ssl
import sys
import zipfile
from datetime import UTC, datetime
from urllib.request import urlopen

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCES = os.path.join(BASE, 'resources')
RECIPES = os.path.join(BASE, 'recipes')


def download_from_calibre_server(url: str) -> bytes:
    # Some calibre hosts use public certificates, others calibre's own root CA
    default = ssl.create_default_context()
    calibre = ssl.create_default_context(cafile=os.path.join(RESOURCES, 'calibre-ebook-root-CA.crt'))
    # calibre's root CA predates the strict X.509 checks Python 3.13 enables
    calibre.verify_flags &= ~ssl.VERIFY_X509_STRICT
    for ctx in (default, calibre):
        try:
            with urlopen(url, context=ctx, timeout=120) as f:
                return f.read()
        except ssl.SSLCertVerificationError:
            if ctx is calibre:
                raise
        except OSError as e:
            if not isinstance(getattr(e, 'reason', None), ssl.SSLCertVerificationError) or ctx is calibre:
                raise
    raise AssertionError('unreachable')


def write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)
    print('Wrote', os.path.relpath(path, BASE))


def iso_codes() -> None:
    from calibre.utils.serialize import msgpack_dumps

    print('Downloading ISO codes...')
    zf = zipfile.ZipFile(io.BytesIO(download_from_calibre_server('https://download.calibre-ebook.com/iso-codes.zip')))
    top = zf.namelist()[0].split('/')[0]

    def db(name: str) -> dict:
        return json.loads(zf.read(f'{top}/data/{name}'))

    by_2: dict[str, str] = {}
    by_3: dict[str, str] = {}
    m2to3: dict[str, str] = {}
    m3to2: dict[str, str] = {}
    name_map: dict[str, str] = {}
    codes2: set[str] = set()
    codes3: set[str] = set()
    for x in db('iso_639-3.json')['639-3']:
        two, three = x.get('alpha_2'), x.get('alpha_3')
        name = x.get('inverted_name') or x.get('name')
        if three is None or not name or name[0] in '!~=/\'"':
            continue
        if two is not None:
            by_2[two] = name
            codes2.add(two)
            m2to3[two] = three
            m3to2[three] = two
        codes3.add(three)
        by_3[three] = name
        name_map[name.lower()] = three
    iso639 = {'by_2': by_2, 'by_3': by_3, 'codes2': codes2, 'codes3': codes3, '2to3': m2to3, '3to2': m3to2, 'name_map': name_map}
    write(os.path.join(RESOURCES, 'localization', 'iso639.calibre_msgpack'), msgpack_dumps(iso639))

    codes: set[str] = set()
    three_map: dict[str, str] = {}
    names: dict[str, str] = {}
    for x in db('iso_3166-1.json')['3166-1']:
        two = x.get('alpha_2')
        codes.add(two)
        names[two] = x.get('common_name') or x.get('name')
        if three := x.get('alpha_3'):
            three_map[three] = two
    iso3166 = {'names': names, 'codes': frozenset(codes), 'three_map': three_map}
    write(os.path.join(RESOURCES, 'localization', 'iso3166.calibre_msgpack'), msgpack_dumps(iso3166))


def user_agents() -> None:
    print('Downloading user agent popularity data...')
    raw = download_from_calibre_server('https://code.calibre-ebook.com/ua-popularity')
    popularity: dict[str, int] = {}
    for line in bz2.decompress(raw).decode('utf-8').splitlines():
        count, _, ua = line.partition(':')
        ua = ua.strip()
        if len(ua) > 25 and 'python' not in ua:
            popularity[ua] = int(count.strip())
    common = sorted(popularity, reverse=True, key=popularity.__getitem__)
    platforms: set[str] = set()
    for ua in common:
        if ' Mobile ' not in ua and 'Mobile/' not in ua and ('Firefox/' in ua or 'Chrome/' in ua):
            parts = ua.partition('(')[2].partition(')')[0].split(';')
            if 'Firefox/' in ua:
                del parts[-1]
            platforms.add(';'.join(parts))
    data = {
        'common_user_agents': common,
        'user_agents_popularity': popularity,
        'timestamp': datetime.now(UTC).isoformat(),
        'desktop_platforms': sorted(platforms),
    }
    write(os.path.join(RESOURCES, 'user-agent-data.json'), json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True).encode('utf-8'))


LIBERATION_VERSION = '2.1.5'
LIBERATION_URL = 'https://github.com/liberationfonts/liberation-fonts/files/7261482/liberation-fonts-ttf-2.1.5.tar.gz'


def fonts() -> None:
    import tarfile

    print('Downloading the Liberation fonts...')
    with urlopen(LIBERATION_URL, context=ssl.create_default_context(), timeout=120) as f:
        data = f.read()
    dest = os.path.join(RESOURCES, 'fonts', 'liberation')
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        # The fonts are under the SIL Open Font License, which must ship with them
        members = [
            m for m in tf.getmembers()
            if m.isfile() and ((os.path.basename(m.name).startswith('Liberation') and m.name.endswith('.ttf')) or os.path.basename(m.name) == 'LICENSE')
        ]
        if not members:
            raise SystemExit('No font files found in the Liberation fonts archive')
        for m in members:
            src = tf.extractfile(m)
            assert src is not None
            write(os.path.join(dest, os.path.basename(m.name)), src.read())
    write(os.path.join(dest, 'version.txt'), LIBERATION_VERSION.encode())


def recipes() -> None:
    from calibre.web.feeds.recipes.collection import iterate_over_builtin_recipe_files, serialize_builtin_recipes

    print('Compiling the built-in recipe index (this imports every recipe)...')
    write(os.path.join(RESOURCES, 'builtin_recipes.xml'), serialize_builtin_recipes())
    files = [x[1] for x in iterate_over_builtin_recipe_files()]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as zf:
        for path in sorted(files, key=os.path.basename):
            with open(path, 'rb') as f:
                zf.writestr(os.path.basename(path), f.read())
    write(os.path.join(RESOURCES, 'builtin_recipes.zip'), buf.getvalue())


ACTIONS = {'iso': iso_codes, 'user-agents': user_agents, 'fonts': fonts, 'recipes': recipes}


def main() -> None:
    which = sys.argv[1:] or list(ACTIONS)
    unknown = [w for w in which if w not in ACTIONS]
    if unknown:
        raise SystemExit(f'Unknown resource(s): {", ".join(unknown)}. Choose from: {", ".join(ACTIONS)}')
    for w in which:
        ACTIONS[w]()


if __name__ == '__main__':
    main()
