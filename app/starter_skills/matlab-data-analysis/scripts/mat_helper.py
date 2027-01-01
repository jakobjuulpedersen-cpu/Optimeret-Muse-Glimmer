"""Deterministic MATLAB (.mat v5-v7.3) loader, stats, and XLSX report helper."""
from __future__ import annotations

import pathlib
from typing import Any

import numpy as np
import openpyxl
import scipy.io as sio


def load_mat_any(path: str | pathlib.Path) -> dict[str, np.ndarray]:
    p = pathlib.Path(path)
    try:
        raw = sio.loadmat(str(p), squeeze_me=True)
        return {k: np.asarray(v) for k, v in raw.items() if not k.startswith("__")}
    except NotImplementedError:
        import h5py
        out: dict[str, np.ndarray] = {}
        with h5py.File(str(p), "r") as hf:
            for k in hf.keys():
                out[k] = np.asarray(hf[k])
        return out


def summary_stats(arr: Any) -> dict[str, float]:
    a = np.asarray(arr, dtype=np.float64).ravel()
    finite = a[np.isfinite(a)]
    if finite.size == 0:
        return {"n": float(a.size), "nan_or_inf": float(a.size), "mean": 0.0, "std": 0.0, "rms": 0.0, "min": 0.0, "max": 0.0, "peak": 0.0}
    return {
        "n": int(a.size),
        "nan_or_inf": int(a.size - finite.size),
        "mean": round(float(np.mean(finite)), 6),
        "std": round(float(np.std(finite)), 6),
        "rms": round(float(np.sqrt(np.mean(finite ** 2))), 6),
        "min": round(float(np.min(finite)), 6),
        "max": round(float(np.max(finite)), 6),
        "peak": round(float(np.max(np.abs(finite))), 6),
    }


def save_xlsx_report(out_path: str | pathlib.Path, rows: list[dict[str, Any]], *, sheet_name: str = "Summary") -> str:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]
    if rows:
        headers = list(rows[0].keys())
        ws.append(headers)
        for r in rows:
            ws.append([r.get(h, "") for h in headers])
    wb.save(str(out_path))
    return str(out_path)
