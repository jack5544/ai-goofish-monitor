import ctypes
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from scripts.run_watchlist_observation_loop import report_is_successful


def test_watchlist_observation_report():
    evidence_dir = Path(os.environ["WATCHLIST_OBSERVATION_EVIDENCE_DIR"])
    readback = json.loads(
        (evidence_dir / "observation-readback.json").read_text(encoding="utf-8")
    )
    rounds = [
        json.loads(line)
        for line in (evidence_dir / "rounds.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert readback["status"] == "RUNNING"
    assert readback["mode"] == "continuous_scheduled_collection"
    assert readback["interval_seconds"] == 1800
    assert readback["successful_rounds"] >= 1
    assert len(rounds) == readback["successful_rounds"]
    assert all(item["status"] == "SUCCESS" for item in rounds)
    assert all(report_is_successful(item["report"]) for item in rounds)
    if os.name == "nt":
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, readback["pid"])
        assert handle
        ctypes.windll.kernel32.CloseHandle(handle)
    else:
        os.kill(readback["pid"], 0)

    snapshot = {
        "schema_version": 1,
        "validated_at": datetime.now(timezone.utc).isoformat(),
        "status": readback["status"],
        "pid": readback["pid"],
        "head": readback["head"],
        "interval_seconds": readback["interval_seconds"],
        "successful_rounds": readback["successful_rounds"],
        "round_lines": len(rounds),
        "last_round": readback["last_round"],
    }
    (evidence_dir.parent / "CHECK-CL-004-readback.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
