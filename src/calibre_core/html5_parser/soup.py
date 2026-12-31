'''BeautifulSoup output for the html5_parser stand-in, like html5_parser.soup.'''

from typing import Any

from bs4 import BeautifulSoup


def parse(markup: str | bytes, return_root: bool = True, **kw: Any) -> Any:  # ruff: ignore[any-type]
    '''Parse markup with the HTML 5 algorithm into a BeautifulSoup tree. With
    return_root, the <html> tag is returned instead of the soup object.'''
    soup = BeautifulSoup(markup, 'html5lib')
    if return_root:
        return soup.find('html') or soup
    return soup
