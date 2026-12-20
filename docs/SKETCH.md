# 白板笔记的本地读取

1.4.1-dev.2 支持按网格定位、日期查找、笔迹去重、可见图层合成，以及可选的 PNG 和 JPEG 插图预览。只读安卓自由笔记的分块笔记。无需安装分析工具，未增加运行依赖。当前跨平台验证范围见[验收记录](ACCEPTANCE.md)。

## 覆盖状态

- `ink_state` 描述可见笔迹与日期的覆盖。日期查询只用它计算 `partial_sketches`。未读图片和文字不影响这项统计。缺少笔迹文件、图层可见性未知、笔画冲突或时间不可靠时仍提示缺口。
- `sketch` 的 `state` 覆盖本次预览。日期命中项另外给出 `preview_state`，仅指索引阶段的笔迹预览。需要核对独立对象时运行 `--preflight`。未知字段会标注文件或块坐标与字段编号，最多显示 10 条警告。已识别文本可以读取，样式与位置仍需核对。

## 全景与局部

先从 `trial search` 选书。以下用模拟编号。用预检返回的 `version` 和全景返回的 `map_id` 替换示例值。接口只提供几何关系和原始内容，不判断箭头含义或题目归属。

```sh
./reader trial sketch fixture --preflight
./reader trial sketch fixture --overview --width 1500 --expect-version VERSION
./reader trial sketch fixture --regions --limit 10 --expect-version VERSION
./reader trial sketch fixture --region R01 --expect-map MAP_ID --width 1400 --expect-version VERSION
./reader trial sketch fixture --text --expect-version VERSION
./reader trial sketch fixture --find "关键词" --expect-version VERSION
```

- `--preflight` 校验可读的笔迹和对象索引，检查图片是否在本机，不解码图片。`matches` 列出发现缺口的块，重复引用的资源可只在首次出现处报缺。`selected_objects`、`object_files` 分别统计所选可见对象文件和读取数。`image_files` 是已发现的不同图片文件数，`images` 是本地可用的放置次数。`references_partial` 为真时还可能存在未知引用。看 `asset_gaps`、`object_gaps` 和警告再判断。
- `--overview` 自动合成图文，在缩略图上标注前 80 个编号。`--regions` 只列几何区域。每项含类型、原边界 `bounds` 和扩展的 `clip`，均为左上角相对坐标与宽高。先保留图片和文字框，再按笔迹中心的邻近程度聚合短笔画，扩大周边留白。长连线保留在图中，可能没有独立编号。密集标注可用普通 `--render --images` 查看。
- `--region R01` 输出不带标签的局部，只解码与裁剪范围相交的图片。命中页图缓存后不重复解码。`decoded_images` 表示本次实际解析的图片文件数，`image_checks` 区分元数据、缓存、局部与选区。局部成功不表示图外资源通过了像素解码。保持相同块、日期和冲突处理方式，用 `--expect-map` 检测编号变化。即使版本未变，本地占位状态变化也可能需要重新看全景。
- `--text` 只提取已识别且可见的独立文字对象，按 400 字符分段，保留换行。位置 `box` 为绝对画布的左、上、右、下。`--find` 返回每个命中文本框的首次匹配上下文，忽略大小写。两个命令都不做 OCR，按 `next_offset` 翻页。已识别的文本字段路径为 6/6/1。短文本仅作简化预览，样式和换行可能不同。复杂变换、过长或过小的文本可能只在正文中可读。单个对象最多 65536 字符，单次总量上限 524288 字符。

## 按网格或日期缩小范围

以下使用模拟编号。先刷新试用目录，用实际结果替换编号、日期、坐标和清单版本。

```sh
./reader trial search "白板"
./reader trial inspect fixture
./reader trial search --priority --recent 7
./reader trial sketch fixture --limit 10
./reader trial sketch fixture --render --width 1200 --expect-version VERSION
./reader trial sketch fixture --block -1 0 --block 0 0 --render --images
./reader trial sketch fixture --render --day 2026-01-02 --until 2026-01-03
./reader trial sketch fixture --render --mark-day 2026-01-02 --clip 0 0 0.5 0.5
```

- 白板显示 `format=sketch`。优先笔记的日期搜索返回 `hit_blocks`，每组是有符号网格坐标。读分页笔记时仍用 `hit_pages`。汇总中的 `blocks` 和 `pages` 分开计算。跨块笔画可以命中多个块，不能把各块笔数相加当成整本笔数。
- 普通标题检索可找到按需白板。按需白板使用 `sketch ID --recent 3` 查本机笔迹。带日期时只列出命中块，`--render` 只画该日期范围内的笔迹。用 `--mark-day` 保留上下文并将当日笔迹标为粉色。图片与打字文本没有参与日期筛选。
- `sketch` 默认从本机内容生成统计。用 `--render`、`--overview` 或 `--region` 生成 PNG 并返回 `path`。默认每批 5 个含引用的块，按 `next_offset` 继续。列表分页不限制渲染范围。缩小读取范围请重复使用 `--block X Y`。负数是有效坐标。
- `--clip X Y W H` 是相对于当前选择范围中笔迹和插图联合外框（含留白）的比例。范围或日期变化后应重新看预览。单次最多解析 48 MiB 笔迹、10 万条记录、100 万采样点。单轴跨度超过 50000 个画布单位时需缩小选区。PNG 共用有上限的页图缓存。
- `--images` 仅读取选中分块在清单中有对应项的独立对象和引用图片。默认笔迹检索不打开图片。分页正文检索、变化记录、整本 PDF 和白板的笔迹检索分别报告覆盖范围。白板不自动生成整本 PDF。

## 判断覆盖范围

清单和文档身份校验通过后，按内容编号而非块编号读取文件。按图层与编号匹配跨块副本。字节相同的记录直接去重。只对已验证的一种差异做例外处理，两份笔画的所有采样点须逐一匹配，一份在尺寸后成对附带固定 64 位字段 4、7，另一份全部不带，其余字段保留顺序与原始内容。额外字段含义未确定，合并时返回 `sample_variants`、警告及 `partial`。不同扩展值的第三份副本仍会触发冲突。

其他同号异内容默认停止。可单独看冲突两侧的块，或在 `sketch` 显式加 `--skip-conflicts`，仅预览剩余内容。冲突编号的所有副本和对应日期均排除，查看 `gaps.conflicts` 与各块缺口。此开关不影响日期索引，不能绕过编号、清单、文件变化或对象冲突检查。用 `--expect-version` 绑定清单，仍需注意同一清单下占位文件可能陆续到达。

- `state=verified_local` 只表示选定范围及返回的 `scope` 已经通过本地检查。不能据此确认原生显示效果或平板已完成同步。
- `partial_sketches` 统计日期搜索中覆盖不全的白板，包括没有日期命中的白板。查看 `loaded_files`、`selected_files`、`content_files`、`hidden_files`、`gaps` 和 `warnings`。缺少清单时停止读取。空索引位置不要求存在内容文件。
- 可读取图层配置时跳过隐藏层，按图层位置升序、同层图片在笔迹下方合成。图层配置缺失或占位时，仅对主层做临时预览，标记 `visibility=unknown`。此时命中日期仅作候选，可能包含原应用中隐藏的笔画。不能由空白推断未作答。
- 白板和分页笔迹共用擦除判断。计算采样圆及相邻圆之间较窄带状区域与笔迹中心线的交集。独立的橡皮路径不相连。变宽、半透明、复杂变换、描边边缘与原生像素遮罩仍可能不同。分页多图层未在本轮新增合成支持。

## 显式选择取回范围

普通搜索、检查与预览均跳过占位。仅在已获授权时去掉下面的 `--dry-run`。要求清单、文档及元数据已在本机。版本不匹配时重新定位。白板不支持自动全库取回。

```sh
./reader trial fetch fixture --sketch --images --dry-run --expect-version VERSION
./reader trial fetch fixture --block -1 0 --images --dry-run --expect-version VERSION
./reader trial fetch fixture --layers --dry-run --expect-version VERSION
./reader trial fetch fixture --block -1 0 --block 0 0 --dry-run --max-mib 5 --expect-version VERSION
```

`--layers` 只涉及图层配置。`--block` 选择显式指定的块，`--sketch` 选择单张白板的全部笔迹块。默认仅包含所选块的笔迹层（含隐藏层）和图层配置。加 `--images` 后依次检查可见层对象索引和经校验引用的图片，不扫描图片目录。未知图层配置时不继续取回对象。

三阶段共用默认 8 MiB 的占位读取预算。预览返回下一阶段的 `needed_bytes`，`partial_estimate` 为真表示仍有依赖未确定。每阶段开始前检查整批预算。后续超限或中断时前面取回的文件可能已在本机，应重新预估。取回成功只代表对应资源校验通过，仍需重新预检并看图。

## 验收与限制

[合成用例](../tests/test_sketch.py)覆盖负坐标、空块、跨块副本、同号冲突、图层显隐、透明笔迹、跨采样点擦除、日期、高亮、插图叠放、占位、文件变化、软链接、校验与预算。图层顺序、对象变换和完整拼接仍需同版本原生导出对照。现有日期、渲染缓存按新规则失效，首次刷新可能耗时较长。既有 PDF 正文的日期过滤若返回过期，请仅对需要的页重新建立索引。

1.4.0-dev.1 的 Mac 合成回归通过 137 项，其中 14 项为白板和擦除新增测试。独立运行 180 页检索基准，12 个固定查询的前五条均包含目标页。近 1、3、7 天各命中 20、60、140 页。合成插图样例核对了左右留白、同一对象去重、笔迹覆盖，以及擦除断口露出下层图片。


1.4.1-dev.2 在 macOS 完成 157 项合成回归，其中白板模块共 23 项。新增覆盖双向副本比较、真冲突排除、元数据预检、可见文本、跨块文本去重、区域图变化、缓存复用、局部解码、分阶段占位取回与累计预算。检查了合成全景和原色图。真实占位网络传输仍需在存在占位且授权的环境复测。
