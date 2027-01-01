from quick_check import check_py_file, timed_roundtrip


def test_quick_check_self():
    res = check_py_file(__file__)
    assert res["compile_ok"] is True and res["ruff_ok"] is True


def test_timed_roundtrip_unicode():
    sample = "Hej æøå ÆØÅ! 🚀 foo_bar __init__\n" * 50
    res = timed_roundtrip(lambda s: list(s.encode("utf-8")), lambda ids: bytes(ids).decode("utf-8"), sample, max_s=1.0)
    assert res["roundtrip_ok"] is True and res["within_budget"] is True
