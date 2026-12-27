"""Exercise the optional installer without contacting font providers."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from scripts import fonts


class FontInstallTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.public = self.root / "public" / "fonts"
        self.public.mkdir(parents=True)
        (self.root / "src").mkdir()
        self.copy = self.root / "src" / "界面.tsx"
        self.copy.write_text("番", encoding="utf-8")

        # Build a tiny font in memory with no external or licensed font data.
        builder = FontBuilder(1000, isTTF=True)
        glyphs = [".notdef", "one", "two"]
        builder.setupGlyphOrder(glyphs)
        builder.setupCharacterMap({ord("番"): "one", ord("茄"): "two"})
        builder.setupGlyf({name: TTGlyphPen(None).glyph() for name in glyphs})
        builder.setupHorizontalMetrics({name: (500, 0) for name in glyphs})
        builder.setupHorizontalHeader(ascent=800, descent=-200)
        builder.setupNameTable({"familyName": "Fixture", "styleName": "Regular"})
        builder.setupOS2()
        builder.setupPost()
        builder.save(self.root / "test.ttf")
        builder.font.flavor = "woff2"
        builder.save(self.root / "test.woff2")
        self.webfont = (self.root / "test.woff2").read_bytes()

    def provide(self, url, path):
        if url in fonts.DIRECT.values():
            path.write_bytes(self.webfont)
        elif url in fonts.SUBSETS.values():
            path.write_bytes((self.root / "test.ttf").read_bytes())
        else:
            filename = next(name for address, name in fonts.ARCHIVES.values() if address == url)
            with ZipFile(path, "w") as bundle:
                bundle.writestr("nested/" + filename, self.webfont)
                bundle.writestr("unrelated.woff2", b"unused")

    def install(self, source):
        with patch.object(fonts, "download", side_effect=source) as download, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            failed = fonts.install(self.root)
        return failed, download.call_count

    def test_repair_bad_download_then_refresh_subsets_only(self):
        (self.public / "Geist-Regular.woff2").write_bytes(b"<html>error</html>")
        self.assertEqual(self.install(self.provide), ([], 10))
        self.assertEqual(len(list(self.public.iterdir())), 10)
        self.assertTrue(all(fonts.valid_font(path) for path in self.public.iterdir()))
        chinese = self.public / "LXGWWenKai.subset.woff2"
        with TTFont(chinese) as font:
            self.assertEqual(set(font.getBestCmap()), {ord("番")})
        self.copy.write_text("番茄", encoding="utf-8")
        self.assertEqual(self.install(self.provide), ([], 4))
        with TTFont(chinese) as font:
            self.assertEqual(set(font.getBestCmap()), {ord("番"), ord("茄")})

    def test_failed_downloads_keep_existing_files_and_allow_other_sources(self):
        previous = self.public / "LXGWWenKai.subset.woff2"
        previous.write_bytes(self.webfont)

        def partial(url, path):
            if url == fonts.DIRECT["Geist-Regular.woff2"]:
                path.write_bytes(b"<html>not a font</html>")
            elif url == fonts.ARCHIVES["Satoshi-Variable.woff2"][0]:
                with ZipFile(path, "w") as bundle:
                    bundle.writestr("unrelated.woff2", self.webfont)
            elif url == fonts.SUBSETS[previous.name]:
                path.write_bytes(b"incomplete")
                raise OSError("interrupted")
            else:
                self.provide(url, path)

        failed, attempts = self.install(partial)
        self.assertEqual(attempts, 10)
        self.assertEqual(failed, ["Geist-Regular.woff2", "Satoshi-Variable.woff2", previous.name])
        self.assertEqual(previous.read_bytes(), self.webfont)
        self.assertEqual(len(list(self.public.iterdir())), 8)
        self.assertTrue(all(fonts.valid_font(path) for path in self.public.iterdir()))
