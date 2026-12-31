#!/usr/bin/env python
# License: GPLv3. Adapted from calibre.gui2, Copyright: Kovid Goyal <kovid at kovidgoyal.net>

'''
Minimal helpers for using Qt for non-GUI work (rendering covers and
mastheads, rasterizing SVG, running a headless browser). These used to live
in calibre.gui2, which has been removed from this project.
'''

import glob
import os
import signal
import sys
from threading import Lock
from types import FrameType, TracebackType
from typing import TYPE_CHECKING, cast

from qt.core import QApplication, QBuffer, QByteArray, QFontDatabase, QImage, QIODevice, QPixmap, QSocketNotifier, Qt, QThread, sip

from calibre.constants import config_dir, ismacos, iswindows
from calibre.utils.img import set_image_allocation_limit
from calibre.utils.resources import get_path as P

if TYPE_CHECKING:
    from collections.abc import Callable

    from qt.core import QObject

    SignalHandlers = dict[signal.Signals, Callable[[int, FrameType | None], object] | int | None]


_store_app: QApplication | None = None
_ea_lock = Lock()
gui_thread: QThread | None = None
builtin_fonts_loaded = False


def webengine_args(disable_gpu: bool = False) -> list[str]:
    # Prevent Qt WebEngine from searching for the Widevine CDM in the install
    # locations of other browsers.
    ans = ['--webEngineArgs', '--widevine-path=' + os.path.join(os.path.abspath(os.sep), 'calibre-no-widevine-cdm')]
    if disable_gpu:
        ans.append('--disable-gpu')
    return ans


def simple_excepthook(t: type[BaseException], v: BaseException, tb: TracebackType | None) -> None:
    return sys.__excepthook__(t, v, tb)


def qapplication_or_fail() -> QApplication:
    ans = QApplication.instance()
    if ans is None:
        raise RuntimeError('No QApplication has been constructed')
    return cast(QApplication, ans)


def ensure_app() -> QApplication:
    '''Create a headless QApplication if one does not already exist.'''
    global _store_app
    with _ea_lock:
        if _store_app is None:
            if QApplication.instance() is None:
                # Qt's built-in offscreen platform needs no display server
                args = sys.argv[:1] + ['-platform', os.environ.get('CALIBRE_HEADLESS_PLATFORM', 'offscreen')]
                args += webengine_args(disable_gpu=True)
                if ismacos:
                    os.environ['QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM'] = '1'
                if iswindows:
                    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseSoftwareOpenGL, True)
                QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
                _store_app = QApplication(args)
                set_image_allocation_limit()
                setattr(_store_app, 'headless', True)
                # PyQt aborts on unhandled exceptions in slots when
                # sys.excepthook is sys.__excepthook__, so install a wrapper.
                sys.excepthook = simple_excepthook
            else:
                _store_app = qapplication_or_fail()
    return _store_app


def destroy_app() -> None:
    global _store_app
    _store_app = None


def must_use_qt() -> None:
    '''Call this before using Qt for non-GUI work. Raises RuntimeError if
    called from a thread other than the one that first used Qt.'''
    global gui_thread
    ensure_app()
    if gui_thread is None:
        gui_thread = QThread.currentThread()
    if gui_thread is not QThread.currentThread():
        raise RuntimeError('Cannot use Qt in non GUI thread')


def is_ok_to_use_qt() -> bool:
    try:
        must_use_qt()
    except RuntimeError:
        return False
    return True


def calibre_font_files() -> list[str]:
    return glob.glob(P('fonts/liberation/*.?tf')) + [P('fonts/calibreSymbols.otf')] + glob.glob(os.path.join(config_dir, 'fonts', '*.?tf'))


def load_builtin_fonts() -> None:
    '''Load the bundled fonts and any user added fonts into Qt.'''
    global builtin_fonts_loaded
    if builtin_fonts_loaded:
        return
    builtin_fonts_loaded = True
    for ff in calibre_font_files():
        if ff.rpartition('.')[-1].lower() in {'ttf', 'otf'}:
            with open(ff, 'rb') as s:
                # Windows requires font files to be executable to load them from
                # disk, so use the in memory loader
                QFontDatabase.addApplicationFontFromData(s.read())


def pixmap_to_data(pixmap: QPixmap | QImage, format: str = 'JPEG', quality: int | None = None) -> bytes:
    '''Return the image serialized in the specified format.'''
    if quality is None:
        # -1 means default quality, which is most reliable for PNG
        quality = -1 if format.upper() == 'PNG' else 90
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buf, format, quality=quality)
    return ba.data()


def setup_unix_signals(self: 'QObject') -> 'SignalHandlers':
    '''Route SIGINT/SIGTERM to self.signal_received() via the Qt event loop.
    self is given a signal_notifier attribute.'''
    if hasattr(os, 'pipe2'):
        read_fd, write_fd = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    else:
        import fcntl

        read_fd, write_fd = os.pipe()
        cloexec_flag = getattr(fcntl, 'FD_CLOEXEC', 1)
        for fd in (read_fd, write_fd):
            flags = fcntl.fcntl(fd, fcntl.F_GETFD)
            if flags != -1:
                fcntl.fcntl(fd, fcntl.F_SETFD, flags | cloexec_flag)
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
            if flags != -1:
                fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    original_handlers: 'SignalHandlers' = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        original_handlers[sig] = signal.signal(sig, lambda x, y: None)
        signal.siginterrupt(sig, False)
    signal.set_wakeup_fd(write_fd)
    notifier = QSocketNotifier(sip.voidptr(read_fd), QSocketNotifier.Type.Read, self)
    setattr(self, 'signal_notifier', notifier)
    notifier.setEnabled(True)
    notifier.activated.connect(getattr(self, 'signal_received'), type=Qt.ConnectionType.QueuedConnection)
    return original_handlers


def setup_qt_logging() -> None:
    '''Silence noisy Qt WebEngine info logging unless running in debug mode.'''
    from calibre.constants import DEBUG

    if not DEBUG:
        from qt.core import QLoggingCategory

        QLoggingCategory.setFilterRules('qt.webenginecontext.info=false\n')
