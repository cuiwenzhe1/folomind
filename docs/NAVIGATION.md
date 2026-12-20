# 1.3.2-dev.2 教材目录、变化追踪与按页读取

后续版本的目录异常处理、日期口径和缓存失效见[可靠性验收](RELIABILITY.md)。本页保留原版本的基准。批量取回和习题定位见[1.4.3-dev.2 学习流程](STUDY.md)。

先按[试用说明](TRIAL.md)绑定本地来源并用 `trial search` 确定目标笔记。下面使用模拟编号 `fixture`，页码从 1 开始。日常对话由试用版 Skill 完成查找。

## 先看教材目录

```sh
./reader trial outline fixture --depth 1
./reader trial outline fixture "TCP 控制" --limit 3
./reader trial page fixture 8 --json --width 800 --expect-version VERSION
```

将最后一行的 `8` 和 `VERSION` 换成命中项的 `page` 和本次目录结果的 `version`。有书签时只提取章节和跳转目标，无需读笔画层、提取正文或生成图片。首次校验仍会顺序读取对应的本地 PDF，不额外保存整本副本。遇到可识别的占位文件会停下。

- 默认选择关联不同 PDF 页数最多的底图。若有多份或并列，可用 `--at 8` 选择笔记第 8 页引用的 PDF。目录按章节名和上级标题匹配，默认显示前 5 项，可按 `next_offset` 用 `--offset` 翻页。章节名命中只代表起始位置，引用前还要查看原页。正文关键词可继续[按页索引](TRIAL.md#按需查-pdf-文字)。
- `source=bookmark` 来自原生书签。`pdf_page` 是 PDF 文件内的页序，`page` 是当前笔记页码。插页或重排后按最新布局重新换算。`ambiguous` 表示同一底图页被多次引用，`candidates` 最多列出 5 个位置。`unmapped` 表示没有对应页。无效书签计入 `skipped`。
- 无有效书签时，最多读取前 12 个 PDF 页的原生文字，查找含目录标题或引导点线的条目。`no_pdf` 表示没有 PDF 底图，`no_text` 表示所查范围无可提取文字，`no_outline` 表示没有识别出目录结构。`ready` 且 `count=0` 仅表示本次查目录未命中。

### 印刷目录与扫描目录

```sh
./reader trial outline fixture --front 3-6
./reader trial outline fixture "网络层" --front 3-4 --ocr
./reader trial outline fixture "网络层" --front 3-4 --ocr --page-offset 6
```

`--front` 指定的是 **PDF 页序**，跳过书签，文字目录一次最多 16 页。`contents_pdf_page` 指目录自身所在的 PDF 页，能唯一映射时另给 `contents_page`。`printed` 是章节的印刷页码。先对照目录和章节起始原页，确认偏移量后再填 `--page-offset`。例如印刷第 2 页对应 PDF 第 8 页，偏移量为 6。未确认时保留 `offset_unknown`。前言、分卷和重新编号可能使同一本书各段偏移不同。

`--ocr` 仅用于明确指定的 1 至 4 页印刷目录。使用 Mac 默认 Vision 或已安装的 RapidOCR 在本机识别，临时图随调用清理，不自动下载模型。多栏排版、数字误识别、无引导线的跨页目录可能漏项或错配。以原图为准。基础功能不依赖 Vision。

`.local/outline-cache/` 每本最多保留一份自动目录和最近一份手动目录，每份最多 4 MiB、10,000 条，含章节和页码，须保持私有。校验值或文件状态变化时重建，笔画单独变化可复用。`reused=true` 表示复用这份目录。`./reader trial outline fixture --clear` 可离线清理该本的两种目录缓存，保留正文索引、原始笔记和阅读副本。

## 区分书写日期与发现变化的日期

```sh
./reader trial search --recent 1 --folder "课程/网络"
./reader trial search --changes --recent 1 --folder "课程/网络"
./reader trial search --changes --id fixture --day 2026-01-01 --until 2026-01-03 --cached
```

第一行找现在还留有当天笔画的页。第二行比较优先笔记的本地检查结果，即使删掉旧笔画后没有再写也能发现净变化。第三行只查已保存记录，不检查新文件。日期按 UTC+8 自然日计算。标题与文件夹筛选使用当前目录。

首次完整核对布局和笔画层时建立基线。常规试用搜索随按需优先笔记的日期索引更新，`--changes` 还会检查优先范围中已有完整副本的笔记。手动设为 `demand` 或 `skip` 的笔记不参加。没有新增后台任务。`tracked` 是有基线的本数，`first_baseline` 与可选的 `last_baseline` 表示所选笔记首次建立基线的最早和最晚时间。`tracking_gaps` 报告当前缺口，遇到缺层、占位或校验失败会保留上次完整基线。

加 `--details` 查看 `tracking.matches` 中各本的标题、建基线时间和状态，缺口排在前面。部分图层缺失时列出前 5 个异常页及原因。即使事件列表为空，也可按 `tracking.next_offset` 继续查看覆盖情况。事件上的 `current_unverified` 表示当前来源核验不完整。

| 记录 | 可以确认的事实 |
| --- | --- |
| `ink_increased`、`ink_reduced`、`ink_cleared` | 页上可解析笔画数净增加、净减少、降为零。`before` 和 `strokes` 是两次计数 |
| `layer_changed`、`layout_changed` | 笔画数相同但层内容变化，或页面布局改变。不能由此认定新增了手写 |
| `page_added`、`page_removed`、`page_reordered` | 页面增删或保留页面的相对顺序改变。仅因插页顺延不会报重排 |
| `book_discovered`、`book_renamed`、`book_moved` | 新发现书目、标题或目录变化。新发现时间不一定是创建时间 |
| `manifest_changed` | 清单变化，尚不能定位为具体页面变动 |

`observed` 是本机检查时间。`historical=true` 表示事件版本已不对应当前基线，`previous_page` 是原页码。无法还原基线前发生的修改、两次检查之间抵消的操作、被擦除的正文或跨笔记移动关系。`.local/dates.sqlite3` 保存页面标识摘要、布局与图层校验摘要、数量和变化，最近 14 天最多保留 4,000 条事件。没有事件时一并检查覆盖范围和同步情况。

## 只请求指定页的占位资源

```sh
./reader trial fetch fixture --page 8 --dry-run
./reader trial fetch fixture --page 8 --ink-only --dry-run
```

`--dry-run` 预览下一批尚未到达本机的资源，`needed_bytes` 和 `needed_files` 显示这一批的规模。`partial_estimate=true` 说明后续依赖仍可能未知。`local_available` 只表示资源信息看起来齐全，仍须用 `inspect --page` 或 `page --json` 核验。普通搜索、查目录、预览和图片提取不会主动取回已识别的占位文件。带或不带 --json 的 page、--expect-version 和 --mark-day 均遵守这一规则。

明确需要取回时移除 `--dry-run`。省略 `--page` 只取清单和布局。指定页并加 `--ink-only` 到笔画层为止，否则还检查该页引用的插图和底图。`ink_pages` 最多列出前 10 个有图层引用的页码，不保证其中有手写。可用 `--expect-version` 约束来源版本。

默认每次请求上限 8 MiB，可用 `--max-mib` 指定 1 至 512。按布局、单页笔画层、页面资源分批检查，超过累计预算会返回 `budget_exceeded` 并停止本批，前一批可能已经到达。`requested_bytes` 按已请求占位文件的标称大小统计，实际网络流量取决于同步客户端。单页可能依赖完整的教材 PDF。显式读取不会自动重复请求，不会改变云盘绑定或文件固定策略。Reader 只能确认本地版本。

## 合成验收

```sh
PYTHONPATH=src .venv/bin/python -sB -m unittest discover -s tests -v
PYTHONPATH=src:tests .venv/bin/python -sB tests/benchmark_navigation.py
PYTHONPATH=src:tests .venv/bin/python -sB tests/benchmark_search.py
```

本次在 macOS 和项目 Python 3.12 环境运行，97 项测试通过。[导航测试](../tests/test_navigation.py)覆盖插页、重排、重复目标、缺页、更新冲突、缓存失效与离线清理、删除旧笔画、同数量改写、日期索引迁移、占位资源及超预算停止。取回占位文件使用模拟客户端。下表计时为进程内调用，包含试用统计，不包含解释器启动。

| 模拟输入 | 本机结果 |
| --- | --- |
| [300 页、300 条书签](../tests/benchmark_navigation.py) | 命中第 265 页，返回 401 字节，缓存 7,905 字节。首次 18.52 毫秒，复查 5.14 毫秒。生成图片与整本副本均为 0 |
| 上述导航基准加 `--ocr` | 实际调用 Vision，单页合成扫描目录 3 个标题及页码全部匹配，611.59 毫秒。已查看图像，样本不足以估算通用准确率 |
| [180 页正文与日期对照](RETRIEVAL.md)，基线为 1.3.1-dev.1 | 12 个查询的前五条均包含目标页，近 1、3、7 日分别命中 20、60、140 个预设页，另有 1 页无文字层 |
| 正文搜索输出与耗时 | 平均 642 字节，最大 1,014 字节，图片 0 张。相对旧版无筛选列表的 12,683 字节减少 94.94%。中位耗时 2.13 毫秒 |
| 正文索引 | 首次 46.70 毫秒，原样重跑 10.63 毫秒。数据库 86,016 字节，查询期间含统计的工作区增量 86,188 字节 |

字节数用于比较传给 Agent 的信息量，不能直接换算为 token。合成样本与真实资料分别验收，公开基准不读取用户数据。
