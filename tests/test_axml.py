import io
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py_modules"))

from split_apk_installer import SplitApkInstaller
from split_apk_installer.axml import (
    ATTR_LABEL_ID,
    ATTR_VERSION_NAME_ID,
    ENTRY_FLAG_COMPACT,
    FLAG_OFFSET16,
    FLAG_SPARSE,
    RES_STRING_POOL_TYPE,
    RES_TABLE_PACKAGE_TYPE,
    RES_TABLE_TYPE,
    RES_TABLE_TYPE_TYPE,
    RES_XML_RESOURCE_MAP_TYPE,
    RES_XML_START_ELEMENT_TYPE,
    TYPE_REFERENCE,
    TYPE_STRING,
    UTF8_FLAG,
    resolve_arsc_string,
)


def _build_string_pool(strings: List[str], utf8: bool = True) -> bytes:
    encoded_entries = []
    offsets = []
    cur = 0
    for s in strings:
        offsets.append(cur)
        if utf8:
            b = s.encode("utf-8")
            entry = bytes([len(s), len(b)]) + b + b"\x00"
        else:
            b = s.encode("utf-16le")
            entry = struct.pack("<H", len(s)) + b + b"\x00\x00"
        encoded_entries.append(entry)
        cur += len(entry)

    blob = b"".join(encoded_entries)
    while len(blob) % 4:
        blob += b"\x00"

    header_size = 28
    offsets_bytes = struct.pack(f"<{len(offsets)}I", *offsets) if offsets else b""
    strings_start = header_size + len(offsets_bytes)
    chunk_size = strings_start + len(blob)
    flags = UTF8_FLAG if utf8 else 0
    header = struct.pack(
        "<HHIIIIII",
        RES_STRING_POOL_TYPE,
        header_size,
        chunk_size,
        len(strings),
        0,
        flags,
        strings_start,
        0,
    )
    return header + offsets_bytes + blob


def _build_start_element(name_idx: int, attrs: List[Tuple[int, int, int, int]]) -> bytes:
    # attrs: list of (attr_name_idx, raw_val_idx, val_type, val_data)
    header_size = 16
    ext = struct.pack("<iiHHHHHH", -1, name_idx, 20, 20, len(attrs), 0, 0, 0)
    attr_bytes = b"".join(
        struct.pack("<iiiHBBI", -1, a_name, raw_val, 8, 0, v_type, v_data)
        for a_name, raw_val, v_type, v_data in attrs
    )
    chunk_size = header_size + len(ext) + len(attr_bytes)
    hdr = struct.pack("<HHIii", RES_XML_START_ELEMENT_TYPE, header_size, chunk_size, 1, -1)
    return hdr + ext + attr_bytes


def _build_binary_manifest(package: str, version: str, label_ref: int) -> bytes:
    strings = [
        "label",
        "versionName",
        "package",
        "manifest",
        "application",
        package,
        version,
    ]
    sp = _build_string_pool(strings, utf8=True)
    # Resource map for first 2 strings: label, versionName
    rmap_body = struct.pack("<II", ATTR_LABEL_ID, ATTR_VERSION_NAME_ID)
    rmap = struct.pack("<HHI", RES_XML_RESOURCE_MAP_TYPE, 8, 8 + len(rmap_body)) + rmap_body

    manifest_el = _build_start_element(
        3,
        [
            (2, 5, TYPE_STRING, 5),
            (1, 6, TYPE_STRING, 6),
        ],
    )
    app_el = _build_start_element(
        4,
        [
            (0, -1, TYPE_REFERENCE, label_ref),
        ],
    )
    body = sp + rmap + manifest_el + app_el
    return struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body


def _build_type_chunk(
    type_id: int,
    entries: List[Optional[Tuple[int, int]]],
    lang: bytes = b"\x00\x00",
    flags: int = 0,
    compact: bool = False,
) -> bytes:
    # Build config (36 bytes): size(u32), mcc(u16), mnc(u16), lang(2B), country(2B), rest 0
    config = struct.pack("<IHH", 36, 0, 0) + lang + b"\x00\x00" + (b"\x00" * 24)
    hdr_size = 20 + len(config)

    entry_blobs = []
    offsets: List[Optional[int]] = []
    cur = 0
    for idx, val in enumerate(entries):
        if val is None:
            offsets.append(None)
            continue
        offsets.append(cur)
        v_type, v_data = val
        if compact:
            e_flags = ENTRY_FLAG_COMPACT | ((v_type & 0xFF) << 8)
            blob = struct.pack("<HHI", idx, e_flags, v_data)
        else:
            blob = struct.pack("<HHIHBBI", 8, 0, idx, 8, 0, v_type, v_data)
        entry_blobs.append(blob)
        cur += len(blob)

    if flags & FLAG_SPARSE:
        sparse_items = [(i, off // 4) for i, off in enumerate(offsets) if off is not None]
        offset_table = b"".join(struct.pack("<HH", i, o) for i, o in sparse_items)
        entry_count = len(sparse_items)
    elif flags & FLAG_OFFSET16:
        offset_table = b"".join(
            struct.pack("<H", 0xFFFF if off is None else off // 4) for off in offsets
        )
        while len(offset_table) % 4:
            offset_table += b"\x00"
        entry_count = len(offsets)
    else:
        offset_table = b"".join(
            struct.pack("<I", 0xFFFFFFFF if off is None else off) for off in offsets
        )
        entry_count = len(offsets)

    entries_start = hdr_size + len(offset_table)
    entries_data = b"".join(entry_blobs)
    chunk_size = entries_start + len(entries_data)

    chunk_hdr = struct.pack(
        "<HHIBBHII",
        RES_TABLE_TYPE_TYPE,
        hdr_size,
        chunk_size,
        type_id,
        flags,
        0,
        entry_count,
        entries_start,
    )
    return chunk_hdr + config + offset_table + entries_data


def _build_arsc(global_strings: List[str], type_chunks: List[bytes], pkg_id: int = 0x7F) -> bytes:
    gsp = _build_string_pool(global_strings, utf8=True)
    pkg_hdr_size = 288
    pkg_body = b"".join(type_chunks)
    pkg_size = pkg_hdr_size + len(pkg_body)
    pkg_hdr = (
        struct.pack("<HHII", RES_TABLE_PACKAGE_TYPE, pkg_hdr_size, pkg_size, pkg_id)
        + b"\x00" * (pkg_hdr_size - 12)
    )
    pkg_chunk = pkg_hdr + pkg_body

    table_size = 12 + len(gsp) + len(pkg_chunk)
    table_hdr = struct.pack("<HHII", RES_TABLE_TYPE, 12, table_size, 1)
    return table_hdr + gsp + pkg_chunk


class TestAxmlAndArsc(unittest.TestCase):
    def test_resolve_standard_and_locale_priority(self) -> None:
        strings = ["ゼンレスゾーンゼロ", "Zenless Zone Zero"]
        ja_chunk = _build_type_chunk(0x0E, [None, (TYPE_STRING, 0)], lang=b"ja")
        default_chunk = _build_type_chunk(0x0E, [None, (TYPE_STRING, 1)], lang=b"\x00\x00")
        arsc = _build_arsc(strings, [ja_chunk, default_chunk])
        self.assertEqual(resolve_arsc_string(arsc, 0x7F0E0001), "Zenless Zone Zero")

    def test_resolve_offset16_and_compact_entry(self) -> None:
        strings = ["Unused", "Genshin Impact"]
        chunk = _build_type_chunk(
            0x10,
            [None, None, (TYPE_STRING, 1)],
            flags=FLAG_OFFSET16,
            compact=True,
        )
        arsc = _build_arsc(strings, [chunk])
        self.assertEqual(resolve_arsc_string(arsc, 0x7F100002), "Genshin Impact")

    def test_resolve_sparse_entry(self) -> None:
        strings = ["Honkai: Star Rail"]
        entries: List[Optional[Tuple[int, int]]] = [None] * 5 + [(TYPE_STRING, 0)]
        chunk = _build_type_chunk(0x12, entries, flags=FLAG_SPARSE, compact=True)
        arsc = _build_arsc(strings, [chunk])
        self.assertEqual(resolve_arsc_string(arsc, 0x7F120005), "Honkai: Star Rail")

    def test_inspect_bundle_extracts_real_title_from_arsc(self) -> None:
        manifest_bin = _build_binary_manifest("com.HoYoverse.Nap", "1.5.0", 0x7F0E0001)
        arsc_bin = _build_arsc(
            ["Zenless Zone Zero"],
            [_build_type_chunk(0x0E, [None, (TYPE_STRING, 0)], flags=FLAG_OFFSET16, compact=True)],
        )

        base_buf = io.BytesIO()
        with zipfile.ZipFile(base_buf, "w") as apk:
            apk.writestr("AndroidManifest.xml", manifest_bin)
            apk.writestr("resources.arsc", arsc_bin)
            apk.writestr("classes.dex", b"dex\n035\x00")

        split_buf = io.BytesIO()
        with zipfile.ZipFile(split_buf, "w") as apk:
            apk.writestr("AndroidManifest.xml", b"split")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xapk_path = root / "com.hoyoverse.nap_388.xapk"
            with zipfile.ZipFile(xapk_path, "w") as bundle:
                bundle.writestr("com.HoYoverse.Nap-388.apk", base_buf.getvalue())
                bundle.writestr("config.arm64_v8a-388.apk", split_buf.getvalue())

            installer = SplitApkInstaller(
                apps_root=root / "apps",
                state_file=root / "state.json",
            )
            info = installer.inspect_bundle(str(xapk_path))
            self.assertEqual(info["name"], "Zenless Zone Zero")
            self.assertEqual(info["packageName"], "com.HoYoverse.Nap")
            self.assertEqual(info["version"], "1.5.0")


if __name__ == "__main__":
    unittest.main()
