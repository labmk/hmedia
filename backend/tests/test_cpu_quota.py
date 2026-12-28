"""Native pools leave the event loop a core (app/cpu_quota.py)."""
from app import cpu_quota


def test_two_cpu_pod_gets_one_native_thread(tmp_path, monkeypatch):
    for name in cpu_quota.VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMP_NUM_THREADS", "3")
    cpu_max = tmp_path / "cpu.max"
    cpu_max.write_text("200000 100000\n")
    assert cpu_quota.cap(str(cpu_max)) == 1
    assert cpu_quota.os.environ["OPENBLAS_NUM_THREADS"] == "1"
    assert cpu_quota.os.environ["OMP_NUM_THREADS"] == "3"   # the deployment's value wins


def test_unlimited_or_missing_quota_is_none(tmp_path):
    (tmp_path / "cpu.max").write_text("max 100000\n")
    assert cpu_quota.quota(str(tmp_path / "cpu.max")) is None
    assert cpu_quota.quota(str(tmp_path / "absent")) is None
