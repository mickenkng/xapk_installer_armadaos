"""Lightweight pure-Python Android Binary XML (AXML) parser for extracting
package name, versionName, and application label from AndroidManifest.xml.
"""

import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

RES_STRING_POOL_TYPE = 0x0001
RES_XML_START_ELEMENT_TYPE = 0x0102

UTF8_FLAG = 1 << 8
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10


def _read_utf8_len(data: bytes, offset: int) -> Tuple[int, int]:
    first = data[offset]
    offset += 1
    if first & 0x80:
        second = data[offset]
        offset += 1
        return ((first & 0x7F) << 8) | second, offset
    return first, offset


def _read_utf16_len(data: bytes, offset: int) -> Tuple[int, int]:
    first = struct.unpack_from("<H", data, offset)[0]
    offset += 2
    if first & 0x8000:
        second = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        return ((first & 0x7FFF) << 16) | second, offset
    return first, offset


def _parse_string_pool(data: bytes, chunk_start: int, chunk_size: int) -> List[str]:
    if chunk_start + 28 > len(data):
        return []
    string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from(
        "<IIIII", data, chunk_start + 8
    )
    is_utf8 = bool(flags & UTF8_FLAG)
    offsets_start = chunk_start + 28
    pool_base = chunk_start + strings_start
    strings: List[str] = []

    for i in range(string_count):
        off_pos = offsets_start + i * 4
        if off_pos + 4 > chunk_start + chunk_size:
            break
        str_rel = struct.unpack_from("<I", data, off_pos)[0]
        pos = pool_base + str_rel
        if pos >= chunk_start + chunk_size:
            strings.append("")
            continue
        try:
            if is_utf8:
                _, pos = _read_utf8_len(data, pos)  # char length
                byte_len, pos = _read_utf8_len(data, pos)
                raw = data[pos : pos + byte_len]
                strings.append(raw.decode("utf-8", errors="replace"))
            else:
                char_len, pos = _read_utf16_len(data, pos)
                raw = data[pos : pos + char_len * 2]
                strings.append(raw.decode("utf-16le", errors="replace"))
        except (IndexError, struct.error):
            strings.append("")
    return strings


def parse_axml_manifest(data: bytes) -> Dict[str, str]:
    """Extract package, versionName, and literal application label from binary AndroidManifest.xml."""
    result: Dict[str, str] = {}
    if len(data) < 8:
        return result

    pos = 8  # skip file header (type, headerSize, fileSize)
    strings: List[str] = []

    while pos + 8 <= len(data):
        chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, pos)
        if chunk_size < 8 or pos + chunk_size > len(data):
            break

        if chunk_type == RES_STRING_POOL_TYPE:
            strings = _parse_string_pool(data, pos, chunk_size)
        elif chunk_type == RES_XML_START_ELEMENT_TYPE and strings:
            if pos + 36 <= len(data):
                name_idx = struct.unpack_from("<i", data, pos + 20)[0]
                attr_count = struct.unpack_from("<H", data, pos + 28)[0]
                elem_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""

                if elem_name in ("manifest", "application"):
                    attr_pos = pos + 36
                    for _ in range(attr_count):
                        if attr_pos + 20 > pos + chunk_size:
                            break
                        _ns_idx, a_name_idx, raw_val_idx = struct.unpack_from(
                            "<iii", data, attr_pos
                        )
                        val_type = data[attr_pos + 15]
                        val_data = struct.unpack_from("<I", data, attr_pos + 16)[0]
                        attr_pos += 20

                        attr_name = (
                            strings[a_name_idx] if 0 <= a_name_idx < len(strings) else ""
                        )

                        str_val: Optional[str] = None
                        if 0 <= raw_val_idx < len(strings):
                            str_val = strings[raw_val_idx]
                        elif val_type == TYPE_STRING and val_data < len(strings):
                            str_val = strings[val_data]

                        if elem_name == "manifest":
                            if attr_name == "package" and str_val:
                                result["package"] = str_val
                            elif attr_name == "versionName" and str_val:
                                result["versionName"] = str_val
                            elif attr_name == "versionCode" and val_type == TYPE_INT_DEC:
                                result.setdefault("versionCode", str(val_data))
                        elif elem_name == "application":
                            if attr_name == "label" and str_val:
                                result["label"] = str_val
                    if elem_name == "application":
                        break
        pos += chunk_size

    return result


def _try_aapt2_badging(apk_path: Path) -> Dict[str, str]:
    """Use aapt2 (if installed on the system) to resolve resource-backed application-label."""
    aapt2 = shutil.which("aapt2") or shutil.which("aapt")
    if not aapt2:
        return {}
    try:
        proc = subprocess.run(
            [aapt2, "dump", "badging", str(apk_path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return {}
        info: Dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if line.startswith("package:"):
                for key, target in (("name='", "package"), ("versionName='", "versionName")):
                    idx = line.find(key)
                    if idx != -1:
                        start = idx + len(key)
                        end = line.find("'", start)
                        if end != -1:
                            info[target] = line[start:end]
            elif line.startswith("application-label:") and "label" not in info:
                val = line.split(":", 1)[1].strip().strip("'")
                if val:
                    info["label"] = val
        return info
    except (OSError, subprocess.SubprocessError):
        return {}


def extract_apk_metadata_from_path(apk_path: Path) -> Dict[str, str]:
    """Extract package, versionName, and label from a standalone APK file."""
    info: Dict[str, str] = {}
    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            if "AndroidManifest.xml" in zf.namelist():
                info.update(parse_axml_manifest(zf.read("AndroidManifest.xml")))
    except (zipfile.BadZipFile, OSError, KeyError):
        pass

    if not info.get("label"):
        aapt_info = _try_aapt2_badging(apk_path)
        for k, v in aapt_info.items():
            if v and not info.get(k):
                info[k] = v
    return info


def extract_apk_metadata_from_zip(zf: zipfile.ZipFile, apk_member: str) -> Dict[str, str]:
    """Extract package, versionName, and label from an APK member inside a bundle ZIP."""
    info: Dict[str, str] = {}
    try:
        with zf.open(apk_member) as inner_stream:
            with zipfile.ZipFile(inner_stream) as inner_zip:
                if "AndroidManifest.xml" in inner_zip.namelist():
                    info.update(parse_axml_manifest(inner_zip.read("AndroidManifest.xml")))
    except (zipfile.BadZipFile, OSError, KeyError):
        pass

    # If label is a resource reference (not literal in AXML) and aapt2 is available, resolve it
    if not info.get("label") and (shutil.which("aapt2") or shutil.which("aapt")):
        try:
            with tempfile.NamedTemporaryFile(suffix=".apk", delete=True) as tmp:
                with zf.open(apk_member) as src:
                    shutil.copyfileobj(src, tmp)
                tmp.flush()
                aapt_info = _try_aapt2_badging(Path(tmp.name))
                for k, v in aapt_info.items():
                    if v and not info.get(k):
                        info[k] = v
        except (OSError, zipfile.BadZipFile, KeyError):
            pass

    return info
