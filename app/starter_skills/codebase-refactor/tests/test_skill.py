from log_triage import scan_log_anomalies


def test_scan_log_anomalies():
    sample = "INFO ok\nWARN slow\nERROR [2026] boom\nINFO done\n"
    hits = scan_log_anomalies(sample)
    assert len(hits) == 1 and hits[0]["line"] == 3 and "boom" in hits[0]["text"]
