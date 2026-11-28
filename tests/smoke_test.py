#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""冒烟测试：构造带 EXIF / mvhd / 文件名时间 / 无日期 的样本，验证四路审查与剪切安全。

python tests/smoke_test.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "file_organize.py"


def jpeg_with_exif(path: Path, when: dt.datetime) -> None:
    data = when.strftime("%Y:%m:%d %H:%M:%S").encode("ascii") + b"\x00"
    tiff = b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)
    tiff += struct.pack("<H", 1) + struct.pack("<HHI", 0x9003, 2, len(data))
    tiff += struct.pack("<I", 26) + struct.pack("<I", 0) + data
    app1 = b"Exif\x00\x00" + tiff
    path.write_bytes(b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")


def mp4_with_mvhd(path: Path, when: dt.datetime) -> None:
    secs = int((when - dt.datetime(1904, 1, 1)).total_seconds())
    mvhd = (struct.pack(">I", 108) + b"mvhd" + b"\x00" + b"\x00\x00\x00"
            + struct.pack(">II", secs, secs) + struct.pack(">II", 1000, 0) + b"\x00" * 80)
    moov = struct.pack(">I", 8 + len(mvhd)) + b"moov" + mvhd
    ftyp = struct.pack(">I", 20) + b"ftyp" + b"isom" + struct.pack(">I", 512) + b"isom"
    path.write_bytes(ftyp + moov)


def set_time(path: Path, when: dt.datetime) -> None:
    os.utime(path, (when.timestamp(), when.timestamp()))


def run(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="fm_test_"))
    src, out = tmp / "in", tmp / "out"
    (src / "camera").mkdir(parents=True)
    (src / "QQ" / "sub").mkdir(parents=True)

    jpeg_with_exif(src / "camera" / "IMG20261107082206.jpg", dt.datetime(2026, 11, 7, 8, 22, 6))
    jpeg_with_exif(src / "QQ" / "exif_only.jpg", dt.datetime(2026, 6, 15, 14, 3, 2))
    set_time(src / "QQ" / "exif_only.jpg", dt.datetime(1998, 1, 1))
    (src / "QQ" / "Screenshot_2026-10-02-11-22-33.png").write_bytes(b"png" * 40)
    mp4_with_mvhd(src / "camera" / "mvhd_only.mp4", dt.datetime(2026, 10, 5, 9, 30))
    set_time(src / "camera" / "mvhd_only.mp4", dt.datetime(1999, 3, 3))
    noinfo = src / "QQ" / "sub" / "noinfo.jpg"
    noinfo.write_bytes(b"z" * 321)
    set_time(noinfo, dt.datetime(1999, 5, 5))
    dupe = src / "QQ" / "dupe_a.jpg"
    dupe.write_bytes(b"dupdup" * 300)
    set_time(dupe, dt.datetime(2026, 11, 9, 10, 0))
    arc = out / "202611" / "1109"
    arc.mkdir(parents=True)
    (arc / "dupe_a.jpg").write_bytes(b"dupdup" * 300)

    plan = tmp / "plan.json"
    r = run("plan", "--src", str(src), "--dest", str(out), "--out", str(plan), "--no-ctime")
    assert r.returncode == 0, r.stderr
    data = json.loads(plan.read_text(encoding="utf-8"))
    rows = {Path(x["src"]).name: x for x in data["rows"]}

    def day_of(name: str) -> str:
        return rows[name]["chosen"]

    assert day_of("IMG20261107082206.jpg").startswith("2026-11-07")
    assert day_of("exif_only.jpg").startswith("2026-06-15")
    assert day_of("Screenshot_2026-10-02-11-22-33.png").startswith("2026-10-02")
    assert day_of("mvhd_only.mp4").startswith("2026-10-05")
    assert rows["noinfo.jpg"]["action"] == "quarantine", rows["noinfo.jpg"]
    assert rows["IMG20261107082206.jpg"]["factor"].startswith("exif")

    r = run("apply", "--plan", str(plan), "--yes", "--dedupe", "--cleanup-empty",
            "--log", str(tmp / "log.json"), "--report", str(tmp / "report.md"))
    assert r.returncode == 0, r.stdout + r.stderr

    assert (out / "202611" / "1107" / "IMG20261107082206.jpg").exists()
    assert (out / "202606" / "0615" / "exif_only.jpg").exists()
    assert (out / "202610" / "1002" / "Screenshot_2026-10-02-11-22-33.png").exists()
    assert (out / "202610" / "1005" / "mvhd_only.mp4").exists()
    assert (src / "隔离文件" / "noinfo.jpg").exists(), "无日期文件应进隔离目录"
    assert not (src / "camera").exists(), "空目录应被清理"
    assert not dupe.exists(), "重复文件应被删源"
    assert (out / "202611" / "1109" / "dupe_a.jpg").read_bytes() == b"dupdup" * 300

    log = json.loads((tmp / "log.json").read_text(encoding="utf-8"))
    assert log["totals"]["errors"] == 0, log["errors"]
    assert log["totals"]["duplicates"] == 1
    assert (tmp / "report.md").read_text(encoding="utf-8").count("隔离清单") == 1

    shutil.rmtree(tmp, ignore_errors=True)
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
