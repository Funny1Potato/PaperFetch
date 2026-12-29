"""Offline, synthetic supplement fixtures. No viewer or network required."""
import base64
from io import BytesIO
import struct
import unittest
from unittest.mock import patch
import zipfile
import zlib

import net
from supp_validate import SUPPORTED, validate


def package(parts, method=zipfile.ZIP_DEFLATED):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=method) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def office_parts(ext):
    name, vocab, kind, root = {
        "xlsx": ("xl/workbook.xml", "spreadsheetml", "sheet", "workbook"),
        "docx": ("word/document.xml", "wordprocessingml", "document", "document"),
        "pptx": ("ppt/presentation.xml", "presentationml", "presentation", "presentation"),
    }[ext]
    ns = "http://schemas.openxmlformats.org/"
    return {
        "[Content_Types].xml": (f'<Types xmlns="{ns}package/2006/content-types">'
                                f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-'
                                f'officedocument.{vocab}.{kind}.main+xml"/></Types>'),
        "_rels/.rels": (f'<Relationships xmlns="{ns}package/2006/relationships">'
                        f'<Relationship Type="{ns}officeDocument/2006/relationships/officeDocument"'
                        f' Target="/{name}" Id="rId1"/></Relationships>'),
        name: f'<{root} xmlns="{ns}{vocab}/2006/main"/>',
    }


def compound(stream):
    data = bytearray(11 * 512)
    data[:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<4H", data, 26, 3, 0xfffe, 9, 6)
    struct.pack_into("<II", data, 44, 1, 1)
    struct.pack_into("<I", data, 56, 4096)
    struct.pack_into("<10i", data, 512, -3, -2, 3, 4, 5, 6, 7, 8, 9, -2)
    for pos, name, kind in ((1024, "Root Entry", 5), (1152, stream, 2)):
        encoded = name.encode("utf-16-le")
        data[pos:pos + len(encoded)] = encoded
        struct.pack_into("<HB", data, pos + 64, len(encoded) + 2, kind)
    struct.pack_into("<IQ", data, 1152 + 116, 2, 4096)
    return bytes(data)


class SupplementValidationTests(unittest.TestCase):
    def rejected(self, data, ext, **kwargs):
        with self.assertRaises(net.Failure) as error:
            validate(data, "PRIVATE." + ext, **kwargs)
        self.assertNotIn("PRIVATE", str(error.exception) + error.exception.code)

    def test_size_type_and_name(self):
        self.assertEqual(validate(b"abc", "a.TXT", "text/plain; charset=utf-8", 3), "txt")
        for size in (0, 2, 4, 3.0, "3"):
            self.rejected(b"abc", "txt", expected_bytes=size)
        with patch.object(net, "MAX_FILE", 2):
            self.rejected(b"abc", "txt")
        self.rejected(b"abc", "txt", mime="text/html;PRIVATE")
        for ext in ("exe", "cmd", "vbs", "docm", "html", "", "txt;echo"):
            self.rejected(b"abc", ext)

    def test_error_pages_and_empty_responses(self):
        for ext in SUPPORTED:
            with self.subTest(ext=ext):
                self.rejected(b"", ext)
                self.rejected(b"\xef\xbb\xbf <!doctype html><html>PRIVATE</html>", ext, mime="application/octet-stream")
        for data in (b"\x00PRIVATE", b" \n\t ", b"Access Denied: PRIVATE", b"429 Too Many Requests",
                     b'{"error": "PRIVATE"}', b"\n<article>PRIVATE</article>", b"%PDF-1.7 PRIVATE",
                     "<HTML>PRIVATE</HTML>".encode("utf-16"), b"a\n" * 5000 + b"<script>PRIVATE</script>"):
            self.rejected(data, "txt")

    def test_tables(self):
        self.assertEqual(validate('name,value\n"a,b",2\n'.encode("utf-8-sig"), "a.csv", "text/csv"), "csv")
        self.assertEqual(validate("列一\t列二\r\n1\t2".encode("utf-16"), "a.tsv", "text/plain"), "tsv")
        for data in (b"a,b", b"a,b\n1", b"a,b\n1,2,3", b'a,b\n1,"2', b"a,b\n1,<html>PRIVATE"):
            self.rejected(data, "csv")

    def test_publisher_office_mime_families_still_require_valid_matching_packages(self):
        for ext, family, other in (("docx", "word", "excel"), ("xlsx", "excel", "word")):
            data = package(office_parts(ext))
            self.assertEqual(validate(data, "a." + ext, "application/" + family), ext)
            self.rejected(data, ext, mime="application/" + other)
            self.rejected(b"<html>Forbidden</html>", ext, mime="application/" + family)

    def test_ooxml_parts_and_types(self):
        for ext in ("docx", "xlsx", "pptx"):
            parts = office_parts(ext)
            data = package(parts)
            self.assertEqual(validate(data, "a." + ext, "application/zip"), ext)
            self.rejected(data, "xlsx" if ext != "xlsx" else "docx")
            self.rejected(data, ext, mime="application/pdf")
            for key in parts:
                self.rejected(package({k: v for k, v in parts.items() if k != key}), ext)
                self.rejected(package({**parts, key: "<html>PRIVATE</html>"}), ext)
                self.rejected(package({**parts, key: "<!DOCTYPE x>" + parts[key]}), ext)
        self.rejected(package({**parts, "ppt/vbaProject.bin": b"x"}), "pptx")
        parts["_rels/.rels"] = parts["_rels/.rels"].replace("Target=", 'TargetMode="External" Target=')
        self.rejected(package(parts), "pptx")

    def test_legacy_directories(self):
        for ext, stream in (("doc", "WordDocument"), ("xls", "Workbook"), ("ppt", "PowerPoint Document")):
            data = compound(stream)
            self.assertEqual(validate(data, "a." + ext), ext)
            self.rejected(data, "ppt" if ext != "ppt" else "doc")
            self.rejected(data[:1536], ext)
        self.rejected(compound("EncryptedPackage"), "doc")

    def test_archive_integrity_and_budget(self):
        data = package({"tables/test.txt": b"PRIVATE"}, zipfile.ZIP_STORED)
        self.assertEqual(validate(data, "a.zip"), "zip")
        self.rejected(data, "docx")
        self.rejected(data[:-1], "zip")
        self.rejected(b"<html>" + data, "zip")
        self.rejected(data.replace(b"PRIVATE", b"DAMAGED"), "zip")
        self.rejected(package({"x": b"a" * 1000000}), "zip")
        # ZipFile.writestr normalizes backslashes on Windows. Mutate the bytes instead.
        self.rejected(package({"a/b": b"x"}).replace(b"a/b", b"a\\b"), "zip")
        for path in ("../x", "C:/foo", "a/../x", "/x"):
            self.rejected(package({path: b"x"}), "zip")
        self.rejected(package({"a.txt": b"x", "A.txt": b"y"}), "zip")

    def test_forged_uncompressed_size(self):
        data = bytearray(package({"x": b"X" * 1000000}))
        for offset in (14, data.index(b"PK\x01\x02") + 16):
            struct.pack_into("<I", data, offset, zlib.crc32(b"X"))
            struct.pack_into("<I", data, offset + 8, 1)
        self.rejected(bytes(data), "zip")

    def test_pdf_cross_reference(self):
        body = b"%PDF-1.7\n1 0 obj<</Type/Catalog>>endobj\n"
        data = body + b"xref\n0 2\n0000000000 65535 f \n0000000009 00000 n \ntrailer <</Root 1 0 R/Size 2>>\n"
        data += b"startxref\n%d\n%%%%EOF" % len(body)
        self.assertEqual(validate(data, "a.pdf"), "pdf")
        self.rejected(data[:-1], "pdf")
        self.rejected(data.replace(b"xref", b"misc", 1), "pdf")
        self.rejected(b"%PDF-1.7\n<html>PRIVATE</html>\n%%EOF", "pdf")

    def test_image_structure(self):
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
        for ext, data in (("gif", gif), ("png", png)):
            self.assertEqual(validate(data, "a." + ext), ext)
            self.rejected(data[:-1], ext)
        self.rejected(png, "jpg")
        self.rejected(png.replace(b"IDAT", b"DEAD"), "png")
        self.rejected(b"\xff\xd8garbage\xff\xd9", "jpeg")
        self.rejected(b"II*\0garbage", "tif")
        self.rejected(b"II*\0\x08" + bytes(9), "tiff")  # IFD without dimensions

    def test_media_framing(self):
        def box(tag, value):
            return struct.pack(">I4s", 8 + len(value), tag) + value

        data = box(b"ftyp", b"isom" + bytes(4)) + box(b"moov", box(b"mvhd", bytes(100))) + box(b"mdat", b"x")
        self.assertEqual(validate(data, "sample.mp4"), "mp4")
        self.assertEqual(validate(data.replace(b"isom", b"qt  "), "sample.mov"), "mov")
        self.rejected(data, "mov")
        self.rejected(data[:-1], "mp4")
        wav = struct.pack("<4sI8sIHHIIHH4sIh", b"RIFF", 38, b"WAVEfmt ", 16, 1, 1, 8000, 16000, 2, 16, b"data", 2, 0)
        self.assertEqual(validate(wav, "a.wav"), "wav")
        self.rejected(wav, "avi")
        self.rejected(wav.replace(b"fmt ", b"junk"), "wav")
        frame = b"AVI LIST" + struct.pack("<I", 12) + b"hdrlavih" + bytes(4)
        frame += b"LIST" + struct.pack("<I", 12) + b"movi00db" + bytes(4)
        avi = b"RIFF" + struct.pack("<I", len(frame)) + frame
        self.assertEqual(validate(avi, "test.avi"), "avi")
        self.rejected(avi.replace(b"hdrl", b"junk"), "avi")


if __name__ == "__main__":
    unittest.main()
