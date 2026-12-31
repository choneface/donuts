'''
Pure-Python stand-in for the html5-parser package, which must be compiled
against the system libxml2. It implements the parts of html5-parser's
``parse()`` that calibre uses on top of html5lib (the reference HTML 5
parsing algorithm, in Python) with lxml trees.

Differences from html5-parser: it is slower, and ``line_number_attr`` and
``stack_size`` are accepted but ignored.
'''

import re
import warnings
from copy import copy
from typing import Any, Literal, overload

import html5lib
from html5lib.constants import DataLossWarning
from lxml import etree

__all__ = ['parse']

XHTML_NS = 'http://www.w3.org/1999/xhtml'
KNOWN_NAMESPACES = {
    'xml': 'http://www.w3.org/XML/1998/namespace',
    'xlink': 'http://www.w3.org/1999/xlink',
    'xmlns': 'http://www.w3.org/2000/xmlns/',
    'epub': 'http://www.idpf.org/2007/ops',
    'svg': 'http://www.w3.org/2000/svg',
    'math': 'http://www.w3.org/1998/Math/MathML',
}
# html5lib's lxml tree builder escapes characters that are not valid in XML
# names as Uxxxxx, for example epub:type becomes epubU0003Atype
_escaped = re.compile(r'U([0-9A-F]{5})')
_COLON = 'U0003A'
_XMLNS_NS = KNOWN_NAMESPACES['xmlns']
_VOID = frozenset('area base br col embed hr img input link meta param source track wbr basefont bgsound frame keygen'.split())
# Elements written self-closed in XHTML, such as <div/>, are start tags in
# HTML 5, which swallows the rest of the document into them
_self_closed = re.compile(r'<([a-zA-Z][a-zA-Z0-9:_-]*)(\s[^<>]*?)?/>')
# Prefixes declared on the root when used by attributes anywhere
_ROOT_PREFIXES = {v: k for k, v in KNOWN_NAMESPACES.items() if k in ('xlink', 'epub')}


def _expand_self_closed(m: re.Match[str]) -> str:
    name = m.group(1)
    if name.lower() in _VOID:
        return m.group()
    return f'<{name}{m.group(2) or ""}></{name}>'


def _clean_name(name: str) -> str:
    return _escaped.sub('_', name)


class _Rebuilder:
    """Copy the tree html5lib built into a clean lxml tree: resolve prefixed
    names (svg:svg, epub:type, ...) against the xmlns: declarations in scope,
    keep the prefixes used in the source, put SVG/MathML in their own default
    namespace and drop xmlns attributes, which lxml handles as declarations."""

    def __init__(self, discard_namespaces: bool, resolve_prefixes: bool) -> None:
        self.discard = discard_namespaces
        # Like html5-parser, prefixes are only resolved when parsing documents
        # that may be XHTML. Otherwise x:script is just an element named
        # x_script, never a script.
        self.resolve_prefixes = resolve_prefixes and not discard_namespaces

    def split(self, name: str) -> tuple[str | None, str | None, str]:
        """(namespace, prefix, local name) of a possibly escaped name."""
        ns: str | None = None
        if name.startswith('{'):
            ns, _, name = name[1:].partition('}')
        prefix, sep, local = name.partition(_COLON)
        if sep:
            return ns, prefix, local
        return ns, None, name

    def declarations(self, elem: etree._Element) -> dict[str, str]:
        ans = {}
        for name, val in elem.attrib.items():
            ns, prefix, local = self.split(name)
            if prefix == 'xmlns' or ns == _XMLNS_NS:
                ans[local] = val
        return ans

    def resolve(self, name: str, scope: dict[str, str], is_attr: bool) -> tuple[str, str | None]:
        """The clean name for name, and the prefix to declare for it, if any."""
        ns, prefix, local = self.split(name)
        local = _clean_name(local)
        if self.discard:
            return local, None
        if prefix is not None and not self.resolve_prefixes:
            return _clean_name(f'{prefix}_{local}'), None
        if prefix is not None:
            uri = scope.get(prefix) or KNOWN_NAMESPACES.get(prefix)
            if uri is None:
                return _clean_name(f'{prefix}_{local}'), None
            if prefix == 'xml':
                return f'{{{uri}}}{local}', None
            return f'{{{uri}}}{local}', prefix
        return (f'{{{ns}}}{local}' if ns else local), None

    def attributes(self, elem: etree._Element, scope: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
        attrs: dict[str, str] = {}
        needed: dict[str, str] = {}
        for name, val in elem.attrib.items():
            ns, prefix, local = self.split(name)
            if name == 'xmlns' or prefix == 'xmlns' or ns == _XMLNS_NS:
                continue
            clean, p = self.resolve(name, scope, True)
            if p is not None:
                needed[p] = etree.QName(clean).namespace or ''
            attrs[clean] = val
        return attrs, needed

    def element(self, src: etree._Element, parent: etree._Element | None, scope: dict[str, str], root_nsmap: dict[str | None, str]) -> etree._Element:
        decls = self.declarations(src)
        if decls:
            scope = {**scope, **decls}
        tag, prefix = self.resolve(src.tag, scope, False)
        attrs, attr_prefixes = self.attributes(src, scope)
        ns = etree.QName(tag).namespace
        if ns in (None, XHTML_NS):
            # On HTML elements, xml:lang means lang, which takes precedence
            xml_lang = attrs.pop(f'{{{KNOWN_NAMESPACES["xml"]}}}lang', None)
            if xml_lang is not None:
                attrs.setdefault('lang', xml_lang)
        nsmap: dict[str | None, str] = {}
        if parent is None:
            nsmap.update(root_nsmap)
        else:
            in_scope = parent.nsmap
            if prefix is not None and in_scope.get(prefix) != ns:
                nsmap[prefix] = ns or ''
            elif prefix is None and ns and in_scope.get(None) != ns and ns not in in_scope.values():
                nsmap[None] = ns  # SVG and MathML get their own default namespace
            for p, uri in attr_prefixes.items():
                if in_scope.get(p) != uri:
                    nsmap[p] = uri
        if parent is None:
            ans = etree.Element(tag, attrs, nsmap=nsmap or None)
        else:
            ans = etree.SubElement(parent, tag, attrs, nsmap=nsmap or None)
        ans.text = src.text
        for child in src:
            if isinstance(child.tag, str):
                c = self.element(child, ans, scope, root_nsmap)
            else:
                c = copy(child)  # comments and processing instructions
                ans.append(c)
            c.tail = child.tail
        return ans

    def __call__(self, root: etree._Element) -> etree._Element:
        root_nsmap: dict[str | None, str] = {}
        if not self.discard:
            ns = etree.QName(root).namespace
            if ns:
                root_nsmap[None] = ns
            for elem in root.iter():
                if isinstance(elem.tag, str):
                    for name in elem.attrib:
                        if name.startswith('{') and (p := _ROOT_PREFIXES.get(name[1:].partition('}')[0])):
                            root_nsmap[p] = KNOWN_NAMESPACES[p]
                        elif self.resolve_prefixes and (pre := self.split(name)[1]) in ('xlink', 'epub'):
                            root_nsmap[pre] = KNOWN_NAMESPACES[pre]
        ans = self.element(root, None, {}, root_nsmap)
        if self.discard:
            etree.cleanup_namespaces(ans)
        return ans


def _builder(namespace_elements: bool) -> html5lib.HTMLParser:
    return html5lib.HTMLParser(tree=html5lib.getTreeBuilder('lxml'), namespaceHTMLElements=namespace_elements)


@overload
def parse(html: str | bytes, *, fragment_context: str, **kw: Any) -> list[etree._Element]: ...  # ruff: ignore[any-type]
@overload
def parse(html: str | bytes, *, return_root: Literal[False], **kw: Any) -> etree._ElementTree: ...  # ruff: ignore[any-type]
@overload
def parse(html: str | bytes, **kw: Any) -> etree._Element: ...  # ruff: ignore[any-type]
def parse(  # noqa: PLR0913
    html: str | bytes,
    transport_encoding: str | None = None,
    namespace_elements: bool = False,
    treebuilder: str = 'lxml',
    fallback_encoding: str | None = None,
    keep_doctype: bool = True,
    maybe_xhtml: bool = False,
    return_root: bool = True,
    line_number_attr: str | None = None,
    sanitize_names: bool = True,
    stack_size: int = 16 * 1024,
    fragment_context: str | None = None,
    discard_namespaces: bool = False,
    **kw: Any,  # ruff: ignore[any-type]
) -> etree._Element | etree._ElementTree | list[etree._Element]:
    '''Parse HTML with the HTML 5 algorithm into an lxml tree, like html5_parser.parse().'''
    if isinstance(html, bytes):
        encoding = transport_encoding
        if encoding is None:
            from calibre.ebooks.chardet import xml_to_unicode

            html = xml_to_unicode(html, assume_utf8=fallback_encoding in (None, 'utf-8'))[0]
        else:
            html = html.decode(encoding, 'replace')
    if maybe_xhtml:
        namespace_elements = True
        html = _self_closed.sub(_expand_self_closed, html)
    if discard_namespaces:
        namespace_elements = False
    namespace_elements = kw.pop('namespaceHTMLElements', namespace_elements)
    parser = _builder(namespace_elements)
    if fragment_context is not None:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', DataLossWarning)
            nodes = parser.parseFragment(html, container=fragment_context)
        rebuild = _Rebuilder(discard_namespaces, maybe_xhtml)
        return [rebuild(n) if isinstance(n.tag, str) else n for n in nodes if isinstance(n, etree._Element)]
    with warnings.catch_warnings():
        # html5lib warns about every name it escapes, _Rebuilder handles them
        warnings.simplefilter('ignore', DataLossWarning)
        tree = parser.parse(html)
    doctype = tree.docinfo.doctype if keep_doctype else ''
    root = _Rebuilder(discard_namespaces, maybe_xhtml)(tree.getroot())
    tree = root.getroottree()
    if doctype:
        tree = etree.ElementTree(etree.fromstring(f'{doctype}\n{etree.tostring(root, encoding="unicode")}'))
        root = tree.getroot()
    if treebuilder == 'lxml_html':
        import lxml.html

        root = lxml.html.document_fromstring(etree.tostring(root, encoding='unicode'))
        tree = root.getroottree()
    elif treebuilder not in ('lxml', 'etree'):
        raise ValueError(f'Unsupported treebuilder: {treebuilder}')
    return root if return_root else tree
