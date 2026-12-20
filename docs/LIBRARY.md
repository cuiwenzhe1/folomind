# 多来源资料库

1.4.1-dev.3 在 macOS 上验证。适合反复查阅的本地 PDF 和截图。偶尔给一份讲义时，直接用 [file](FILES.md) 即可。已有自由笔记继续走 [trial](TRIAL.md)。三个入口可以分别使用，无需重新绑定。

## 从一个资料夹开始

下面使用模拟目录。`add` 只登记目录，`refresh` 才发现文件。传入相对路径时按执行命令的位置解析。来源名允许中文、数字、空格、点、横线和下划线。`notes` 专指已配置的开发版自由笔记。

```sh
./reader library add "网络教材" "./模拟教材" --mode priority
./reader library add "课堂图" "./模拟截图"
./reader library refresh "网络教材"
./reader library refresh "课堂图"
./reader library list "网络教材"
./reader library status
```

| 策略 | 手动刷新时的行为 |
|---|---|
| `demand` 默认 | 登记相对路径和文件状态。正文、目录和图片识别需再指定目标 |
| `priority` | 刷新文件清单，按预算对待处理的 PDF 建立书签或前置文字目录及前 32 页文字索引 |
| `off` | 停止刷新、定位和查询，保留配置和索引 |

`./reader library mode "网络教材" demand` 可以随时切换。切回按需仍可查已建立的索引。没有后台任务。`refresh` 每次只处理指定目录，递归检查元数据，未变化的有效页不再计算摘要或提取内容。优先模式每次最多尝试 4 份 PDF，累计文件大小最多 64 MiB。若 `deferred` 非零，可继续刷新。单份超过预算时用 `index` 显式选页。`list` 是上次刷新快照，列出相对路径和文件状态。`status` 显示各来源最近一次成功登记清单的时间。

只接受 PDF、PNG、JPG、JPEG。跳过隐藏项、符号链接、目录联接和笔记包，避开可识别的云端占位。上限为 64 个来源，每次刷新最多检查 5 万个目录项、32 层子目录。跳过的链接计入 skipped_links。拒绝把链接作为来源或直接读取，未知重解析点会中止刷新。登记时按路径和已存在目录的文件标识检查重叠，避免通过大小写别名登记工作区。不要登记整个用户目录、缓存目录或相互嵌套的目录。离线、目录被替换、子目录无法完整列举时保留上次清单。目录仍能正常列举但文件消失时，按删除处理。移动按同一来源内的设备号和文件编号判断，跨目录来源按新增和删除处理。移动或变动后需要重新确认内容，按需页段和 OCR 区域须重新选择。

## 选页与联合检索

```sh
./reader library index "网络教材" "讲义.pdf" --pages 66-70
./reader library ocr "课堂图" "例题.png" --clip 0 0 1 0.5
./reader library ocr "网络教材" "扫描件.pdf" --page 8
./reader library search "TCP 窗口"
./reader library search "TCP" --source "课堂图" --source notes
./reader library search --day 2026-01-02 --source notes
```

- 指定页段每次最多 128 页，只提取这些页。省略页段时读取目录与前 32 页。书签缺失时从前 12 页尝试解析文字目录。首次读取或状态变化时按块计算整份选定文件的摘要。沿用单文件大小、像素和页数上限。
- 只有 `library ocr` 在本机明确识别一页或一张图片，PDF 必须给出页码。`--clip` 的四个数依次是相对显示页面的横坐标、纵坐标、宽、高。用 `search` 查已经识别的区域，手写和公式应回看原图。
- 普通查询不发现新文件、不打开 PDF 正文、不执行 OCR。查询会核对目录和已登记文件的状态，发生变化或离线的旧文件不会给出当前命中。没有关键词时需要指定 `--day`。日期仅用于自由笔记的可见笔迹，无法按此筛选普通文件。
- 默认查已启用目录和已配置的试用笔记索引。`--source` 可重复。`collection` 标出资料来源，`source` 标出文件名或路径、章节、原生正文、OCR 或笔画日期。正文按连续短语、[最短覆盖区间](CROSS_SOURCE.md)和频次排序，各来源轮流返回，默认共 5 条。`--offset` 接 `next_offset`。`count` 统计命中条目，同页不同层可以分别命中。
- 自由笔记使用现有标题、笔画日期、已索引 PDF 文字和 OCR 结果。需要最新内容先用 `./reader trial search` 刷新对应笔记清单，再查目标页。`notes.catalog_checked` 是目录检查时间。日期命中只作为手写定位依据。白板正文和几何导航继续用 [sketch](SKETCH.md)，本版不对手写语义做全文检索。
- 注意 `coverage`、`gaps` 和 `notes`。笔记库有索引故障时查看 `notes.index_errors`，其他来源仍可命中。`unindexed_files` 是仅登记的文件数，`unindexed_pages` 是已知页数中未建正文索引的页数，`no_text` 是没有可提取文字的页数，`ocr_regions` 只统计已选区域。`no_match` 仅说明已查范围未命中。

## 核对原文件

```sh
./reader library locate "网络教材" "讲义.pdf" --expect-version VERSION
./reader file page "返回的路径" 68 --width 800 --expect-version VERSION
```

将 VERSION 换成命中的 `version`。只有文件名时，先省略版本条件执行 `locate`，再用 `file inspect` 获取版本。若发生变化，重新刷新和定位。`outline` 命中的 `offset_unknown` 表示页码是目录所在页，`printed` 是尚未映射的印刷页码。不要把两者混用。引用时给出来源、文件和页码或区域。

## 容量和回退

```sh
./reader library clear "课堂图"
./reader library remove "课堂图"
```

以上只预览。确认后给相应命令加 `--apply`。`clear` 清除该来源的内容索引，保留登记和文件名。优先目录下次刷新可重建。`remove` 还删除该来源的登记和清单。两者均不删除原文件，不修改自由笔记配置或 `file` 页图。

资料库使用 `.local/library/catalog.sqlite3`，包含本地路径、已提取文字和 OCR 结果，需按私人资料保管。预算独立使用 `text_mib` 与 `ocr_mib` 之和，与单文件及原生笔记的用量相加。相同内容仅存一份有效页或区域结果，各来源仅能检索自己选择的页或区域。`exclusive_bytes` 为独占内容字节数，`shared_bytes` 为仍被其他来源使用的部分。数据库文件大小含索引与空闲页，清理后可复用空间，不保证磁盘文件立即缩小。

## 模拟验收

```sh
PYTHONPATH=src:tests .venv/bin/python -sB -m unittest -v test_library
PYTHONPATH=src:tests .venv/bin/python -sB tests/benchmark_library.py --ocr
```

日常按改动选择用例。第二条命令中的 `--ocr` 仅在有本机识别能力时使用，可省略。1.4.1-dev.3 收尾时完整合成回归 168 项通过，含 11 项资料库测试。覆盖跨源复用与选页隔离、异常文件排队、目录离线与改名、文件变化、占位、缓存版本升级、锁冲突、回滚与清理。

180 页模拟教材的 12 个固定查询均在前五命中目标，检索平均返回 560 字节，进程内耗时中位数约 3.1 毫秒，检索阶段生成图片 0 张，数据库约 156 KiB。另一目录的相同教材只选 5 页，5 页均复用。两份相同模拟截图各请求相同区域两次，实际调用 Vision 一次。已从命中结果定位并实看裁剪图。性能数据来自本机模拟样本，未测量真实大目录和各网盘客户端的行为。
