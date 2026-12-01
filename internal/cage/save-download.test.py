import errno
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import sys
import unittest
from unittest import mock
import zipfile

sys.dont_write_bytecode = True

spec = importlib.util.spec_from_file_location('save_download', Path(__file__).with_name('save-download.py'))
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


class DownloadSaveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='cage-download-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.write_bytes(b'complete download\x00data')
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()

    def copy(self, name='report.txt'):
        fd = os.open(self.source, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            return helper.copy_to_workspace(fd, self.source.stat().st_size, str(self.workspace), name)
        finally:
            os.close(fd)

    def test_atomic_publish_does_not_overwrite_existing_file_or_symlink(self):
        destination = self.workspace / 'Downloads'
        destination.mkdir()
        (destination / 'report.txt').write_text('original')
        (destination / 'report (1).txt').symlink_to(self.source)
        result = self.copy()
        self.assertEqual(Path(result['path']).name, 'report (2).txt')
        self.assertEqual(Path(result['path']).read_bytes(), self.source.read_bytes())
        self.assertEqual((destination / 'report.txt').read_text(), 'original')
        self.assertTrue((destination / 'report (1).txt').is_symlink())
        self.assertFalse(list(destination.glob('.cage-download-*')))

    def test_write_failure_keeps_source_and_publishes_no_partial_file(self):
        with mock.patch.object(helper.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(OSError):
                self.copy()
        self.assertTrue(self.source.exists())
        self.assertEqual(list((self.workspace / 'Downloads').iterdir()), [])
        result = self.copy()
        self.assertEqual(Path(result['path']).read_bytes(), self.source.read_bytes())

    def test_symlink_download_directory_is_refused(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (self.workspace / 'Downloads').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.copy()
        self.assertEqual(list(outside.iterdir()), [])

    def test_cleanup_does_not_delete_replaced_source(self):
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, directory)
        original = self.source.stat()
        self.source.rename(self.root / 'original')
        self.source.write_text('replacement')
        self.assertFalse(helper.remove_source_if_unchanged(directory, 'source', original))
        self.assertEqual(self.source.read_text(), 'replacement')
        current = self.source.stat()
        self.assertTrue(helper.remove_source_if_unchanged(directory, 'source', current))
        self.assertFalse(self.source.exists())

    def test_only_fixed_guid_and_leaf_names_are_accepted(self):
        valid = '01234567-89ab-cdef-0123-456789abcdef'
        helper.checked_download(valid, '中文文件.txt')
        for name in ('../outside', '/absolute', '.', '..', 'bad\0name'):
            with self.assertRaises(ValueError):
                helper.checked_download(valid, name)
        with self.assertRaises(ValueError):
            helper.checked_download('../outside', 'report.txt')

    def test_cleanup_keeps_source_modified_after_copy(self):
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, directory)
        original = self.source.stat()
        with self.source.open('ab') as changed:
            changed.write(b'new bytes')
        self.assertFalse(helper.remove_source_if_unchanged(directory, 'source', original))
        self.assertTrue(self.source.read_bytes().endswith(b'new bytes'))

    def test_growing_source_during_copy_is_refused_without_publishing(self):
        fd = os.open(self.source, os.O_RDONLY | os.O_NOFOLLOW)
        self.addCleanup(os.close, fd)
        initial_size = self.source.stat().st_size
        real_read = helper.os.read
        appended = False

        def growing_read(read_fd, count):
            nonlocal appended
            data = real_read(read_fd, count)
            if not appended and read_fd == fd:
                appended = True
                with self.source.open('ab') as writer:
                    writer.write(b'more-video-frames')
            return data

        with mock.patch.object(helper.os, 'read', side_effect=growing_read):
            with self.assertRaises(OSError):
                helper.copy_to_workspace(fd, initial_size, str(self.workspace), 'video.mp4')
        self.assertEqual(list((self.workspace / 'Downloads').iterdir()), [])

    def _make_zip(self, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            for entry_name, content, compress in entries:
                zf.writestr(zipfile.ZipInfo(entry_name), content, compress_type=compress)
        return buf.getvalue()

    def test_extensionless_downloads_infer_extension_from_magic_bytes(self):
        cases = [
            ('clock_neon_ink_banana', b'\x89PNG\r\n\x1a\n' + b'\x00' * 16, 'clock_neon_ink_banana.png'),
            ('pixel cutted Gemini_Generated_Image_pmgu7f', b'RIFF\x24\x00\x00\x00WEBPVP8 ' + b'\x00' * 8, 'pixel cutted Gemini_Generated_Image_pmgu7f.webp'),
            ('photo', b'\xff\xd8\xff\xe0\x00\x10JFIF', 'photo.jpg'),
            ('anim', b'GIF89a\x01\x00\x01\x00', 'anim.gif'),
            ('avif_from_mif1', b'\x00\x00\x00\x1cftypmif1\x00\x00\x00\x00mif1avif', 'avif_from_mif1.avif'),
            ('heic_photo', b'\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1', 'heic_photo.heic'),
            ('paper', b'%PDF-1.7\n%\xe2\xe3\xcf\xd3\n', 'paper.pdf'),
            ('melody', b'MThd\x00\x00\x00\x06\x00\x01\x00\x01\x00\x60', 'melody.mid'),
            ('vector', b'<?xml version="1.0" encoding="UTF-8"?>\n<!-- export -->\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg>', 'vector.svg'),
            ('clip', b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp41', 'clip.mp4'),
            ('model_v1.2', b'\x89PNG\r\n\x1a\n' + b'\x00' * 8, 'model_v1.2.png'),
            ('2026.12.01 render', b'\x89PNG\r\n\x1a\n' + b'\x00' * 8, '2026.12.01 render.png'),
            ('trailing_dot.', b'\x89PNG\r\n\x1a\n' + b'\x00' * 8, 'trailing_dot.png'),
        ]
        for raw_name, payload, expected in cases:
            with self.subTest(raw_name=raw_name):
                self.source.write_bytes(payload)
                result = self.copy(raw_name)
                self.assertEqual(result['name'], expected)
                self.assertEqual(Path(result['path']).name, expected)
                self.assertEqual(Path(result['path']).read_bytes(), payload)

    def test_zip_container_distinguishes_ooxml_epub_and_plain_zip(self):
        cases = [
            ('doc_export', self._make_zip([('[Content_Types].xml', b'<Types/>', zipfile.ZIP_DEFLATED), ('word/document.xml', b'<w/>', zipfile.ZIP_DEFLATED)]), 'doc_export.docx'),
            ('sheet_export', self._make_zip([('[Content_Types].xml', b'<Types/>', zipfile.ZIP_DEFLATED), ('xl/workbook.xml', b'<x/>', zipfile.ZIP_DEFLATED)]), 'sheet_export.xlsx'),
            ('slides_export', self._make_zip([('[Content_Types].xml', b'<Types/>', zipfile.ZIP_DEFLATED), ('ppt/presentation.xml', b'<p/>', zipfile.ZIP_DEFLATED)]), 'slides_export.pptx'),
            ('book_export', self._make_zip([('mimetype', b'application/epub+zip', zipfile.ZIP_STORED), ('META-INF/container.xml', b'<c/>', zipfile.ZIP_DEFLATED)]), 'book_export.epub'),
            ('bundle_export', self._make_zip([('readme.txt', b'hello', zipfile.ZIP_DEFLATED)]), 'bundle_export.zip'),
        ]
        for raw_name, payload, expected in cases:
            with self.subTest(raw_name=raw_name):
                self.source.write_bytes(payload)
                result = self.copy(raw_name)
                self.assertEqual(result['name'], expected)
                self.assertEqual(Path(result['path']).name, expected)

    def test_existing_extension_and_plain_text_or_executables_are_not_modified(self):
        # Existing extension is preserved verbatim even if bytes differ.
        self.source.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 8)
        self.assertEqual(self.copy('already.webp')['name'], 'already.webp')
        self.assertEqual(self.copy('weights.safetensors')['name'], 'weights.safetensors')
        self.assertEqual(self.copy('archive.7z')['name'], 'archive.7z')

        # Plain text, HTML containing inline SVG, and executable binaries never
        # gain an inferred extension.
        unchanged = [
            ('Makefile', b'all:\n\techo hi\n'),
            ('page_with_svg', b'<!DOCTYPE html><html><body><svg></svg></body></html>'),
            ('script_no_ext', b'#!/bin/sh\necho hi\n'),
            ('pe_binary', b'MZ\x90\x00' + b'\x00' * 32),
            ('elf_binary', b'\x7fELF\x02\x01\x01\x00' + b'\x00' * 16),
            ('empty_file', b''),
        ]
        for raw_name, payload in unchanged:
            with self.subTest(raw_name=raw_name):
                self.source.write_bytes(payload)
                result = self.copy(raw_name)
                self.assertEqual(result['name'], raw_name)

    def test_inferred_extension_deduplicates_and_caps_long_utf8_names(self):
        payload = b'\x89PNG\r\n\x1a\n' + b'\x00' * 8
        self.source.write_bytes(payload)
        first = self.copy('Gemini_Image')
        second = self.copy('Gemini_Image')
        self.assertEqual(first['name'], 'Gemini_Image.png')
        self.assertEqual(second['name'], 'Gemini_Image (1).png')

        long_name = '图' * 85  # 255 UTF-8 bytes
        third = self.copy(long_name)
        self.assertTrue(third['name'].endswith('.png'))
        self.assertLessEqual(len(third['name'].encode('utf-8')), 255)
        self.assertEqual(Path(third['path']).read_bytes(), payload)


if __name__ == '__main__':
    unittest.main()
