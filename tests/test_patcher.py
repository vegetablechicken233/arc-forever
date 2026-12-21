import json
import struct
import tempfile
import unittest
from pathlib import Path

from patcher import arc_patch, freeze_rules


def _encode_adrp(pc: int, target_va: int, rd: int = 8) -> int:
    imm = ((target_va & ~0xFFF) - (pc & ~0xFFF)) >> 12
    imm_u = imm & ((1 << 21) - 1)
    immlo = imm_u & 0x3
    immhi = (imm_u >> 2) & 0x7FFFF
    return 0x90000000 | (immlo << 29) | (immhi << 5) | (rd & 0x1F)


def _encode_add_imm(rd: int, rn: int, imm12: int) -> int:
    return 0x91000000 | ((imm12 & 0xFFF) << 10) | ((rn & 0x1F) << 5) | (rd & 0x1F)


def _encode_uleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def build_synthetic_macho_arm64(
    *,
    include_prompt: bool = True,
    duplicate_farewell_getter: bool = False,
    corrupt_user_prologue: bool = False,
    omit_signout_method: bool = False,
    wrap_universal: bool = False,
) -> bytes:
    """Build a minimal valid arm64 Mach-O with __text, __cstring, __objc_classlist, __objc_methlist."""
    base_va = 0x100000000
    text_off = 0x1000
    text_size = 0x1000
    cstring_off = 0x2000
    cstring_size = 0x1000
    methlist_off = 0x3000
    methlist_size = 0x1000
    data_off = 0x4000
    data_size = 0x1000
    fs_off = 0x5000
    total_size = 0x6000

    buf = bytearray(total_size)

    # Populate __cstring
    cstr_cursor = cstring_off
    str_vas = {}

    def put_cstr(key: str, raw: bytes) -> int:
        nonlocal cstr_cursor
        va = base_va + cstr_cursor
        buf[cstr_cursor : cstr_cursor + len(raw) + 1] = raw + b"\x00"
        cstr_cursor += len(raw) + 1
        cstr_cursor = (cstr_cursor + 7) & ~7
        str_vas[key] = va
        return va

    if include_prompt:
        put_cstr("prompt", arc_patch.USER_STATUS_MARKERS[0])
    put_cstr("swiftfile", arc_patch.USER_STATUS_MARKERS[2])
    put_cstr("farewell", b"arc-farewell-banner-enabled")
    put_cstr("force", b"arc-force-sign-out-enabled")
    put_cstr("cls_name", b"_TtC3Arc11AppDelegate")
    put_cstr("sel_name", b"signOut:")
    put_cstr("sel_types", b"v24@0:8@16")
    for idx, host in enumerate(arc_patch.BACKEND_HOSTNAMES):
        put_cstr(f"host_{idx}", host.encode("ascii"))

    # Populate __text with 4 functions:
    # 1) userStatus(client:) at 0x1000
    us_off = text_off + 0x00
    us_va = base_va + us_off
    if corrupt_user_prologue:
        insns_us = [0xD503201F, 0xD503201F]  # nop; nop (invalid prologue)
    else:
        insns_us = [
            0xD106C3FF,  # sub sp, sp, #0x1b0
            0xA91667FA,  # stp x26, x25, [sp, #0x160]
        ]
    # Add ADRP+ADD xrefs to swiftfile & prompt
    pc_sf = us_va + 8
    insns_us.append(_encode_adrp(pc_sf, str_vas["swiftfile"], rd=8))
    insns_us.append(_encode_add_imm(8, 8, str_vas["swiftfile"] & 0xFFF))
    if include_prompt:
        pc_pr = us_va + 16
        insns_us.append(_encode_adrp(pc_pr, str_vas["prompt"], rd=9))
        insns_us.append(_encode_add_imm(9, 9, str_vas["prompt"] & 0xFFF))
    insns_us.append(arc_patch.INSN_RET)
    struct.pack_into(f"<{len(insns_us)}I", buf, us_off, *insns_us)

    # 2) farewell flag metadata getter at 0x1100
    fw_off = text_off + 0x100
    fw_va = base_va + fw_off
    insns_fw = [
        _encode_adrp(fw_va, str_vas["farewell"], rd=8),
        _encode_add_imm(8, 8, str_vas["farewell"] & 0xFFF),
        0xD503201F,
        arc_patch.INSN_MOV_W2_0X201,
        arc_patch.INSN_RET,
    ]
    struct.pack_into(f"<{len(insns_fw)}I", buf, fw_off, *insns_fw)

    if duplicate_farewell_getter:
        fw2_off = text_off + 0x140
        fw2_va = base_va + fw2_off
        insns_fw2 = [
            _encode_adrp(fw2_va, str_vas["farewell"], rd=8),
            _encode_add_imm(8, 8, str_vas["farewell"] & 0xFFF),
            arc_patch.INSN_MOV_W2_0X201,
            arc_patch.INSN_RET,
        ]
        struct.pack_into(f"<{len(insns_fw2)}I", buf, fw2_off, *insns_fw2)

    # 3) force-sign-out flag metadata getter at 0x1200
    fso_off = text_off + 0x200
    fso_va = base_va + fso_off
    insns_fso = [
        _encode_adrp(fso_va, str_vas["force"], rd=8),
        _encode_add_imm(8, 8, str_vas["force"] & 0xFFF),
        arc_patch.INSN_MOV_W2_0X200,
        arc_patch.INSN_RET,
    ]
    struct.pack_into(f"<{len(insns_fso)}I", buf, fso_off, *insns_fso)

    # 4) AppDelegate.signOut: at 0x1300
    so_off = text_off + 0x300
    so_va = base_va + so_off
    insns_so = [
        0xD10103FF,  # sub sp, sp, #0x40
        0xA9024FF4,  # stp x20, x19, [sp, #0x20]
        arc_patch.INSN_RET,
    ]
    struct.pack_into(f"<{len(insns_so)}I", buf, so_off, *insns_so)

    # Build relative __objc_methlist at methlist_off (0x3000)
    # Place selref pointer at data_off + 0x200
    selref_off = data_off + 0x200
    selref_va = base_va + selref_off
    struct.pack_into("<Q", buf, selref_off, str_vas["sel_name"])

    ml_va = base_va + methlist_off
    if omit_signout_method:
        struct.pack_into("<II", buf, methlist_off, 0x8000000C, 0)
    else:
        struct.pack_into("<II", buf, methlist_off, 0x8000000C, 1)
        entry_va = ml_va + 8
        name_rel = selref_va - entry_va
        types_rel = str_vas["sel_types"] - (entry_va + 4)
        imp_rel = so_va - (entry_va + 8)
        struct.pack_into("<iii", buf, methlist_off + 8, name_rel, types_rel, imp_rel)

    # Build __objc_classlist at data_off (0x4000), class_t at 0x4040, class_ro_t at 0x4080
    cls_off = data_off + 0x40
    cls_va = base_va + cls_off
    ro_off = data_off + 0x80
    ro_va = base_va + ro_off

    struct.pack_into("<Q", buf, data_off, cls_va)
    struct.pack_into("<Q", buf, cls_off + 32, ro_va)
    struct.pack_into("<QQ", buf, ro_off + 24, str_vas["cls_name"], ml_va)

    # Build LC_FUNCTION_STARTS at fs_off (0x5000)
    fs_bytes = bytearray()
    prev = base_va
    for va in [us_va, fw_va, fso_va, so_va]:
        fs_bytes.extend(_encode_uleb128(va - prev))
        prev = va
    fs_bytes.append(0)
    buf[fs_off : fs_off + len(fs_bytes)] = fs_bytes

    # Build Mach-O 64-bit header + load commands:
    # LC_SEGMENT_64 __TEXT (3 sections: __text, __cstring, __objc_methlist)
    # LC_SEGMENT_64 __DATA_CONST (1 section: __objc_classlist)
    # LC_FUNCTION_STARTS
    def pack_section(sect: str, seg: str, addr: int, size: int, off: int) -> bytes:
        return struct.pack(
            "<16s16sQQIIIIIIII",
            sect.encode("ascii"),
            seg.encode("ascii"),
            addr,
            size,
            off,
            4,
            0,
            0,
            0,
            0,
            0,
            0,
        )

    text_sects = (
        pack_section("__text", "__TEXT", base_va + text_off, text_size, text_off)
        + pack_section("__cstring", "__TEXT", base_va + cstring_off, cstring_size, cstring_off)
        + pack_section("__objc_methlist", "__TEXT", base_va + methlist_off, methlist_size, methlist_off)
    )
    lc_text_size = 72 + len(text_sects)
    lc_text = (
        struct.pack(
            "<II16sQQQQIIII",
            arc_patch.LC_SEGMENT_64,
            lc_text_size,
            b"__TEXT",
            base_va,
            0x4000,
            0,
            0x4000,
            5,
            5,
            3,
            0,
        )
        + text_sects
    )

    data_sects = pack_section("__objc_classlist", "__DATA_CONST", base_va + data_off, 8, data_off)
    lc_data_size = 72 + len(data_sects)
    lc_data = (
        struct.pack(
            "<II16sQQQQIIII",
            arc_patch.LC_SEGMENT_64,
            lc_data_size,
            b"__DATA_CONST",
            base_va + data_off,
            0x2000,
            data_off,
            0x2000,
            3,
            3,
            1,
            0,
        )
        + data_sects
    )

    lc_fs = struct.pack("<IIII", arc_patch.LC_FUNCTION_STARTS, 16, fs_off, len(fs_bytes))
    cmds = lc_text + lc_data + lc_fs
    hdr = struct.pack(
        "<IIIIIIII",
        arc_patch.MH_MAGIC_64,
        arc_patch.CPU_TYPE_ARM64,
        0,
        2,
        3,
        len(cmds),
        0,
        0,
    )
    buf[0 : len(hdr) + len(cmds)] = hdr + cmds

    thin = bytes(buf)
    if not wrap_universal:
        return thin

    # Wrap in universal fat header with dummy x86_64 slice + real arm64 slice
    arm64_offset = 0x1000
    fat = bytearray(arm64_offset + len(thin))
    struct.pack_into(">II", fat, 0, arc_patch.FAT_MAGIC, 2)
    struct.pack_into(">IIIII", fat, 8, 0x01000007, 3, 0x100, 0x100, 12)  # x86_64 dummy
    struct.pack_into(">IIIII", fat, 28, arc_patch.CPU_TYPE_ARM64, 0, arm64_offset, len(thin), 12)
    fat[arm64_offset:] = thin
    return bytes(fat)


class TestPatcher(unittest.TestCase):
    def test_inspect_and_patch_thin_arm64(self):
        raw = build_synthetic_macho_arm64()
        rep = arc_patch.inspect_binary(raw, "synthetic-thin")
        self.assertFalse(rep.is_universal)
        by_name = {t.name: t for t in rep.code_targets}
        self.assertEqual(by_name["userStatus(client:)"].file_offset, 0x1000)
        self.assertEqual(by_name["userStatus(client:)"].status, "unpatched")
        self.assertEqual(by_name["flag:arc-farewell-banner-enabled"].file_offset, 0x110C)
        self.assertEqual(by_name["flag:arc-farewell-banner-enabled"].status, "unpatched")
        self.assertEqual(by_name["flag:arc-force-sign-out-enabled"].file_offset, 0x1208)
        self.assertEqual(by_name["flag:arc-force-sign-out-enabled"].status, "already_patched")
        self.assertEqual(by_name["_TtC3Arc11AppDelegate.signOut:"].file_offset, 0x1300)
        self.assertEqual(by_name["_TtC3Arc11AppDelegate.signOut:"].status, "unpatched")
        self.assertEqual(len(rep.host_targets), 10)
        self.assertTrue(all(len(h.offsets) == 1 for h in rep.host_targets))

        patched, _ = arc_patch.apply_patches_to_arm64_bytes(raw)
        self.assertEqual(len(patched), len(raw))
        post = arc_patch.inspect_binary(patched, "synthetic-patched")
        self.assertTrue(all(t.status == "already_patched" for t in post.code_targets))
        self.assertTrue(all(h.status == "already_patched" for h in post.host_targets))

    def test_inspect_and_patch_universal_binary(self):
        raw = build_synthetic_macho_arm64(wrap_universal=True)
        rep = arc_patch.inspect_binary(raw, "synthetic-fat")
        self.assertTrue(rep.is_universal)
        self.assertEqual(rep.arm64_slice_offset, 0x1000)
        patched, _ = arc_patch.apply_patches_to_arm64_bytes(raw)
        post = arc_patch.inspect_binary(patched)
        self.assertFalse(post.is_universal)
        self.assertTrue(all(t.status == "already_patched" for t in post.code_targets))

    def test_fail_closed_missing_prompt(self):
        raw = build_synthetic_macho_arm64(include_prompt=False)
        with self.assertRaises(arc_patch.PatchError):
            arc_patch.apply_patches_to_arm64_bytes(raw)

    def test_fail_closed_ambiguous_flag_getter(self):
        raw = build_synthetic_macho_arm64(duplicate_farewell_getter=True)
        with self.assertRaises(arc_patch.PatchError):
            arc_patch.apply_patches_to_arm64_bytes(raw)

    def test_fail_closed_invalid_prologue(self):
        raw = build_synthetic_macho_arm64(corrupt_user_prologue=True)
        with self.assertRaises(arc_patch.PatchError):
            arc_patch.apply_patches_to_arm64_bytes(raw)

    def test_fail_closed_missing_objc_signout(self):
        raw = build_synthetic_macho_arm64(omit_signout_method=True)
        with self.assertRaises(arc_patch.PatchError):
            arc_patch.apply_patches_to_arm64_bytes(raw)

    def test_freeze_rules_generation_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out = freeze_rules.generate_all_rules(tmp_path / "rules")
            self.assertEqual(
                set(out.keys()),
                {"lulu", "little-snitch", "clash-mihomo", "hosts", "windows-firewall"},
            )
            lulu = json.loads(out["lulu"].read_text(encoding="utf-8"))
            self.assertIn("Arc", lulu)
            self.assertGreaterEqual(len(lulu["Arc"]), 10)
            ls = json.loads(out["little-snitch"].read_text(encoding="utf-8"))
            self.assertIn("releases.arc.net", ls["rules"][0]["remote-domains"])
            clash = out["clash-mihomo"].read_text(encoding="utf-8")
            self.assertIn("DOMAIN,app.launchdarkly.com", clash)
            ps1 = out["windows-firewall"].read_text(encoding="utf-8")
            self.assertIn("New-NetFirewallRule", ps1)

            # Test cold backup on synthetic dirs
            supp = tmp_path / "Arc"
            prefs = tmp_path / "Preferences"
            supp.mkdir()
            prefs.mkdir()
            (supp / "StorableSidebar.json").write_text("{}", encoding="utf-8")
            (prefs / "company.thebrowser.Browser.plist").write_bytes(b"bplist00")
            bk = freeze_rules.cold_backup(support_dir=supp, prefs_dir=prefs, output_dir=tmp_path / "bk")
            self.assertTrue((bk / "StorableSidebar.json").exists())
            self.assertTrue((bk / "company.thebrowser.Browser.plist").exists())
            self.assertTrue((bk / "manifest.json").exists())

    def test_strip_bundle_detritus_removes_custom_icon(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "Arc-Offline.app"
            bundle.mkdir()
            icon = bundle / "Icon\r"
            icon.write_bytes(b"")
            self.assertTrue(icon.exists())
            arc_patch.strip_bundle_detritus(bundle)
            self.assertFalse(icon.exists())

    def test_patch_cli_positional_source_and_output_alias(self):
        parser = arc_patch.build_arg_parser()
        args1 = parser.parse_args(["patch", "/Applications/Arc.app", "--output", "/tmp/Arc-Offline.app", "--dry-run"])
        self.assertEqual(args1.source_pos, "/Applications/Arc.app")
        self.assertIsNone(args1.source_opt)
        self.assertEqual(args1.dest, "/tmp/Arc-Offline.app")

        args2 = parser.parse_args(["patch", "--source", "/Applications/Arc.app", "--dest", "/tmp/Arc-Offline.app"])
        self.assertEqual(args2.source_opt, "/Applications/Arc.app")
        self.assertEqual(args2.dest, "/tmp/Arc-Offline.app")


if __name__ == "__main__":
    unittest.main()
