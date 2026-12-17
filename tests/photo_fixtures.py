"""Offline PNG inputs and photo operations shared by API checks."""
import struct
import zlib


def _chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data)))


def png():
    """Tiny lossless fixture with camera, capture time and GPS in a TIFF IFD."""
    def field(tag, kind, count, value):
        return struct.pack("<HHII", tag, kind, count, value)

    def angle(x):
        return struct.pack("<IIIIII", x, 1, 30, 1, 0, 1)

    exif = (b"II*\0\x08\0\0\0\x03\0" + field(0x110, 2, 8, 50)
            + field(0x132, 2, 20, 58) + field(0x8825, 4, 1, 78)
            + bytes(4) + b"TestCam\0" + b"2025:06:23 04:05:06\0"
            + b"\x04\0" + field(1, 2, 2, ord("N")) + field(2, 5, 3, 132)
            + field(3, 2, 2, ord("W")) + field(4, 5, 3, 156)
            + bytes(4) + angle(25) + angle(121))
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + _chunk(b"eXIf", exif) + _chunk(b"IDAT", zlib.compress(b"\0\xcc\xdd\xee")) + _chunk(b"IEND", b""))


IMAGE = png()
SIZE = len(IMAGE)


def upload(api, name="旅行.png", parent=-1, content=IMAGE, **extra):
    task = api.action("createUpload", name=name, size=len(content), parent=parent, **extra)
    assert task["status"] == "uploading"
    api.request("/api/part?id=%d&offset=0" % task["id"], content)
    ready = api.action("finishUpload", id=task["id"])
    return dict(id=task["id"], rev=ready["rev"])


def transfer(api, parent, *ids, move=False, expected=200, **extra):
    return api.action("photoTransfer", items=api.selection(*ids), move=move, parent=parent,
                      confirm=True, expected=expected, **extra)


def label():
    # Pixel-font test input built without Pillow, fonts or external services.
    font = {"H": [17, 17, 17, 31, 17, 17, 17], "E": [31, 16, 16, 31, 16, 16, 31],
            "L": [16, 16, 16, 16, 16, 16, 31], "O": [14, 17, 17, 17, 17, 17, 14]}
    words = "HELLO"
    w = (len(words) * 6 + 6) * 12
    data = b""
    for y in range(-3, 10):
        bits = "".join(format(font[ch][y], "05b") + "0" for ch in words) if 0 <= y < 7 else "0" * 30
        row = b"".join(bytes([0 if c == "1" else 255]) * 12 for c in "000" + bits + "000")
        data += (b"\0" + row) * 12

    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, 156, 8, 0, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(data)) + _chunk(b"IEND", b""))
