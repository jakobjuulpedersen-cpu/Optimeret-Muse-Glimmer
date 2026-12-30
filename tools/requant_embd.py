#!/usr/bin/env python3
"""
Surgical GGUF re-quantizer: ONLY re-quantizes `token_embd.weight` (BF16/F16/F32 -> Q4_K)
using system libggml-base.so.1's native `quantize_q4_K`, copying ALL other tensors
(all 728 blk.*, output.weight, output_norm.weight) strictly byte-for-byte,
and verifying EVERY untouched tensor with SHA-256 (source vs. output).
"""
import argparse
import ctypes
import hashlib
import json
import os
import struct
import sys
import time
import numpy as np

# Exact GGML type table (incl. type 42 = q2_0 verified against libggml-base.so.1.3.0)
GGML_TYPES = {
    0:  ("F32",     1,   4),
    1:  ("F16",     1,   2),
    2:  ("Q4_0",   32,  18),
    3:  ("Q4_1",   32,  20),
    6:  ("Q5_0",   32,  22),
    7:  ("Q5_1",   32,  24),
    8:  ("Q8_0",   32,  34),
    9:  ("Q8_1",   32,  36),
    10: ("Q2_K",  256,  84),
    11: ("Q3_K",  256, 110),
    12: ("Q4_K",  256, 144),
    13: ("Q5_K",  256, 176),
    14: ("Q6_K",  256, 210),
    15: ("Q8_K",  256, 292),
    16: ("IQ2_XXS", 256, 66),
    17: ("IQ2_XS",  256, 74),
    18: ("IQ3_XXS", 256, 98),
    19: ("IQ1_S",   256, 50),
    20: ("IQ4_NL",   32, 18),
    21: ("IQ3_S",   256, 110),
    22: ("IQ2_S",   256, 82),
    23: ("IQ4_XS",  256, 136),
    29: ("IQ1_M",   256, 56),
    30: ("BF16",      1,  2),
    34: ("TQ1_0",   256, 54),
    35: ("TQ2_0",   256, 66),
    39: ("MXFP4",    32, 17),
    40: ("NVFP4",    64, 36),
    41: ("Q1_0",    128, 18),
    42: ("Q2_0",     64, 18),
    43: ("F8_E4M3",   1,  1),
}

GGML_TYPE_Q4_K = 12
GGML_TYPE_BF16 = 30
GGML_TYPE_F16  = 1
GGML_TYPE_F32  = 0

def align_up(x, a):
    return (x + a - 1) // a * a

class FileReader:
    def __init__(self, fp):
        self.fp = fp

    def take(self, n):
        b = self.fp.read(n)
        if len(b) != n:
            raise EOFError(f"Expected {n} bytes, got {len(b)}")
        return b

    def u8(self):  return struct.unpack("<B", self.take(1))[0]
    def u32(self): return struct.unpack("<I", self.take(4))[0]
    def u64(self): return struct.unpack("<Q", self.take(8))[0]
    def s(self):
        n = self.u64()
        return self.take(n).decode("utf-8")

    def skip_val(self, vt, capture_scalar=False):
        sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
        if vt in sizes:
            raw = self.take(sizes[vt])
            if capture_scalar and vt == 4: return struct.unpack("<I", raw)[0]
            if capture_scalar and vt == 10: return struct.unpack("<Q", raw)[0]
            return None
        if vt == 8:
            n = self.u64()
            raw = self.take(n)
            return raw.decode("utf-8", errors="replace") if capture_scalar else None
        if vt == 9:
            etype = self.u32()
            count = self.u64()
            if etype in sizes:
                self.fp.seek(sizes[etype] * count, os.SEEK_CUR)
            else:
                for _ in range(count):
                    self.skip_val(etype, False)
            return None
        raise ValueError(f"Unknown GGUF kv type {vt}")

def parse_gguf_header_with_positions(fp):
    """Parse GGUF header and record exact byte offsets of each tensor's type_id & offset fields."""
    fp.seek(0)
    r = FileReader(fp)
    magic = r.take(4)
    if magic != b"GGUF":
        raise ValueError(f"Bad magic: {magic!r}")
    version = r.u32()
    tensor_count = r.u64()
    kv_count = r.u64()
    alignment = 32
    for _ in range(kv_count):
        k = r.s()
        vt = r.u32()
        v = r.skip_val(vt, capture_scalar=(k == "general.alignment"))
        if k == "general.alignment" and v is not None:
            alignment = int(v)
    kv_end = fp.tell()

    tensors = []
    for _ in range(tensor_count):
        name = r.s()
        ndims = r.u32()
        dims = [r.u64() for _ in range(ndims)]
        type_pos = fp.tell()
        type_id = r.u32()
        offset_pos = fp.tell()
        offset = r.u64()
        nelems = 1
        for d in dims:
            nelems *= d
        if type_id not in GGML_TYPES:
            raise ValueError(f"Unknown ggml type_id {type_id} for tensor {name}")
        tname, be, bb = GGML_TYPES[type_id]
        if nelems % be != 0:
            raise ValueError(f"Tensor {name} nelems={nelems} not divisible by block {be}")
        nbytes = (nelems // be) * bb
        tensors.append({
            "name": name,
            "dims": dims,
            "nelems": nelems,
            "type_id": type_id,
            "type_name": tname,
            "type_pos": type_pos,
            "offset_pos": offset_pos,
            "offset": offset,
            "nbytes": nbytes,
        })
    header_end = fp.tell()
    data_offset = align_up(header_end, alignment)
    return {
        "version": version,
        "tensor_count": tensor_count,
        "kv_count": kv_count,
        "kv_end": kv_end,
        "header_end": header_end,
        "data_offset": data_offset,
        "alignment": alignment,
        "tensors": tensors,
    }

def bf16_to_f32(raw_u16):
    u32 = raw_u16.astype(np.uint32) << 16
    return u32.view(np.float32)

def copy_and_hash(fin, fout, src_abs, nbytes, chunk_bytes=16 * 1024 * 1024):
    fin.seek(src_abs)
    h = hashlib.sha256()
    rem = nbytes
    while rem > 0:
        to_read = min(rem, chunk_bytes)
        buf = fin.read(to_read)
        if len(buf) != to_read:
            raise EOFError(f"Short read at {fin.tell()}: want {to_read}, got {len(buf)}")
        h.update(buf)
        fout.write(buf)
        rem -= to_read
    return h.hexdigest()

def hash_range(fp, abs_off, nbytes, chunk_bytes=16 * 1024 * 1024):
    fp.seek(abs_off)
    h = hashlib.sha256()
    rem = nbytes
    while rem > 0:
        to_read = min(rem, chunk_bytes)
        buf = fp.read(to_read)
        if len(buf) != to_read:
            raise EOFError(f"Short read verifying at {fp.tell()}")
        h.update(buf)
        rem -= to_read
    return h.hexdigest()

def _auto_find_libggml(explicit: str = "") -> str:
    if explicit:
        return explicit
    here = os.path.dirname(os.path.abspath(__file__))
    engine_dir = os.path.dirname(here)
    is_win = sys.platform.startswith("win")
    candidates = []
    if is_win:
        candidates += [
            os.path.join(engine_dir, "llama", "ggml-base.dll"),
            os.path.join(engine_dir, "llama", "bin", "ggml-base.dll"),
            os.path.join(engine_dir, "llama-vk-custom", "build", "bin", "Release", "ggml-base.dll"),
            os.path.join(engine_dir, "llama-vk-custom", "build", "bin", "ggml-base.dll"),
            "ggml-base.dll",
        ]
    else:
        candidates += [
            os.path.join(engine_dir, "llama-vk-custom", "build", "bin", "libggml-base.so.1"),
            os.path.join(engine_dir, "llama-vk-custom", "build", "bin", "libggml-base.so"),
            os.path.join(engine_dir, "llama", "libggml-base.so.1"),
            os.path.join(engine_dir, "llama", "libggml-base.so"),
            "/usr/lib64/llama-cpp/libggml-base.so.1",
            "/usr/lib/llama-cpp/libggml-base.so.1",
            "/usr/local/lib/libggml-base.so.1",
            "libggml-base.so.1",
            "libggml-base.so",
        ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--libggml", default="")
    ap.add_argument("--report", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    lib_path = _auto_find_libggml(args.libggml)
    if sys.platform.startswith("win") and hasattr(os, "add_dll_directory"):
        lib_dir = os.path.dirname(os.path.abspath(lib_path))
        if os.path.isdir(lib_dir):
            os.add_dll_directory(lib_dir)

    lib = ctypes.CDLL(lib_path)
    lib.ggml_quantize_init.argtypes = [ctypes.c_int]
    lib.ggml_quantize_init.restype = None
    use_q4k_direct = hasattr(lib, "quantize_q4_K")
    if use_q4k_direct:
        lib.quantize_q4_K.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int64, ctypes.c_int64,
            ctypes.c_void_p,
        ]
        lib.quantize_q4_K.restype = ctypes.c_size_t
        def _quant(src_ptr, dst_ptr, nrows, n_per_row):
            return lib.quantize_q4_K(src_ptr, dst_ptr, nrows, n_per_row, None)
    else:
        lib.ggml_quantize_chunk.argtypes = [
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int64, ctypes.c_int64, ctypes.c_int64, ctypes.c_void_p,
        ]
        lib.ggml_quantize_chunk.restype = ctypes.c_size_t
        def _quant(src_ptr, dst_ptr, nrows, n_per_row):
            return lib.ggml_quantize_chunk(GGML_TYPE_Q4_K, src_ptr, dst_ptr, 0, nrows, n_per_row, None)

    has_dequant = hasattr(lib, "dequantize_row_q4_K")
    if has_dequant:
        lib.dequantize_row_q4_K.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int64]
        lib.dequantize_row_q4_K.restype = None
    lib.ggml_quantize_init(GGML_TYPE_Q4_K)

    if args.self_test:
        rng = np.random.default_rng(42)
        f = rng.normal(0.0, 0.02, size=(4, 6656)).astype(np.float32)
        out = np.empty(4 * (6656 // 256) * 144, dtype=np.uint8)
        written = _quant(f.ctypes.data, out.ctypes.data, 4, 6656)
        assert written == out.size, (written, out.size)
        if has_dequant:
            rec = np.empty_like(f[0])
            lib.dequantize_row_q4_K(out.ctypes.data, rec.ctypes.data, 6656)
            cos = float(np.dot(f[0], rec) / (np.linalg.norm(f[0]) * np.linalg.norm(rec)))
            rmse = float(np.sqrt(np.mean((f[0] - rec) ** 2)))
            print(f"SELF-TEST OK ({lib_path}): written={written} B, row0 cos={cos:.6f}, rmse={rmse:.6e}")
        else:
            print(f"SELF-TEST OK ({lib_path}): written={written} B")
        return

    t0 = time.monotonic()
    src_size = os.path.getsize(args.src)
    print(f"Opening source: {args.src} ({src_size:,} B)")

    with open(args.src, "rb") as fin:
        hdr = parse_gguf_header_with_positions(fin)
        align = hdr["alignment"]
        data_off = hdr["data_offset"]
        tensors_by_off = sorted(hdr["tensors"], key=lambda t: t["offset"])

        # Sanity-check source size accounting
        last = tensors_by_off[-1]
        expected_src_end = data_off + last["offset"] + last["nbytes"]
        if expected_src_end != src_size:
            raise ValueError(f"Source EOF mismatch: {expected_src_end} vs {src_size}")

        # Locate token_embd.weight and confirm output.weight is untouched
        embd = [t for t in tensors_by_off if t["name"] == "token_embd.weight"]
        if len(embd) != 1:
            raise ValueError(f"Expected 1 token_embd.weight, found {len(embd)}")
        embd = embd[0]
        if embd["type_id"] not in (GGML_TYPE_BF16, GGML_TYPE_F16, GGML_TYPE_F32):
            raise ValueError(f"token_embd.weight type is {embd['type_name']}, expected BF16/F16/F32")
        if embd["dims"][0] % 256 != 0:
            raise ValueError(f"token_embd row length {embd['dims'][0]} not divisible by 256")
        if len(embd["dims"]) != 2:
            raise ValueError(f"Expected 2D token_embd.weight, got dims={embd['dims']}")

        n_per_row = embd["dims"][0]
        nrows = embd["dims"][1]
        new_embd_bytes = nrows * (n_per_row // 256) * 144
        print(f"Header OK: {hdr['tensor_count']} tensors, alignment={align}, data_offset={data_off:,}")
        print(f"Target tensor: token_embd.weight dims={embd['dims']} {embd['type_name']} ({embd['nbytes']:,} B) -> Q4_K ({new_embd_bytes:,} B)")

        # Read full raw header + alignment padding into bytearray
        fin.seek(0)
        new_header = bytearray(fin.read(data_off))

        # Recompute sequential aligned offsets (exact same tensor order!)
        cur_off = 0
        plan = []
        for t in tensors_by_off:
            new_type = GGML_TYPE_Q4_K if t["name"] == "token_embd.weight" else t["type_id"]
            new_size = new_embd_bytes if t["name"] == "token_embd.weight" else t["nbytes"]
            struct.pack_into("<I", new_header, t["type_pos"], new_type)
            struct.pack_into("<Q", new_header, t["offset_pos"], cur_off)
            plan.append((t, cur_off, new_size, new_type))
            cur_off = align_up(cur_off + new_size, align)
        # Note: final tensor size doesn't need trailing pad unless alignment required
        last_t, last_off, last_sz, _ = plan[-1]
        expected_dst_size = data_off + last_off + last_sz
        print(f"Planned output size: {expected_dst_size:,} B ({expected_dst_size/1e9:.4f} GB / {expected_dst_size/(1024**3):.4f} GiB)")

        # Stream-write destination file atomically via .tmp
        tmp_dst = args.dst + ".tmp"
        src_hashes = {}
        cos_samples = []
        rmse_samples = []
        with open(tmp_dst, "wb") as fout:
            fout.write(new_header)
            cur_file_pos = data_off
            for idx, (t, dst_rel_off, dst_sz, dst_type) in enumerate(plan):
                target_abs = data_off + dst_rel_off
                if cur_file_pos < target_abs:
                    fout.write(b"\x00" * (target_abs - cur_file_pos))
                    cur_file_pos = target_abs
                assert cur_file_pos == target_abs

                if t["name"] == "token_embd.weight":
                    print(f"  [{idx+1}/{len(plan)}] Re-quantizing token_embd.weight ({nrows} x {n_per_row}) {t['type_name']} -> Q4_K...")
                    fin.seek(data_off + t["offset"])
                    chunk_rows = 2048
                    bytes_per_row_out = (n_per_row // 256) * 144
                    out_buf = np.empty(chunk_rows * bytes_per_row_out, dtype=np.uint8)
                    total_written = 0
                    row_done = 0
                    qt0 = time.monotonic()
                    while row_done < nrows:
                        rc = min(chunk_rows, nrows - row_done)
                        raw_bytes = fin.read(rc * n_per_row * 2 if t["type_id"] != GGML_TYPE_F32 else rc * n_per_row * 4)
                        if t["type_id"] == GGML_TYPE_BF16:
                            src_f32 = bf16_to_f32(np.frombuffer(raw_bytes, dtype=np.uint16))
                        elif t["type_id"] == GGML_TYPE_F16:
                            src_f32 = np.frombuffer(raw_bytes, dtype=np.float16).astype(np.float32)
                        else:
                            src_f32 = np.frombuffer(raw_bytes, dtype=np.float32)
                        src_f32 = np.ascontiguousarray(src_f32, dtype=np.float32)
                        w = _quant(src_f32.ctypes.data, out_buf.ctypes.data, rc, n_per_row)
                        assert w == rc * bytes_per_row_out, (w, rc * bytes_per_row_out)
                        fout.write(memoryview(out_buf)[:w])
                        total_written += w

                        # Sample round-trip accuracy on first row of chunks 0, 20, 50, 80
                        if has_dequant and row_done in (0, 40960, 102400, 163840):
                            orig = src_f32[:n_per_row]
                            rec = np.empty(n_per_row, dtype=np.float32)
                            lib.dequantize_row_q4_K(out_buf.ctypes.data, rec.ctypes.data, n_per_row)
                            denom = float(np.linalg.norm(orig) * np.linalg.norm(rec))
                            cos = float(np.dot(orig, rec) / denom) if denom > 0 else 1.0
                            rmse = float(np.sqrt(np.mean((orig - rec) ** 2)))
                            cos_samples.append((row_done, cos))
                            rmse_samples.append((row_done, rmse))
                        row_done += rc
                    assert total_written == dst_sz, (total_written, dst_sz)
                    print(f"      Done in {time.monotonic()-qt0:.2f}s ({total_written:,} B written)")
                    cur_file_pos += total_written
                else:
                    h = copy_and_hash(fin, fout, data_off + t["offset"], t["nbytes"])
                    src_hashes[t["name"]] = (h, dst_rel_off, t["nbytes"])
                    cur_file_pos += t["nbytes"]
                    if (idx + 1) % 200 == 0:
                        print(f"  [{idx+1}/{len(plan)}] Copied & hashed untouched tensors...")

            actual_sz = fout.tell()
            assert actual_sz == expected_dst_size, (actual_sz, expected_dst_size)

    # Full independent read-back verification of output GGUF!
    print("\nVerifying output GGUF header + SHA-256 of EVERY untouched tensor...")
    vt0 = time.monotonic()
    with open(tmp_dst, "rb") as fchk:
        ohdr = parse_gguf_header_with_positions(fchk)
        assert ohdr["tensor_count"] == hdr["tensor_count"]
        assert ohdr["data_offset"] == data_off
        omap = {t["name"]: t for t in ohdr["tensors"]}
        assert omap["token_embd.weight"]["type_id"] == GGML_TYPE_Q4_K
        assert omap["token_embd.weight"]["nbytes"] == new_embd_bytes
        verified = 0
        for name, (src_sha, dst_rel, nbytes) in src_hashes.items():
            ot = omap[name]
            assert ot["offset"] == dst_rel and ot["nbytes"] == nbytes
            dst_sha = hash_range(fchk, data_off + ot["offset"], ot["nbytes"])
            if dst_sha != src_sha:
                raise RuntimeError(f"SHA-256 MISMATCH on {name}: src={src_sha} dst={dst_sha}")
            verified += 1
    print(f"VERIFIED {verified}/{len(src_hashes)} untouched tensors byte-for-byte identical (SHA-256) in {time.monotonic()-vt0:.2f}s!")

    os.replace(tmp_dst, args.dst)
    print(f"Wrote final file: {args.dst} ({os.path.getsize(args.dst):,} B) in {time.monotonic()-t0:.2f}s total")
    print("Round-trip sample accuracy (token_embd BF16 -> Q4_K -> F32):")
    for (r, cos), (_, rmse) in zip(cos_samples, rmse_samples):
        print(f"  row {r:6d}: cos={cos:.6f}, rmse={rmse:.6e}")

    if args.report:
        with open(args.report, "w") as rf:
            json.dump({
                "src": args.src,
                "src_bytes": src_size,
                "dst": args.dst,
                "dst_bytes": os.path.getsize(args.dst),
                "untouched_tensors_verified": verified,
                "blk_count": sum(1 for n in src_hashes if n.startswith("blk.")),
                "output_weight_sha256": src_hashes.get("output.weight", (None,))[0],
                "output_norm_sha256": src_hashes.get("output_norm.weight", (None,))[0],
                "embd_old_bytes": embd["nbytes"],
                "embd_new_bytes": new_embd_bytes,
                "sample_cos": cos_samples,
                "sample_rmse": rmse_samples,
                "all_untouched_sha256_match": True,
                "elapsed_s": round(time.monotonic() - t0, 2),
            }, rf, indent=2)
        print(f"Saved verification report to {args.report}")

if __name__ == "__main__":
    main()
