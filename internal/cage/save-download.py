#!/usr/bin/python3
"""Publish one completed browser download into the fixed shared workspace."""
import errno
import json
import os
import pwd
import re
import secrets
import stat
import sys
import zipfile

_SNIFF_LIMIT = 8192
_MAX_ZIP_ENTRIES = 10000
_EXTENSION_PATTERN = re.compile(r'^\.(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{1,16}$')
_BMP_DIB_SIZES = frozenset((12, 40, 52, 56, 108, 124))
_ODF_MIMETYPES = {
    b'application/epub+zip': '.epub',
    b'application/vnd.oasis.opendocument.text': '.odt',
    b'application/vnd.oasis.opendocument.spreadsheet': '.ods',
    b'application/vnd.oasis.opendocument.presentation': '.odp',
}


def checked_download(source_name, name):
    if not re.fullmatch(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', source_name):
        raise ValueError('下载标识无效')
    if not name or name != os.path.basename(name) or name in ('.', '..') or '\0' in name:
        raise ValueError('下载文件名无效')


def has_file_extension(name):
    """Report whether name already ends with a plausible file extension."""
    root, ext = os.path.splitext(name)
    return bool(root) and bool(_EXTENSION_PATTERN.fullmatch(ext))


def _is_svg(header):
    if not header or b'\x00' in header:
        return False
    text = header.decode('utf-8-sig', errors='ignore').lstrip()
    if not text.startswith('<'):
        return False
    while True:
        text = text.lstrip()
        if text.startswith('<?xml'):
            end = text.find('?>')
            if end < 0:
                return False
            text = text[end + 2:]
        elif text.startswith('<!--'):
            end = text.find('-->')
            if end < 0:
                return False
            text = text[end + 3:]
        elif text[:9].lower() == '<!doctype':
            end = text.find('>')
            if end < 0 or 'svg' not in text[:end].lower():
                return False
            text = text[end + 1:]
        else:
            break
    return bool(re.match(r'^<svg(?:\s|>|/)', text, re.IGNORECASE))


def _sniff_ftyp(header):
    if len(header) < 12 or header[4:8] != b'ftyp':
        return ''
    box_size = int.from_bytes(header[0:4], 'big')
    if box_size < 12:
        return ''
    limit = min(len(header), box_size, 128)
    brands = [header[8:12]]
    for offset in range(16, limit - 3, 4):
        brands.append(header[offset:offset + 4])
    for brand in brands:
        if brand in (b'avif', b'avis'):
            return '.avif'
        if brand in (b'heic', b'heix', b'hevc', b'hevx'):
            return '.heic'
    if brands[0] in (b'mif1', b'msf1'):
        return '.heic'
    if brands[0] in (b'M4A ', b'M4B '):
        return '.m4a'
    if brands[0] == b'qt  ':
        return '.mov'
    for brand in brands:
        if brand in (b'isom', b'iso2', b'mp41', b'mp42', b'avc1', b'dash', b'M4V '):
            return '.mp4'
    return ''


def _sniff_zip_extension(directory_fd, filename):
    """Distinguish OOXML / EPUB / ODF containers from plain ZIP without decompression."""
    if directory_fd is None or not filename:
        return '.zip'
    fd = None
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            with zipfile.ZipFile(stream, 'r') as archive:
                infos = archive.infolist()
                if len(infos) > _MAX_ZIP_ENTRIES:
                    return '.zip'
                names = {info.filename for info in infos}
                if 'mimetype' in names:
                    mime_info = archive.getinfo('mimetype')
                    if mime_info.compress_type == zipfile.ZIP_STORED and mime_info.file_size <= 128:
                        raw_mime = archive.read(mime_info).strip()
                        if raw_mime in _ODF_MIMETYPES:
                            return _ODF_MIMETYPES[raw_mime]
                if '[Content_Types].xml' in names:
                    if any(entry.startswith('word/') for entry in names):
                        return '.docx'
                    if any(entry.startswith('xl/') for entry in names):
                        return '.xlsx'
                    if any(entry.startswith('ppt/') for entry in names):
                        return '.pptx'
    except Exception:
        return '.zip'
    finally:
        if fd is not None:
            os.close(fd)
    return '.zip'


def sniff_extension(header, directory_fd=None, filename=None):
    """Infer a safe, unambiguous data/media/document extension from file bytes.

    Never infers executable, script, or HTML extensions so sniffing cannot turn
    an extensionless download into an auto-executed or browser-rendered payload.
    """
    if not header:
        return ''
    # Images
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if header.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if header.startswith((b'GIF87a', b'GIF89a')):
        return '.gif'
    if len(header) >= 12 and header[:4] == b'RIFF':
        fourcc = header[8:12]
        if fourcc == b'WEBP':
            return '.webp'
        if fourcc == b'WAVE':
            return '.wav'
        if fourcc == b'AVI ':
            return '.avi'
    if header.startswith(b'BM') and len(header) >= 18 and int.from_bytes(header[14:18], 'little') in _BMP_DIB_SIZES:
        return '.bmp'
    if header.startswith((b'II*\x00', b'MM\x00*')):
        return '.tiff'
    if header.startswith(b'\x00\x00\x01\x00') and len(header) >= 6 and int.from_bytes(header[4:6], 'little') >= 1:
        return '.ico'
    ftyp_ext = _sniff_ftyp(header)
    if ftyp_ext:
        return ftyp_ext
    # Documents
    if header.startswith(b'%PDF-'):
        return '.pdf'
    if header.startswith(b'{\\rtf'):
        return '.rtf'
    if header.startswith(b'PK\x03\x04'):
        return _sniff_zip_extension(directory_fd, filename)
    # Audio / Video
    if header.startswith(b'MThd\x00\x00\x00\x06'):
        return '.mid'
    if header.startswith(b'fLaC'):
        return '.flac'
    if header.startswith(b'OggS'):
        return '.ogg'
    if header.startswith(b'ID3'):
        return '.mp3'
    if header.startswith(b'\x1a\x45\xdf\xa3'):
        probe = header[:64].lower()
        if b'webm' in probe:
            return '.webm'
        if b'matroska' in probe:
            return '.mkv'
    # Archives / Compressed
    if header.startswith(b'\x1f\x8b\x08'):
        return '.gz'
    if (header.startswith(b'BZh') and len(header) >= 10
            and header[3:4] in b'123456789' and header[4:10] == b'\x31\x41\x59\x26\x53\x59'):
        return '.bz2'
    if header.startswith(b'\xfd7zXZ\x00'):
        return '.xz'
    if header.startswith(b'\x28\xb5\x2f\xfd'):
        return '.zst'
    if header.startswith(b'7z\xbc\xaf\x27\x1c'):
        return '.7z'
    if header.startswith((b'Rar!\x1a\x07\x00', b'Rar!\x1a\x07\x01\x00')):
        return '.rar'
    if len(header) >= 263 and header[257:263] in (b'ustar\x00', b'ustar '):
        return '.tar'
    # Structured data / Fonts
    if header.startswith(b'SQLite format 3\x00'):
        return '.sqlite'
    if header.startswith(b'PAR1') and len(header) >= 12:
        return '.parquet'
    if header.startswith(b'wOF2'):
        return '.woff2'
    if header.startswith(b'wOFF'):
        return '.woff'
    if _is_svg(header):
        return '.svg'
    return ''


def append_extension(name, ext):
    if not ext:
        return name
    stem = name.rstrip('.')
    if not stem:
        return name
    # Leave room for up to " (999)" (6 bytes) deduplication within the 255-byte
    # filename limit on ext4/APFS/NTFS.
    max_stem_bytes = 249 - len(ext.encode('utf-8'))
    if max_stem_bytes <= 0:
        return name
    encoded = stem.encode('utf-8')
    if len(encoded) > max_stem_bytes:
        stem = encoded[:max_stem_bytes].decode('utf-8', errors='ignore').rstrip('.')
        if not stem:
            return name
    return stem + ext


def resolve_download_name(name, header, directory_fd=None, filename=None):
    if has_file_extension(name):
        return name
    ext = sniff_extension(header, directory_fd, filename)
    return append_extension(name, ext) if ext else name


def copy_to_workspace(source, size, workspace, name):
    """Run as the coding user; final names only become visible after fsync."""
    parent = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    destination = None
    published = None
    temporary = '.cage-download-' + secrets.token_hex(12) + '.part'
    try:
        try:
            os.mkdir('Downloads', mode=0o755, dir_fd=parent)
        except FileExistsError:
            pass
        destination = os.open('Downloads', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=destination)
        header = bytearray()
        with os.fdopen(output, 'wb') as dst:
            remaining = size
            while remaining:
                chunk = os.read(source, min(remaining, 1024 * 1024))
                if not chunk:
                    raise OSError(errno.EIO, '下载源文件在保存过程中发生变化')
                if len(header) < _SNIFF_LIMIT:
                    header.extend(chunk[:_SNIFF_LIMIT - len(header)])
                dst.write(chunk)
                remaining -= len(chunk)
            dst.flush()
            if os.fstat(source).st_size != size or os.read(source, 1):
                raise OSError(errno.EIO, '下载源文件在保存过程中发生变化')
            os.fchmod(dst.fileno(), 0o644)
            os.fsync(dst.fileno())
            final_name = resolve_download_name(name, bytes(header), destination, temporary)
            root, extension = os.path.splitext(final_name)
            for number in range(1000):
                candidate = final_name if number == 0 else f'{root} ({number}){extension}'
                try:
                    # The complete file is published without replacing any entry.
                    os.link(temporary, candidate, src_dir_fd=destination, dst_dir_fd=destination, follow_symlinks=False)
                    published = {'ok': True, 'path': os.path.join(workspace, 'Downloads', candidate), 'name': candidate, 'bytes': size}
                    return published
                except FileExistsError:
                    continue
            raise OSError(errno.EEXIST, '同名文件过多，请整理 Downloads 后重试')
    finally:
        if destination is not None:
            try:
                os.unlink(temporary, dir_fd=destination)
            except FileNotFoundError:
                pass
            except OSError:
                if published is None:
                    raise
                published['warning'] = '文件已保存到本机；共享目录中的临时文件暂时无法清理。'
            finally:
                os.close(destination)
        os.close(parent)


def remove_source_if_unchanged(directory, name, expected):
    """Do not remove a replacement created after the source was opened."""
    try:
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return True
    identity = lambda st: (st.st_dev, st.st_ino, st.st_uid, st.st_size, st.st_mtime_ns)
    if not stat.S_ISREG(current.st_mode) or identity(current) != identity(expected):
        return False
    os.unlink(name, dir_fd=directory)
    return True


def error_message(error):
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, OSError):
        if error.errno == errno.ENOSPC:
            return '空间不足，文件尚未保存到本机。清理空间后可重试。'
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return '无法写入共享下载目录。检查目录权限和共享连接后可重试。'
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            return '下载目录包含符号链接或已不再是目录，请修复后重试。'
        if error.errno == errno.ENOENT:
            return '下载源文件或共享目录不可用，请检查后重试。'
    return '文件尚未保存到本机。检查共享连接和可用空间后可重试。'


def main():
    source_name, name = sys.argv[1:] if len(sys.argv) == 3 else ('', '')
    checked_download(source_name, name)
    with open('/etc/claude-cage/browser-control.json') as config:
        workspace = json.load(config)['workspace']
    directory = os.open('/home/cage-browser/Downloads', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    source = None
    try:
        browser_uid = pwd.getpwnam('cage-browser').pw_uid
        if os.fstat(directory).st_uid != browser_uid:
            raise ValueError('下载目录所有者无效')
        source = os.open(source_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        source_stat = os.fstat(source)
        if not stat.S_ISREG(source_stat.st_mode) or source_stat.st_uid != browser_uid:
            raise ValueError('下载源文件不是普通文件')
        user = pwd.getpwnam('cage')
        receive, send = os.pipe()
        child = os.fork()
        if child == 0:
            os.close(receive)
            try:
                # Only the parent retains permission to clean up browser files.
                os.setgroups([user.pw_gid])
                os.setgid(user.pw_gid)
                os.setuid(user.pw_uid)
                result = copy_to_workspace(source, source_stat.st_size, workspace, name)
            except Exception as error:
                result = {'ok': False, 'error': error_message(error)}
            with os.fdopen(send, 'wb') as pipe:
                pipe.write(json.dumps(result, ensure_ascii=False).encode())
            os._exit(0 if result['ok'] else 1)
        os.close(send)
        with os.fdopen(receive, 'rb') as pipe:
            data = pipe.read(16385)
        _, status = os.waitpid(child, 0)
        if len(data) > 16384:
            raise ValueError('下载保存结果无效')
        result = json.loads(data)
        if os.waitstatus_to_exitcode(status) != 0 or not result.get('ok'):
            print(json.dumps({'ok': False, 'error': result.get('error', '下载保存未完成')}, ensure_ascii=False))
            return 1
        try:
            cleaned = remove_source_if_unchanged(directory, source_name, source_stat)
        except OSError:
            cleaned = False
        if not cleaned:
            result['warning'] = '文件已保存到本机；客机中的下载源文件发生变化或暂时无法清理。'
        print(json.dumps(result, ensure_ascii=False))
        return 0
    finally:
        if source is not None:
            os.close(source)
        os.close(directory)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(json.dumps({'ok': False, 'error': error_message(error)}, ensure_ascii=False))
        sys.exit(1)
