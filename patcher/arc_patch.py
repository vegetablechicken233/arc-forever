#!/usr/bin/env python3
"""Dynamic arm64 Mach-O inspector and offline patcher for Arc Browser.

Locates every patch target dynamically via Mach-O section headers, ADRP+ADD
cross-references, LC_FUNCTION_STARTS / prologue analysis, and ObjC class/method
metadata (__objc_classlist / __objc_methlist). Zero hardcoded version offsets.
Fail-closed: aborts without writing if any required target is missing or ambiguous.
"""

from __future__ import annotations

import argparse
import bisect
import dataclasses
import datetime as _dt
import json
import os
import plistlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from patcher.process_guard import ensure_arc_not_running

# Mach-O constants
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
MH_MAGIC_64 = 0xFEEDFACF
CPU_TYPE_ARM64 = 0x0100000C
LC_SEGMENT_64 = 0x19
LC_FUNCTION_STARTS = 0x26

# ARM64 instructions (little-endian uint32)
INSN_MOV_W0_0 = 0x52800000      # mov w0, #0
INSN_RET = 0xD65F03C0           # ret
INSN_MOV_W2_0X200 = 0x52804002  # mov w2, #0x200 (flag default = false)
INSN_MOV_W2_0X201 = 0x52804022  # mov w2, #0x201 (flag default = true)

PATCH_USER_STATUS = struct.pack("<II", INSN_MOV_W0_0, INSN_RET)
PATCH_FLAG_FALSE = struct.pack("<I", INSN_MOV_W2_0X200)
PATCH_RET = struct.pack("<I", INSN_RET)

USER_STATUS_MARKERS = (
    b"Prompt user to sign out current session because Firebase UserID doesn't exist",
    b"Cleaning up session because Firebase UserID doesn't match",
    b"SharedAppFeature/AuthSession+UserStatus.swift",
)

FLAG_STRINGS = (
    ("arc-farewell-banner-enabled", True),
    ("arc-force-sign-out-enabled", False),
)

# Ordered longest-first so releases.arc.net.s3... is neutralized before releases.arc.net.
BACKEND_HOSTNAMES: Tuple[str, ...] = (
    "releases.arc.net.s3.us-east-2.amazonaws.com",
    "identitytoolkit.googleapis.com",
    "clientstream.launchdarkly.com",
    "thebrowsercompany.sentry.io",
    "securetoken.googleapis.com",
    "firestore.googleapis.com",
    "mobile.launchdarkly.com",
    "app.launchdarkly.com",
    "releases.arc.net",
    "content.arc.net",
)

STATE_FILES = (
    "StorableSidebar.json",
    "StorableWindows.json",
    "StorableArchive.json",
    "StorableAuthState.json",
)

DEFAULT_ARC_APP = Path("/Applications/Arc.app")
DEFAULT_OFFLINE_APP = Path("/Applications/Arc-Offline.app")
DEFAULT_ARC_SUPPORT = Path.home() / "Library" / "Application Support" / "Arc"
DEFAULT_BACKUP_ROOT = Path.home() / ".config" / "arc-forever" / "backups"
ENTITLEMENTS_PATH = Path(__file__).resolve().parent / "templates" / "entitlements.plist"


class PatchError(RuntimeError):
    """Raised when a required target is missing, ambiguous, or invalid (fail-closed)."""


@dataclasses.dataclass
class Section:
    segname: str
    sectname: str
    addr: int
    size: int
    offset: int


@dataclasses.dataclass
class Segment:
    segname: str
    vmaddr: int
    vmsize: int
    fileoff: int
    filesize: int


@dataclasses.dataclass
class CodeTarget:
    name: str
    va: int
    file_offset: int
    current_bytes: bytes
    patch_bytes: bytes
    status: str  # "unpatched" | "already_patched"
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "va": hex(self.va),
            "file_offset": hex(self.file_offset),
            "current_hex": self.current_bytes.hex(),
            "patch_hex": self.patch_bytes.hex(),
            "status": self.status,
            "detail": self.detail,
        }


@dataclasses.dataclass
class HostTarget:
    hostname: str
    replacement: str
    offsets: List[int]
    status: str  # "unpatched" | "already_patched"

    def to_dict(self) -> dict:
        return {
            "hostname": self.hostname,
            "replacement": self.replacement,
            "count": len(self.offsets),
            "offsets": [hex(o) for o in self.offsets],
            "status": self.status,
        }


@dataclasses.dataclass
class InspectionReport:
    binary_path: str
    app_version: Optional[str]
    is_universal: bool
    arm64_slice_offset: int
    arm64_slice_size: int
    code_targets: List[CodeTarget]
    host_targets: List[HostTarget]
    notes: List[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "binary_path": self.binary_path,
            "app_version": self.app_version,
            "is_universal": self.is_universal,
            "arm64_slice_offset": hex(self.arm64_slice_offset),
            "arm64_slice_size": self.arm64_slice_size,
            "code_targets": [t.to_dict() for t in self.code_targets],
            "host_targets": [h.to_dict() for h in self.host_targets],
            "notes": self.notes,
        }


def make_invalid_host(hostname: str) -> str:
    """Return an exact-length RFC 2606 .invalid replacement for hostname."""
    suffix = ".invalid"
    if len(hostname) <= len(suffix):
        raise ValueError(f"Hostname too short for .invalid replacement: {hostname}")
    return ("0" * (len(hostname) - len(suffix))) + suffix


class MachOArm64:
    """Minimal pure-Python arm64 Mach-O parser (supports universal & thin binaries)."""

    def __init__(self, raw: bytes) -> None:
        self.is_universal = False
        self.slice_offset = 0
        self.buf = self._extract_arm64(raw)
        self.slice_size = len(self.buf)
        self.segments: List[Segment] = []
        self.sections: Dict[Tuple[str, str], Section] = {}
        self.text_base: int = 0x100000000
        self.function_starts: List[int] = []
        self._parse_headers()

    def _extract_arm64(self, raw: bytes) -> bytes:
        if len(raw) < 32:
            raise PatchError("Binary too small to be a valid Mach-O file")
        be_magic = struct.unpack(">I", raw[:4])[0]
        le_magic = struct.unpack("<I", raw[:4])[0]
        if be_magic == FAT_MAGIC:
            self.is_universal = True
            nfat = struct.unpack(">I", raw[4:8])[0]
            for i in range(nfat):
                off_hdr = 8 + i * 20
                cputype, _cpusub, offset, size, _align = struct.unpack(
                    ">IIIII", raw[off_hdr : off_hdr + 20]
                )
                if cputype == CPU_TYPE_ARM64:
                    self.slice_offset = offset
                    return raw[offset : offset + size]
            raise PatchError("Universal Mach-O does not contain an arm64 slice")
        if le_magic == MH_MAGIC_64:
            cputype = struct.unpack("<I", raw[4:8])[0]
            if cputype != CPU_TYPE_ARM64:
                raise PatchError(f"Expected arm64 Mach-O, got cputype={hex(cputype)}")
            return raw
        raise PatchError(f"Unsupported binary magic: {raw[:4].hex()}")

    def _parse_headers(self) -> None:
        magic, cputype, _cpusub, _ft, ncmds, _sizeofcmds, _flags, _res = struct.unpack(
            "<IIIIIIII", self.buf[:32]
        )
        if magic != MH_MAGIC_64 or cputype != CPU_TYPE_ARM64:
            raise PatchError("Invalid arm64 Mach-O slice header")

        pos = 32
        fs_off = 0
        fs_size = 0
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack("<II", self.buf[pos : pos + 8])
            if cmd == LC_SEGMENT_64:
                segname = self.buf[pos + 8 : pos + 24].rstrip(b"\x00").decode("ascii", "ignore")
                vmaddr, vmsize, fileoff, filesize, _mp, _ip, nsects, _sf = struct.unpack(
                    "<QQQQIIII", self.buf[pos + 24 : pos + 72]
                )
                self.segments.append(Segment(segname, vmaddr, vmsize, fileoff, filesize))
                if segname == "__TEXT":
                    self.text_base = vmaddr
                spos = pos + 72
                for _ in range(nsects):
                    sectname = self.buf[spos : spos + 16].rstrip(b"\x00").decode("ascii", "ignore")
                    ssegname = self.buf[spos + 16 : spos + 32].rstrip(b"\x00").decode("ascii", "ignore")
                    addr, size, offset = struct.unpack("<QQI", self.buf[spos + 32 : spos + 52])
                    self.sections[(ssegname, sectname)] = Section(ssegname, sectname, addr, size, offset)
                    spos += 80
            elif cmd == LC_FUNCTION_STARTS:
                fs_off, fs_size = struct.unpack("<II", self.buf[pos + 8 : pos + 16])
            pos += cmdsize

        if fs_size > 0 and fs_off + fs_size <= len(self.buf):
            self.function_starts = self._decode_uleb128_starts(fs_off, fs_size)

    def _decode_uleb128_starts(self, offset: int, size: int) -> List[int]:
        starts: List[int] = []
        addr = self.text_base
        i = offset
        end = offset + size
        buf = self.buf
        while i < end:
            val = 0
            shift = 0
            while i < end:
                b = buf[i]
                i += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            if val == 0:
                break
            addr += val
            starts.append(addr)
        return starts

    def va_to_offset(self, va: int) -> Optional[int]:
        for seg in self.segments:
            if seg.vmaddr <= va < seg.vmaddr + seg.filesize:
                return seg.fileoff + (va - seg.vmaddr)
        return None

    def offset_to_va(self, offset: int) -> Optional[int]:
        for seg in self.segments:
            if seg.fileoff <= offset < seg.fileoff + seg.filesize:
                return seg.vmaddr + (offset - seg.fileoff)
        return None

    def decode_ptr(self, raw_val: int) -> int:
        """Decode either a raw 64-bit VA or an arm64 DYLD_CHAINED_PTR_64_OFFSET rebase."""
        if raw_val == 0:
            return 0
        if self.va_to_offset(raw_val) is not None:
            return raw_val
        # Chained rebase: bit 63 == 0, target offset from __TEXT in low 36 bits
        if (raw_val >> 63) == 0:
            target = raw_val & ((1 << 36) - 1)
            if target:
                cand = self.text_base + target
                if self.va_to_offset(cand) is not None:
                    return cand
        return 0

    def read_u32(self, offset: int) -> int:
        return struct.unpack("<I", self.buf[offset : offset + 4])[0]

    def read_cstr(self, offset: int) -> str:
        end = self.buf.find(b"\x00", offset)
        if end == -1:
            end = min(len(self.buf), offset + 256)
        return self.buf[offset:end].decode("utf-8", "replace")

    def find_string_va(self, needle: bytes) -> Optional[int]:
        cstring = self.sections.get(("__TEXT", "__cstring"))
        if cstring:
            idx = self.buf.find(needle, cstring.offset, cstring.offset + cstring.size)
            if idx != -1:
                return cstring.addr + (idx - cstring.offset)
        idx = self.buf.find(needle)
        if idx != -1:
            return self.offset_to_va(idx)
        return None

    def find_adrp_add_xrefs_multi(self, target_vas: Dict[str, int]) -> Dict[str, List[Tuple[int, int]]]:
        """Single-pass scan of __text for ADRP+ADD xrefs to all target_vas."""
        text = self.sections.get(("__TEXT", "__text"))
        if not text:
            raise PatchError("Missing __TEXT,__text section")

        # Index targets by page for O(1) lookup per ADRP instruction
        by_page: Dict[int, List[Tuple[str, int]]] = {}
        results: Dict[str, List[Tuple[int, int]]] = {k: [] for k in target_vas}
        for name, va in target_vas.items():
            by_page.setdefault(va & ~0xFFF, []).append((name, va & 0xFFF))

        n_insns = text.size // 4
        insns = struct.unpack(f"<{n_insns}I", memoryview(self.buf)[text.offset : text.offset + n_insns * 4])
        text_addr = text.addr
        text_off = text.offset

        for i, insn in enumerate(insns):
            if (insn & 0x9F000000) != 0x90000000:
                continue
            pc = text_addr + i * 4
            immlo = (insn >> 29) & 0x3
            immhi = (insn >> 5) & 0x7FFFF
            imm = (immhi << 2) | immlo
            if imm & (1 << 20):
                imm -= 1 << 21
            page = (pc & ~0xFFF) + (imm << 12)
            cands = by_page.get(page)
            if not cands:
                continue
            rd = insn & 0x1F
            limit = min(6, n_insns - i)
            for j in range(1, limit):
                ni = insns[i + j]
                if (ni & 0xFFC00000) == 0x91000000:
                    rn = (ni >> 5) & 0x1F
                    if rn == rd:
                        imm12 = (ni >> 10) & 0xFFF
                        for name, poff in cands:
                            if imm12 == poff:
                                results[name].append((pc, text_off + i * 4))
                        break
        return results

    def find_function_start(self, code_va: int) -> int:
        """Locate enclosing function start via LC_FUNCTION_STARTS or prologue walk."""
        if self.function_starts:
            idx = bisect.bisect_right(self.function_starts, code_va) - 1
            if idx >= 0:
                fstart = self.function_starts[idx]
                if 0 <= (code_va - fstart) <= 0x2000:
                    return fstart

        # Fallback: walk backwards up to 0x1000 bytes looking for arm64 prologue
        text = self.sections[("__TEXT", "__text")]
        cur_va = code_va
        min_va = max(text.addr, code_va - 0x1000)
        while cur_va >= min_va:
            off = self.va_to_offset(cur_va)
            if off is None or off + 8 > len(self.buf):
                break
            i0, i1 = struct.unpack("<II", self.buf[off : off + 8])
            if _is_arm64_prologue(i0, i1) or (i0 == INSN_MOV_W0_0 and i1 == INSN_RET):
                return cur_va
            cur_va -= 4
        raise PatchError(f"Unable to locate enclosing function prologue for {hex(code_va)}")

    def find_objc_method_imp(self, class_name: str, selector_name: str) -> int:
        """Locate ObjC method IMP VA from __objc_classlist / __objc_methlist."""
        matches: List[int] = []
        for seg_name in ("__DATA_CONST", "__DATA"):
            sect = self.sections.get((seg_name, "__objc_classlist"))
            if not sect:
                continue
            for pos in range(sect.offset, sect.offset + sect.size, 8):
                raw = struct.unpack("<Q", self.buf[pos : pos + 8])[0]
                cls_va = self.decode_ptr(raw)
                cls_off = self.va_to_offset(cls_va)
                if cls_off is None or cls_off + 40 > len(self.buf):
                    continue
                bits = struct.unpack("<Q", self.buf[cls_off + 32 : cls_off + 40])[0]
                ro_va = self.decode_ptr(bits & ~0x7)
                ro_off = self.va_to_offset(ro_va)
                if ro_off is None or ro_off + 40 > len(self.buf):
                    continue
                name_raw, methods_raw = struct.unpack("<QQ", self.buf[ro_off + 24 : ro_off + 40])
                name_va = self.decode_ptr(name_raw)
                name_off = self.va_to_offset(name_va)
                if name_off is None:
                    continue
                if self.read_cstr(name_off) != class_name:
                    continue
                ml_va = self.decode_ptr(methods_raw)
                if not ml_va:
                    continue
                for sel, imp_va in self._parse_methlist(ml_va):
                    if sel == selector_name:
                        matches.append(imp_va)

        if not matches:
            raise PatchError(f"ObjC method {class_name}.{selector_name} not found")
        if len(set(matches)) != 1:
            raise PatchError(f"Ambiguous ObjC method {class_name}.{selector_name}: {[hex(x) for x in matches]}")
        return matches[0]

    def _parse_methlist(self, ml_va: int) -> List[Tuple[str, int]]:
        ml_off = self.va_to_offset(ml_va)
        if ml_off is None or ml_off + 8 > len(self.buf):
            return []
        entsize_flags, count = struct.unpack("<II", self.buf[ml_off : ml_off + 8])
        is_rel = bool(entsize_flags & 0x80000000)
        is_direct_sel = bool(entsize_flags & 0x40000000)
        entsize = entsize_flags & 0xFFFF
        if entsize == 0:
            return []

        methods: List[Tuple[str, int]] = []
        cur_off = ml_off + 8
        cur_va = ml_va + 8
        for _ in range(count):
            if cur_off + entsize > len(self.buf):
                break
            if is_rel:
                name_rel, _types_rel, imp_rel = struct.unpack("<iii", self.buf[cur_off : cur_off + 12])
                name_ptr_va = cur_va + name_rel
                if is_direct_sel:
                    sel_va = name_ptr_va
                else:
                    p_off = self.va_to_offset(name_ptr_va)
                    if p_off is None:
                        cur_off += entsize
                        cur_va += entsize
                        continue
                    raw_p = struct.unpack("<Q", self.buf[p_off : p_off + 8])[0]
                    sel_va = self.decode_ptr(raw_p)
                    if self.va_to_offset(sel_va) is None:
                        sel_va = name_ptr_va
                sel_off = self.va_to_offset(sel_va)
                sel = self.read_cstr(sel_off) if sel_off is not None else ""
                imp_va = (cur_va + 8) + imp_rel
                methods.append((sel, imp_va))
            else:
                name_raw, _types_raw, imp_raw = struct.unpack("<QQQ", self.buf[cur_off : cur_off + 24])
                sel_va = self.decode_ptr(name_raw)
                imp_va = self.decode_ptr(imp_raw)
                sel_off = self.va_to_offset(sel_va)
                sel = self.read_cstr(sel_off) if sel_off is not None else ""
                methods.append((sel, imp_va))
            cur_off += entsize
            cur_va += entsize
        return methods


def _is_arm64_sub_sp(insn: int) -> bool:
    """True if insn is `sub sp, sp, #imm` (64-bit immediate)."""
    # 1 1 0 1 0 0 0 1 00 imm12(12) Rn=31(5) Rd=31(5) => (insn & 0xFFC003FF) == 0xD10003FF
    return (insn & 0xFFC003FF) == 0xD10003FF


def _is_arm64_stp_sp(insn: int) -> bool:
    """True if insn is a 64-bit `stp xA, xB, [sp, ...]` (signed offset or pre-index)."""
    # pre-index:  0xA9800000 mask 0xFFC003E0 == 0xA98003E0 (Rn=31)
    # signed off: 0xA9000000 mask 0xFFC003E0 == 0xA90003E0 (Rn=31)
    return (insn & 0xFF4003E0) == 0xA90003E0


def _is_arm64_pacibsp(insn: int) -> bool:
    return insn in (0xD503237F, 0xD503233F)


def _is_arm64_prologue(i0: int, i1: int) -> bool:
    if _is_arm64_pacibsp(i0):
        return _is_arm64_sub_sp(i1) or _is_arm64_stp_sp(i1)
    if _is_arm64_sub_sp(i0) and _is_arm64_stp_sp(i1):
        return True
    if _is_arm64_stp_sp(i0) and (_is_arm64_stp_sp(i1) or _is_arm64_sub_sp(i1) or (i1 & 0xFFC003FF) == 0x910003FD):
        return True
    return False


def resolve_app_binary(path: Path) -> Tuple[Path, Optional[Path], Optional[str]]:
    """Accept either an .app bundle or direct Mach-O binary path."""
    if path.is_dir() and path.suffix == ".app":
        bin_path = path / "Contents" / "MacOS" / "Arc"
        info_plist = path / "Contents" / "Info.plist"
        version = None
        if info_plist.exists():
            try:
                with open(info_plist, "rb") as f:
                    plist = plistlib.load(f)
                short_ver = plist.get("CFBundleShortVersionString", "")
                build_ver = plist.get("CFBundleVersion", "")
                version = f"{short_ver} ({build_ver})" if build_ver else short_ver
            except Exception:
                version = None
        if not bin_path.exists():
            raise PatchError(f"Arc executable not found inside bundle: {bin_path}")
        return bin_path, path, version
    if path.is_file():
        return path, None, None
    raise PatchError(f"Path does not exist: {path}")


def inspect_binary(raw: bytes, binary_label: str = "<memory>", app_version: Optional[str] = None) -> InspectionReport:
    """Dynamically locate and validate all required code and hostname targets."""
    macho = MachOArm64(raw)
    code_targets: List[CodeTarget] = []

    # Collect required string VAs for single-pass ADRP+ADD scan
    str_vas: Dict[str, int] = {}
    prompt_va = macho.find_string_va(USER_STATUS_MARKERS[0])
    if prompt_va is None:
        raise PatchError("Required string not found: Firebase UserID sign-out prompt")
    str_vas["user_status_prompt"] = prompt_va

    swift_file_va = macho.find_string_va(USER_STATUS_MARKERS[2])
    if swift_file_va is not None:
        str_vas["user_status_file"] = swift_file_va

    for flag_name, _ in FLAG_STRINGS:
        fva = macho.find_string_va(flag_name.encode("ascii") + b"\x00")
        if fva is None:
            raise PatchError(f"Required LaunchDarkly flag string not found: {flag_name}")
        str_vas[flag_name] = fva

    xrefs = macho.find_adrp_add_xrefs_multi(str_vas)

    # 1. userStatus(client:)
    prompt_xrefs = xrefs["user_status_prompt"]
    if len(prompt_xrefs) != 1:
        raise PatchError(
            f"Expected exactly 1 xref to userStatus prompt string, found {len(prompt_xrefs)}"
        )
    prompt_xref_va, _ = prompt_xrefs[0]
    user_status_va = macho.find_function_start(prompt_xref_va)
    user_status_off = macho.va_to_offset(user_status_va)
    if user_status_off is None:
        raise PatchError(f"Could not map userStatus VA {hex(user_status_va)} to file offset")

    # Cross-check that AuthSession+UserStatus.swift xref also falls in the same function if present
    if "user_status_file" in xrefs and xrefs["user_status_file"]:
        same_fn = any(
            user_status_va <= xva < prompt_xref_va + 0x400
            for xva, _ in xrefs["user_status_file"]
        )
        if not same_fn:
            raise PatchError("AuthSession+UserStatus.swift xrefs do not match userStatus function")

    u0, u1 = struct.unpack("<II", macho.buf[user_status_off : user_status_off + 8])
    cur_bytes = macho.buf[user_status_off : user_status_off + 8]
    if cur_bytes == PATCH_USER_STATUS:
        us_status = "already_patched"
    elif _is_arm64_prologue(u0, u1):
        us_status = "unpatched"
    else:
        raise PatchError(
            f"Unexpected prologue at userStatus {hex(user_status_va)}: {cur_bytes.hex()}"
        )

    code_targets.append(
        CodeTarget(
            name="userStatus(client:)",
            va=user_status_va,
            file_offset=user_status_off,
            current_bytes=cur_bytes,
            patch_bytes=PATCH_USER_STATUS,
            status=us_status,
            detail=f"xref={hex(prompt_xref_va)} -> mov w0,#0; ret",
        )
    )

    # 2. arc-farewell-banner-enabled & arc-force-sign-out-enabled flag metadata functions
    for flag_name, _expect_true in FLAG_STRINGS:
        flag_xrefs = xrefs[flag_name]
        if not flag_xrefs:
            raise PatchError(f"No ADRP+ADD xrefs found for flag '{flag_name}'")
        matched_sites: List[Tuple[int, int, int]] = []
        for xva, xoff in flag_xrefs:
            # Scan 1..12 instructions after xref for `mov w2, #0x201/#0x200` followed by `ret`
            for k in range(1, 12):
                pos = xoff + k * 4
                if pos + 8 > len(macho.buf):
                    break
                i0, i1 = struct.unpack("<II", macho.buf[pos : pos + 8])
                if i0 in (INSN_MOV_W2_0X201, INSN_MOV_W2_0X200) and i1 == INSN_RET:
                    matched_sites.append((xva + k * 4, pos, i0))
                    break
        if len(matched_sites) != 1:
            raise PatchError(
                f"Expected exactly 1 metadata getter site for '{flag_name}', found {len(matched_sites)}"
            )
        site_va, site_off, insn = matched_sites[0]
        cur = struct.pack("<I", insn)
        st = "already_patched" if insn == INSN_MOV_W2_0X200 else "unpatched"
        code_targets.append(
            CodeTarget(
                name=f"flag:{flag_name}",
                va=site_va,
                file_offset=site_off,
                current_bytes=cur,
                patch_bytes=PATCH_FLAG_FALSE,
                status=st,
                detail="mov w2,#0x200 (default=false)",
            )
        )

    # 3. _TtC3Arc11AppDelegate.signOut: via ObjC metadata
    signout_va = macho.find_objc_method_imp("_TtC3Arc11AppDelegate", "signOut:")
    signout_off = macho.va_to_offset(signout_va)
    if signout_off is None:
        raise PatchError(f"Could not map AppDelegate.signOut: VA {hex(signout_va)} to file offset")
    s0, s1 = struct.unpack("<II", macho.buf[signout_off : signout_off + 8])
    cur_so = macho.buf[signout_off : signout_off + 4]
    if s0 == INSN_RET:
        so_status = "already_patched"
    elif _is_arm64_prologue(s0, s1):
        so_status = "unpatched"
    else:
        raise PatchError(
            f"Unexpected instruction at AppDelegate.signOut: {hex(signout_va)}: {s0:#x} {s1:#x}"
        )

    code_targets.append(
        CodeTarget(
            name="_TtC3Arc11AppDelegate.signOut:",
            va=signout_va,
            file_offset=signout_off,
            current_bytes=cur_so,
            patch_bytes=PATCH_RET,
            status=so_status,
            detail="ret (disable menu Sign Out)",
        )
    )

    # 4. Backend hostnames (exact-length in-place replacement; longest-first non-overlapping)
    host_targets: List[HostTarget] = []
    claimed_ranges: List[Tuple[int, int]] = []
    for host in BACKEND_HOSTNAMES:
        needle = host.encode("ascii")
        repl = make_invalid_host(host)
        offsets: List[int] = []
        start = 0
        while True:
            idx = macho.buf.find(needle, start)
            if idx == -1:
                break
            end = idx + len(needle)
            overlaps = any(not (end <= s or idx >= e) for s, e in claimed_ranges)
            if not overlaps:
                offsets.append(idx)
                claimed_ranges.append((idx, end))
            start = idx + 1
        status = "unpatched" if offsets else "already_patched"
        host_targets.append(
            HostTarget(
                hostname=host,
                replacement=repl,
                offsets=offsets,
                status=status,
            )
        )

    notes = [
        "Swift UI sign-out helpers (AppData+Auth.swift / onSignOutTapped / didClickSignOut) "
        "exist only in stripped reflection metadata; pair AppDelegate.signOut: patch with "
        "`arc-forever lock-auth` (chflags uchg) and pre-launch auto-restore from backup."
    ]

    return InspectionReport(
        binary_path=binary_label,
        app_version=app_version,
        is_universal=macho.is_universal,
        arm64_slice_offset=macho.slice_offset,
        arm64_slice_size=macho.slice_size,
        code_targets=code_targets,
        host_targets=host_targets,
        notes=notes,
    )


def apply_patches_to_arm64_bytes(raw: bytes) -> Tuple[bytes, InspectionReport]:
    """Validate and apply all code and hostname patches to an arm64 (or universal) Mach-O.

    Returns the patched thin arm64 binary bytes and the pre-patch InspectionReport.
    Fail-closed: raises PatchError before mutating anything if validation fails.
    """
    report = inspect_binary(raw)
    macho = MachOArm64(raw)
    out = bytearray(macho.buf)

    for ct in report.code_targets:
        if ct.status == "unpatched":
            assert len(ct.patch_bytes) == len(ct.current_bytes)
            out[ct.file_offset : ct.file_offset + len(ct.patch_bytes)] = ct.patch_bytes

    for ht in report.host_targets:
        repl_bytes = ht.replacement.encode("ascii")
        assert len(repl_bytes) == len(ht.hostname.encode("ascii"))
        for off in ht.offsets:
            out[off : off + len(repl_bytes)] = repl_bytes

    # Post-patch verification: inspect the resulting binary to guarantee all targets are patched
    post = inspect_binary(bytes(out))
    remaining_code = [t.name for t in post.code_targets if t.status != "already_patched"]
    remaining_hosts = [h.hostname for h in post.host_targets if h.status != "already_patched"]
    if remaining_code or remaining_hosts:
        raise PatchError(
            f"Post-patch verification failed: code={remaining_code}, hosts={remaining_hosts}"
        )
    return bytes(out), report


def backup_state_files(
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
) -> Path:
    """Create a timestamped backup snapshot of Arc state JSON files."""
    ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_root / f"pre-patch-{ts}"
    dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for name in STATE_FILES:
        src = support_dir / name
        if src.exists():
            shutil.copy2(src, dest / name)
            copied += 1
    if copied == 0:
        raise PatchError(f"No Arc state files found in {support_dir}")
    return dest


def patch_app_plists(app_bundle: Path) -> None:
    """Update Info.plist and GoogleService-Info.plist in the copied offline bundle."""
    info_plist = app_bundle / "Contents" / "Info.plist"
    if not info_plist.exists():
        raise PatchError(f"Missing Info.plist: {info_plist}")
    with open(info_plist, "rb") as f:
        info = plistlib.load(f)
    info["SUEnableAutomaticChecks"] = False
    info["SUAutomaticallyUpdate"] = False
    info["SUFeedURL"] = "https://releases.arc.invalid/updates.xml"
    info["CFBundleDisplayName"] = "Arc Offline"
    with open(info_plist, "wb") as f:
        plistlib.dump(info, f, fmt=plistlib.FMT_XML)

    google_plist = app_bundle / "Contents" / "Resources" / "GoogleService-Info.plist"
    if google_plist.exists():
        with open(google_plist, "rb") as f:
            ginfo = plistlib.load(f)
        ginfo["DATABASE_URL"] = "https://bcny-arc-server.invalid"
        with open(google_plist, "wb") as f:
            plistlib.dump(ginfo, f, fmt=plistlib.FMT_XML)


def strip_bundle_detritus(app_bundle: Path) -> None:
    """Remove Finder custom icon (`Icon\\r`) and extended attributes that break macOS codesign."""
    custom_icon = app_bundle / "Icon\r"
    if custom_icon.exists() or custom_icon.is_symlink():
        custom_icon.unlink()
    if shutil.which("xattr"):
        # Clear FinderInfo / ResourceFork / quarantine xattrs; ignore non-removable SIP xattrs
        subprocess.run(["xattr", "-cr", str(app_bundle)], check=False, capture_output=True)


def adhoc_resign_app(app_bundle: Path, entitlements: Path = ENTITLEMENTS_PATH) -> None:
    """Ad-hoc re-sign top-level .app bundle ONLY (no --deep) and verify."""
    if not entitlements.exists():
        raise PatchError(f"Missing entitlements template: {entitlements}")
    strip_bundle_detritus(app_bundle)
    subprocess.run(
        [
            "codesign",
            "--force",
            "--sign",
            "-",
            "--entitlements",
            str(entitlements),
            str(app_bundle),
        ],
        check=True,
    )
    subprocess.run(["codesign", "--verify", "--verbose=2", str(app_bundle)], check=True)


def patch_app_bundle(
    source_app: Path = DEFAULT_ARC_APP,
    dest_app: Path = DEFAULT_OFFLINE_APP,
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    force: bool = False,
    skip_backup: bool = False,
    allow_running: bool = False,
) -> Tuple[InspectionReport, Optional[Path]]:
    """Copy Arc.app -> Arc-Offline.app, patch arm64 binary & plists, ad-hoc sign, and verify."""
    if source_app.resolve() == dest_app.resolve():
        raise PatchError("Refusing to patch source app in-place; specify a separate destination .app")

    ensure_arc_not_running("patch", allow_running=allow_running, app_path=dest_app, error_cls=PatchError)

    bin_path, bundle_path, version = resolve_app_binary(source_app)
    if bundle_path is None:
        raise PatchError("`patch` requires a source .app bundle path (e.g. /Applications/Arc.app)")

    # Fail-closed validation BEFORE copying or modifying anything on disk
    raw = bin_path.read_bytes()
    patched_arm64, report = apply_patches_to_arm64_bytes(raw)
    report.binary_path = str(bin_path)
    report.app_version = version

    if dest_app.exists():
        if not force:
            raise PatchError(f"Destination already exists: {dest_app} (pass --force to overwrite)")
        shutil.rmtree(dest_app)

    backup_dir: Optional[Path] = None
    if not skip_backup and support_dir.exists() and any((support_dir / name).exists() for name in STATE_FILES):
        backup_dir = backup_state_files(support_dir=support_dir, backup_root=backup_root)

    # Copy bundle preserving symlinks & permissions without resource forks / FinderInfo detritus
    if shutil.which("ditto"):
        subprocess.run(["ditto", "--norsrc", str(source_app), str(dest_app)], check=True)
    else:
        shutil.copytree(source_app, dest_app, symlinks=True)

    dest_bin = dest_app / "Contents" / "MacOS" / "Arc"
    # Replace executable with the patched thin arm64 slice so Rosetta can never launch unpatched x86_64
    dest_bin.write_bytes(patched_arm64)
    os.chmod(dest_bin, 0o755)

    patch_app_plists(dest_app)
    adhoc_resign_app(dest_app)
    return report, backup_dir


def lock_auth_state(
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    unlock: bool = False,
    allow_running: bool = False,
) -> dict:
    """Protect StorableAuthState.json with a backup copy + macOS chflags uchg."""
    ensure_arc_not_running(
        "lock-auth --unlock" if unlock else "lock-auth",
        allow_running=allow_running,
        error_cls=PatchError,
    )
    auth_file = support_dir / "StorableAuthState.json"
    if not auth_file.exists():
        raise PatchError(f"StorableAuthState.json not found: {auth_file}")

    guard_backup = backup_root / "StorableAuthState.guard.json"
    if not unlock:
        backup_root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(auth_file, guard_backup)
        subprocess.run(["chflags", "uchg", str(auth_file)], check=True)
        return {"action": "locked", "path": str(auth_file), "backup": str(guard_backup)}
    subprocess.run(["chflags", "nouchg", str(auth_file)], check=True)
    return {"action": "unlocked", "path": str(auth_file)}


def format_report(report: InspectionReport) -> str:
    lines = [
        f"Binary: {report.binary_path}",
        f"Version: {report.app_version or 'unknown'}",
        f"Format: {'universal (arm64 @ ' + hex(report.arm64_slice_offset) + ')' if report.is_universal else 'thin arm64'} "
        f"({report.arm64_slice_size:,} bytes)",
        "",
        "Code targets:",
    ]
    for t in report.code_targets:
        lines.append(
            f"  [{t.status:15s}] {t.name:32s} VA={hex(t.va)} off={hex(t.file_offset)} "
            f"cur={t.current_bytes.hex()} -> {t.patch_bytes.hex()} ({t.detail})"
        )
    lines.append("")
    lines.append("Backend hostnames:")
    for h in report.host_targets:
        lines.append(
            f"  [{h.status:15s}] {h.hostname:45s} hits={len(h.offsets):2d} -> {h.replacement}"
        )
    if report.notes:
        lines.append("")
        lines.append("Notes:")
        for n in report.notes:
            lines.append(f"  - {n}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Arc Browser dynamic arm64 offline patcher")
    sub = p.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Read-only inspection of Arc.app or Arc Mach-O binary")
    p_ins.add_argument("target", nargs="?", default=str(DEFAULT_ARC_APP), help="Path to Arc.app or Mach-O binary")
    p_ins.add_argument("--json", action="store_true", help="Emit JSON output")

    p_pat = sub.add_parser("patch", help="Copy Arc.app to Arc-Offline.app and apply offline patches")
    p_pat.add_argument("source_pos", nargs="?", metavar="source", help="Source Arc.app bundle (default /Applications/Arc.app)")
    p_pat.add_argument("--source", dest="source_opt", default=None, help="Source Arc.app bundle")
    p_pat.add_argument("-o", "--output", "--dest", dest="dest", default=str(DEFAULT_OFFLINE_APP), help="Destination offline .app bundle")
    p_pat.add_argument("--dry-run", action="store_true", help="Inspect only; do not copy or modify anything")
    p_pat.add_argument("--force", action="store_true", help="Overwrite destination .app if it exists")
    p_pat.add_argument("--skip-backup", action="store_true", help="Skip backing up ~/Library/Application Support/Arc")
    p_pat.add_argument("--support-dir", default=str(DEFAULT_ARC_SUPPORT), help="Arc support dir (default ~/Library/Application Support/Arc)")
    p_pat.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_ROOT), help="Backup root directory (default ~/.config/arc-forever/backups)")
    p_pat.add_argument(
        "--init-auth-if-missing",
        action="store_true",
        help="Synthesize local StorableAuthState.json if missing, empty, or signed out",
    )
    p_pat.add_argument(
        "--lock-auth",
        action="store_true",
        help="Also back up and lock StorableAuthState.json with chflags uchg after patching",
    )
    p_pat.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow patching/auth writes even if Arc or destination app is currently running",
    )
    p_pat.add_argument("--json", action="store_true", help="Emit JSON output")

    p_lock = sub.add_parser("lock-auth", help="Back up and lock StorableAuthState.json with chflags uchg")
    p_lock.add_argument("--support-dir", default=str(DEFAULT_ARC_SUPPORT))
    p_lock.add_argument("--unlock", action="store_true", help="Remove uchg immutable flag")
    p_lock.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow locking/unlocking even if Arc / Arc Offline is currently running",
    )
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            bin_path, _bundle, version = resolve_app_binary(Path(args.target))
            report = inspect_binary(bin_path.read_bytes(), str(bin_path), version)
            if args.json:
                print(json.dumps(report.to_dict(), indent=2))
            else:
                print(format_report(report))
            return 0

        if args.command == "patch":
            if args.source_pos and args.source_opt and Path(args.source_pos) != Path(args.source_opt):
                raise PatchError(
                    f"Conflicting source paths: positional '{args.source_pos}' vs --source '{args.source_opt}'"
                )
            source_path = Path(args.source_opt or args.source_pos or DEFAULT_ARC_APP)
            support_dir = Path(args.support_dir).expanduser()
            backup_root = Path(args.backup_dir).expanduser()

            from sync.rescue import init_auth_if_needed, inspect_auth_state

            def _handle_auth(dry_run: bool) -> Tuple[Optional[dict], Optional[str]]:
                auth_info = inspect_auth_state(support_dir / "StorableAuthState.json")
                if auth_info["has_valid_session"]:
                    return None, None
                if args.init_auth_if_missing:
                    return (
                        init_auth_if_needed(
                            support_dir=support_dir,
                            backup_root=backup_root,
                            dry_run=dry_run,
                            allow_running=args.allow_running,
                        ),
                        None,
                    )
                return (
                    None,
                    f"StorableAuthState.json is currently {auth_info['status']} ({auth_info['path']}). "
                    "Run `arc-forever init-offline-auth --lock` (or re-run with `--init-auth-if-missing`) "
                    "to bypass the post-shutdown login screen.",
                )

            if args.dry_run:
                bin_path, _bundle, version = resolve_app_binary(source_path)
                report = inspect_binary(bin_path.read_bytes(), str(bin_path), version)
                auth_init_res, auth_notice = _handle_auth(dry_run=True)
                if args.json:
                    out_obj = report.to_dict()
                    if auth_init_res is not None:
                        out_obj["offline_auth"] = auth_init_res
                    if auth_notice is not None:
                        out_obj["auth_notice"] = auth_notice
                    if args.lock_auth:
                        out_obj["would_lock_auth"] = True
                    print(json.dumps(out_obj, indent=2))
                else:
                    print("[DRY RUN] No files modified.\n")
                    print(format_report(report))
                    if auth_init_res is not None:
                        print(f"\n[DRY RUN] Would initialize offline StorableAuthState.json at: {auth_init_res['path']}")
                    elif auth_notice is not None:
                        print(f"\nNote: {auth_notice}")
                    if args.lock_auth:
                        print(f"\n[DRY RUN] Would lock StorableAuthState.json under: {support_dir}")
                return 0

            if args.init_auth_if_missing or args.lock_auth:
                ensure_arc_not_running("patch", allow_running=args.allow_running, error_cls=PatchError)

            report, backup_dir = patch_app_bundle(
                source_app=source_path,
                dest_app=Path(args.dest),
                support_dir=support_dir,
                backup_root=backup_root,
                force=args.force,
                skip_backup=args.skip_backup,
                allow_running=args.allow_running,
            )
            auth_init_res, auth_notice = _handle_auth(dry_run=False)
            auth_lock_res = (
                lock_auth_state(
                    support_dir=support_dir,
                    backup_root=backup_root,
                    unlock=False,
                    allow_running=args.allow_running,
                )
                if args.lock_auth
                else None
            )
            if args.json:
                print(
                    json.dumps(
                        {
                            "report": report.to_dict(),
                            "backup_dir": str(backup_dir) if backup_dir else None,
                            "offline_auth": auth_init_res,
                            "auth_lock": auth_lock_res,
                            "auth_notice": auth_notice,
                        },
                        indent=2,
                    )
                )
            else:
                print(f"Patched offline app created at: {args.dest}")
                if backup_dir:
                    print(f"State backup saved at: {backup_dir}")
                if auth_init_res is not None:
                    print(f"Offline auth initialized at: {auth_init_res['path']}")
                elif auth_notice is not None:
                    print(f"Note: {auth_notice}")
                if auth_lock_res is not None:
                    print(f"Auth state locked at: {auth_lock_res['path']}")
                print()
                print(format_report(report))
            return 0

        if args.command == "lock-auth":
            res = lock_auth_state(
                support_dir=Path(args.support_dir),
                unlock=args.unlock,
                allow_running=args.allow_running,
            )
            print(json.dumps(res, indent=2))
            return 0

    except PatchError as exc:
        print(f"ERROR (fail-closed): {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: command failed ({exc.returncode}): {exc.cmd}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
