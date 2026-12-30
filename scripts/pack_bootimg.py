#!/usr/bin/env python3
"""Pack, patch DTBO sink, and verify Android Boot Image v2 for OnePlus 8T (kebab / sm8250)."""

import argparse
import gzip
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

BOOT_MAGIC = b"ANDROID!"
PAGE_SIZE = 4096
KERNEL_ADDR = 0x00008000
RAMDISK_ADDR = 0x01000000
SECOND_ADDR = 0x00000000
TAGS_ADDR = 0x00000100
DTB_ADDR = 0x01F00000
HEADER_VERSION = 2
HEADER_SIZE_V2 = 1660
OS_VERSION = 0
MAX_BOOTIMG_SIZE = 96 * 1024 * 1024  # boot_a / boot_b partition size on OnePlus 8T

HEADER_V0_FMT = "<8s10I16s512s32s1024s"
HEADER_V2_TAIL_FMT = "<IQIIQ"  # rec_dtbo_size, rec_dtbo_offset, header_size, dtb_size, dtb_addr
FDT_MAGIC = b"\xd0\x0d\xfe\xed"

DEFAULT_CMDLINE = (
    "root=UUID=c947f9a2-adc3-4fad-8064-cf368abf63fd "
    "slot_suffix=_a clk_ignore_unused pd_ignore_unused"
)

SINK_NAME = "oplus-sink"
SINK_PATH = f"/{SINK_NAME}"


def pad_to_page(data: bytes, page_size: int = PAGE_SIZE) -> bytes:
    rem = len(data) % page_size
    if rem == 0:
        return data
    return data + b"\x00" * (page_size - rem)


def compute_boot_id(kernel: bytes, ramdisk: bytes, dtb: bytes) -> bytes:
    h = hashlib.sha1()
    for blob in (kernel, ramdisk, b"", b"", dtb):
        h.update(blob)
        h.update(struct.pack("<I", len(blob)))
    return h.digest().ljust(32, b"\x00")


def gzip_if_needed(raw: bytes) -> bytes:
    if raw[:2] == b"\x1f\x8b":
        return raw
    return gzip.compress(raw, compresslevel=9, mtime=0)


def load_labels(labels_path: str) -> list[str]:
    seen = set()
    labels = []
    with open(labels_path, "r", encoding="utf-8") as f:
        for line in f:
            lbl = line.strip()
            if not lbl or lbl.startswith("#") or lbl in seen:
                continue
            seen.add(lbl)
            labels.append(lbl)
    if not labels:
        raise ValueError(f"No labels loaded from {labels_path}")
    return labels


def patch_dtb_with_oplus_sink(base_dtb_path: str, labels_path: str, out_dtb_path: str) -> None:
    """Inject stock OnePlus 8T root matching props, /oplus-sink, and /__symbols__ into DTB."""
    if not shutil.which("dtc"):
        raise RuntimeError("dtc is required to patch DTB with /oplus-sink")

    labels = load_labels(labels_path)
    with tempfile.TemporaryDirectory() as tmp:
        dts_in = os.path.join(tmp, "base.dts")
        dts_out = os.path.join(tmp, "patched.dts")
        subprocess.run(
            ["dtc", "-q", "-I", "dtb", "-O", "dts", "-o", dts_in, base_dtb_path],
            check=True,
        )
        with open(dts_in, "r", encoding="utf-8", errors="replace") as f:
            dts_text = f.read()

        if re.search(r"^\s*oplus-sink\s*\{", dts_text, re.MULTILINE) or re.search(
            r"^\s*__symbols__\s*\{", dts_text, re.MULTILINE
        ):
            raise RuntimeError(
                f"{base_dtb_path} already contains /{SINK_NAME} or /__symbols__; "
                "pass --skip-oplus-patch if already patched."
            )

        phandles = [int(m, 16) for m in re.findall(r"\bphandle\s*=\s*<(0x[0-9a-fA-F]+)>", dts_text)]
        if not phandles:
            raise RuntimeError(f"No existing phandles found in {base_dtb_path}")
        next_ph = max(phandles)

        sink_lines = [
            "",
            "/ {",
            "\toplus,dtsi_no = <0x4d5d>;",
            "\toplus,pcb_range = <0x0 0x38>;",
            "\toppo,pcb_range = <0x0 0x38>;",
            "\toem,project-id = <0x4d5d 0x5149>;",
            "\toem,hw-id = <0x15>;",
            "",
            f"\t{SINK_NAME} {{",
            '\t\tstatus = "disabled";',
        ]
        sym_lines = ["", "\t__symbols__ {"]
        for lbl in labels:
            next_ph += 1
            sink_lines.append(
                f'\t\t{lbl} {{ status = "disabled"; phandle = <{hex(next_ph)}>; }};'
            )
            sym_lines.append(f'\t\t{lbl} = "{SINK_PATH}/{lbl}";')
        sink_lines.append("\t};")
        sym_lines.append("\t};")
        sym_lines.append("};")
        sym_lines.append("")

        with open(dts_out, "w", encoding="utf-8", newline="\n") as f:
            f.write(dts_text)
            f.write("\n".join(sink_lines + sym_lines))

        out_dir = os.path.dirname(os.path.abspath(out_dtb_path))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        subprocess.run(
            ["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", out_dtb_path, dts_out],
            check=True,
        )

    print(
        f"Patched DTB {out_dtb_path}: added {len(labels)} /{SINK_NAME} nodes "
        f"(phandles {hex(max(phandles) + 1)}..{hex(next_ph)})"
    )


def pack_bootimg_v2(
    kernel_path: str,
    ramdisk_path: str,
    dtb_path: str,
    output_path: str,
    cmdline: str,
) -> None:
    with open(kernel_path, "rb") as f:
        kernel = gzip_if_needed(f.read())
    with open(ramdisk_path, "rb") as f:
        ramdisk = f.read()
    with open(dtb_path, "rb") as f:
        dtb = f.read()

    if dtb[:4] != FDT_MAGIC:
        raise ValueError(f"DTB missing FDT magic: {dtb[:4].hex()}")

    cmdline_bytes = cmdline.encode("ascii")
    if len(cmdline_bytes) >= 512:
        raise ValueError(f"cmdline too long: {len(cmdline_bytes)} bytes")

    boot_id = compute_boot_id(kernel, ramdisk, dtb)
    header_v0 = struct.pack(
        HEADER_V0_FMT,
        BOOT_MAGIC,
        len(kernel),
        KERNEL_ADDR,
        len(ramdisk),
        RAMDISK_ADDR,
        0,  # second_size
        SECOND_ADDR,
        TAGS_ADDR,
        PAGE_SIZE,
        HEADER_VERSION,
        OS_VERSION,
        b"",  # product name
        cmdline_bytes,
        boot_id,
        b"",  # extra_cmdline
    )
    header_tail = struct.pack(
        HEADER_V2_TAIL_FMT,
        0,  # recovery_dtbo_size
        0,  # recovery_dtbo_offset
        HEADER_SIZE_V2,
        len(dtb),
        DTB_ADDR,
    )
    header = header_v0 + header_tail
    assert len(header) == HEADER_SIZE_V2, f"Unexpected header length: {len(header)}"

    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with open(output_path, "wb") as f:
        f.write(pad_to_page(header))
        f.write(pad_to_page(kernel))
        f.write(pad_to_page(ramdisk))
        f.write(pad_to_page(dtb))

    total_size = os.path.getsize(output_path)
    print(
        f"Packed v2 {output_path}: total={total_size} bytes "
        f"(kernel={len(kernel)}, ramdisk={len(ramdisk)}, dtb={len(dtb)}, id={boot_id[:20].hex()})"
    )


def _check_initrd_magic(ramdisk: bytes) -> str:
    if ramdisk[:2] == b"\x1f\x8b":
        cpio = gzip.decompress(ramdisk)
        assert cpio[:6] in (b"070701", b"070702"), f"gzip initrd not newc cpio: {cpio[:6]!r}"
        return "gzip cpio"
    if ramdisk[:4] == b"\x28\xb5\x2f\xfd":
        return "zstd"
    if ramdisk[:4] == b"\x04\x22\x4d\x18" or ramdisk[:4] == b"\x02\x21\x4c\x18":
        return "lz4"
    if ramdisk[:6] == b"\xfd7zXZ\x00":
        return "xz"
    raise AssertionError(f"Unknown initrd magic: {ramdisk[:8].hex()}")


def verify_bootimg_v2(image_path: str, expected_cmdline: str, require_oplus_sink: bool = True) -> None:
    with open(image_path, "rb") as f:
        data = f.read()

    total_size = len(data)
    if total_size > MAX_BOOTIMG_SIZE:
        raise AssertionError(
            f"boot image exceeds 96 MiB OnePlus 8T boot partition: {total_size} bytes"
        )

    v0_sz = struct.calcsize(HEADER_V0_FMT)
    tail_sz = struct.calcsize(HEADER_V2_TAIL_FMT)
    (
        magic,
        kernel_size,
        kernel_addr,
        ramdisk_size,
        ramdisk_addr,
        second_size,
        second_addr,
        tags_addr,
        page_size,
        header_ver,
        os_ver,
        _name_raw,
        cmdline_raw,
        boot_id,
        _extra_cmdline_raw,
    ) = struct.unpack(HEADER_V0_FMT, data[:v0_sz])
    rec_sz, rec_off, header_size, dtb_size, dtb_addr = struct.unpack(
        HEADER_V2_TAIL_FMT, data[v0_sz : v0_sz + tail_sz]
    )

    assert magic == BOOT_MAGIC, f"Invalid magic: {magic!r}"
    assert page_size == PAGE_SIZE, f"Unexpected page_size: {page_size}"
    assert header_ver == HEADER_VERSION, f"Unexpected header_version: {header_ver}"
    assert header_size == HEADER_SIZE_V2, f"Unexpected header_size: {header_size}"
    assert os_ver == OS_VERSION, f"Unexpected os_version: {os_ver}"
    assert kernel_addr == KERNEL_ADDR, f"Unexpected kernel_addr: {hex(kernel_addr)}"
    assert ramdisk_addr == RAMDISK_ADDR, f"Unexpected ramdisk_addr: {hex(ramdisk_addr)}"
    assert second_size == 0 and second_addr == SECOND_ADDR, "Unexpected second section"
    assert rec_sz == 0 and rec_off == 0, "Unexpected recovery_dtbo section"
    assert tags_addr == TAGS_ADDR, f"Unexpected tags_addr: {hex(tags_addr)}"
    assert dtb_addr == DTB_ADDR, f"Unexpected dtb_addr: {hex(dtb_addr)}"
    assert dtb_size > 40, f"Invalid dtb_size: {dtb_size}"

    cmdline = cmdline_raw.split(b"\x00", 1)[0].decode("ascii")
    assert cmdline == expected_cmdline, f"cmdline mismatch: {cmdline!r} != {expected_cmdline!r}"

    def pages(n: int) -> int:
        return (n + page_size - 1) // page_size

    k_off = page_size
    r_off = k_off + pages(kernel_size) * page_size
    d_off = r_off + pages(ramdisk_size) * page_size
    kernel = data[k_off : k_off + kernel_size]
    ramdisk = data[r_off : r_off + ramdisk_size]
    dtb = data[d_off : d_off + dtb_size]

    assert len(kernel) == kernel_size, "Truncated kernel payload"
    assert len(ramdisk) == ramdisk_size, "Truncated ramdisk payload"
    assert len(dtb) == dtb_size, "Truncated DTB payload"

    expected_id = compute_boot_id(kernel, ramdisk, dtb)
    assert boot_id == expected_id, f"Boot ID mismatch: {boot_id.hex()} != {expected_id.hex()}"

    # Verify gzipped kernel image
    assert kernel[:2] == b"\x1f\x8b", f"Kernel not gzipped: {kernel[:4].hex()}"
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    kernel_image = decomp.decompress(kernel) + decomp.flush()
    assert decomp.eof, "Kernel gzip stream did not reach EOF"
    assert b"Linux version " in kernel_image, "Kernel missing 'Linux version '"
    assert b"IKCFG_ST" in kernel_image, "Kernel missing embedded IKCONFIG"

    # Verify initrd format
    initrd_fmt = _check_initrd_magic(ramdisk)

    # Verify separate v2 DTB
    assert dtb[:4] == FDT_MAGIC, f"DTB missing FDT magic: {dtb[:4].hex()}"
    fdt_totalsize = struct.unpack(">I", dtb[4:8])[0]
    assert fdt_totalsize == dtb_size, f"DTB totalsize mismatch: header={fdt_totalsize} size={dtb_size}"
    assert b"oneplus,kebab" in dtb, "DTB missing 'oneplus,kebab'"
    if require_oplus_sink:
        assert b"oplus-sink" in dtb, "DTB missing '/oplus-sink'"
        assert b"__symbols__" in dtb, "DTB missing '/__symbols__'"
        assert b"oplus,dtsi_no" in dtb, "DTB missing 'oplus,dtsi_no'"
        assert b"oem,project-id" in dtb, "DTB missing 'oem,project-id'"

    ver_idx = kernel_image.find(b"Linux version ")
    ver_line = kernel_image[ver_idx : ver_idx + 180].split(b"\x00", 1)[0].split(b"\n", 1)[0]
    print(f"Verified OK (Header v2): {image_path}")
    print(f"  Total size : {total_size} bytes ({total_size / (1024 * 1024):.2f} MiB / 96.00 MiB max)")
    print(f"  Kernel     : {ver_line.decode('ascii', errors='replace')}")
    print(f"  Ramdisk    : {len(ramdisk)} bytes ({initrd_fmt})")
    print(f"  DTB size   : {len(dtb)} bytes (oneplus,kebab + oplus-sink={require_oplus_sink})")
    print(f"  Cmdline    : {cmdline}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pack/verify Android Boot Image v2 with OnePlus /oplus-sink DTB patch"
    )
    parser.add_argument("--kernel", help="Path to Image or Image.gz")
    parser.add_argument("--ramdisk", help="Path to initrd image")
    parser.add_argument("--dtb", required=True, help="Path to base or patched sm8250-oneplus-kebab.dtb")
    parser.add_argument("--labels", help="Path to oplus-dtbo-labels.txt for /oplus-sink patching")
    parser.add_argument("--skip-oplus-patch", action="store_true", help="Use --dtb verbatim without patching")
    parser.add_argument("--patch-dtb-only", help="Only output the patched DTB to this path and exit")
    parser.add_argument("--output", help="Output boot.img path")
    parser.add_argument("--cmdline", default=DEFAULT_CMDLINE, help="Kernel command line")
    parser.add_argument("--verify", action="store_true", help="Verify output image after packing")
    args = parser.parse_args()

    if args.patch_dtb_only:
        if not args.labels:
            parser.error("--patch-dtb-only requires --labels")
        patch_dtb_with_oplus_sink(args.dtb, args.labels, args.patch_dtb_only)
        return 0

    if not args.kernel or not args.ramdisk or not args.output:
        parser.error("--kernel, --ramdisk, and --output are required unless using --patch-dtb-only")

    with tempfile.TemporaryDirectory() as tmp:
        dtb_to_use = args.dtb
        if args.labels and not args.skip_oplus_patch:
            dtb_to_use = os.path.join(tmp, "kebab-oplus.dtb")
            patch_dtb_with_oplus_sink(args.dtb, args.labels, dtb_to_use)
        pack_bootimg_v2(args.kernel, args.ramdisk, dtb_to_use, args.output, args.cmdline)

    if args.verify:
        require_sink = bool(args.labels) or args.skip_oplus_patch
        verify_bootimg_v2(args.output, args.cmdline, require_oplus_sink=require_sink)
    return 0


if __name__ == "__main__":
    sys.exit(main())
