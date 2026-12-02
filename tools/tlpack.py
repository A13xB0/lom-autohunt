#!/usr/bin/env python3
"""tlpack - make and read Legendary Mir texture libraries (.tl) for addons.

An addon's own pictures ship beside its Lua as a .tl file, and the addon
draws them with

    local ART = art.addon_library(ADDON, "cards")   -- cards.tl in your folder
    art.draw(ART, 0, x, y)

This script turns a folder of PNGs into such a file, and reads one back.
It needs only Python 3.8 or later. If Pillow is installed it is used to
read and write PNGs (it understands every PNG there is); without it a
small built-in reader handles ordinary, non-interlaced PNGs.

The format is described in full at
https://legendarymir.uk/addons/guide/tl-format.html

PACKING

    python tlpack.py <folder> -o cards.tl

The folder holds either

  * an index.txt saying which number each picture is, one per line:

        # comments run from # to the end of the line
        0   back
        1   ace_of_hearts
        2   two_of_hearts     -4 -10    <- optional draw offsets x y

    with <name>.png beside it for every line (names are lower case
    letters, digits and _ and start with a letter; numbers 0 to 9999),
    and no other PNGs; or
  * no index.txt, and PNGs named by number: 0.png, 1.png, 17.png ...

Numbers you skip are holes: they cost 128 bytes each and draw nothing.
Pictures are stored as uncompressed 32-bit colour (BGRA8), deflated when
that saves at least 5%, which is exactly what the game's own packer does.

READING

    python tlpack.py --list cards.tl            check it and list what is in it
    python tlpack.py --extract cards.tl -o out  write every picture as a PNG,
                                                plus an index.txt that packs
                                                straight back
"""

from __future__ import annotations

import argparse
import os
import re
import struct
import sys
import zlib

try:  # optional
    from PIL import Image as _PILImage  # type: ignore
except Exception:  # pragma: no cover - Pillow is optional
    _PILImage = None

# ---------------------------------------------------------------------------
# The format's numbers. Every one of these is checked by the game's readers.
# ---------------------------------------------------------------------------

MAGIC = b"TexLib"
VERSION = 1
HEADER_SIZE = 64
RECORD_SIZE = 128
MAX_RECORD_SIZE = 1024
MAX_IMAGES = 1 << 20
MAX_TEXTURE_SIDE = 16384
MAX_RAW_BYTES = 256 << 20
DATA_ALIGN = 4096
BLOCK_ALIGN = 16
SLOTS_AT = 48
SLOT_SIZE = 20
SLOT_COUNT = 4
FLAG_PRESENT = 0x01
MAX_INFLATE_RATIO = 1032  # the most DEFLATE can expand

CODEC_ABSENT, CODEC_BC1, CODEC_BC3, CODEC_BC7, CODEC_BGRA8 = 0, 1, 2, 3, 4
CODEC_NAMES = {0: "absent", 1: "BC1", 2: "BC3", 3: "BC7", 4: "BGRA8"}
COMPRESSION_NONE, COMPRESSION_DEFLATE = 0, 1
LAYER_NAMES = ("image", "shadow", "overlay")

# The packer's own rules, the same as the game's euipack.
MAX_INDEX = 9999
DEFAULT_MAX_SIDE = 1024
NAME_RULE = re.compile(r"^[a-z][a-z0-9_]*$")
MIN_SAVING = 0.05
ZIP_RATIO_LIMIT = 100  # what the catalogue allows one zip entry
ZIP_RATIO_WARN = 80    # a margin: zip tools do not all compress alike


class TlError(Exception):
    """A file or a folder that breaks a rule."""


def raw_size(codec: int, width: int, height: int) -> int:
    """The bytes a texture of this codec and size needs, 0 if it is not one."""
    if width <= 0 or height <= 0:
        return 0
    if codec == CODEC_BC1:
        return 0 if width % 4 or height % 4 else (width // 4) * (height // 4) * 8
    if codec in (CODEC_BC3, CODEC_BC7):
        return 0 if width % 4 or height % 4 else (width // 4) * (height // 4) * 16
    if codec == CODEC_BGRA8:
        return width * height * 4
    return 0


def raw_deflate(data: bytes) -> bytes:
    """Raw DEFLATE (no zlib header, no checksum), best compression."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def raw_inflate(data: bytes, size: int) -> bytes:
    d = zlib.decompressobj(-15)
    out = d.decompress(data, size)
    if len(out) != size:
        raise TlError("a deflated layer does not inflate to its size")
    return out


def align_up(v: int, to: int) -> int:
    return (v + to - 1) // to * to


# ---------------------------------------------------------------------------
# PNG in and out. Pillow when it is there, otherwise a small reader.
# ---------------------------------------------------------------------------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _read_png_builtin(path: str):
    """Decode a non-interlaced PNG to (width, height, straight RGBA bytes)."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise TlError(f"{path}: not a PNG")
    pos, idat = 8, []
    width = height = depth = ctype = interlace = None
    palette, trns = None, None
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if width is None:
        raise TlError(f"{path}: no IHDR")
    if interlace:
        raise TlError(f"{path}: an interlaced PNG; save it without interlacing or install Pillow")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if channels is None or depth not in (1, 2, 4, 8, 16) or (depth == 16 and ctype == 3) \
            or (depth < 8 and ctype not in (0, 3)):
        raise TlError(f"{path}: colour type {ctype} at {depth} bits is not a PNG this reads")
    bits = channels * depth
    stride = (width * bits + 7) // 8
    bpp = max(1, bits // 8)
    raw = zlib.decompress(b"".join(idat))
    if len(raw) < (stride + 1) * height:
        raise TlError(f"{path}: the picture data is short")

    # Undo the per-row filters.
    rows, prev = [], bytearray(stride)
    for y in range(height):
        at = y * (stride + 1)
        ftype, row = raw[at], bytearray(raw[at + 1:at + 1 + stride])
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up_left = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, prev[i], up_left)) & 0xFF
        elif ftype != 0:
            raise TlError(f"{path}: row {y} has filter {ftype}")
        rows.append(row)
        prev = row

    # To straight 8-bit RGBA.
    out = bytearray(width * height * 4)
    o = 0
    for row in rows:
        if depth == 16:  # keep the high byte of each sample
            samples = row[0::2]
        elif depth == 8:
            samples = row
        else:
            per = 8 // depth
            mask = (1 << depth) - 1
            samples = bytearray(width)
            for x in range(width):
                byte = row[x // per]
                shift = 8 - depth * (x % per + 1)
                samples[x] = (byte >> shift) & mask
        for x in range(width):
            if ctype == 6:
                r, g, b, a = samples[x * 4:x * 4 + 4]
            elif ctype == 2:
                r, g, b = samples[x * 3:x * 3 + 3]
                a = 255
                if trns is not None and len(trns) >= 6:
                    tr = struct.unpack(">HHH", trns[:6])
                    key = tuple(v >> 8 if depth == 16 else v for v in tr)
                    if (r, g, b) == key:
                        a = 0
            elif ctype == 4:
                r = g = b = samples[x * 2]
                a = samples[x * 2 + 1]
            elif ctype == 0:
                v = samples[x]
                if trns is not None and len(trns) >= 2:
                    key = struct.unpack(">H", trns[:2])[0]
                    a = 0 if v == (key >> 8 if depth == 16 else key) else 255
                else:
                    a = 255
                if depth < 8:
                    v = v * 255 // ((1 << depth) - 1)
                r = g = b = v
            else:  # palette
                i = samples[x]
                if palette is None or i * 3 + 3 > len(palette):
                    raise TlError(f"{path}: a palette index past the palette")
                r, g, b = palette[i * 3:i * 3 + 3]
                a = trns[i] if trns is not None and i < len(trns) else 255
            out[o:o + 4] = bytes((r, g, b, a))
            o += 4
    return width, height, bytes(out)


def png_size(path: str):
    """A PNG's width and height from its header, without decoding it."""
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise TlError(f"{path}: not a PNG")
    return struct.unpack(">II", head[16:24])


def read_png(path: str):
    """(width, height, straight RGBA bytes, top row first)."""
    if _PILImage is not None:
        with _PILImage.open(path) as im:
            im = im.convert("RGBA")
            return im.width, im.height, im.tobytes()
    return _read_png_builtin(path)


def write_png(path: str, width: int, height: int, rgba: bytes) -> None:
    if _PILImage is not None:
        _PILImage.frombytes("RGBA", (width, height), rgba).save(path)
        return
    stride = width * 4
    lines = b"".join(b"\x00" + rgba[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(lines, 9)))
        f.write(chunk(b"IEND", b""))


def rgba_to_bgra(rgba: bytes) -> bytes:
    out = bytearray(rgba)
    out[0::4], out[2::4] = rgba[2::4], rgba[0::4]
    return bytes(out)


bgra_to_rgba = rgba_to_bgra  # the same swap


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

class Picture:
    def __init__(self, index: int, name: str, path: str, offset_x: int = 0, offset_y: int = 0):
        self.index, self.name, self.path = index, name, path
        self.offset_x, self.offset_y = offset_x, offset_y


def read_folder(folder: str):
    """The pictures a folder holds, by index.txt or by numbered file names."""
    index_path = os.path.join(folder, "index.txt")
    pngs = sorted(n for n in os.listdir(folder) if n.lower().endswith(".png"))
    pictures = []
    if os.path.exists(index_path):
        by_index, by_name = {}, {}
        with open(index_path, encoding="utf-8") as f:
            for line_no, text in enumerate(f, 1):
                text = text.split("#", 1)[0]
                fields = text.split()
                if not fields:
                    continue
                if len(fields) not in (2, 4):
                    raise TlError(f"{index_path}:{line_no}: want `<index> <name>` or `<index> <name> <x> <y>`")
                try:
                    index = int(fields[0])
                except ValueError:
                    index = -1
                if not 0 <= index <= MAX_INDEX:
                    raise TlError(f"{index_path}:{line_no}: {fields[0]!r} is not an index from 0 to {MAX_INDEX}")
                name = fields[1]
                if not NAME_RULE.match(name):
                    raise TlError(f"{index_path}:{line_no}: {name!r} is not a name (lower case, digits, underscores)")
                if index in by_index:
                    raise TlError(f"{index_path}:{line_no}: {index} is {by_index[index]} already")
                if name in by_name:
                    raise TlError(f"{index_path}:{line_no}: {name} is {by_name[name]} already")
                ox = oy = 0
                if len(fields) == 4:
                    try:
                        ox, oy = int(fields[2]), int(fields[3])
                    except ValueError:
                        raise TlError(f"{index_path}:{line_no}: the offsets must be whole numbers")
                    if not (-32768 <= ox <= 32767 and -32768 <= oy <= 32767):
                        raise TlError(f"{index_path}:{line_no}: an offset is outside -32768 to 32767")
                by_index[index], by_name[name] = name, index
                pictures.append(Picture(index, name, os.path.join(folder, name + ".png"), ox, oy))
        named = {p.name + ".png" for p in pictures}
        for n in pngs:
            if n not in named:
                raise TlError(f"{os.path.join(folder, n)} is not in index.txt")
    else:
        for n in pngs:
            stem = n[:-4]
            if not stem.isdigit():
                raise TlError(f"{os.path.join(folder, n)}: with no index.txt every PNG is named by its number (0.png, 1.png ...)")
            index = int(stem)
            if index > MAX_INDEX:
                raise TlError(f"{os.path.join(folder, n)}: {index} is past {MAX_INDEX}")
            if any(p.index == index for p in pictures):
                raise TlError(f"{os.path.join(folder, n)}: {index} is there twice")
            pictures.append(Picture(index, stem, os.path.join(folder, n)))
    if not pictures:
        raise TlError(f"{folder}: no pictures")
    pictures.sort(key=lambda p: p.index)
    return pictures


def build_library(images, deflate: bool = True) -> bytes:
    """Assemble a library.

    `images` is a list, in index order, of None (a hole) or a dict:
      width, height, offset_x, offset_y : the image's geometry
      bgra : width*height*4 bytes, straight (not premultiplied) alpha,
             blue green red alpha, top row first
    """
    if len(images) > MAX_IMAGES:
        raise TlError(f"a library holds at most {MAX_IMAGES} images")
    count = len(images)
    index_offset = HEADER_SIZE
    index_end = index_offset + count * RECORD_SIZE
    data_offset = align_up(index_end, DATA_ALIGN)

    data = bytearray()
    records = bytearray(count * RECORD_SIZE)
    for i, img in enumerate(images):
        if img is None:
            continue  # a hole is an all-zero record
        w, h, bgra = img["width"], img["height"], img["bgra"]
        want = raw_size(CODEC_BGRA8, w, h)
        if w > MAX_TEXTURE_SIDE or h > MAX_TEXTURE_SIDE or want == 0 or want > MAX_RAW_BYTES \
                or len(bgra) != want or w > 32767 or h > 32767:
            raise TlError(f"image {i} is {len(bgra)} bytes for a {w}x{h} BGRA8 texture")
        # The image's block, then its one layer, both 16-aligned.
        data.extend(b"\0" * (align_up(len(data), BLOCK_ALIGN) - len(data)))
        block = len(data)
        payload, comp = bgra, COMPRESSION_NONE
        if deflate:
            packed = raw_deflate(bgra)
            if len(packed) <= len(bgra) * (1 - MIN_SAVING):
                payload, comp = packed, COMPRESSION_DEFLATE
        layer_offset = len(data) - block  # 0: the image layer opens the block
        data.extend(payload)
        block_size = len(data) - block

        r = memoryview(records)[i * RECORD_SIZE:(i + 1) * RECORD_SIZE]
        r[0] = FLAG_PRESENT
        r[1] = 0  # shadow type: none
        # width, height, offset x, offset y, shadow w/h/x/y, overlay w/h, visible x/y/w/h
        struct.pack_into("<14h", r, 4, w, h, img.get("offset_x", 0), img.get("offset_y", 0),
                         0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        struct.pack_into("<QI", r, 32, data_offset + block, block_size)
        struct.pack_into("<BBHHHIII", r, SLOTS_AT, CODEC_BGRA8, comp, w, h, 0,
                         layer_offset, len(payload), want)

    size = data_offset + len(data)
    head = bytearray(HEADER_SIZE)
    head[0:6] = MAGIC
    struct.pack_into("<HIIIIQQQ", head, 6, VERSION, HEADER_SIZE, 0, count, RECORD_SIZE,
                     index_offset, data_offset, size)
    struct.pack_into("<I", head, 48, zlib.crc32(bytes(records)) & 0xFFFFFFFF)
    struct.pack_into("<I", head, 52, zlib.crc32(bytes(head[:52])) & 0xFFFFFFFF)

    out = bytearray(size)
    out[0:HEADER_SIZE] = head
    out[index_offset:index_end] = records
    out[data_offset:] = data
    return bytes(out)


def pack(folder: str, out_path: str, deflate: bool = True, max_side: int = DEFAULT_MAX_SIDE) -> int:
    pictures = read_folder(folder)
    by_index = {}
    for p in pictures:
        if not os.path.exists(p.path):
            raise TlError(f"{p.path}: missing")
        w, h = png_size(p.path)  # refuse a huge picture before decoding it
        if not (1 <= w <= max_side and 1 <= h <= max_side):
            raise TlError(f"{p.path}: {w}x{h} is outside 1 to {max_side} a side")
        w, h, rgba = read_png(p.path)
        by_index[p.index] = {"width": w, "height": h, "offset_x": p.offset_x,
                             "offset_y": p.offset_y, "bgra": rgba_to_bgra(rgba)}
    images = [by_index.get(i) for i in range(pictures[-1].index + 1)]
    library = build_library(images, deflate)
    parse(library)  # never write a file the game would refuse
    tmp = out_path + ".part"
    with open(tmp, "wb") as f:
        f.write(library)
    os.replace(tmp, out_path)
    # The addon catalogue (and the game's installer) refuse a zip entry that
    # inflates more than 100 to 1, as a guard against zip bombs. A library
    # that is mostly holes or mostly uncompressed empty pixels can do that.
    ratio = len(library) / max(1, len(zlib.compress(library, 6)))
    if ratio > ZIP_RATIO_WARN:
        print(f"tlpack: warning: {out_path} squeezes {ratio:.0f} to 1 in a zip, and the catalogue refuses a file "
              f"past {ZIP_RATIO_LIMIT} to 1. Number your pictures without big gaps, and do not use --no-deflate.",
              file=sys.stderr)
    return len(library)


# ---------------------------------------------------------------------------
# Reading: every check the game makes when it opens a library.
# ---------------------------------------------------------------------------

def parse(data: bytes):
    """Validate a whole library. Returns a list, one per index, of None or a
    dict of the record's fields and its layers. Raises TlError on anything the
    game would refuse."""
    if len(data) < HEADER_SIZE or data[:6] != MAGIC:
        raise TlError("not a texture library")
    if zlib.crc32(data[:52]) & 0xFFFFFFFF != struct.unpack_from("<I", data, 52)[0]:
        raise TlError("the header is damaged (its CRC does not match)")
    version, header_size, flags, count, record_size, index_offset, data_offset, file_size = \
        struct.unpack_from("<HIIIIQQQ", data, 6)
    if version != VERSION:
        raise TlError(f"format version {version} is not one this reads")
    if flags != 0:
        raise TlError("the header sets flags this version does not know")
    if file_size != len(data):
        raise TlError(f"the file is {len(data)} bytes and says it is {file_size}")
    if count > MAX_IMAGES or record_size < RECORD_SIZE or record_size > MAX_RECORD_SIZE or record_size % 8:
        raise TlError(f"the index declares {count} records of {record_size} bytes")
    index_end = index_offset + count * record_size
    if header_size < HEADER_SIZE or index_offset < header_size or index_offset % 64 \
            or index_offset > len(data) or index_end > data_offset or data_offset % DATA_ALIGN \
            or data_offset > len(data):
        raise TlError("the index or data section is out of place")
    index = data[index_offset:index_end]
    if zlib.crc32(index) & 0xFFFFFFFF != struct.unpack_from("<I", data, 48)[0]:
        raise TlError("the index is damaged (its CRC does not match)")

    out = []
    for i in range(count):
        r = index[i * record_size:i * record_size + RECORD_SIZE]
        if not r[0] & FLAG_PRESENT:
            out.append(None)
            continue
        if r[0] & ~FLAG_PRESENT:
            raise TlError(f"image {i} sets flags this version does not know")
        geo = struct.unpack_from("<14h", r, 4)
        block, block_size = struct.unpack_from("<QI", r, 32)
        if block % BLOCK_ALIGN or block < data_offset or block > len(data) or block_size > len(data) - block:
            raise TlError(f"image {i}: its block lies outside the data")
        layers = []
        for s in range(SLOT_COUNT):
            codec, comp, w, h, _res, off, stored, raw = struct.unpack_from("<BBHHHIII", r, SLOTS_AT + s * SLOT_SIZE)
            if codec == CODEC_ABSENT:
                layers.append(None)
                continue
            if s == 3 or codec > CODEC_BGRA8 or comp > COMPRESSION_DEFLATE:
                raise TlError(f"image {i}: a layer has a codec or compression this does not know")
            if w == 0 or h == 0 or w > MAX_TEXTURE_SIDE or h > MAX_TEXTURE_SIDE:
                raise TlError(f"image {i}: a layer's texture size is out of range")
            want = raw_size(codec, w, h)
            if want == 0 or want != raw or want > MAX_RAW_BYTES:
                raise TlError(f"image {i}: a layer's raw size does not match its codec and size")
            if off % BLOCK_ALIGN or off > block_size or stored > block_size - off or stored == 0:
                raise TlError(f"image {i}: a layer lies outside its block")
            if comp == COMPRESSION_NONE and stored != raw:
                raise TlError(f"image {i}: an uncompressed layer is not the size of its texture")
            if comp == COMPRESSION_DEFLATE and raw > stored * MAX_INFLATE_RATIO:
                raise TlError(f"image {i}: a deflated layer claims more than its bytes could hold")
            layers.append({"codec": codec, "compression": comp, "width": w, "height": h,
                           "start": block + off, "stored": stored, "raw": raw})
        out.append({
            "shadow_type": r[1],
            "width": geo[0], "height": geo[1], "offset_x": geo[2], "offset_y": geo[3],
            "shadow": geo[4:8], "overlay": geo[8:10], "visible": geo[10:14],
            "block": block, "block_size": block_size, "layers": layers,
        })
    return out


def layer_bytes(data: bytes, layer) -> bytes:
    stored = data[layer["start"]:layer["start"] + layer["stored"]]
    if layer["compression"] == COMPRESSION_DEFLATE:
        return raw_inflate(stored, layer["raw"])
    return stored


def _rgb565(c: int):
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return (r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2)


def _decode_bc(raw: bytes, w: int, h: int, codec: int) -> bytes:
    """BC1 or BC3 blocks to straight RGBA (for --extract of the game's art)."""
    out = bytearray(w * h * 4)
    at = 0
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            alpha = None
            if codec == CODEC_BC3:
                a0, a1 = raw[at], raw[at + 1]
                bits = int.from_bytes(raw[at + 2:at + 8], "little")
                if a0 > a1:
                    table = [a0, a1] + [((7 - k) * a0 + k * a1) // 7 for k in range(1, 7)]
                else:
                    table = [a0, a1] + [((5 - k) * a0 + k * a1) // 5 for k in range(1, 5)] + [0, 255]
                alpha = [table[(bits >> (3 * k)) & 7] for k in range(16)]
                at += 8
            c0, c1, idx = struct.unpack_from("<HHI", raw, at)
            at += 8
            p0, p1 = _rgb565(c0), _rgb565(c1)
            if c0 > c1 or codec == CODEC_BC3:
                colours = [p0 + (255,), p1 + (255,),
                           tuple((2 * a + b) // 3 for a, b in zip(p0, p1)) + (255,),
                           tuple((a + 2 * b) // 3 for a, b in zip(p0, p1)) + (255,)]
            else:
                colours = [p0 + (255,), p1 + (255,),
                           tuple((a + b) // 2 for a, b in zip(p0, p1)) + (255,), (0, 0, 0, 0)]
            for k in range(16):
                x, y = bx + k % 4, by + k // 4
                px = colours[(idx >> (2 * k)) & 3]
                if alpha is not None:
                    px = px[:3] + (alpha[k],)
                o = (y * w + x) * 4
                out[o:o + 4] = bytes(px)
    return bytes(out)


def layer_rgba(data: bytes, record, layer_no: int = 0):
    """A layer as (width, height, straight RGBA), cut to the size the record
    gives it, or None when it cannot be decoded here (BC7)."""
    layer = record["layers"][layer_no]
    if layer is None:
        return None
    raw = layer_bytes(data, layer)
    tw, th = layer["width"], layer["height"]
    if layer["codec"] == CODEC_BGRA8:
        rgba = bgra_to_rgba(raw)
        w, h = tw, th
    elif layer["codec"] in (CODEC_BC1, CODEC_BC3):
        rgba = _decode_bc(raw, tw, th, layer["codec"])
        sizes = [(record["width"], record["height"]), record["shadow"][:2], record["overlay"]]
        w, h = min(sizes[layer_no][0], tw), min(sizes[layer_no][1], th)
    else:
        return None
    if (w, h) != (tw, th):
        rgba = b"".join(rgba[y * tw * 4:y * tw * 4 + w * 4] for y in range(h))
    return w, h, rgba


def list_library(path: str) -> None:
    with open(path, "rb") as f:
        data = f.read()
    records = parse(data)
    present = [i for i, r in enumerate(records) if r is not None]
    # The game inflates a layer only when it is first drawn, so a bad one
    # would open fine and then never draw. Inflate every one now.
    for i in present:
        for s, layer in enumerate(records[i]["layers"]):
            if layer is not None and layer["compression"] == COMPRESSION_DEFLATE:
                try:
                    layer_bytes(data, layer)
                except (TlError, zlib.error):
                    raise TlError(f"image {i}: its {LAYER_NAMES[s]} layer does not inflate to its size")
        if records[i]["width"] <= 0 or records[i]["height"] <= 0:
            print(f"tlpack: note: image {i} is present but {records[i]['width']}x{records[i]['height']}, "
                  "so the game treats it as missing", file=sys.stderr)
    print(f"{path}: {len(data)} bytes, {len(records)} index slots, {len(present)} pictures - the game will open it")
    for i in present:
        r = records[i]
        parts = [f"{i:5d}  {r['width']}x{r['height']}"]
        if r["offset_x"] or r["offset_y"]:
            parts.append(f"offset {r['offset_x']},{r['offset_y']}")
        for s, layer in enumerate(r["layers"][:3]):
            if layer is None:
                continue
            how = "deflated" if layer["compression"] else "stored"
            parts.append(f"{LAYER_NAMES[s]}: {CODEC_NAMES[layer['codec']]} {layer['width']}x{layer['height']} "
                         f"{how} {layer['stored']}/{layer['raw']} bytes")
        print("  ".join(parts))


def extract(path: str, out_dir: str) -> None:
    with open(path, "rb") as f:
        data = f.read()
    records = parse(data)
    os.makedirs(out_dir, exist_ok=True)
    lines = [f"# Extracted from {os.path.basename(path)} by tlpack.py. Pack it back with\n",
             f"#   python tlpack.py {out_dir} -o {os.path.basename(path)}\n"]
    skipped = 0
    for i, r in enumerate(records):
        if r is None or r["width"] <= 0 or r["height"] <= 0:
            continue
        decoded = layer_rgba(data, r, 0)
        if decoded is None:
            skipped += 1
            continue
        w, h, rgba = decoded
        name = f"image_{i}"
        write_png(os.path.join(out_dir, name + ".png"), w, h, rgba)
        offsets = f" {r['offset_x']} {r['offset_y']}" if r["offset_x"] or r["offset_y"] else ""
        lines.append(f"{i} {name}{offsets}\n")
    with open(os.path.join(out_dir, "index.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.writelines(lines)
    note = f" ({skipped} in BC7, which this does not decode, left out)" if skipped else ""
    print(f"{out_dir}: {len(lines) - 2} pictures{note}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Make and read Legendary Mir .tl texture libraries for addons.",
        epilog="Packing: tlpack.py <folder> -o file.tl   Reading: tlpack.py --list file.tl | --extract file.tl -o folder")
    ap.add_argument("source", help="the folder of PNGs to pack, or the .tl to --list / --extract")
    ap.add_argument("-o", "--out", help="the .tl to write, or the folder --extract writes into")
    ap.add_argument("--list", action="store_true", help="check a .tl and list its pictures")
    ap.add_argument("--extract", action="store_true", help="write a .tl's pictures out as PNGs")
    ap.add_argument("--no-deflate", action="store_true", help="store every picture uncompressed")
    ap.add_argument("--max-side", type=int, default=DEFAULT_MAX_SIDE,
                    help=f"the largest width or height to pack (default {DEFAULT_MAX_SIDE}, at most {MAX_TEXTURE_SIDE})")
    args = ap.parse_args(argv)
    try:
        if args.list:
            list_library(args.source)
        elif args.extract:
            if not args.out:
                ap.error("--extract needs -o <folder>")
            extract(args.source, args.out)
        else:
            if not args.out:
                ap.error("packing needs -o <file>.tl")
            if not 1 <= args.max_side <= MAX_TEXTURE_SIDE:
                ap.error(f"--max-side is 1 to {MAX_TEXTURE_SIDE}")
            size = pack(args.source, args.out, not args.no_deflate, args.max_side)
            print(f"{args.out}: {size} bytes")
    except (TlError, OSError, zlib.error) as e:
        print(f"tlpack: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
