# 日期覆盖、批量笔迹与同书习题定位

1.4.3-dev.2 的示例使用生成的资料。命令中的编号、日期、页段、预算和 VERSION 都需换成实际结果。只在开发工作区使用试用入口。

## 1.4.4-beta.1 · 从多页笔记定位扫描题

~~~sh
./reader trial search "模拟教材" --day 2026-01-02 --details
./reader trial regions ID --pages 2,5-8 --day 2026-01-02 --expect-version VERSION
./reader trial regions ID --pages 5-6 --day 2026-01-02 --preview 2 --max-pixels 600000 --highlight --expect-version VERSION
./reader trial exercise ID 8 --chapter 2 --pages 5-8 --expect-version VERSION
./reader trial exercise ID 8 --chapter 2 --pages 5-8 --ocr-pages 6-8 --answers --expect-version VERSION
~~~

1. 替换示例编号和本地版本。日期查书时先看 `scope_books` 和 `date_state`。单本非汇总结果的 `date_source` 包含清单修改时间、最近可核实的留存笔画日期和版本。没有证据时为 null。版本可另用 inspect 获取。检查时间、文件时间、书写时间各自独立。清单较早、使用旧索引或有缺页时明确说明，不能推断平板状态。
2. `search --details` 的 strokes 是全页可见数。批量 regions 的 matching 才是区间内可见数。一次 1 到 16 页，按页输出区域数及首个区域的裁剪建议。无可靠结果时查看该页 state、undated、unresolved 和 warnings。其余区域与文字上下文仍用单页 regions。默认无图，显式预览上限 6 张、宽 360，默认总计 200 万像素，最多 400 万。单日高亮仅预览有当天笔画的页面。预算不足时看 preview_state。图片像素和 JSON 字节无法直接换算模型费用。
3. 查题先选最多 32 页。纯扫描和疑似仅有页码、页眉的页面分别提示 no_text、sparse_text。需要时以 `--ocr-pages` 明确选择其中最多 12 个本机 PDF 底图页，需锁定版本。只处理缺文字或文字过少的选页，沿用[OCR 缓存与清理](OCR.md)。同一查询再次显式给出该参数才会使用扫描识别位置。ocr_pages 包含复用页，ocr_reused 是其中复用的数量，ocr_pixels 统计本次新栅格化像素。引擎缺失、识别失败和疑似跨栏均提示缺口。缺少可靠标题时不可断言无题。
4. 最后一条命令仅在明确要核对答案时运行。扫描命中给出 source=scan_ocr、page 和 clip，识别框只用于定位。用 `page ID N --json --clip X Y W H --expect-version VERSION` 回原图核对。不同节可能重号，section 对应最近识别的小节标题，可能是解析小节。不要把单个候选当作唯一证明。日期只附加附近作答线索，解析页无需笔迹。试做时勿展示整页或未经核实的局部。

## 如何判断空结果

~~~sh
./reader trial status --brief
./reader trial search "模拟教材" --day 2026-01-02
~~~

`running_version` 是当前引擎。原有 `version` 和新增的 `last_task_version` 都是上次写入状态的任务版本。仅查看状态不会刷新目录。日期查询同时核对 `checked`、`cached` 和 `tablet_latest`。本机无法确认平板是否已上传。

| date_state | 解释 |
|---|---|
| match | 所查范围内有日期命中，未发现日期缺口 |
| no_match | 所查范围内没有日期命中，未发现日期缺口 |
| incomplete | 暂无命中且有覆盖缺口 |
| partial_match | 有命中，另有可能漏查的范围 |

以上都是检索结论。结果为零时先核对标题和目录。无法由此推断没学习、没作答或者完整的编辑历史。日期来自可显示的留存笔画。正文联合检索另受文字层和所选索引页段限制。资料库联合检索只查上次建立的索引。

保留 `partial_pages`、`date_gaps`、`partial_sketches`。普通查询至多列 3 本 `page_gaps`，每本优先显示云端占位的一组页段，至多 64 页，余量看 `more`、`more_gap_books`。同书多种原因以汇总和去掉日期后的 `search --cached --id ID --details` 为准。按目录汇总不返回单本编号。缺口中的页码只代表需要核验的位置，未读页的日期未知。`estimated_bytes=null` 表示无法可靠估算。

## 只取回选定笔画

~~~sh
./reader trial fetch fixture --pages 18-23,212-217 --ink-only --day 2026-01-02 --dry-run --expect-version VERSION
./reader trial fetch fixture --pages 18-23,212-217 --ink-only --day 2026-01-02 --max-bytes 1503050 --expect-version VERSION
~~~

1. 普通搜索只用本地信息。预检要求布局和校验清单已在本机。若清单版本未知，可以先省略预检的 `--expect-version`。逐项核对 `state`、`needed_files`、`needed_bytes` 和返回的 `version`。预检不触发取回。
2. 只有明确要取回的资料才执行第二条。一次限定一本，1 至 64 个明确页码，允许不连续和重复，禁止 all。实际取回必须锁定版本。默认总上限 8 MiB，`--max-mib` 可设置 1 至 512 MiB，精确预算 `--max-bytes` 与之取小值。预算只统计选中笔画层中需要取回的文件。预检超限或缺失时不会先下载其中一部分。Windows 坚果云已用单页模拟笔迹验证，范围见[双端验收](ACCEPTANCE.md)。
3. 共用一把工作区锁，按页序串行处理，跳过本地资源，仅读笔画层及必要元数据，不请求底图、截图原件或整本副本。文件提供方的实际网络传输量未知。`requested_bytes` 按发起读取的文件大小累计，失败尝试也计入。断网不自动重试。核对剩余预算，按 `retry_pages` 重新预检。遇 `changing` 重查版本，遇 `busy` 等前一操作结束再串行调用。
4. `recheck.scope=book` 表示只更新了该优先笔记的日期索引，其他书的索引和追踪基线保留。按需策略等未采用该索引时只核验选页，返回 `selection`。传入 `--day` 可配 `--until`，直接查看 `recheck.date_state`、`hit_pages_total`、`pages` 和 `more`。未指定日期只报告覆盖。缺少复查或复查失败时另查日期，1.4.4-dev.1 起对已经索引的页自动刷新文字日期关联。text_dates=ready 表示完成，not_indexed 表示选页没有可复用文字记录。stale 或索引错误需先核对来源与覆盖，再对相关页执行 index。

## 从题号回到原页

先用 [outline](NAVIGATION.md) 缩小范围。以下命令针对另一份合成练习册。

~~~sh
./reader trial exercise fixture 12 --chapter 3 --pages 1-3 --ink-day 2026-01-02
./reader trial page fixture 1 --json --clip 0.1093 0.7474 0.5201 0.1082 --expect-version VERSION
~~~

- 默认只返回位置，不输出题目、笔迹或答案正文。每次明确选 1 至 32 个笔记页，默认前五条，最多十条。核验本地底图摘要时需顺序读对应 PDF，默认只提取选中页的原生文字，不自动执行 OCR 或全书渲染。章号与编号依赖可提取的行首标记，例如「第三章」「12.」「第12题」。缺少章标题时适当扩展到本节开头再核实。不同题型重号、页眉、双栏与异常断行仍会影响定位。
- `ambiguous` 表示存在多个候选。仅在笔记页和同一底图页都连续时才延续章节，并把页尾题目与下一页开头的未编号内容列为可能的 `continuation`。用各自的 `page` 和 `clip` 查原页。跨页只提示相邻一页。可选 `--ink-day` 仅查本批候选的笔迹范围。检查 `ink_state`、`nearby_ink`。空间相邻无法证明题目归属或作答正确性。
- `gaps` 区分无文字层、无底图、旋转等暂不支持的布局和章号缺失。正文和题号无法匹配时不能直接推断书中没有该题。试做时避免打开解析范围或展示整页，未识别的答案标记仍可能落入原图裁剪中。
- 明确需要核对答案时，再使用 `./reader trial exercise fixture 12 --chapter 3 --pages 3-7 --answers --expect-version VERSION`。原生文字命中返回带解析区证据的编号候选和最多 72 字的片段。仍须用原页核对，语义判断由调用方负责。

## 2026-12-18 · Mac 合成验收

使用隔离目录重建一本 340 页的模拟笔记。两个不连续页段共 12 个占位笔画层，含跨日留存笔迹，补齐总计 1,503,050 字节。同一套夹具在冻结的 dev.1 源码和本版分别执行。另用 7 页合成练习册模拟同号题、跨页题干和 5 页书后候选范围。未对真实文件执行驱逐或批量取回。

| 场景 | dev.1 回放 | dev.2 回放 |
|---|---|---|
| 日期定位、预检、取回和复查 | 27 次调用，11,923 字节 | 3 次调用，1,409 字节 |
| 书后解析定位与查看 | 5 次调用，5 张整页，2,195 字节 | 2 次调用，1 张局部，860 字节 |

字节只统计 CLI 的 JSON 输出，不含图片。路径长度可能带来小幅变化，不能直接换算为模型 Token。旧流程按页逐一预检并取回，另查详情和日期。新流程在取回结束时复查同书，仍命中 12 页。书后测试模拟指定范围逐页查看，文字层可以定位第 5 页，另有 1 页无文字层，仍须保留覆盖提示。已实看题干、跨页续文和答案解析的渲染。测试包含预算差 1 字节与恰好满足、断线续取、锁竞争、版本中途变化、无效范围、未知大小、本地复用及源文件摘要。耗时仅供本机参考，模拟文件不反映真实网速。

~~~sh
PYTHONPATH=src .venv/bin/python -sB tests/benchmark_study.py
PYTHONPATH=src .venv/bin/python -sB tests/benchmark_study.py --legacy
~~~

`--legacy` 复演逐页调用方式。严格对照旧版应把 PYTHONPATH 指向已核验的旧版 src。Mac 快速用例 10/10，完整回归 211 项中 205 项通过，6 项 Windows 专属跳过。自检 51/51。笔记、独立文件、资料库各 12/12，跨来源目标 36/36，叠加日期 12/12，300 项目录定位通过。更多教材排版待验证。后续 Windows 真机与占位取回结果见[双端验收](ACCEPTANCE.md)。
