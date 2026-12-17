import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Photo processing requires Pillow")
class IntakePhotoTests(unittest.TestCase):
    def setUp(self):
        from archive_research import intake_photo

        self.intake = intake_photo

    def photo(self, format="PNG", **options):
        from PIL import Image

        with Image.new("RGB", (18, 12), "white") as image, io.BytesIO() as stream:
            image.save(stream, format, **options)
            return stream.getvalue()

    def test_jpeg_is_oriented_and_hashes_original_bytes(self):
        from PIL import Image

        exif = Image.Exif()
        exif[274] = 6
        raw = self.photo("JPEG", exif=exif)
        vector = [0.0] * 383 + [1.0]
        with (patch.object(self.intake, "read_ocr", return_value="Lesung"),
              patch.object(self.intake, "encode_images", return_value=[vector])):
            result = self.intake.process_photo(raw, Path("/runner.zip"))
        self.assertEqual(result, {"ocr": "Lesung", "vector": vector, "width": 12,
                                  "height": 18, "sha256": hashlib.sha256(raw).hexdigest()})

    def test_rejects_non_photo_truncated_and_multiframe_inputs(self):
        from PIL import Image

        with Image.new("RGB", (18, 12), "black") as second:
            animated = self.photo(save_all=True, append_images=[second])
        for raw in (b"invalid", self.photo("GIF"), self.photo("JPEG")[:-10],
                    self.photo()[:48], animated):
            with self.subTest(length=len(raw)), self.assertRaises((OSError, ValueError, SyntaxError)):
                self.intake.decode_photo(raw)

    def test_applies_byte_and_pixel_limits(self):
        raw = self.photo()
        for limit, value in (("MAX_BYTES", len(raw) - 1), ("MAX_PIXELS", 215)):
            with self.subTest(limit=limit), patch.object(self.intake, limit, value):
                with self.assertRaises(ValueError):
                    self.intake.decode_photo(raw)

    def test_transparent_pixels_are_white_in_ocr_and_embedding_input(self):
        from PIL import Image

        for mode, color in [('RGBA', (1, 2, 3, 0)), ('LA', (0, 0)), ('P', 0)]:
            with Image.new(mode, (18, 12), color) as image, io.BytesIO() as data:
                image.save(data, format='PNG', **({'transparency': 0} if mode == 'P' else {}))
                with self.intake.decode_photo(data.getvalue()) as actual:
                    self.assertEqual(actual.getpixel((0, 0)), (255, 255, 255))

    def test_ocr_and_embedding_fail_independently(self):
        raw = self.photo()
        vector = [0.0] * 383 + [1.0]
        for ocr, embedding, expected in (
            ("Lesung", OSError("no runner"), ("Lesung", None)),
            (subprocess.TimeoutExpired("tesseract", 20), [vector], (None, vector)),
        ):
            with (patch.object(self.intake, "read_ocr", side_effect=[ocr]),
                  patch.object(self.intake, "encode_images", side_effect=[embedding])):
                result = self.intake.process_photo(raw, Path("/runner.zip"))
            self.assertEqual((result["ocr"], result["vector"]), expected)
