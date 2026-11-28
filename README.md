# file-manage-skill

给 AI Agent 用的「按日期归档」技能：指一个文件夹，它先把每个文件到底属于哪一天查清楚，再干净利落地剪进 `202611\1107` 这种日目录里——**复制、校验、才删源**，一个文件都不会丢。

同时也是一个能直接当命令行工具用的脚本，纯标准库，`Plan → Apply` 两段式，先看报告再动手。

```
待整理/
├── camera/IMG20261107082206.jpg
├── QQ/Image_1795244625442_632.jpg
├── 微信/无标题.png
└── 家里/2026-06-13_11.55.14.562
                ↓
202611/1107/IMG20261107082206.jpg
202611/1121/Image_1795244625442_632.jpg
隔离文件/无标题.png          ← 没有可信日期，单列清单
隔离文件/2026-06-13_11.55.14.562
```

## 为什么不是 `mv` 一把梭

文件名里的日期经常是假的、缺的、或者干脆没有；文件属性里的「创建时间」在跨设备拷贝后通常变成拷贝那一刻。只用一个来源，必然错一堆。这个技能的做法是**四路交叉审查**：

| 因素 | 读什么 | 强度 | 谁有这个信息 |
|---|---|---|---|
| `exif` | JPEG/TIFF/PNG 的 `DateTimeOriginal` / `DateTimeDigitized` / `DateTime` | ★★★ 拍摄时刻 | 相机、手机原图 |
| `media` | MP4/MOV/M4V/3GP/HEIC 的 `mvhd` `creation_time` | ★★★ 录制时刻 | 视频、实况图 |
| `filename` | `20261107`、`2026-10-02`、`IMG20261107_082206`、`Image_1795244625442`（毫秒时间戳） | ★★ 导出时写入 | 微信/QQ/相册导出 |
| `fs` | 修改时间优先，创建时间兜底 | ★ 拷贝会重置 | 什么都没有的文件 |

- **优先级**：`exif → media → filename → fs`，可改（`--priority filename,fs`）。
- **合理性过滤**：早于 2000 年、晚于今天 +2 天的值直接丢弃，1999 / 1970 / 2100 不会被当成真日期。
- **冲突留痕**：强因素之间的分歧进 `disagree`，与文件系统时间的偏差单独进 `fs_diff`（迁移拷贝导致的偏差不算错）。
- **弱日期标记**：只靠创建时间推断出来的条目 `weak: true`，摘要里单独计数，提示人工抽检。
- **查不出来就隔离**：四路都给不出合理日期 → `隔离文件/`，并给出清单，绝不硬塞进某一天。

## 安全保证

1. `plan` 只读：只 `stat` + 读文件头，不写不删。
2. `apply` 每个文件都走 `copy2 → 比大小 → 比 SHA-256 → 全一致才删源`。
3. 任何异常只记录进 `errors`，源文件原封不动；有失败时退出码非 0。
4. 同名不覆盖：目标已存在自动追加 ` (2)`、` (3)`。
5. 不加 `--yes` 就是演练，只打印计划路径。

## 快速开始

```bash
# 1) 审查（只读），产出 plan.json
python scripts/file_organize.py plan --src "D:\待整理" --out plan.json

# 输出示例
# 计划文件: plan.json
# 总文件: 514  归档: 316  隔离: 198  跳过: 0
# 日期来源: exif=190, filename=101, fs=25
# [注意] 因素分歧 3 个（plan 里 disagree 字段可查）
#   202610\1002: 128
#   202611\1107: 14
#   ...
# 隔离 198 个（无可用日期）

# 2) 执行（复制→校验→删源）
python scripts/file_organize.py apply --plan plan.json --yes \
    --log log.json --report 归档执行清单.md
```

要求 Python 3.9+，**无第三方依赖**。装了 Pillow 会自动用它读 EXIF，没装就用内置的最小 TIFF/EXIF 解析器，结果一致。

## 命令行

```
file_organize.py plan     --src DIR [--dest DIR] [--layout 见下] [--priority ...] [--out plan.json]
file_organize.py apply    --plan plan.json [--yes] [--dedupe] [--cleanup-empty] [--log ...] [--report ...]
file_organize.py inspect  --src DIR [--limit N]
```

| 参数 | 说明 |
|---|---|
| `--layout` | `year-month`（默认，`202611/1107`）/ `year`（`2026/1107`）/ `flat`（`20261107`）/ `month-flat`（`202611`） |
| `--priority` | 默认 `exif,media,filename,fs`；「以文件属性为准」用 `fs`，想更严格加 `--no-ctime` |
| `--quarantine` | 隔离子目录名，默认 `隔离文件` |
| `--min-year` / `--future-slack` | 合理性窗口，默认 2000 / 2 天 |
| `--no-ctime` | 忽略创建时间，只信修改时间（迁移场景隔离更多、更保守） |
| `--only-ext` | 只处理指定扩展名，如 `jpg,mp4,heic` |
| `--dedupe` | 与目标目录已有文件比 SHA-256，完全相同则删源不复制 |
| `--cleanup-empty` | 搬完删掉源目录里的空子目录（保留源根与隔离目录） |
| `--no-fs-earlier` | 文件系统时间取较晚者（默认取较早且不离谱的那个） |

`inspect` 用来回答「这个文件凭什么进这天」：逐条打印所有因素读到的值、最终采用哪个。

## 输出产物

- `plan.json` — 每个文件的 `chosen / factor / factors / disagree / fs_diff / weak / dest_rel / action`
- `log.json` — 移动、重复跳过、失败、创建目录、字节总计
- `归档执行清单.md` — 每日文件数量表、隔离清单、因素分歧表、失败清单

## 测试

```bash
python tests/smoke_test.py      # 构造 EXIF / mvhd / 文件名时间 / 无日期 / 重复文件样本，断言落位与清理
```

测试会自己建临时目录、跑完删掉，不碰真实文件。想在 GitHub 上跑 CI，把 `ci/github-actions-test.yml` 复制到 `.github/workflows/test.yml`（推送 workflow 需要带 `workflow` 权限的 token）。

## 装成 Agent 技能

把整个目录放到 `~/.dsh/skills/file-manage`（或你所用 harness 的技能目录），Skill 名就是 `file-manage`。之后对 Agent 说「把这个文件夹按日期整理一下」就会命中。

Agent 侧的规矩写死在 `SKILL.md` 里：先跑 `plan`、把统计和隔离清单念给用户、确认后才 `apply`；只整理用户点名的目录，不碰已归档目录和兄弟目录；汇报要带执行清单与校验结果。

## 适用 / 不适用

适合：手机相册导出、微信/QQ/相机文件夹混在一起、跨设备迁移后时间属性混乱、需要留下审计记录的一次性整理。

不适合：需要按内容（人脸/地点/事件）分类、需要改文件内容、需要处理正在被占用的系统文件、或者用户其实只想删重复文件（那用 `--dedupe` 加别的工具更合适）。

## 已知边界

- Windows 长路径、只读属性、被占用文件会让 `copy2` 抛异常，这些进 `errors` 而不是静默跳过。
- HEIC/HEIF 的 EXIF 依赖 Pillow + pillow-heif；没有时退到容器时间与文件名。
- 6 位 `yymmdd` 这类含糊命名默认不当日期用（宁可隔离，不瞎猜）。
- 几万文件的目录建议先用 `--only-ext` 收窄，再跑全量。

## License

MIT
