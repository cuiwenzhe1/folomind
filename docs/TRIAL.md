# 自由笔记的只读入口与回退

先看[首次使用](QUICKSTART.md)和[Agent 指南](AGENT.md)。试用入口使用源码目录下独立的 .local。Windows 下以 .\folomind.cmd 替代 ./reader。

以下是独立验证方式，使用模拟编号、日期和页码。命令中的版本值应替换为上一步实际返回的 `version`。

## 白板

白板使用 [sketch](SKETCH.md) 查看网格、日期和笔迹。笔迹日期覆盖看 ink_state，图片和文字等整体预览覆盖另看 state。日期查询的白板命中位于 `hit_blocks`。白板不能套用分页命令。先用 `sketch ID --preflight` 查看资源缺口。用 `--overview` 读带编号的整图，再用 `--region R01 --expect-map MAP_ID` 查看原色局部。两步保持相同的范围和日期。用 `--text` 核对原生文字。

## 日期空结果与习题核对

遇到 `date_state=incomplete` 或 `partial_match` 先看覆盖范围。单本不连续页段可合并预检，实际取回锁定版本和总预算。按章查题用 `exercise`，先做题时保留默认隐藏答案。详见[命令、状态和验收](STUDY.md)。

## 先定位和核验

```sh
./reader trial search --priority --recent 7 --summary
./reader trial search "网络" --recent 3
./reader trial search --id fixture --day 2026-01-01 --until 2026-01-02 --cached --details
./reader trial inspect fixture
./reader trial inspect fixture --page 1 --expect-version VERSION
./reader trial regions fixture 1 --day 2026-01-02 --expect-version VERSION
```

- 普通试用搜索刷新目录和优先笔记日期，沿用仍匹配的完整副本。不会渲染页面、生成 PDF 或计入阅读日。普通开发命令 `search` 读已有目录。确需保存整本时，用 `trial plan` 预览范围，`trial sync --now --brief` 仍按[选择策略](SELECTION.md)工作。
- `--recent 1/3/7` 以 UTC+8 计自然日，包含今天。可改用 `--day` 和可选的 `--until`，包含两端。`--priority` 仅查优先条目。单本规则优先。标题、目录、编号支持连续文字匹配。默认 5 项，按 `next_offset` 翻页，标题翻页可加 `--cached`。每本列出前 5 个命中页，`--details` 显示所有页码、命中日期和页面总笔画数。
- `--summary` 按完整目录汇总。`hit_books_total`、`hit_pages_total` 覆盖所选范围，跨日重复命中同一页只计一次。`count` 是命中目录数，`incomplete_pages` 是筛选范围内轻量索引已知日期不完整的页数，可能含未命中页。不能据此推断学习时长和掌握程度。
- `date_gaps` 和 `date_unindexed` 说明无法按日期检索的笔记，`partial_pages` 说明异常页。`undated` 表示时间不可靠，`index_missing` 表示目录和日期库暂不一致，`changed` 表示建索引期间文件变化。`unmapped` 表示目录映射未知。`folder_changes` 记录目录改名跟随和未匹配的规则。
- `inspect` 默认只检查清单和布局。加 `--page` 核验指定页的图层、截图和底图校验值，未验证像素还原的正确性。`regions` 默认检查布局和笔画层，不为找坐标解码图片。按需加 `--context` 校验本地 PDF，补充[附近文字和题图范围](CROSS_SOURCE.md)，留意 `pdf_context` 和 `check_full_page`。页码从 1 开始。

## 查教材章节和近期修改

- “使用试用版，在教材里找流量控制，只看对应的小节。”先查 `outline` 返回的笔记页，再核对原页。书签失效或目录仅标注印刷页码时须确认对应关系。
- “使用试用版，检查网络目录这三天有什么修改，包括擦掉的笔画。”用 `search --changes` 比较优先笔记的本地快照。普通 `search --recent 3` 仍按留存笔画的日期筛选。加 `--changes --details` 可看每本的覆盖状态和缺页位置。
- 遇到云端占位先用 `fetch --dry-run` 检查下一批资源。真正读取需要显式执行 `fetch`，可能触发同步客户端取回整个底图。见[操作示例、状态和验收](NAVIGATION.md)。

```sh
./reader trial outline fixture "流量控制"
./reader trial search --changes --recent 3 --folder "课程/网络"
./reader trial fetch fixture --page 8 --ink-only --dry-run
```

## 日期和目录的可靠性

按日查找只统计当前仍能显示且日期可信的笔画。完全擦除、透明、空轨迹与完全越界的笔画不命中。`strokes` 统计该页可见笔画，`visible_undated` 统计其中缺时间戳的笔画。`partial_pages` 汇总缺时间戳、几何不明或读取失败的页。`legacy_dates` 表示旧副本缺少可见性数据。问改动时另查 `--changes`，其笔数差使用原始记录。

用 `./reader trial status --brief` 对比 `checked` 和 `last_success`。目录索引缺失、损坏或为占位时，使用目录规则的刷新会暂停。需要旧资料时运行 `./reader trial search --cached`。`index_state=partial` 与 `unmapped` 表示部分笔记的路径无法确认。恢复后重试普通查询即可。见[异常与恢复](RELIABILITY.md)。

## 按需查 PDF 文字

```sh
./reader trial index fixture --pages 1,3-6
./reader trial search --body "窗口 TCP" --folder "课程/网络" --day 2026-01-02
./reader trial search --body "控制" --id fixture --limit 3
```

先用普通 `trial search` 刷新目录。只有显式 `index` 才建立指定书目的 PDF 正文索引，同时读取所选页的笔画日期。默认前 64 页，`--pages` 限定范围，`--all` 选择这一整本。无需打开截图。校验底图时仍要顺序读取对应的本地 PDF 文件，按页提取不代表只读取几页的文件字节。

`search --body` 使用现有目录和文字索引，检查文件状态，不打开 PDF。结果按页返回，包含标题、目录、页码、版本、`source=pdf_text` 和不超过 80 个正文字符的片段。空格分隔最多 8 个词，要求同页同时命中。支持中文短词、宽窄字符、大小写和跨空白匹配。按连续命中和词频排序。日期条件指同一页存在对应日期的笔画，不能推出关键词和笔画位置相邻。

| 结果 | 如何判断 |
| --- | --- |
| `match`、`no_match`、`unavailable` | 分别表示命中、有可查文字但未找到、没有可查文字。均需查看覆盖范围 |
| `books` 与 `coverage` | 分别按本和按页统计。未索引的整本不猜页数。正文筛选的 `date_gaps` 按可检索文字页统计 |
| `layers` 与 `--details` 的 `review` | 统计可查 PDF 文字、截图或图片底图、可见笔迹、图层不明的页数。各项可能重叠。详细列表单独分页。未建库范围另见 `books` 和 `coverage` |
| `not_indexed`、`stale` | 尚未建库或来源已变化。重新对所需页运行 `index`，失效的旧页码会清除 |
| `no_text`、`unsupported`、`too_long` | 没有可提取的底图文字、格式或页码不支持、单页超过 32768 字。手写和截图可回到日期与看图流程 |

## 按需找印刷内容

在对话中可以说“使用试用版，查这本笔记里讲滑动窗口的题图，只识别选中的截图，再看我旁边的批注”。先用标题、教材目录、日期或 `search --body` 定位。若已经识别过，直接查 `search --ocr`。示例中的对象编号来自 `images`。

```sh
./reader trial images fixture --page 2
./reader trial ocr fixture --page 2 --image slide --expect-version VERSION
./reader trial ocr fixture --page 3 --scan --clip 0 0.2 1 0.4
./reader trial search --ocr "TCP 窗口" --id fixture
```

`--image` 只读目标截图，`--scan` 只读该页底图，两者都不含上层手写。`region` 在原图坐标系中。将 `page_clip` 用于 `page --clip`，按返回的版本检查原页。`coverage` 按已选区域统计，可能有同页重叠。识别无命中时仍应检查未识别的图层。见[按需识别、容量和清理](OCR.md)。

## 分级查看和同步提示

```sh
./reader trial page fixture 1 --json --width 800 --expect-version VERSION
./reader trial page fixture 1 --json --clip 0.1 0.2 0.7 0.3 --width 1200 --expect-version VERSION
./reader trial page fixture 1 --json --mark-day 2026-01-02 --expect-version VERSION
./reader trial images fixture --page 1 --expect-version VERSION
./reader trial images fixture --page 1 --extract red --expect-version VERSION
```

从标题日期（L0）到文字与区域（L1），再按需要查看预览（L2）、高清局部（L3）和高清整页或截图原件（L4）。`bounds` 为估计笔迹范围，`clip` 加上周边上下文。四个数依次为左、上、宽、高，相对于完整页图。`nearby_images` 表示空间关系，无法证明题目归属。若题干不完整或有 `check_full_page`，回看整页。日期高亮使用粉红色辅助层。原色和圈画以普通合成页为准。

定位只使用仍保留且有可解析时间的笔画。时间来自笔画记录，不能重建已删除内容、修改顺序或完整编辑历史。缺时间、几何异常或无法核实的情况见 `undated`、`unresolved` 和警告。密集笔迹、擦除轨迹、旋转和图形可能影响分组。

`verified_local` 仅表示指定范围本地校验通过，`tablet_latest` 始终为 `unknown`。核对 `scope`、`checked` 和 `version`，`manifest_time` 是本地清单的修改时间。使用 `--expect-version` 可防止不同清单版本混读。`changing`、`missing` 默认再试一次，可用 `--retries 0` 至 `3` 调整。`cloud_only`、`offline`、`unsupported`、`unverified` 分别表示云端占位、来源离线、暂不支持、无法校验。请读取 JSON 状态与警告，不能只看进程退出码。批改时若新作答未能核实，应明确说出已看到的版本和范围。

## 隐私、空间和回退

- `.local/dates.sqlite3` 记录优先笔记的页码、笔画数、日期、异常类别、校验标记和变化摘要，不保存正文或坐标。`.local/outline-cache/` 保存书签或提取的章节名和页码，须保持私有。用 `./reader trial outline fixture --clear` 清理单本目录缓存。手动 `demand` 默认只登记目录，仍可显式索引单本。`skip` 隐藏条目。
- `.local/text.sqlite3` 含所选页的原生文字及规范化文本、笔画日期和校验信息，须保持私有。未变化页面复用。使用 `./reader policy --text-mib 32` 调整数据库预算。健康库使用 `./reader trial index fixture --clear` 清理单本正文索引并压缩数据库。若报告 corrupt_index，--clear 会隔离整个损坏的正文库，其他书目也需重建。先阅读[恢复说明](RELIABILITY.md)。事务与压缩可能临时占用额外空间。
- `trial status --brief` 查看最近目录检查。`dates_only` 表示仅刷新目录和日期，`available` 统计完整副本。`trial storage` 显示本地工作区逻辑用量。`trial stats` 保存最近 14 天的计数、失败类型、耗时、返回字节数和缓存用量，不记录查询词、正文、编号、路径或对话。字节数不等于 token。
- `trial search --cached` 使用旧目录。配合 `--body` 可查看未经当前来源核对的旧索引。`trial page fixture 1 --previous` 在页图仍保留且校验通过时返回历史整页。仅支持新版生成的普通整页图，缓存会按预算淘汰。已有完整副本时可用 `--saved --json`，不能把历史副本当作最新作答。
- 停止调用即可退出试用。工作区内 `.local/trial.json` 仅供试用入口使用，开发命令共享同一检出目录的缓存。不要混用多个来源。复测见[检索验收](RETRIEVAL.md)。
