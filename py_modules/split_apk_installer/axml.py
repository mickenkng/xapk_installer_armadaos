"""Pure-Python Android Binary XML (AXML) and Resource Table (resources.arsc) parser
for extracting real package name, versionName, and application title from APKs
without requiring external binaries like aapt2.
"""

import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Chunk types
RES_STRING_POOL_TYPE = 0x0001
RES_TABLE_TYPE = 0x0002
RES_XML_START_ELEMENT_TYPE = 0x0102
RES_XML_END_ELEMENT_TYPE = 0x0103
RES_XML_RESOURCE_MAP_TYPE = 0x0180
RES_TABLE_PACKAGE_TYPE = 0x0200
RES_TABLE_TYPE_TYPE = 0x0201

# String pool flags
UTF8_FLAG = 1 << 8

# Res_value data types
TYPE_REFERENCE = 0x01
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10

# ResTable_type flags
FLAG_SPARSE = 0x01
FLAG_OFFSET16 = 0x02

# ResTable_entry flags
ENTRY_FLAG_COMPLEX = 0x0001
ENTRY_FLAG_COMPACT = 0x0008

# Android framework attribute resource IDs (from android.R.attr)
ATTR_LABEL_ID = 0x01010001
ATTR_NAME_ID = 0x01010003
ATTR_VERSION_CODE_ID = 0x0101021B
ATTR_VERSION_NAME_ID = 0x0101021C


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
    chunk_end = min(len(data), chunk_start + chunk_size)
    strings: List[str] = []

    for i in range(string_count):
        off_pos = offsets_start + i * 4
        if off_pos + 4 > chunk_end:
            break
        str_rel = struct.unpack_from("<I", data, off_pos)[0]
        pos = pool_base + str_rel
        if pos >= chunk_end:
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


def _config_priority(data: bytes, chunk_start: int, header_size: int) -> int:
    """Rank a ResTable_config so default or English strings win over arbitrary locales.
    Higher score = preferred.
    """
    # ResTable_config starts at offset 20 in ResTable_type chunk
    # +20: size (u32), +24: mcc (u16), +26: mnc (u16), +28: language (2B), +30: country (2B)
    if header_size < 32 or chunk_start + 32 > len(data):
        return 50
    lang = data[chunk_start + 28 : chunk_start + 30]
    country = data[chunk_start + 30 : chunk_start + 32]
    if lang == b"\x00\x00" and country == b"\x00\x00":
        return 100  # Default (fallback) locale
    if lang == b"en":
        return 95 if country in (b"\x00\x00", b"US") else 90
    if lang == b"\x00\x00":
        return 80
    return 10  # Any other locale (still usable if no default/en exists)


def _lookup_entry_offset(
    data: bytes,
    offsets_pos: int,
    chunk_end: int,
    entry_count: int,
    flags: int,
    target_entry_id: int,
) -> Optional[int]:
    """Return byte offset relative to entries_base for target_entry_id, or None if absent."""
    if flags & FLAG_SPARSE:
        # Array of (idx: u16, offset16: u16) sorted by idx
        for i in range(entry_count):
            p = offsets_pos + i * 4
            if p + 4 > chunk_end:
                break
            idx, off16 = struct.unpack_from("<HH", data, p)
            if idx == target_entry_id:
                return None if off16 == 0xFFFF else off16 * 4
            if idx > target_entry_id:
                break
        return None

    if target_entry_id >= entry_count:
        return None

    if flags & FLAG_OFFSET16:
        p = offsets_pos + target_entry_id * 2
        if p + 2 > chunk_end:
            return None
        off16 = struct.unpack_from("<H", data, p)[0]
        return None if off16 == 0xFFFF else off16 * 4

    p = offsets_pos + target_entry_id * 4
    if p + 4 > chunk_end:
        return None
    off32 = struct.unpack_from("<I", data, p)[0]
    return None if off32 == 0xFFFFFFFF else off32


def _read_entry_value(
    data: bytes, entry_pos: int, chunk_end: int
) -> Optional[Tuple[int, int]]:
    """Read (data_type, data_value) from a ResTable_entry (standard or compact)."""
    if entry_pos + 8 > chunk_end:
        return None
    size_or_key, entry_flags = struct.unpack_from("<HH", data, entry_pos)

    if entry_flags & ENTRY_FLAG_COMPACT:
        # Compact entry (8 bytes): key (u16), flags (u16 where high byte = dataType), data (u32)
        val_type = (entry_flags >> 8) & 0xFF
        val_data = struct.unpack_from("<I", data, entry_pos + 4)[0]
        return val_type, val_data

    if entry_flags & ENTRY_FLAG_COMPLEX:
        return None

    val_pos = entry_pos + size_or_key
    if val_pos + 8 > chunk_end:
        return None
    val_type = data[val_pos + 3]
    val_data = struct.unpack_from("<I", data, val_pos + 4)[0]
    return val_type, val_data


def resolve_arsc_string(arsc_data: bytes, res_id: int, _depth: int = 0) -> Optional[str]:
    """Resolve an Android resource ID (e.g. 0x7f0e001b) from resources.arsc bytes."""
    if _depth > 4 or len(arsc_data) < 12:
        return None

    file_type, file_hdr_size, file_size = struct.unpack_from("<HHI", arsc_data, 0)
    if file_type != RES_TABLE_TYPE:
        return None
    file_end = min(len(arsc_data), file_size)

    target_pkg = (res_id >> 24) & 0xFF
    target_type = (res_id >> 16) & 0xFF
    target_entry = res_id & 0xFFFF

    global_strings: List[str] = []
    best_priority = -1
    best_value: Optional[Tuple[int, int]] = None

    pos = file_hdr_size
    while pos + 8 <= file_end:
        chunk_type, hdr_size, chunk_size = struct.unpack_from("<HHI", arsc_data, pos)
        if chunk_size < 8 or pos + chunk_size > file_end:
            break

        if chunk_type == RES_STRING_POOL_TYPE and not global_strings:
            global_strings = _parse_string_pool(arsc_data, pos, chunk_size)
        elif chunk_type == RES_TABLE_PACKAGE_TYPE and pos + 12 <= file_end:
            pkg_id = struct.unpack_from("<I", arsc_data, pos + 8)[0]
            if pkg_id == target_pkg:
                pkg_end = pos + chunk_size
                sub_pos = pos + hdr_size
                while sub_pos + 8 <= pkg_end:
                    s_type, s_hdr, s_size = struct.unpack_from("<HHI", arsc_data, sub_pos)
                    if s_size < 8 or sub_pos + s_size > pkg_end:
                        break
                    if s_type == RES_TABLE_TYPE_TYPE and sub_pos + 20 <= pkg_end:
                        t_id = arsc_data[sub_pos + 8]
                        t_flags = arsc_data[sub_pos + 9]
                        if t_id == target_type:
                            entry_count, entries_start = struct.unpack_from(
                                "<II", arsc_data, sub_pos + 12
                            )
                            s_end = sub_pos + s_size
                            rel_off = _lookup_entry_offset(
                                arsc_data,
                                sub_pos + s_hdr,
                                s_end,
                                entry_count,
                                t_flags,
                                target_entry,
                            )
                            if rel_off is not None:
                                val = _read_entry_value(
                                    arsc_data, sub_pos + entries_start + rel_off, s_end
                                )
                                if val is not None and val[0] in (TYPE_STRING, TYPE_REFERENCE):
                                    prio = _config_priority(arsc_data, sub_pos, s_hdr)
                                    if prio > best_priority:
                                        best_priority = prio
                                        best_value = val
                    sub_pos += s_size
        pos += chunk_size

    if best_value is None:
        return None
    val_type, val_data = best_value
    if val_type == TYPE_STRING and 0 <= val_data < len(global_strings):
        text = global_strings[val_data].strip()
        return text or None
    if val_type == TYPE_REFERENCE and val_data != res_id and val_data != 0:
        return resolve_arsc_string(arsc_data, val_data, _depth + 1)
    return None


def parse_axml_manifest(data: bytes) -> Dict[str, object]:
    """Extract package, versionName, versionCode, literal label, and label resource IDs
    from binary AndroidManifest.xml.
    """
    result: Dict[str, object] = {}
    if len(data) < 8:
        return result

    pos = 8  # skip file header (type, headerSize, fileSize)
    strings: List[str] = []
    res_map: List[int] = []

    in_activity = False
    cur_activity_label: Optional[str] = None
    cur_activity_label_ref: Optional[int] = None
    cur_activity_is_launcher = False

    while pos + 8 <= len(data):
        chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, pos)
        if chunk_size < 8 or pos + chunk_size > len(data):
            break

        if chunk_type == RES_STRING_POOL_TYPE:
            strings = _parse_string_pool(data, pos, chunk_size)
        elif chunk_type == RES_XML_RESOURCE_MAP_TYPE:
            count = (chunk_size - header_size) // 4
            if count > 0:
                res_map = list(struct.unpack_from(f"<{count}I", data, pos + header_size))
        elif chunk_type == RES_XML_END_ELEMENT_TYPE and strings:
            name_idx = struct.unpack_from("<i", data, pos + header_size + 4)[0]
            elem_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""
            if elem_name in ("activity", "activity-alias") and in_activity:
                if cur_activity_is_launcher:
                    if cur_activity_label and "launcherLabel" not in result:
                        result["launcherLabel"] = cur_activity_label
                    if cur_activity_label_ref and "launcherLabelRef" not in result:
                        result["launcherLabelRef"] = cur_activity_label_ref
                in_activity = False
                cur_activity_label = None
                cur_activity_label_ref = None
                cur_activity_is_launcher = False
        elif chunk_type == RES_XML_START_ELEMENT_TYPE and strings:
            ext_pos = pos + header_size
            if ext_pos + 20 <= pos + chunk_size:
                name_idx = struct.unpack_from("<i", data, ext_pos + 4)[0]
                attr_start, attr_size, attr_count = struct.unpack_from("<HHH", data, ext_pos + 8)
                elem_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""

                if elem_name in ("activity", "activity-alias"):
                    in_activity = True
                    cur_activity_label = None
                    cur_activity_label_ref = None
                    cur_activity_is_launcher = False

                if elem_name in ("manifest", "application", "activity", "activity-alias", "action"):
                    attr_pos = ext_pos + attr_start
                    step = max(attr_size, 20)
                    for _ in range(attr_count):
                        if attr_pos + 20 > pos + chunk_size:
                            break
                        _ns_idx, a_name_idx, raw_val_idx = struct.unpack_from(
                            "<iii", data, attr_pos
                        )
                        val_type = data[attr_pos + 15]
                        val_data = struct.unpack_from("<I", data, attr_pos + 16)[0]
                        attr_pos += step

                        attr_name = (
                            strings[a_name_idx] if 0 <= a_name_idx < len(strings) else ""
                        )
                        attr_res_id = (
                            res_map[a_name_idx] if 0 <= a_name_idx < len(res_map) else 0
                        )

                        str_val: Optional[str] = None
                        if 0 <= raw_val_idx < len(strings):
                            str_val = strings[raw_val_idx]
                        elif val_type == TYPE_STRING and val_data < len(strings):
                            str_val = strings[val_data]

                        if elem_name == "manifest":
                            if attr_name == "package" and str_val:
                                result["package"] = str_val
                            elif (attr_name == "versionName" or attr_res_id == ATTR_VERSION_NAME_ID) and str_val:
                                result["versionName"] = str_val
                            elif (attr_name == "versionCode" or attr_res_id == ATTR_VERSION_CODE_ID) and val_type == TYPE_INT_DEC:
                                result.setdefault("versionCode", str(val_data))
                        elif elem_name == "application":
                            if attr_name == "label" or attr_res_id == ATTR_LABEL_ID:
                                if val_type == TYPE_REFERENCE and val_data:
                                    result["labelRef"] = val_data
                                elif str_val and not str_val.startswith("@"):
                                    result["label"] = str_val
                        elif elem_name in ("activity", "activity-alias") and in_activity:
                            if attr_name == "label" or attr_res_id == ATTR_LABEL_ID:
                                if val_type == TYPE_REFERENCE and val_data:
                                    cur_activity_label_ref = val_data
                                elif str_val and not str_val.startswith("@"):
                                    cur_activity_label = str_val
                        elif elem_name == "action" and in_activity:
                            if (attr_name == "name" or attr_res_id == ATTR_NAME_ID) and str_val == "android.intent.action.MAIN":
                                cur_activity_is_launcher = True
        pos += chunk_size

    return result


def _extract_from_apk_zip(apk_zip: zipfile.ZipFile) -> Dict[str, str]:
    """Parse AndroidManifest.xml and resolve @string label via resources.arsc."""
    info: Dict[str, str] = {}
    namelist = apk_zip.namelist()
    if "AndroidManifest.xml" not in namelist:
        return info

    parsed = parse_axml_manifest(apk_zip.read("AndroidManifest.xml"))
    for key in ("package", "versionName", "versionCode", "label"):
        val = parsed.get(key)
        if isinstance(val, str) and val.strip():
            info[key] = val.strip()

    # Resolve @string/app_name resource reference from resources.arsc
    if not info.get("label") and "resources.arsc" in namelist:
        arsc_bytes = apk_zip.read("resources.arsc")
        for ref_key in ("labelRef", "launcherLabelRef"):
            ref_id = parsed.get(ref_key)
            if isinstance(ref_id, int) and ref_id > 0:
                resolved = resolve_arsc_string(arsc_bytes, ref_id)
                if resolved:
                    info["label"] = resolved
                    break

    if not info.get("label"):
        launcher_lbl = parsed.get("launcherLabel")
        if isinstance(launcher_lbl, str) and launcher_lbl.strip():
            info["label"] = launcher_lbl.strip()

    return info


def _try_aapt2_badging(apk_path: Path) -> Dict[str, str]:
    """Use aapt2 (if installed on the system) as a last-resort fallback."""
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
    """Extract package, versionName, and resolved application label from a standalone APK."""
    info: Dict[str, str] = {}
    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            info.update(_extract_from_apk_zip(zf))
    except (zipfile.BadZipFile, OSError, KeyError):
        pass

    if not info.get("label"):
        aapt_info = _try_aapt2_badging(apk_path)
        for k, v in aapt_info.items():
            if v and not info.get(k):
                info[k] = v
    return info


def extract_apk_metadata_from_zip(zf: zipfile.ZipFile, apk_member: str) -> Dict[str, str]:
    """Extract package, versionName, and resolved application label from an APK inside a bundle."""
    info: Dict[str, str] = {}
    try:
        with zf.open(apk_member) as inner_stream:
            with zipfile.ZipFile(inner_stream) as inner_zip:
                info.update(_extract_from_apk_zip(inner_zip))
    except (zipfile.BadZipFile, OSError, KeyError):
        pass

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
