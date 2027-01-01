import numpy as np
import openpyxl
import scipy.io as sio
from mat_helper import load_mat_any, save_xlsx_report, summary_stats


def test_load_stats_and_xlsx(tmp_path):
    mat_p = tmp_path / "sig.mat"
    arr = np.array([1.0, 2.0, 3.0, 4.0])
    sio.savemat(str(mat_p), {"signal": arr, "fs": np.array([[100.0]])})
    data = load_mat_any(mat_p)
    assert "signal" in data and float(data["fs"]) == 100.0
    st = summary_stats(data["signal"])
    assert st["n"] == 4 and abs(st["mean"] - 2.5) < 1e-6 and st["peak"] == 4.0
    xp = tmp_path / "rep.xlsx"
    save_xlsx_report(xp, [{"channel": "signal", **st}])
    wb = openpyxl.load_workbook(str(xp))
    assert wb.active["A2"].value == "signal"


def test_position_and_velocity(tmp_path):
    from bode_report import build
    for c, num in [([1, 0], [1]), ([0, 1], [1, 0])]:
        r = build([[0, 1], [-4, -1]], [0, 1], c, 0, tmp_path / "plot.pdf")
        assert np.allclose(r["num"], num) and np.allclose(r["den"], [1, 1, 4])
        assert r["samples"] == 801 and r["max_error"] < 1e-9


def test_oscillator_pair(tmp_path):
    from bode_report import oscillator, build
    model, source = oscillator(2, 1, 8, .2, 2)
    script = tmp_path / "response.m"
    r = build(**model, output=tmp_path / "response.pdf", matlab=script, _definitions=source)
    assert np.allclose(r["den"], [1, .5, 5.2]) and np.allclose(r["num"], [.5])
    text = script.read_text()
    assert "k+3*a*q0^2" in text and "freqresp(G,w)" in text and "bode(G,w)" in text
    assert "q0 = 2.0;" in text and "m = 2.0;" in text
