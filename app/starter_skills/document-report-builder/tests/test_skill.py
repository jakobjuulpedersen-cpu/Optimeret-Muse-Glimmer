import json
from verify_outputs import verify_dir


def test_verify_outputs_good_and_bad(tmp_path):
    (tmp_path / "ok.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
    (tmp_path / "ok.csv").write_text("k,v\nx,1\n", encoding="utf-8")
    assert verify_dir(str(tmp_path))["ok"] is True
    (tmp_path / "bad.pdf").write_bytes(b"NOTPDF")
    assert verify_dir(str(tmp_path))["ok"] is False
