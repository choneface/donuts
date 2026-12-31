# License: GPLv3 Copyright: 2008, Kovid Goyal <kovid at kovidgoyal.net>

'''
The plugin manager. This project only has the built-in plugins listed in
calibre.customize.builtins: there are no third party plugins, file type
plugins or metadata plugins.
'''

from collections.abc import Iterable, Iterator
from typing import Any

from calibre.customize import Plugin, PluginInstallationType
from calibre.customize.builtins import plugins as builtin_plugins
from calibre.customize.conversion import InputFormatPlugin, OutputFormatPlugin
from calibre.customize.profiles import InputProfile, OutputProfile

#: Kept for code that reads plugin customization or the disabled plugin list
config: dict[str, Any] = {'plugin_customization': {}, 'disabled_plugins': set(), 'enabled_plugins': set(), 'plugins': {}}


def _initialize() -> list[Plugin]:
    ans = []
    for cls in builtin_plugins:
        p = cls(None)
        p.installation_type = PluginInstallationType.BUILTIN
        p.initialize()
        ans.append(p)
    ans.sort(key=lambda x: x.priority, reverse=True)
    return ans


_initialized_plugins: list[Plugin] = _initialize()


def initialized_plugins() -> Iterator[Plugin]:
    yield from _initialized_plugins


def find_plugin(name: str) -> Plugin | None:
    for plugin in _initialized_plugins:
        if plugin.name == name:
            return plugin
    return None


def is_disabled(plugin: object) -> bool:
    return False


def plugin_customization(plugin: Plugin) -> str:
    return config['plugin_customization'].get(plugin.name, '')


def customize_plugin(plugin: Plugin, custom: str) -> None:
    config['plugin_customization'][plugin.name] = custom.strip()


def run_plugins_on_preprocess(path_to_file: str, ft: str | None = None) -> str:
    '''There are no file type plugins, so files pass through unchanged.'''
    return path_to_file


def run_plugins_on_postprocess(path_to_file: str, ft: str | None = None) -> str:
    return path_to_file


def metadata_plugins(capabilities: Iterable[str]) -> Iterator[Plugin]:
    '''There are no metadata download plugins.'''
    return iter(())


def input_profiles() -> Iterator[InputProfile]:
    for plugin in _initialized_plugins:
        if isinstance(plugin, InputProfile):
            yield plugin


def output_profiles() -> Iterator[OutputProfile]:
    for plugin in _initialized_plugins:
        if isinstance(plugin, OutputProfile):
            yield plugin


def input_format_plugins() -> Iterator[InputFormatPlugin]:
    for plugin in _initialized_plugins:
        if isinstance(plugin, InputFormatPlugin):
            yield plugin


def plugin_for_input_format(fmt: str) -> InputFormatPlugin | None:
    for plugin in input_format_plugins():
        if fmt.lower() in plugin.file_types:
            return plugin
    return None


def available_input_formats() -> set[str]:
    return {fmt for plugin in input_format_plugins() for fmt in plugin.file_types}


def output_format_plugins() -> Iterator[OutputFormatPlugin]:
    for plugin in _initialized_plugins:
        if isinstance(plugin, OutputFormatPlugin):
            yield plugin


def plugin_for_output_format(fmt: str) -> OutputFormatPlugin | None:
    for plugin in output_format_plugins():
        if fmt.lower() == plugin.file_type:
            return plugin
    return None


def available_output_formats() -> set[str]:
    return {plugin.file_type for plugin in output_format_plugins() if plugin.file_type is not None}
