---
name: file-manage
description: 用户指定一个文件夹，对里面的照片/视频做「多因素日期审查」后按日期归档：文件名时间标识、EXIF DateTimeOriginal、MP4/MOV 容器 mvhd 时间、文件系统创建/修改时间四路交叉验证，取值有优先级、冲突留痕，日期不可信的文件进隔离目录并出清单。剪切采用「复制 → 大小+SHA-256 校验 → 一致才删源」，失败不丢文件；支持 plan/apply 两段式、dry-run、同名保留、与已归档内容去重、空目录清理，产出执行清单与 JSON 日志。用于整理手机/微信/QQ 导出的照片视频、把一堆乱序文件按 2026MM\MMDD 分好，或回答「这些文件到底算哪天的」。Organize a folder of photos/videos into dated folders using multi-factor date review (filename, EXIF, container metadata, filesystem times) with copy-verify-delete safety and a quarantine list.
---

# 按日期归档：多因素审查 + 安全剪切

用户给一个文件夹，产出「按日期分好的目录 + 一份能审计的执行清单」。默认目录格式 `YYYYMM\MMDD`（如 `202611\1107`），一个文件只进一个日目录。

## 一句话流程

```bash
# 1) 只读审查，产出可审阅的 plan（不写任何文件）
python scripts/file_organize.py plan --src "D:\待整理" --out plan.json

# 2) 用户确认 plan 后执行（复制→校验→删源）
python scripts/file_organize.py apply --plan plan.json --yes \
    --log log.json --report 归档执行清单.md
```

先 `plan`，把摘要（总数/隔离数/每日分布/日期来源/分歧数/弱日期数）念给用户，得到「开始」再 `apply`。用户明确要求「直接做」时才可以一次跑完，但仍要先跑 plan 拿统计。

## 四个日期因素

| 因素 | 来源 | 强度 | 典型文件 |
|---|---|---|---|
| `exif` | JPEG/TIFF/PNG 的 DateTimeOriginal / DateTimeDigitized / DateTime | 最高（拍摄时刻） | 相机、手机原图 |
| `media` | MP4/MOV/M4V/3GP/HEIC 的 `mvhd` creation_time | 高（录制时刻） | 视频 |
| `filename` | 文件名里的 `20261107`、`2026-10-02`、`IMG20261107_082206`、`Image_1795244625442`（13 位毫秒时间戳） | 中（导出时常被写入） | 微信/QQ/相册导出 |
| `fs` | 修改时间优先，创建时间兜底 | 低（拷贝会重置） | 无任何元数据的文件 |

- 默认优先级 `--priority exif,media,filename,fs`，可用 `--priority filename,fs` 等改写；比如「以文件属性为准」就用 `--priority fs`（配合 `--no-ctime` 只信修改时间）。
- 合理性窗口：年份 ≥ `--min-year`（默认 2000）、不晚于今天 + `--future-slack`（默认 2 天）。1999、1970、2100 这类明显离谱的时间会被丢弃，不会被当成有效日期。
- 多因素不一致时：按优先级取值，plan 里 `disagree` 记录强因素之间的冲突，`fs_diff` 单独记录与文件系统时间的偏差（迁移拷贝导致的偏差很常见，不算错误）。
- 只有创建时间可用（修改时间已损坏/离谱）时，该条标记 `weak: true`，摘要里单列「弱日期」数量，提示人工抽检。

## 安全保证（不许丢文件）

1. `plan` 阶段只 `stat` + 读头部字节，不写、不删、不改。
2. `apply` 对每个文件：`copy2` → 比较大小 → 比较 SHA-256 → 全一致才 `remove` 源文件。
3. 任何一步异常只记 `errors`，源文件保持原样；退出码非 0 时把失败清单原样报给用户。
4. 同名不覆盖：目标已存在就追加 ` (2)`、` (3)`……，文件名可追溯。
5. 默认 `apply` 传 `--yes` 才真动手，不加就是演练（打印 dest 但不动文件）。

## 隔离与清单

文件名/EXIF/容器/文件系统都给不出合理日期的文件，落到 `<src>/隔离文件/`，`plan` 里 `action=quarantine`。给用户的清单要包含：文件名、大小、为什么没日期（`Image_17…` 纯 ID、`wx_camera_…`、`mmexport…`、扫描件、被重置的时间戳……）。隔离目录本身不参与扫描，所以重复跑不会把隔离文件又扫进去。

用户如果要求「暂时存在隔离文件夹」但没指定位置，默认就在源目录下建 `隔离文件`；指定了就用 `--quarantine`。

## 常用参数

```bash
--layout year-month   # 202611/1107（默认）；year → 2026/1107；flat → 20261107；month-flat → 202611
--no-ctime            # 忽略创建时间，只信修改时间（迁移场景更严格，隔离更多）
--only-ext jpg,mp4    # 只处理这些扩展名
--dedupe              # apply 时与目标目录已有文件比 SHA-256，完全相同则删除源、不复制
--cleanup-empty       # 搬完删掉源目录里的空子目录（保留源根与隔离目录）
inspect --limit 50    # 逐条打印判定过程，排查「为什么这个文件进了这天」
```

## 给用户的汇报模板

```
总文件 N：归档 A 个（X 字节），隔离 Q 个，失败 0
日期来源：exif=…, media=…, filename=…, fs=…（弱日期 W 个需抽检）
每日分布：202610\1002: 128 … 202611\1107: 14 …
隔离清单：<文件名> — <原因>
校验：源字节 = 目标字节；日志 plan.json / log.json；执行清单 .md
```

## 注意

- Windows 长路径、只读属性、被占用文件会让 `copy2` 抛异常，这类会进 `errors` 而不是静默跳过——报给用户时要说清文件名。
- 大目录（几万文件）先 `--only-ext` 缩小范围；`--dedupe` 会读目标目录所有文件的头部元数据，目录特别大时提示用户耗时。
- 只整理用户点名的那个文件夹；不要顺手改已归档目录、不要动用户没提的兄弟目录。
- 时间戳名（`Image_1795244625442_632.jpg`）解析出的日期常常和文件属性一致，若不一致以文件名居多——但要在 `disagree` 里留痕。
