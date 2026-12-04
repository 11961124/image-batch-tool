import tempfile
import unittest
from pathlib import Path

from PIL import Image

from engine import Options, run, target_size, validate_options


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.output = self.root / "output"
        self.source.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_size_modes_keep_ratio(self):
        base = Options(self.source, output=self.output)
        self.assertEqual(target_size((1200, 800), base), (1200, 800))
        self.assertEqual(target_size((1200, 800), Options(self.source, output=self.output, size_mode="longest", longest=600)), (600, 400))
        self.assertEqual(target_size((1200, 800), Options(self.source, output=self.output, size_mode="percent", percent=50)), (600, 400))
        self.assertEqual(target_size((1200, 800), Options(self.source, output=self.output, size_mode="dimensions", width=600)), (600, 400))

    def test_skip_copy_without_report_file(self):
        original = self.source / "tiny.jpg"
        Image.new("RGB", (20, 10), "red").save(original)
        rows, _ = run(Options(self.source, output=self.output))
        self.assertEqual(rows[0]["status"], "跳过")
        self.assertEqual((self.output / "tiny.jpg").read_bytes(), original.read_bytes())
        self.assertEqual([path.name for path in self.output.iterdir()], ["tiny.jpg"])

    def test_transparent_png_never_converts(self):
        image = Image.new("RGBA", (160, 160), (255, 0, 0, 0))
        image.putpixel((0, 0), (255, 0, 0, 255))
        path = self.source / "alpha.png"
        image.save(path)
        rows, _ = run(Options(self.source, output=self.output, target_bytes=100,
                                  allow_png_to_jpg=True, allow_quantize=False))
        self.assertEqual(rows[0]["status"], "失败")
        self.assertFalse((self.output / "alpha.jpg").exists())

    def test_jpeg_target_and_dimensions(self):
        image = Image.effect_noise((500, 300), 80).convert("RGB")
        image.save(self.source / "large.jpg", quality=95)
        rows, _ = run(Options(self.source, output=self.output, target_bytes=20_000,
                                  size_mode="dimensions", width=200, height=200, fit="pad"))
        self.assertEqual(rows[0]["status"], "成功")
        dest = self.output / "large.jpg"
        self.assertLessEqual(dest.stat().st_size, 20_000)
        self.assertFalse(list(self.output.rglob("*.csv")))
        with Image.open(dest) as result:
            self.assertEqual(result.size, (200, 200))

    def test_overwrite_creates_backup(self):
        path = self.source / "large.jpg"
        Image.effect_noise((400, 400), 80).convert("RGB").save(path, quality=95)
        before = path.read_bytes()
        rows, backup = run(Options(self.source, overwrite=True, target_bytes=15_000))
        self.assertEqual(rows[0]["status"], "成功")
        self.assertIsNotNone(backup)
        self.assertEqual(backup.parent, self.root)
        self.assertTrue(backup.name.startswith("source_备份_"))
        self.assertEqual((backup / "large.jpg").read_bytes(), before)
        self.assertLessEqual(path.stat().st_size, 15_000)
        self.assertFalse(list(self.root.rglob("*.csv")))

    def test_existing_output_protected(self):
        Image.new("RGB", (10, 10)).save(self.source / "a.jpg")
        self.output.mkdir()
        (self.output / "a.jpg").write_bytes(b"keep")
        rows, _ = run(Options(self.source, output=self.output))
        self.assertEqual(rows[0]["status"], "成功")
        self.assertEqual((self.output / "a.jpg").read_bytes(), b"keep")
        self.assertTrue((self.output / "a修改.jpg").exists())

    def test_exif_orientation_is_applied(self):
        path = self.source / "rotated.jpg"
        image = Image.new("RGB", (30, 10), "blue")
        exif = Image.Exif()
        exif[274] = 6
        image.save(path, exif=exif)
        rows, _ = run(Options(self.source, output=self.output))
        self.assertEqual(rows[0]["status"], "成功")
        with Image.open(self.output / "rotated.jpg") as result:
            self.assertEqual(result.size, (10, 30))
            self.assertEqual(result.getexif().get(274, 1), 1)

    def test_lossless_mode_rejects_jpeg_reencode(self):
        path = self.source / "large.jpg"
        Image.effect_noise((400, 400), 80).convert("RGB").save(path, quality=95)
        original = path.read_bytes()
        rows, _ = run(Options(self.source, output=self.output, target_bytes=1000, quality_priority=False))
        self.assertEqual(rows[0]["status"], "失败")
        self.assertEqual(path.read_bytes(), original)

    def test_opaque_png_can_convert(self):
        path = self.source / "photo.png"
        Image.effect_noise((300, 300), 80).convert("RGB").save(path)
        rows, _ = run(Options(self.source, output=self.output, target_bytes=25_000,
                                  allow_png_to_jpg=True))
        self.assertEqual(rows[0]["status"], "成功")
        with Image.open(self.output / "photo.jpg") as result:
            self.assertEqual(result.format, "JPEG")
        self.assertFalse((self.output / "photo.png").exists())

    def test_force_jpg_even_when_png_is_below_limit(self):
        Image.new("RGB", (40, 20), "blue").save(self.source / "small.png")
        rows, _ = run(Options(self.source, output=self.output, output_format="JPEG"))
        self.assertEqual(rows[0]["status"], "成功")
        self.assertEqual(rows[0]["output_format"], "JPEG")
        with Image.open(self.output / "small.jpg") as result:
            self.assertEqual((result.format, result.size), ("JPEG", (40, 20)))

    def test_force_png_from_jpg(self):
        Image.new("RGB", (40, 20), "green").save(self.source / "small.jpg")
        rows, _ = run(Options(self.source, output=self.output, output_format="PNG", quality_priority=False))
        self.assertEqual(rows[0]["status"], "成功")
        with Image.open(self.output / "small.png") as result:
            self.assertEqual((result.format, result.size), ("PNG", (40, 20)))

    def test_force_jpg_rejects_transparency(self):
        Image.new("RGBA", (20, 20), (0, 0, 0, 0)).save(self.source / "transparent.png")
        rows, _ = run(Options(self.source, output=self.output, output_format="JPEG"))
        self.assertEqual(rows[0]["status"], "失败")
        self.assertIn("透明", rows[0]["reason"])
        self.assertFalse((self.output / "transparent.jpg").exists())

    def test_force_jpg_renames_jpeg_without_reencoding(self):
        path = self.source / "small.jpeg"
        Image.new("RGB", (20, 10), "red").save(path)
        rows, _ = run(Options(self.source, output=self.output, output_format="JPEG"))
        self.assertEqual(rows[0]["status"], "成功")
        self.assertEqual((self.output / "small.jpg").read_bytes(), path.read_bytes())

    def test_forced_format_collision_does_not_overwrite(self):
        Image.new("RGB", (20, 10), "red").save(self.source / "same.jpg")
        Image.new("RGB", (20, 10), "blue").save(self.source / "same.png")
        rows, _ = run(Options(self.source, output=self.output, output_format="PNG"))
        self.assertEqual([row["status"] for row in rows], ["成功", "成功"])
        with Image.open(self.output / "same.png") as result:
            self.assertGreater(result.getpixel((0, 0))[0], 200)
        with Image.open(self.output / "same修改.png") as result:
            self.assertGreater(result.getpixel((0, 0))[2], 200)

    def test_forced_format_requires_new_folder(self):
        with self.assertRaisesRegex(ValueError, "指定文件夹"):
            validate_options(Options(self.source, overwrite=True, output_format="PNG"))

    def test_selected_single_file_only(self):
        chosen = self.source / "chosen.jpg"
        other = self.source / "other.jpg"
        Image.new("RGB", (20, 10), "red").save(chosen)
        Image.new("RGB", (20, 10), "blue").save(other)
        rows, _ = run(Options(self.source, output=self.output, selected_files=(chosen,)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], str(chosen))
        self.assertTrue((self.output / "chosen.jpg").exists())
        self.assertFalse((self.output / "other.jpg").exists())

    def test_selected_multiple_files(self):
        chosen = []
        for name in ("one.png", "two.jpg"):
            path = self.source / name
            Image.new("RGB", (20, 10), "red").save(path)
            chosen.append(path)
        Image.new("RGB", (20, 10), "blue").save(self.source / "not_selected.jpg")
        rows, _ = run(Options(self.source, output=self.output, selected_files=tuple(chosen)))
        self.assertEqual(len(rows), 2)
        self.assertTrue((self.output / "one.png").exists())
        self.assertTrue((self.output / "two.jpg").exists())
        self.assertFalse((self.output / "not_selected.jpg").exists())

    def test_selected_png_to_jpg_in_same_folder(self):
        path = self.source / "desktop.png"
        Image.new("RGB", (30, 20), "blue").save(path)
        original = path.read_bytes()
        rows, _ = run(Options(self.source, output=self.source, output_format="JPEG", selected_files=(path,)))
        self.assertEqual(rows[0]["status"], "成功")
        self.assertEqual(rows[0]["output"], str(self.source / "desktop.jpg"))
        self.assertEqual(path.read_bytes(), original)
        with Image.open(self.source / "desktop.jpg") as image:
            self.assertEqual(image.format, "JPEG")

    def test_selected_compliant_file_in_same_folder_is_skipped(self):
        path = self.source / "ready.png"
        Image.new("RGB", (30, 20), "blue").save(path)
        original = path.read_bytes()
        rows, backup = run(Options(self.source, output=self.source, selected_files=(path,)))
        self.assertEqual(rows[0]["status"], "跳过")
        self.assertIsNone(backup)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual([item.name for item in self.source.iterdir()], ["ready.png"])

    def test_same_folder_conflict_adds_suffix_and_number(self):
        path = self.source / "desktop.png"
        Image.new("RGB", (30, 20), "blue").save(path)
        for name in ("desktop.jpg", "desktop修改.jpg"):
            (self.source / name).write_bytes(b"keep")
        rows, _ = run(Options(self.source, output=self.source, output_format="JPEG", selected_files=(path,)))
        self.assertEqual(rows[0]["status"], "成功")
        self.assertEqual(rows[0]["output"], str(self.source / "desktop修改2.jpg"))
        self.assertEqual((self.source / "desktop.jpg").read_bytes(), b"keep")
        self.assertEqual((self.source / "desktop修改.jpg").read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
