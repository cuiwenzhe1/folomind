# 独立 PDF 和图片

1.4.1-dev.1 在 macOS 上验证。`./reader file` 每次只读一份明确选定的本地 PDF、PNG 或 JPEG。无需绑定自由笔记、设置网盘或启动服务。从其他目录调用时，资料的相对路径按调用者当前目录解释。

## 先找章节，再读少量页面

```sh
./reader file inspect "教材.pdf"
./reader file outline "教材.pdf" "传输层"
./reader file outline "教材.pdf" "传输层" --front 2-4 --page-offset 8
./reader file search "教材.pdf" "TCP 滑动窗口" --pages 230-260
./reader file annotations "教材.pdf" --page 248
./reader file page "教材.pdf" 248 --width 800
./reader file page "教材.pdf" 248 --width 1400 --clip 0.1 0.3 0.8 0.4
```

- 核对 `state`、`id`、`version`、`pages` 和 `capabilities`。多步阅读时附加 `--expect-version VERSION`，将 VERSION 换为该文件实际返回值。引用时保留文件名、版本、从 1 开始的 PDF 页序及必要的区域。
- 目录先读书签，无有效书签才尝试前 12 页的文字目录。`--front` 指定最多 16 页，直接跳过书签。`printed` 是印刷页码，`offset_unknown` 时先核对原页。示例偏移 8 仅适用于 PDF 页序等于印刷页码加 8 的区间。
- 正文查找要求关键词同页，忽略空白和英文大小写。默认仅前 32 页，`--pages 3,7-9` 只提取指定页。按 `coverage`、`unsearched_pages` 和 `next_page` 判断覆盖。`no_match` 表示所查文字未命中，`no_text` 表示没有提取到有效文字。扫描图、手写和批注不计入 PDF 正文。列表默认 5 项，`--offset` 接 `next_offset`，`--limit` 最大 50。
- 批注可返回高亮、墨迹、文字等 PDF 对象的类型、位置和可用的创建及修改日期。无法确认就返回空值。压平到图像里的标记无法单独列出。批注时间不能代替逐笔日期。
- `page` 输出 JSON，按 `path` 打开 PNG。`region` 是对象范围，`clip` 带少量上下文。四个比例依次表示显示方向左上角的横纵坐标、宽和高。已校正 PDF 旋转和图片 EXIF。请求宽度 300 至 3600，默认 1200，实际输出受长边和放大倍率限制。

## 只识别选中的印刷内容

```sh
./reader file page "课堂截图.jpg" --width 600
./reader file ocr "课堂截图.jpg" --clip 0 0 1 0.5
./reader file search "课堂截图.jpg" "TCP 窗口" --ocr
./reader file ocr "扫描件.pdf" --page 8 --clip 0 0.1 1 0.4
./reader file search "扫描件.pdf" "窗口" --pages 8 --ocr
```

图片固定第 1 页。PDF 识别必须指定一页。只有 `ocr` 会调用本机 Apple Vision。`search --ocr` 仅查已识别区域，`not_indexed` 或 `stale` 说明覆盖有缺口。识别位置已换算回整页，手写和公式需要核实原图。PDF 和图片没有可验证的笔画日期。

## 校验、缓存与限制

首次读取或文件状态变化时，按 1 MiB 分块读完这一个文件校验 SHA-256。后续检查设备、文件编号、大小、修改时间和状态变化时间，未变则复用摘要。按页提取文字，无需生成整本副本。路径摘要区分来源，内容摘要和处理版本区分缓存。相同内容可以复用，变更或读取中替换时旧引用不能当作新版本。

仅接受普通本地文件，拒绝符号链接和系统可识别的云端占位。PDF 上限 512 MiB、两万页。图片上限 32 MiB、2500 万像素、单边 16384。没有对 PDF 库另做进程隔离。`locked` 为需要密码，`damaged` 为损坏或需修复，`incomplete` 为可能未到齐，`cloud_only` 为占位，`changing` 需重新定位，`unsupported` 为格式或能力不支持。当前只验证本机文件，不能确认远端设备是否已上传。

`.local/files/` 独立保存目录、已提取页的正文、图像元数据、页图和明确识别的结果。它们属于私人数据，不能随项目分享。沿用 [容量配置](SELECTION.md) 的 `text_mib`、`cache_mib` 和 `ocr_mib`，独立计额，空间占用会与自由笔记缓存相加。页图和文字按使用情况淘汰，数据库容量不足会报错。未写入查询日志。文件命令不执行笔记发现、转换或同步。需要多目录管理和按来源清理时使用独立的[资料库](LIBRARY.md)。

## 模拟验收

日常优先运行受改动影响的测试。快速抽样覆盖限页、旋转、透明、识别坐标、重复读取、读取中替换、目录缺失、占位、日期高亮和白板擦除。需要真实引擎验收时，在 macOS 上给最后一条命令加 `--ocr`。

```sh
PYTHONPATH=src .venv/bin/python -sB tests/smoke.py
PYTHONPATH=src:tests .venv/bin/python -sB -m unittest -v test_files
PYTHONPATH=src:tests .venv/bin/python -sB tests/benchmark_files.py
```

开发基线 137 项通过。引入文件入口后，第一轮完整合成回归通过 145 项。补充缓存、路径隐私和前置目录用例后，仅复测文件、OCR 和启动器，21 项通过。快速抽样复用已有测试，10 项耗时约 1.1 秒。各轮有重叠，不能相加。

180 页模拟教材显式指定全范围的 12 个固定查询均在前五条命中，平均每次返回 526 字节。另一次只选第 66 至 70 页，正文提取恰好 5 次。检索未生成图片和 PDF 副本，整套检索的 SQLite 文件共 56 KiB。合成截图、扫描页各调用一次 Vision，重复请求均复用结果。实看旋转批注、局部图、透明 PNG、带方向的 JPEG 与识别命中上下文。上述结果仅代表该模拟集。
