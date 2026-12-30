#!/usr/bin/env python3
"""
Lossless GGUF header-only tensor renamer for spiritbuun DFlash-2 -> llama.cpp b13806 names.
Copies ALL tensor data bytes verbatim and verifies the entire tensor data region with SHA-256.
"""
import hashlib
import struct
import sys

RENAME_EXACT = {
    "selector.hidden_proj.weight": "selector_hidden.weight",
    "selector.pred_codebook":      "selector_predecessor.weight",
    "selector.succ_codebook":      "selector_successor.weight",
}

def rename_tensor(name: str) -> str:
    if name in RENAME_EXACT:
        return RENAME_EXACT[name]
    if name.endswith(".attn_conv.base"):
        return name[:-len(".attn_conv.base")] + ".attn_conv_base"
    if name.endswith(".attn_conv.proj.weight"):
        return name[:-len(".attn_conv.proj.weight")] + ".attn_conv_proj.weight"
    if name.endswith(".ffn_conv.base"):
        return name[:-len(".ffn_conv.base")] + ".ffn_conv_base"
    if name.endswith(".ffn_conv.proj.weight"):
        return name[:-len(".ffn_conv.proj.weight")] + ".ffn_conv_proj.weight"
    return name

def align_up(x: int, a: int) -> int:
    return (x + a - 1) // a * a

def main(src_path: str, dst_path: str) -> None:
    with open(src_path, "rb") as f:
        header_raw = f.read(24)
        magic, ver, nt, nkv = struct.unpack("<4sIQQ", header_raw)
        if magic != b"GGUF":
            raise ValueError(f"Bad magic: {magic!r}")

        def read_exact(n):
            b = f.read(n)
            if len(b) != n:
                raise EOFError(n)
            return b

        def read_str():
            n = struct.unpack("<Q", read_exact(8))[0]
            return read_exact(n).decode("utf-8")

        kv_start = f.tell()
        alignment = 32
        sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}

        def skip_val(vt, capture=False):
            if vt in sizes:
                raw = read_exact(sizes[vt])
                if capture and vt == 4:
                    return struct.unpack("<I", raw)[0]
                if capture and vt == 10:
                    return struct.unpack("<Q", raw)[0]
                return None
            if vt == 8:
                n = struct.unpack("<Q", read_exact(8))[0]
                read_exact(n)
                return None
            if vt == 9:
                et, el = struct.unpack("<IQ", read_exact(12))
                if et in sizes:
                    read_exact(el * sizes[et])
                else:
                    for _ in range(el):
                        skip_val(et)
                return None
            raise ValueError(f"Unknown kv type {vt}")

        for _ in range(nkv):
            k = read_str()
            vt = struct.unpack("<I", read_exact(4))[0]
            v = skip_val(vt, capture=(k == "general.alignment"))
            if k == "general.alignment" and v is not None:
                alignment = int(v)
        kv_end = f.tell()
        f.seek(kv_start)
        kv_bytes = read_exact(kv_end - kv_start)

        tensor_entries = bytearray()
        renamed = []
        for _ in range(nt):
            old_name = read_str()
            new_name = rename_tensor(old_name)
            if new_name != old_name:
                renamed.append((old_name, new_name))
            nd = struct.unpack("<I", read_exact(4))[0]
            rest = read_exact(nd * 8 + 12)
            nb = new_name.encode("utf-8")
            tensor_entries += struct.pack("<Q", len(nb)) + nb + struct.pack("<I", nd) + rest

        old_header_end = f.tell()
        old_data_off = align_up(old_header_end, alignment)

        new_header = header_raw + kv_bytes + bytes(tensor_entries)
        new_data_off = align_up(len(new_header), alignment)
        pad = b"\x00" * (new_data_off - len(new_header))

        f.seek(old_data_off)
        h_src = hashlib.sha256()
        h_dst = hashlib.sha256()
        with open(dst_path, "wb") as out:
            out.write(new_header)
            out.write(pad)
            total = 0
            while True:
                chunk = f.read(16 * 1024 * 1024)
                if not chunk:
                    break
                h_src.update(chunk)
                h_dst.update(chunk)
                out.write(chunk)
                total += len(chunk)

    print(f"Renamed {len(renamed)}/{nt} tensors; copied {total} data bytes verbatim.")
    print(f"Tensor data SHA-256 src={h_src.hexdigest()} dst={h_dst.hexdigest()} match={h_src.hexdigest()==h_dst.hexdigest()}")
    for old, new in renamed:
        print(f"  {old} -> {new}")
    assert h_src.hexdigest() == h_dst.hexdigest()

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
