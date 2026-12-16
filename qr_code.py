# -*- coding: utf-8 -*-
"""A tiny QR code encoder: byte mode, error correction M, versions 1-10 (up to 213 bytes of text).

The layout needs a QR picture and QGIS has no QR generator that works in every version, so the code is made
here and handed to the layout as an SVG.  No external libraries.

    modules = make_qr("77NQ68DC78GFH0")     # list of rows of booleans (True = dark)
    svg_text = qr_svg(modules)
"""

# Tables for error correction level M, index = version (1..10)
_ECC_PER_BLOCK = [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26]
_NUM_BLOCKS = [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5]
_FORMAT_BITS_M = 0
MAX_VERSION = 10


class QrTooLong(ValueError):
    pass


def _raw_modules(ver):
    r = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        r -= (25 * n - 10) * n - 55
        if ver >= 7:
            r -= 36
    return r


def _data_codewords(ver):
    return _raw_modules(ver) // 8 - _ECC_PER_BLOCK[ver] * _NUM_BLOCKS[ver]


def _bit(x, i):
    return (x >> i) & 1 != 0


def _rs_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _rs_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _rs_mul(root, 2)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _rs_mul(coef, factor)
    return result


class _Qr:
    def __init__(self, ver, data_codewords):
        self.ver = ver
        self.size = ver * 4 + 17
        n = self.size
        self.mod = [[False] * n for _ in range(n)]
        self.fn = [[False] * n for _ in range(n)]
        self._draw_function_patterns()
        self._draw_codewords(self._interleave(data_codewords))
        best, best_pen = 0, None
        for m in range(8):
            self._apply_mask(m)
            self._draw_format(m)
            pen = self._penalty()
            if best_pen is None or pen < best_pen:
                best, best_pen = m, pen
            self._apply_mask(m)                    # undo (xor)
        self._apply_mask(best)
        self._draw_format(best)

    # ---- function patterns
    def _set_fn(self, x, y, dark):
        self.mod[y][x] = dark
        self.fn[y][x] = True

    def _draw_function_patterns(self):
        n = self.size
        for i in range(n):
            self._set_fn(6, i, i % 2 == 0)
            self._set_fn(i, 6, i % 2 == 0)
        self._finder(3, 3)
        self._finder(n - 4, 3)
        self._finder(3, n - 4)
        pos = self._align_positions()
        k = len(pos)
        for i in range(k):
            for j in range(k):
                if not ((i == 0 and j == 0) or (i == 0 and j == k - 1) or (i == k - 1 and j == 0)):
                    self._alignment(pos[i], pos[j])
        self._draw_format(0)
        self._draw_version()

    def _finder(self, cx, cy):
        n = self.size
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                d = max(abs(dx), abs(dy))
                x, y = cx + dx, cy + dy
                if 0 <= x < n and 0 <= y < n:
                    self._set_fn(x, y, d not in (2, 4))

    def _alignment(self, cx, cy):
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self._set_fn(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def _align_positions(self):
        ver = self.ver
        if ver == 1:
            return []
        k = ver // 7 + 2
        step = 26 if ver == 32 else (ver * 4 + k * 2 + 1) // (k * 2 - 2) * 2
        res = [self.size - 7 - i * step for i in range(k - 1)] + [6]
        return list(reversed(res))

    def _draw_format(self, mask):
        data = _FORMAT_BITS_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        n = self.size
        for i in range(0, 6):
            self._set_fn(8, i, _bit(bits, i))
        self._set_fn(8, 7, _bit(bits, 6))
        self._set_fn(8, 8, _bit(bits, 7))
        self._set_fn(7, 8, _bit(bits, 8))
        for i in range(9, 15):
            self._set_fn(14 - i, 8, _bit(bits, i))
        for i in range(8):
            self._set_fn(n - 1 - i, 8, _bit(bits, i))
        for i in range(8, 15):
            self._set_fn(8, n - 15 + i, _bit(bits, i))
        self._set_fn(8, n - 8, True)

    def _draw_version(self):
        if self.ver < 7:
            return
        rem = self.ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = self.ver << 12 | rem
        n = self.size
        for i in range(18):
            b = _bit(bits, i)
            a = n - 11 + i % 3
            c = i // 3
            self._set_fn(a, c, b)
            self._set_fn(c, a, b)

    # ---- codewords
    def _interleave(self, data):
        ver = self.ver
        nb, el = _NUM_BLOCKS[ver], _ECC_PER_BLOCK[ver]
        raw = _raw_modules(ver) // 8
        nshort = nb - raw % nb
        shortlen = raw // nb
        blocks, div, k = [], _rs_divisor(el), 0
        for i in range(nb):
            dat = list(data[k:k + shortlen - el + (0 if i < nshort else 1)])
            k += len(dat)
            ecc = _rs_remainder(dat, div)
            if i < nshort:
                dat.append(0)
            blocks.append(dat + ecc)
        out = []
        for i in range(len(blocks[0])):
            for j, blk in enumerate(blocks):
                if i != shortlen - el or j >= nshort:
                    out.append(blk[i])
        return out

    def _draw_codewords(self, data):
        n = self.size
        i = 0
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = n - 1 - vert if upward else vert
                    if not self.fn[y][x] and i < len(data) * 8:
                        self.mod[y][x] = _bit(data[i >> 3], 7 - (i & 7))
                        i += 1
            right -= 2

    def _apply_mask(self, m):
        n = self.size
        for y in range(n):
            for x in range(n):
                if m == 0:
                    inv = (x + y) % 2 == 0
                elif m == 1:
                    inv = y % 2 == 0
                elif m == 2:
                    inv = x % 3 == 0
                elif m == 3:
                    inv = (x + y) % 3 == 0
                elif m == 4:
                    inv = (x // 3 + y // 2) % 2 == 0
                elif m == 5:
                    inv = x * y % 2 + x * y % 3 == 0
                elif m == 6:
                    inv = (x * y % 2 + x * y % 3) % 2 == 0
                else:
                    inv = ((x + y) % 2 + x * y % 3) % 2 == 0
                if inv and not self.fn[y][x]:
                    self.mod[y][x] = not self.mod[y][x]

    def _penalty(self):
        n, g = self.size, self.mod
        pen = 0
        for lines in (g, [list(c) for c in zip(*g)]):          # rows, then columns
            for row in lines:
                run, prev = 1, row[0]
                for v in row[1:]:
                    if v == prev:
                        run += 1
                    else:
                        if run >= 5:
                            pen += 3 + run - 5
                        run, prev = 1, v
                if run >= 5:
                    pen += 3 + run - 5
                s = "".join("1" if v else "0" for v in row)
                pen += 40 * (s.count("10111010000") + s.count("00001011101"))
        for y in range(n - 1):
            for x in range(n - 1):
                if g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]:
                    pen += 3
        dark = sum(v for row in g for v in row)
        pen += abs(dark * 20 - n * n * 10) // (n * n) * 10
        return pen


def make_qr(text):
    """Return the QR as a list of rows (True = dark).  Raises QrTooLong when it does not fit version 10."""
    data = text.encode("utf-8")
    for ver in range(1, MAX_VERSION + 1):
        cap = _data_codewords(ver) * 8
        cc_bits = 8 if ver < 10 else 16
        need = 4 + cc_bits + 8 * len(data)
        if need <= cap and len(data) < (1 << cc_bits):
            break
    else:
        raise QrTooLong("text too long for the built-in QR code (%d bytes)" % len(data))
    bits = []

    def put(val, n):
        bits.extend(((val >> i) & 1) for i in reversed(range(n)))
    put(0x4, 4)
    put(len(data), cc_bits)
    for b in data:
        put(b, 8)
    put(0, min(4, cap - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    pad = 0xEC
    while len(bits) < cap:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    cw = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    return _Qr(ver, cw).mod


def qr_svg(modules, border=1, dark="#000000"):
    """The QR as SVG text (white background, `border` quiet modules around it)."""
    n = len(modules)
    total = n + 2 * border
    cells = []
    for y, row in enumerate(modules):
        x = 0
        while x < n:
            if row[x]:
                x0 = x
                while x < n and row[x]:
                    x += 1
                cells.append("M%d,%dh%dv1h-%dz" % (x0 + border, y + border, x - x0, x - x0))
            else:
                x += 1
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'shape-rendering="crispEdges"><rect width="%d" height="%d" fill="#ffffff"/>'
            '<path d="%s" fill="%s"/></svg>' % (total, total, total, total, total, total, "".join(cells), dark))
