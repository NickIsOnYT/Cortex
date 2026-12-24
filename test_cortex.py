"""Tests for Cortex's core file-corruption logic."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cortex


class ParseHexTests(unittest.TestCase):
    def test_accepts_plain_hex_and_0x_prefix(self) -> None:
        self.assertEqual(cortex.parse_hex("0"), 0)
        self.assertEqual(cortex.parse_hex("1f"), 0x1F)
        self.assertEqual(cortex.parse_hex("0x1F"), 0x1F)
        self.assertEqual(cortex.parse_hex("  0Xdead_BEEF  "), 0xDEADBEEF)
        self.assertEqual(cortex.parse_hex("0000FF"), 0xFF)

    def test_rejects_invalid_values(self) -> None:
        for text in ("", "   ", "0x", "0x_", "xyz", "-1", "+1", "0xGG", "1 2", "12.5"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    cortex.parse_hex(text)


class ValidateRangesTests(unittest.TestCase):
    def test_accepts_boundary_values(self) -> None:
        cortex.validate_ranges(1, 0, 0, 0x00, 0xFF)
        cortex.validate_ranges(0x100, 0x10, 0xFF, 0x41, 0x41)

    def test_rejects_bad_offsets(self) -> None:
        cases = [
            ((0, 0, 0, 0x00, 0xFF), "file"),
            ((10, 5, 4, 0x00, 0xFF), "end"),
            ((10, 10, 10, 0x00, 0xFF), "start"),
            ((10, 0, 10, 0x00, 0xFF), "end"),
            ((10, -1, 0, 0x00, 0xFF), "start"),
        ]
        for args, field in cases:
            with self.subTest(args=args):
                with self.assertRaises(cortex.RangeError) as caught:
                    cortex.validate_ranges(*args)
                self.assertEqual(caught.exception.field, field)

    def test_rejects_bad_value_ranges(self) -> None:
        cases = [
            ((10, 0, 9, -1, 0xFF), "min_value"),
            ((10, 0, 9, 0x00, 0x100), "max_value"),
            ((10, 0, 9, 0x50, 0x4F), "min_value"),
            ((10, 0, 9, 0x100, 0x100), "min_value"),
            ((10, 0, 9, 0x00, -1), "max_value"),
        ]
        for args, field in cases:
            with self.subTest(args=args):
                with self.assertRaises(cortex.RangeError) as caught:
                    cortex.validate_ranges(*args)
                self.assertEqual(caught.exception.field, field)


class CorruptFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.dir = Path(self._temp_dir.name)
        self.path = self.dir / "sample.bin"

    def _write(self, data: bytes) -> None:
        self.path.write_bytes(data)

    def test_corrupts_only_the_selected_range(self) -> None:
        original = bytes(range(256)) * 4
        self._write(original)

        with mock.patch.object(cortex, "CHUNK_SIZE", 7):
            result = cortex.corrupt_file(self.path, 0x20, 0x120, backup=False)

        changed = self.path.read_bytes()
        self.assertEqual(result.bytes_changed, 0x101)
        self.assertIsNone(result.backup_path)
        self.assertEqual(len(changed), len(original))
        self.assertEqual(changed[:0x20], original[:0x20])
        self.assertEqual(changed[0x121:], original[0x121:])
        self.assertNotEqual(changed[0x20:0x121], original[0x20:0x121])

    def test_full_byte_range_stays_in_bounds(self) -> None:
        self._write(b"\x00" * 1024)
        with mock.patch.object(cortex, "CHUNK_SIZE", 100):
            cortex.corrupt_file(self.path, 0, 1023, 0x00, 0xFF, backup=False)

        data = self.path.read_bytes()
        self.assertEqual(len(data), 1024)
        self.assertGreater(len(set(data)), 100)

    def test_partial_value_range_is_respected(self) -> None:
        original = b"\xAA" * 4096
        self._write(original)

        with mock.patch.object(cortex, "CHUNK_SIZE", 333):
            cortex.corrupt_file(self.path, 100, 4000, 0x41, 0x43, backup=False)

        data = self.path.read_bytes()
        self.assertEqual(data[:100], original[:100])
        self.assertEqual(data[4001:], original[4001:])
        overwritten = data[100:4001]
        self.assertEqual(set(overwritten), {0x41, 0x42, 0x43})

    def test_single_value_fills_the_range(self) -> None:
        self._write(b"\x00" * 32)
        cortex.corrupt_file(self.path, 4, 20, 0x7E, 0x7E, backup=False)
        self.assertEqual(self.path.read_bytes(), b"\x00" * 4 + b"\x7E" * 17 + b"\x00" * 11)

    def test_whole_file_with_default_value_range(self) -> None:
        self._write(b"\x00" * 64)
        result = cortex.corrupt_file(self.path, 0, 63, backup=False)
        self.assertEqual(result.bytes_changed, 64)
        self.assertEqual(len(self.path.read_bytes()), 64)

    def test_backup_is_created_and_previous_backup_is_preserved(self) -> None:
        original = b"original content"
        self._write(original)

        first = cortex.corrupt_file(self.path, 0, 3, 0x41, 0x41, backup=True)
        self.assertEqual(first.backup_path, self.dir / "sample.bin.bak")
        self.assertEqual(first.backup_path.read_bytes(), original)
        after_first = self.path.read_bytes()

        second = cortex.corrupt_file(self.path, 0, 3, 0x42, 0x42, backup=True)
        self.assertEqual(second.backup_path, self.dir / "sample.bin.bak.1")
        self.assertEqual(second.backup_path.read_bytes(), after_first)
        self.assertEqual(first.backup_path.read_bytes(), original)
        self.assertTrue(self.path.read_bytes().startswith(b"BBBB"))

    def test_backup_copies_metadata(self) -> None:
        self._write(b"metadata")
        fixed_time = 1_700_000_000
        os.utime(self.path, (fixed_time, fixed_time))

        result = cortex.corrupt_file(self.path, 0, 0, backup=True)
        assert result.backup_path is not None
        self.assertEqual(int(result.backup_path.stat().st_mtime), fixed_time)

    def test_validation_failure_leaves_file_and_disk_untouched(self) -> None:
        original = b"do not touch"
        self._write(original)

        with self.assertRaises(cortex.RangeError):
            cortex.corrupt_file(self.path, 0, 999, backup=True)

        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.dir.iterdir()), [self.path])

    def test_empty_file_is_rejected(self) -> None:
        self._write(b"")
        with self.assertRaises(cortex.RangeError):
            cortex.corrupt_file(self.path, 0, 0, backup=True)
        self.assertEqual(list(self.dir.iterdir()), [self.path])

    def test_missing_file_is_rejected(self) -> None:
        with self.assertRaises(FileNotFoundError):
            cortex.corrupt_file(self.dir / "missing.bin", 0, 0, backup=True)

    def test_directory_is_rejected(self) -> None:
        with self.assertRaises(IsADirectoryError):
            cortex.corrupt_file(self.dir, 0, 0, backup=True)


if __name__ == "__main__":
    unittest.main()
