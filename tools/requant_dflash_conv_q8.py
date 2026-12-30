#!/usr/bin/env python3
"""
Surgical DFlash-2 GGUF re-quantizer: ONLY re-quantizes the 10 hot F16 conv_proj
tensors (blk.*.attn_conv_proj.weight, blk.*.ffn_conv_proj.weight) and
selector_hidden.weight from F16 -> Q8_0 using libggml-base.so.1.
Leaves selector_predecessor.weight / selector_successor.weight (for -otd CPU),
all conv_base tensors, all norms, and all Q2_K/Q3_K/Q4_K weights byte-for-byte
identical (verified with SHA-256).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import struct
import sys
import time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import requant_embd as rq  # noqa: E402

GGML_TYPE_F16 = 1
GGML_TYPE_Q8_0 = 8
Q8_0_BLOCK_ELEMS = 32
Q8_0_BLOCK_BYTES = 34

DEFAULT_SRC = os.path.expanduser(
    "~/AI/muse-glimmer-engine/models/Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-b13806.gguf"
)
DEFAULT_DST = os.path.expanduser(
    "~/AI/muse-glimmer-engine/models/Muse-Glimmer-1.5-30B-DFlash-Q2_K_smart-convQ8_0.gguf"
)


def is_target_tensor(name: str) -> bool:
    if name == "selector_hidden.weight":
        return True
    if name.startswith("blk.") and (
        name.endswith(".attn_conv_proj.weight") or name.endswith(".ffn_conv_proj.weight")
    ):
        return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--dst", default=DEFAULT_DST)
    ap.add_argument("--libggml", default="")
    ap.add_argument("--report", default="")
    args = ap.parse_args()

    lib_path = rq._auto_find_libggml(args.libggml)
    if sys.platform.startswith("win") and hasattr(os, "add_dll_directory"):
        lib_dir = os.path.dirname(os.path.abspath(lib_path))
        if os.path.isdir(lib_dir):
            os.add_dll_directory(lib_dir)
    lib = ctypes.CDLL(lib_path)
    lib.ggml_quantize_init.argtypes = [ctypes.c_int]
    lib.ggml_quantize_init.restype = None
    lib.ggml_quantize_init(GGML_TYPE_Q8_0)

    if hasattr(lib, "quantize_q8_0"):
        lib.quantize_q8_0.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int64, ctypes.c_int64, ctypes.c_void_p,
        ]
        lib.quantize_q8_0.restype = ctypes.c_size_t
        def _quant_q8(src_ptr, dst_ptr, nrows, n_per_row):
            return lib.quantize_q8_0(src_ptr, dst_ptr, nrows, n_per_row, None)
    else:
        lib.ggml_quantize_chunk.argtypes = [
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int64, ctypes.c_int64, ctypes.c_int64, ctypes.c_void_p,
        ]
        lib.ggml_quantize_chunk.restype = ctypes.c_size_t
        def _quant_q8(src_ptr, dst_ptr, nrows, n_per_row):
            return lib.ggml_quantize_chunk(GGML_TYPE_Q8_0, src_ptr, dst_ptr, 0, nrows, n_per_row, None)

    has_dequant = hasattr(lib, "dequantize_row_q8_0")
    if has_dequant:
        lib.dequantize_row_q8_0.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int64]
        lib.dequantize_row_q8_0.restype = None

    t0 = time.monotonic()
    src_size = os.path.getsize(args.src)
    with open(args.src, "rb") as fin:
        hdr = rq.parse_gguf_header_with_positions(fin)
        align = hdr["alignment"]
        data_off = hdr["data_offset"]
        tensors_by_off = sorted(hdr["tensors"], key=lambda t: t["offset"])
        last = tensors_by_off[-1]
        if data_off + last["offset"] + last["nbytes"] != src_size:
            raise ValueError("Source GGUF EOF mismatch")

        targets = [t for t in tensors_by_off if is_target_tensor(t["name"])]
        if len(targets) != 11:
            raise ValueError(f"Expected 11 target tensors, found {len(targets)}: {[t['name'] for t in targets]}")
        for t in targets:
            if t["type_id"] != GGML_TYPE_F16:
                raise ValueError(f"Tensor {t['name']} is {t['type_name']}, expected F16")
            if t["dims"][0] % Q8_0_BLOCK_ELEMS != 0:
                raise ValueError(f"Tensor {t['name']} row width {t['dims'][0]} not divisible by {Q8_0_BLOCK_ELEMS}")

        fin.seek(0)
        new_header = bytearray(fin.read(data_off))

        cur_off = 0
        plan = []
        old_target_bytes = 0
        new_target_bytes = 0
        for t in tensors_by_off:
            if is_target_tensor(t["name"]):
                n_per_row = t["dims"][0]
                nrows = t["nelems"] // n_per_row
                new_size = nrows * (n_per_row // Q8_0_BLOCK_ELEMS) * Q8_0_BLOCK_BYTES
                new_type = GGML_TYPE_Q8_0
                old_target_bytes += t["nbytes"]
                new_target_bytes += new_size
            else:
                new_size = t["nbytes"]
                new_type = t["type_id"]
            struct.pack_into("<I", new_header, t["type_pos"], new_type)
            struct.pack_into("<Q", new_header, t["offset_pos"], cur_off)
            plan.append((t, cur_off, new_size, new_type))
            cur_off = rq.align_up(cur_off + new_size, align)

        last_t, last_off, last_sz, _ = plan[-1]
        expected_dst_size = data_off + last_off + last_sz
        print(
            f"Requantizing 11 F16 tensors -> Q8_0 ({old_target_bytes/1048576:.3f} -> {new_target_bytes/1048576:.3f} MiB, "
            f"saved {(old_target_bytes - new_target_bytes)/1048576:.3f} MiB) using {lib_path}"
        )

        tmp_dst = args.dst + ".tmp"
        src_hashes = {}
        cos_stats = []
        with open(tmp_dst, "wb") as fout:
            fout.write(new_header)
            cur_pos = data_off
            for t, dst_rel, dst_sz, dst_type in plan:
                target_abs = data_off + dst_rel
                if cur_pos < target_abs:
                    fout.write(b"\x00" * (target_abs - cur_pos))
                    cur_pos = target_abs
                if is_target_tensor(t["name"]):
                    n_per_row = t["dims"][0]
                    nrows = t["nelems"] // n_per_row
                    fin.seek(data_off + t["offset"])
                    raw_f16 = fin.read(t["nbytes"])
                    src_f32 = np.ascontiguousarray(np.frombuffer(raw_f16, dtype=np.float16).astype(np.float32))
                    out_buf = np.empty(dst_sz, dtype=np.uint8)
                    w = _quant_q8(src_f32.ctypes.data, out_buf.ctypes.data, nrows, n_per_row)
                    assert w == dst_sz, (t["name"], w, dst_sz)
                    fout.write(memoryview(out_buf))
                    cur_pos += w
                    if has_dequant:
                        rec = np.empty(n_per_row, dtype=np.float32)
                        row_b = (n_per_row // Q8_0_BLOCK_ELEMS) * Q8_0_BLOCK_BYTES
                        cos_vals = []
                        for r_idx in (0, nrows // 2, nrows - 1):
                            lib.dequantize_row_q8_0(
                                out_buf[r_idx * row_b :].ctypes.data, rec.ctypes.data, n_per_row
                            )
                            orig = src_f32[r_idx * n_per_row : (r_idx + 1) * n_per_row]
                            den = float(np.linalg.norm(orig) * np.linalg.norm(rec))
                            cos_vals.append(float(np.dot(orig, rec) / den) if den > 0 else 1.0)
                        cos_stats.append((t["name"], min(cos_vals), float(np.mean(cos_vals))))
                        print(f"  Q8_0 {t['name']:36s} {t['nbytes']/1048576:7.3f} -> {w/1048576:7.3f} MiB | min_cos={min(cos_vals):.6f}")
                else:
                    h = rq.copy_and_hash(fin, fout, data_off + t["offset"], t["nbytes"])
                    src_hashes[t["name"]] = (h, dst_rel, t["nbytes"])
                    cur_pos += t["nbytes"]
            assert fout.tell() == expected_dst_size

    # Full SHA-256 verification of EVERY untouched tensor
    with open(tmp_dst, "rb") as fchk:
        ohdr = rq.parse_gguf_header_with_positions(fchk)
        omap = {t["name"]: t for t in ohdr["tensors"]}
        assert ohdr["tensor_count"] == hdr["tensor_count"]
        for name, (src_sha, dst_rel, nbytes) in src_hashes.items():
            ot = omap[name]
            assert ot["offset"] == dst_rel and ot["nbytes"] == nbytes
            dst_sha = rq.hash_range(fchk, data_off + ot["offset"], ot["nbytes"])
            if dst_sha != src_sha:
                raise RuntimeError(f"SHA-256 mismatch on untouched tensor {name}")
        for t in targets:
            assert omap[t["name"]]["type_id"] == GGML_TYPE_Q8_0

    os.replace(tmp_dst, args.dst)
    final_sz = os.path.getsize(args.dst)
    saved_mib = (src_size - final_sz) / 1048576.0
    print(
        f"VERIFIED {len(src_hashes)}/{len(src_hashes)} untouched tensors byte-for-byte identical (SHA-256)!"
    )
    print(
        f"Wrote {args.dst}: {src_size/1048576:.3f} -> {final_sz/1048576:.3f} MiB "
        f"(saved {saved_mib:.3f} MiB) in {time.monotonic() - t0:.2f}s"
    )
    if args.report:
        with open(args.report, "w", encoding="utf-8") as rf:
            json.dump({
                "src": args.src,
                "src_bytes": src_size,
                "dst": args.dst,
                "dst_bytes": final_sz,
                "saved_mib": round(saved_mib, 3),
                "quantized_tensors": [t["name"] for t in targets],
                "untouched_verified": len(src_hashes),
                "cos_stats": [{"name": n, "min_cos": round(mn, 6), "mean_cos": round(av, 6)} for n, mn, av in cos_stats],
                "libggml": lib_path,
            }, rf, indent=2)


if __name__ == "__main__":
    main()
