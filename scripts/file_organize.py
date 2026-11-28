#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""file_organize.py — 多因素日期审查 + 按日期归档。

设计目标：
  1) 日期来源多因素交叉审查（文件名 / EXIF / 视频容器 / 文件系统时间），
     每个因素单独打分，冲突时按优先级取值并记录分歧。
  2) 复制 → 校验（大小 + SHA-256）→ 一致后才删源，任何一步失败都不动源文件。
  3) plan 只读、apply 才写；plan 产物是可审阅的 JSON，apply 用它干活。
  4) 无可用日期的文件进隔离目录，并单独出清单。

仅用标准库：Pillow / exifread 存在时会自动用来读 EXIF，不存在也不影响运行。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

VERSION = "1.0.0"

# ---------------------------------------------------------------- 通用工具

MEDIA_EXT = {
    ".jpg", ".jpeg", ".jpe", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".heic", ".heif", ".avif", ".dng", ".raw", ".cr2", ".nef", ".arw",
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".wmv", ".flv", ".webm",
    ".mp3", ".m4a", ".aac", ".wav", ".amr", ".ogg", ".opus", ".flac",
}

DEFAULT_PRIORITY = ("exif", "media", "filename", "fs")
MONTH_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def eprint(*args):
    print(*args, file=sys.stderr)


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def fmt(d: dt.datetime | None) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S") if d else ""


def is_sane(d: dt.datetime | None, min_year: int, max_dt: dt.datetime) -> bool:
    if d is None:
        return False
    return min_year <= d.year <= max_dt.year and d <= max_dt


# ---------------------------------------------------------------- 因素 1：文件名

# 20261107 / IMG20261107082206 / Screenshot_2026-10-02-... / 2026_11_07
# 注意：不加 (?!\d) —— IMG20261107082206 / VID20261114104534 这类「日期+时分秒」连写
# 文件名，日期后面紧跟 6 位时间，加了右边界反而匹配不到。左侧 (?<!\d) 已足够避免截取。
RE_EIGHT = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})")
RE_SEP = re.compile(r"(?<!\d)(20\d{2})[-_.年/](\d{1,2})[-_.月/](\d{1,2})(?!\d)")
# 微信/QQ 导出的 13 位毫秒时间戳：Image_1795244625442_632.jpg
RE_MS = re.compile(r"(?<!\d)(1[3-9]\d{11})(?!\d)")


def from_filename(name: str, min_year: int, max_dt: dt.datetime):
    """返回 (datetime|None, 命中说明)。"""
    stem = Path(name).stem

    for m in RE_EIGHT.finditer(stem):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            cand = dt.datetime(y, mo, d)
        except ValueError:
            continue
        if is_sane(cand, min_year, max_dt):
            return cand, f"filename:8digit:{m.group(0)}"

    for m in RE_SEP.finditer(stem):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            cand = dt.datetime(y, mo, d)
        except ValueError:
            continue
        if is_sane(cand, min_year, max_dt):
            return cand, f"filename:sep:{m.group(0)}"

    for m in RE_MS.finditer(stem):
        try:
            cand = dt.datetime.fromtimestamp(int(m.group(1)) / 1000.0)
        except (OverflowError, OSError, ValueError):
            continue
        if is_sane(cand, min_year, max_dt):
            return cand, f"filename:epoch_ms:{m.group(1)}"

    return None, ""


# ---------------------------------------------------------------- 因素 2：EXIF

EXIF_DT_TAGS = (0x9003, 0x9004, 0x0132)  # DateTimeOriginal / Digitized / DateTime


def _tiff_ifd0_date(buf: bytes, base: int, endian: str):
    """解析 TIFF 头（base 为 TIFF 头在 buf 中的偏移），返回最早的 EXIF 时间。"""
    order = "little" if endian == "II" else "big"
    if base + 8 > len(buf):
        return None
    magic = int.from_bytes(buf[base + 2:base + 4], order)
    if magic != 42:
        return None
    off = int.from_bytes(buf[base + 4:base + 8], order)
    found = []

    def read_ifd(offset, depth):
        if depth > 3 or offset <= 0 or base + offset + 2 > len(buf):
            return
        n = int.from_bytes(buf[base + offset:base + offset + 2], order)
        pos = base + offset + 2
        for _ in range(min(n, 200)):
            if pos + 12 > len(buf):
                break
            tag = int.from_bytes(buf[pos:pos + 2], order)
            typ = int.from_bytes(buf[pos + 2:pos + 4], order)
            cnt = int.from_bytes(buf[pos + 4:pos + 8], order)
            val = int.from_bytes(buf[pos + 8:pos + 12], order)
            if tag in EXIF_DT_TAGS and typ == 2 and 0 < cnt < 32:
                start = base + val if cnt > 4 else pos + 8
                raw = buf[start:start + cnt - 1]
                try:
                    txt = raw.decode("ascii", "ignore").strip()
                    found.append(dt.datetime.strptime(txt[:19], "%Y:%m:%d %H:%M:%S"))
                except ValueError:
                    pass
            if tag == 0x8769:  # ExifIFD
                read_ifd(val, depth + 1)
            pos += 12

    read_ifd(off, 0)
    return min(found) if found else None


def from_exif(path: Path, min_year: int, max_dt: dt.datetime):
    """先试 Pillow，失败则用内置的最小解析器（JPEG APP1 / TIFF / PNG eXIf）。"""
    try:  # 有 Pillow 就用，最稳
        from PIL import Image  # type: ignore

        with Image.open(path) as im:
            exif = im.getexif()
            if exif:
                for tag in EXIF_DT_TAGS:
                    v = exif.get(tag)
                    if isinstance(v, str) and len(v) >= 19:
                        try:
                            cand = dt.datetime.strptime(v[:19], "%Y:%m:%d %H:%M:%S")
                        except ValueError:
                            continue
                        if is_sane(cand, min_year, max_dt):
                            return cand, f"exif:{tag:#06x}"
    except Exception:
        pass

    try:
        with open(path, "rb") as f:
            head = f.read(4 << 20)  # 只读前 4MB，够覆盖 APP1/eXIf
    except OSError:
        return None, ""

    cand = None
    if head[:2] == b"II" or head[:2] == b"MM":
        cand = _tiff_ifd0_date(head, 0, head[:2].decode("ascii", "ignore"))
    else:
        i = head.find(b"Exif\x00\x00")
        if i >= 0:
            cand = _tiff_ifd0_date(head, i + 6, head[i + 6:i + 8].decode("ascii", "ignore"))

    if is_sane(cand, min_year, max_dt):
        return cand, "exif:builtin"
    return None, ""


# ---------------------------------------------------------------- 因素 3：视频/音频容器

MP4_EPOCH = dt.datetime(1904, 1, 1)


def from_media(path: Path, min_year: int, max_dt: dt.datetime):
    """MP4/MOV 的 mvhd creation_time（秒，1904 起算）。"""
    if path.suffix.lower() not in {".mp4", ".mov", ".m4v", ".m4a", ".3gp", ".heic"}:
        return None, ""
    try:
        with open(path, "rb") as f:
            head = f.read(1 << 20)
            i = head.find(b"mvhd")
            if i < 0:
                f.seek(0)
                head = f.read(16 << 20)  # moov 可能靠后
                i = head.find(b"mvhd")
            if i < 0:
                return None, ""
            body = head[i + 4:i + 4 + 32]
            version = body[0]
            if version == 1:
                secs = int.from_bytes(body[4:12], "big")
            else:
                secs = int.from_bytes(body[4:8], "big")
            if secs in (0, 0xFFFFFFFF):
                return None, ""
            cand = MP4_EPOCH + dt.timedelta(seconds=secs)
    except OSError:
        return None, ""
    if is_sane(cand, min_year, max_dt):
        return cand, "media:mvhd"
    return None, ""


# ---------------------------------------------------------------- 因素 4：文件系统时间


def from_fs(st: os.stat_result, min_year: int, max_dt: dt.datetime,
            earlier: bool, allow_ctime: bool = True):
    """文件系统时间：修改时间优先，创建时间只作为兜底（英文 ctime 在 Windows 上是复制时间）。

    规则对齐「取较早但不离谱的那个」：两个都合理时取较早者；modify 合理就优先用它；
    只有创建时间合理（典型场景：从别的设备拷来，mtime 被重置或异常）时才退到 ctime，
    并把结果标记为 weak。
    """
    def conv(ts):
        try:
            d = dt.datetime.fromtimestamp(ts)
        except (OverflowError, OSError, ValueError):
            return None
        return d if is_sane(d, min_year, max_dt) else None

    m, c = conv(st.st_mtime), conv(st.st_ctime) if allow_ctime else None
    if m and c:
        if m <= c:
            return (m, "fs:mtime", False) if earlier else (c, "fs:ctime", False)
        return (c, "fs:ctime", False) if earlier else (m, "fs:mtime", False)
    if m:
        return m, "fs:mtime", False
    if c:
        return c, "fs:ctime", True
    return None, "", False


# ---------------------------------------------------------------- 综合审查


def classify(path: Path, opts) -> dict:
    st = path.stat()
    max_dt = opts.now + dt.timedelta(days=opts.future_slack)
    factors: dict[str, str] = {}
    values: dict[str, dt.datetime] = {}
    weak = False

    for factor in opts.priority:
        if factor == "filename":
            d, why = from_filename(path.name, opts.min_year, max_dt)
        elif factor == "exif":
            d, why = from_exif(path, opts.min_year, max_dt)
        elif factor == "media":
            d, why = from_media(path, opts.min_year, max_dt)
        elif factor == "fs":
            d, why, fs_weak = from_fs(st, opts.min_year, max_dt, opts.fs_earlier,
                                      getattr(opts, "allow_ctime", True))
        else:
            d, why = None, ""
        if d:
            values[factor] = d
            factors[factor] = why

    chosen, why = None, "none"
    for factor in opts.priority:
        if factor in values:
            chosen, why = values[factor], factors[factor]
            weak = factor == "fs" and why.endswith("ctime")
            break

    # 分歧只统计强因素（EXIF / 容器 / 文件名）；文件系统时间在「迁移拷贝」场景里
    # 经常等于拷贝那一刻，把它算进分歧只会制造噪声，单独用 fs_diff 记录。
    disagree = [f for f, d in values.items()
                if f != "fs" and chosen and d.date() != chosen.date()]
    fs_diff = ""
    if "fs" in values and chosen and values["fs"].date() != chosen.date():
        fs_diff = fmt(values["fs"])
    return {
        "src": str(path),
        "name": path.name,
        "size": st.st_size,
        "ext": path.suffix.lower(),
        "chosen": fmt(chosen),
        "factor": why,
        "weak": weak,
        "factors": {k: fmt(v) for k, v in values.items()},
        "disagree": disagree,
        "fs_diff": fs_diff,
        "ctime": fmt(dt.datetime.fromtimestamp(st.st_ctime)),
        "mtime": fmt(dt.datetime.fromtimestamp(st.st_mtime)),
    }


def day_dir_for(d: dt.datetime, layout: str) -> Path:
    if layout == "year-month":
        return Path(d.strftime("%Y%m")) / d.strftime("%m%d")
    if layout == "year":
        return Path(d.strftime("%Y")) / d.strftime("%m%d")
    if layout == "flat":
        return Path(d.strftime("%Y%m%d"))
    if layout == "month-flat":
        return Path(d.strftime("%Y%m"))
    raise SystemExit(f"未知 layout: {layout}")


def unique_path(dest_dir: Path, name: str) -> Path:
    target = dest_dir / name
    if not target.exists():
        return target
    stem, ext = os.path.splitext(name)
    i = 2
    while True:
        cand = dest_dir / f"{stem} ({i}){ext}"
        if not cand.exists():
            return cand
        i += 1


def iter_files(root: Path, exclude: set[Path], exts: set[str] | None):
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d not in {".git", "$RECYCLE.BIN", "System Volume Information"}
                       and (cur / d).resolve() not in exclude]
        for fn in filenames:
            p = cur / fn
            try:
                if not p.is_file() or p.is_symlink():
                    continue
            except OSError:
                continue
            if exts and p.suffix.lower() not in exts:
                continue
            yield p


# ---------------------------------------------------------------- plan


def cmd_plan(opts) -> int:
    src: Path = opts.src
    if not src.is_dir():
        eprint(f"[错误] 源目录不存在: {src}")
        return 2
    quarantine = (src / opts.quarantine)
    rows, skipped = [], 0
    for p in iter_files(src, {quarantine.resolve()}, opts.only_ext):
        try:
            info = classify(p, opts)
        except OSError as exc:
            eprint(f"[跳过] {p}: {exc}")
            skipped += 1
            continue
        if info["chosen"]:
            d = dt.datetime.strptime(info["chosen"], "%Y-%m-%d %H:%M:%S")
            info["month"] = d.strftime("%Y%m")
            info["day"] = d.strftime("%m%d")
            info["dest_rel"] = str(day_dir_for(d, opts.layout) / info["name"])
            info["action"] = "move"
        else:
            info["month"] = ""
            info["day"] = ""
            info["dest_rel"] = str(Path(opts.quarantine) / info["name"])
            info["action"] = "quarantine"
        rows.append(info)

    plan = {
        "version": VERSION,
        "created": fmt(dt.datetime.now()),
        "src": str(src),
        "dest": str(opts.dest),
        "layout": opts.layout,
        "priority": list(opts.priority),
        "quarantine": opts.quarantine,
        "rows": rows,
    }
    out = Path(opts.out) if opts.out else Path(f"plan_{dt.datetime.now():%Y%m%d_%H%M%S}.json")
    out.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    print_summary(rows, skipped, out)
    return 0


def print_summary(rows, skipped, out: Path):
    moves = [r for r in rows if r["action"] == "move"]
    quar = [r for r in rows if r["action"] == "quarantine"]
    total = sum(r["size"] for r in moves)
    print(f"计划文件: {out}")
    print(f"总文件: {len(rows)}  归档: {len(moves)}  隔离: {len(quar)}  跳过: {skipped}")
    print(f"归档字节: {total:,}")
    by_factor: dict[str, int] = {}
    for r in moves:
        key = r["factor"].split(":")[0] or "?"
        by_factor[key] = by_factor.get(key, 0) + 1
    print("日期来源: " + ", ".join(f"{k}={v}" for k, v in sorted(by_factor.items())))
    conf = [r for r in moves if r["disagree"]]
    if conf:
        print(f"[注意] 因素分歧 {len(conf)} 个（plan 里 disagree 字段可查）")
    weak = [r for r in moves if r.get("weak")]
    if weak:
        print(f"[注意] 弱日期 {len(weak)} 个（仅靠创建时间推断，建议人工抽检）")
    days: dict[str, int] = {}
    for r in moves:
        days[r["month"] + "\\" + r["day"]] = days.get(r["month"] + "\\" + r["day"], 0) + 1
    for k in sorted(days):
        print(f"  {k}: {days[k]}")
    if quar:
        print(f"隔离 {len(quar)} 个（无可用日期）")


# ---------------------------------------------------------------- apply


def cmd_apply(opts) -> int:
    plan = json.loads(Path(opts.plan).read_text(encoding="utf-8"))
    src = Path(plan["src"])
    dest_root = Path(plan["dest"]) if plan.get("dest") else src.parent
    quarantine = Path(plan["quarantine"])
    moved, dups, errors, created = [], [], [], []
    dry = not opts.yes

    dup_index: dict[int, list[Path]] = {}
    if opts.dedupe and dest_root.is_dir():
        for p in iter_files(dest_root, set(), None):
            try:
                dup_index.setdefault(p.stat().st_size, []).append(p)
            except OSError:
                pass

    for r in plan["rows"]:
        s = Path(r["src"])
        if not s.exists():
            errors.append({"src": str(s), "error": "源文件不存在"})
            continue
        try:
            if r["action"] == "quarantine":
                dest_dir = src / quarantine
            else:
                dest_dir = dest_root / Path(r["dest_rel"]).parent
            if not dry and not dest_dir.exists():
                dest_dir.mkdir(parents=True, exist_ok=True)
                created.append(str(dest_dir))
            dest = dest_dir / Path(r["dest_rel"]).name
            if dest.exists():
                dest = unique_path(dest_dir, Path(r["dest_rel"]).name)

            if opts.dedupe and r["action"] == "move":
                h = sha256_of(s)
                hit = None
                for cand in dup_index.get(s.stat().st_size, []):
                    if sha256_of(cand) == h:
                        hit = cand
                        break
                if hit:
                    dups.append({"src": str(s), "existing": str(hit), "size": r["size"]})
                    if dry:
                        print(f"[dry] DUP {s.name} == {hit}")
                    else:
                        s.unlink()
                        print(f"DUP {s.name}  (已存在 {hit})")
                    continue

            if dry:
                print(f"[dry] {s.name} -> {dest}")
                continue

            shutil.copy2(s, dest)
            if dest.stat().st_size != s.stat().st_size:
                raise RuntimeError("大小不一致")
            if sha256_of(s) != sha256_of(dest):
                raise RuntimeError("SHA-256 不一致")
            s.unlink()
            moved.append({"src": str(s), "dest": str(dest), "size": r["size"], "factor": r["factor"]})
            print(f"OK  {s.name} -> {dest}")
        except Exception as exc:  # noqa: BLE001
            errors.append({"src": str(s), "error": str(exc)})
            print(f"ERR {s.name}: {exc}")

    if opts.cleanup_empty and not dry:
        for dirpath, dirnames, filenames in os.walk(src, topdown=False):
            p = Path(dirpath)
            if p == src or p == src / quarantine:
                continue
            try:
                if not any(p.iterdir()):
                    p.rmdir()
                    print(f"RMDIR {p}")
            except OSError:
                pass

    log = {
        "time": fmt(dt.datetime.now()),
        "dry_run": dry,
        "plan": str(opts.plan),
        "moved": moved,
        "duplicates_skipped": dups,
        "errors": errors,
        "created_dirs": created,
        "totals": {
            "moved": len(moved),
            "duplicates": len(dups),
            "errors": len(errors),
            "bytes": sum(m["size"] for m in moved),
        },
    }
    if opts.log:
        Path(opts.log).write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"日志: {opts.log}")
    if opts.report:
        write_report(Path(opts.report), plan, log)
        print(f"报告: {opts.report}")
    t = log["totals"]
    print(f"移动 {t['moved']} | 重复跳过 {t['duplicates']} | 失败 {t['errors']} | 字节 {t['bytes']:,}")
    return 0 if not errors else 1


def write_report(path: Path, plan: dict, log: dict):
    rows = log["moved"]
    lines = ["# 按日期归档报告", ""]
    lines.append(f"- 源目录: `{plan['src']}`")
    lines.append(f"- 目录布局: `{plan['layout']}`")
    lines.append(f"- 日期优先级: {', '.join(plan['priority'])}")
    lines.append(f"- 执行时间: {log['time']}  （dry_run={log['dry_run']}）")
    t = log["totals"]
    lines.append(f"- 移动 {t['moved']}，重复跳过 {t['duplicates']}，失败 {t['errors']}，字节 {t['bytes']:,}")
    if rows:
        lines += ["", "## 每日归档", "", "| 日 | 数量 |", "|---|---|"]
        agg: dict[str, int] = {}
        for r in rows:
            key = r["dest"].split(os.sep)[-3] + "\\" + r["dest"].split(os.sep)[-2]
            agg[key] = agg.get(key, 0) + 1
        for k in sorted(agg):
            lines.append(f"| {k} | {agg[k]} |")
    quar = [r for r in plan["rows"] if r["action"] == "quarantine"]
    if quar:
        lines += ["", "## 隔离清单（无可用日期）", "", "| 文件 | 大小 | 说明 |", "|---|---|---|"]
        for r in quar:
            lines.append(f"| {r['name']} | {r['size']:,} | 文件名/EXIF/容器/文件时间均无合理日期 |")
    conf = [r for r in plan["rows"] if r["disagree"]]
    if conf:
        lines += ["", "## 因素分歧", "", "| 文件 | 采用 | 其它 |", "|---|---|---|"]
        for r in conf[:200]:
            other = ", ".join(f"{k}={v}" for k, v in r["factors"].items() if k != r["factor"].split(":")[0])
            lines.append(f"| {r['name']} | {r['chosen']} ({r['factor']}) | {other} |")
    if log["errors"]:
        lines += ["", "## 失败", ""]
        for e in log["errors"]:
            lines.append(f"- `{e['src']}`: {e['error']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- inspect


def cmd_inspect(opts) -> int:
    src: Path = opts.src
    n = 0
    for p in iter_files(src, {Path(opts.quarantine).resolve()}, opts.only_ext):
        info = classify(p, opts)
        print(json.dumps({k: info[k] for k in ("name", "chosen", "factor", "factors", "disagree")},
                         ensure_ascii=False))
        n += 1
        if opts.limit and n >= opts.limit:
            break
    return 0


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--src", required=True, help="要整理的源目录（递归扫描）")
    common.add_argument("--dest", default="", help="归档根目录，默认 = 源目录的上一级")
    common.add_argument("--layout", default="year-month",
                        choices=["year-month", "year", "flat", "month-flat"],
                        help="目录布局，默认 year-month（202611/1107）")
    common.add_argument("--priority", default=",".join(DEFAULT_PRIORITY),
                        help="日期来源优先级，逗号分隔，默认 exif,media,filename,fs")
    common.add_argument("--quarantine", default="隔离文件", help="隔离子目录名，默认 隔离文件")
    common.add_argument("--min-year", type=int, default=2000, help="合理年份下限")
    common.add_argument("--future-slack", type=int, default=2, help="允许超前天数")
    common.add_argument("--fs-earlier", action="store_true", default=True,
                        help="文件系统时间取创建/修改中较早者（默认开）")
    common.add_argument("--no-fs-earlier", dest="fs_earlier", action="store_false")
    common.add_argument("--no-ctime", dest="allow_ctime", action="store_false", default=True,
                        help="忽略创建时间（只看修改时间）；迁移场景推荐，能识别更多无日期文件")
    common.add_argument("--only-ext", default="", help="只处理这些扩展名，逗号分隔")

    ap = argparse.ArgumentParser(prog="file_organize.py", description="多因素日期审查 + 按日期归档")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("plan", parents=[common], help="只读扫描，生成 plan JSON")
    p1.add_argument("--out", default="", help="plan 输出路径")
    p1.set_defaults(func=cmd_plan)

    p2 = sub.add_parser("apply", help="执行 plan（复制→校验→删源）")
    p2.add_argument("--plan", required=True)
    p2.add_argument("--yes", action="store_true", help="真正执行；不加则为演练")
    p2.add_argument("--dedupe", action="store_true", help="与目标目录已有内容比对 SHA-256，相同则跳过")
    p2.add_argument("--cleanup-empty", action="store_true", help="清掉源目录里的空子目录")
    p2.add_argument("--log", default="", help="JSON 日志输出路径")
    p2.add_argument("--report", default="", help="Markdown 报告输出路径")
    p2.set_defaults(func=cmd_apply)

    p3 = sub.add_parser("inspect", parents=[common], help="逐个文件打印日期判定")
    p3.add_argument("--limit", type=int, default=0)
    p3.set_defaults(func=cmd_inspect)
    return ap


def normalize(opts):
    if isinstance(getattr(opts, "priority", None), str):
        opts.priority = tuple(x.strip() for x in opts.priority.split(",") if x.strip())
    if isinstance(getattr(opts, "only_ext", None), str):
        exts = [x.strip().lower() for x in opts.only_ext.split(",") if x.strip()]
        opts.only_ext = {e if e.startswith(".") else "." + e for e in exts} or None
    opts.now = dt.datetime.now()
    if getattr(opts, "src", None) is not None:
        opts.src = Path(opts.src).expanduser()
    if getattr(opts, "dest", None):
        opts.dest = Path(opts.dest).expanduser()
    else:
        if hasattr(opts, "dest"):
            opts.dest = None
    return opts


def main(argv=None) -> int:
    opts = normalize(build_parser().parse_args(argv))
    return opts.func(opts)


if __name__ == "__main__":
    sys.exit(main())
