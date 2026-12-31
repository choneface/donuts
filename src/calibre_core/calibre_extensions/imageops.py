'''
Pure-Python replacement for calibre's imageops extension (a Qt C++ module).
Compositing is done with QPainter; filters go through Pillow. Results are
close to, but not pixel-identical with, the C++ implementation.
'''

from PIL import Image, ImageFilter, ImageOps, ImageStat
from qt.core import QImage, QPainter


def _ensure32(img: QImage) -> QImage:
    if img.format() not in (QImage.Format.Format_RGB32, QImage.Format.Format_ARGB32, QImage.Format.Format_ARGB32_Premultiplied):
        img = img.convertToFormat(QImage.Format.Format_ARGB32 if img.hasAlphaChannel() else QImage.Format.Format_RGB32)
        if img.isNull():
            raise MemoryError('Failed to convert image')
    return img


def _to_pil(img: QImage) -> Image.Image:
    q = img.convertToFormat(QImage.Format.Format_RGBA8888)
    ptr = q.constBits()
    ptr.setsize(q.sizeInBytes())
    return Image.frombuffer('RGBA', (q.width(), q.height()), bytes(ptr), 'raw', 'RGBA', q.bytesPerLine(), 1)


def _from_pil(pimg: Image.Image, keep_alpha: bool = True) -> QImage:
    pimg = pimg.convert('RGBA')
    data = pimg.tobytes('raw', 'RGBA')
    q = QImage(data, pimg.width, pimg.height, pimg.width * 4, QImage.Format.Format_RGBA8888).copy()
    return q.convertToFormat(QImage.Format.Format_ARGB32 if keep_alpha else QImage.Format.Format_RGB32)


def load_from_data_without_gil(image: QImage, data: bytes) -> bool:
    return image.loadFromData(data)


def _border_rows(pimg: Image.Image, fuzz: float, from_top: bool) -> int:
    '''Number of homogeneous rows of similar color at the top or bottom.'''
    w, h = pimg.size
    rows = range(h) if from_top else range(h - 1, 0, -1)
    first: tuple[float, ...] | None = None
    count = 0
    for r in rows:
        row = pimg.crop((0, r, w, r + 1))
        mean = tuple(x / 255 for x in ImageStat.Stat(row).mean[:3])
        # Upper bound on the largest distance of any pixel from the row's mean color
        extrema = row.getextrema()[:3]
        dist = sum(max(abs(lo / 255 - m), abs(hi / 255 - m)) ** 2 for (lo, hi), m in zip(extrema, mean))
        if dist > fuzz:
            break
        if first is None:
            first = mean
        elif sum((a - b) ** 2 for a, b in zip(first, mean)) > fuzz:
            break
        count += 1
    return count


def remove_borders(image: QImage, fuzz: float) -> QImage:
    '''Trim uniformly colored borders, treating colors within fuzz (0-255) as equal.'''
    pimg = _to_pil(image).convert('RGB')
    w, h = pimg.size
    f = fuzz / 255.0
    top = _border_rows(pimg, f, True)
    if top >= h - 1:
        return image
    bottom = _border_rows(pimg, f, False)
    if bottom >= h - 1:
        return image
    t = pimg.transpose(Image.Transpose.ROTATE_90)
    # After rotating 90 degrees counter-clockwise, the right edge is on top
    right = _border_rows(t, f, True)
    if right >= w - 1:
        return image
    left = _border_rows(t, f, False)
    if left >= w - 1:
        return image
    if not (left or right or top or bottom):
        return image
    return image.copy(left, top, w - left - right, h - top - bottom)


def grayscale(image: QImage) -> QImage:
    return _from_pil(ImageOps.grayscale(_to_pil(image)), keep_alpha=False)


def overlay(image: QImage, canvas: QImage, left: int, top: int) -> None:
    '''Draw image onto canvas (in place) with its top-left corner at (left, top).'''
    if canvas.isNull() or canvas.width() < 1 or canvas.height() < 1:
        raise ValueError('The canvas cannot be a null image')
    if canvas.hasAlphaChannel():
        raise ValueError('The canvas must not have transparent pixels')
    left = min(canvas.width() - 1, int(left))
    top = min(canvas.height() - 1, int(top))
    p = QPainter(canvas)
    try:
        p.drawImage(left, top, image)
    finally:
        p.end()


def texture_image(image: QImage, texture: QImage) -> QImage:
    '''Tile texture over image and return the result.'''
    if texture.isNull():
        raise ValueError('Cannot use null texture image')
    if image.isNull():
        raise ValueError('Cannot use null canvas image')
    canvas = _ensure32(QImage(image))
    p = QPainter(canvas)
    try:
        if not texture.hasAlphaChannel():
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        for y in range(0, canvas.height(), texture.height()):
            for x in range(0, canvas.width(), texture.width()):
                p.drawImage(x, y, texture)
    finally:
        p.end()
    return canvas


def has_transparent_pixels(image: QImage) -> bool:
    if not image.hasAlphaChannel():
        return False
    lo, _ = _to_pil(image).getextrema()[3]
    return lo != 255


def set_opacity(image: QImage, alpha: float) -> QImage:
    pimg = _to_pil(image)
    a = pimg.getchannel('A').point(lambda v: int(v * alpha))
    pimg.putalpha(a)
    return _from_pil(pimg)


def _filtered(image: QImage, flt: ImageFilter.Filter | ImageFilter.MultibandFilter) -> QImage:
    pimg = _to_pil(image)
    alpha = pimg.getchannel('A')
    out = pimg.convert('RGB').filter(flt).convert('RGBA')
    out.putalpha(alpha)
    return _from_pil(out, keep_alpha=image.hasAlphaChannel())


def gaussian_sharpen(img: QImage, radius: float, sigma: float, high_quality: bool = True) -> QImage:
    return _filtered(img, ImageFilter.UnsharpMask(radius=max(sigma, 0.5), percent=150, threshold=0))


def gaussian_blur(img: QImage, radius: float, sigma: float) -> QImage:
    return _filtered(img, ImageFilter.GaussianBlur(radius=max(sigma, 0.5)))


def despeckle(image: QImage) -> QImage:
    return _filtered(image, ImageFilter.MedianFilter(3))


def oil_paint(image: QImage, radius: float = -1, high_quality: bool = True) -> QImage:
    size = 3 if radius < 1 else int(radius) * 2 + 1
    return _filtered(image, ImageFilter.ModeFilter(size))


def normalize(image: QImage) -> QImage:
    pimg = _to_pil(image)
    alpha = pimg.getchannel('A')
    out = ImageOps.autocontrast(pimg.convert('RGB')).convert('RGBA')
    out.putalpha(alpha)
    return _from_pil(out, keep_alpha=image.hasAlphaChannel())


def quantize(image: QImage, maximum_colors: int, dither: bool, palette: tuple[int, ...]) -> QImage:
    '''Reduce the image to at most maximum_colors colors, or to the given palette (QRgb values).'''
    pimg = _to_pil(image).convert('RGB')
    d = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    if palette:
        pal = Image.new('P', (1, 1))
        flat: list[int] = []
        for rgb in palette[:256]:
            flat += [(rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF]
        pal.putpalette(flat)
        out = pimg.quantize(palette=pal, dither=d)
    else:
        out = pimg.quantize(colors=max(2, min(256, maximum_colors)), dither=d)
    return _from_pil(out.convert('RGB'), keep_alpha=False)


def ordered_dither(image: QImage) -> QImage:
    '''Dither to the 16 gray levels used by e-ink screens.'''
    gray = ImageOps.grayscale(_to_pil(image))
    pal = Image.new('P', (1, 1))
    pal.putpalette([v for i in range(16) for v in (i * 17,) * 3])
    out = gray.convert('RGB').quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG)
    return _from_pil(out.convert('L'), keep_alpha=False)
