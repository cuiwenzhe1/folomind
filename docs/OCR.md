# 指定印刷区域的本机识别

用于 PDF 文字层搜不到的截图和扫描底图。先用目录、标题、日期或原生文字缩小范围。Mac 默认使用 Vision，Windows 可选 RapidOCR，见[安装指南](../INSTALL.md)。普通搜索、日期刷新和同步都不会启动 OCR。识别结果只用于定位，回答问题前查看原页。

## 选定一张图或一个底图区域

以下编号来自[合成样本](../tests/benchmark_ocr.py)。`VERSION` 使用最近一次 `inspect` 返回的本地版本。

```sh
./reader trial search "模拟识别"
./reader trial inspect fixture
./reader trial images fixture --page 2 --expect-version VERSION
./reader trial ocr fixture --page 2 --image slide --expect-version VERSION
./reader trial ocr fixture --page 3 --scan --clip 0 0.2 1 0.4 --expect-version VERSION
./reader trial search --ocr "TCP 窗口" --id fixture
```

- `--image` 指定一张嵌入截图，`--scan` 选取该笔记页的 PDF 或图片底图。两者均排除叠加的手写层。仅识别本地已有资源。PDF 底图校验仍可能顺序读取整个源 PDF，渲染和识别仅限选定区域。
- `--clip` 相对所选原图左上角，以比例表示横坐标、纵坐标、宽、高。`region` 表示命中行在该原图中的范围。`page_clip` 为投影到合成页后带上下文的范围，可直接用于 `page ID N --json --clip X Y W H`。缺少投影、底图旋转、对象有复杂变换或文字被截断时回看整页和原件。
- `search --ocr` 只查已选择区域。可按 `--id`、`--folder`、`--priority` 缩小范围。空格分隔的词需要在同一识别区域中出现。默认返回 5 项，有后续结果时按 `next_offset` 翻页。`coverage` 按区域计数，多次裁剪可能重叠。`search --body` 仍只查原生文字。笔画日期和 OCR 命中应分开核对。
- `no_text` 表示本次没有识别到文字。`unavailable` 表示没有可搜的记录。`stale` 表示资料或处理版本需要复核，重新选取目标即可。`--cached` 只看本地历史索引。任何状态都无法证明平板上传进度。

## 保存、失效和清理

`.local/ocr.sqlite3` 含私人识别结果、定位信息和来源签名。识别时使用临时 PNG，结束后清除。相同输入图像的 SHA-256 与处理流程、系统和识别引擎版本共同决定识别结果能否复用。重复请求先比较依赖状态，跨页、跨书共享同一识别结果。来源变化会暂停使用旧记录。再次显式索引时，只对文档顺序、布局、相关图层及素材仍可确认一致的记录更新版本。失败回滚。试用统计只记录计数、耗时和空间等指标。

`./reader storage` 报告 `ocr_index_bytes`。默认预算见[空间管理](SELECTION.md)，上限 16 MiB。用 `./reader policy --ocr-mib 8` 调整。超出预算会暂停写入，不会主动删除其他书目。用 `./reader trial ocr fixture --clear` 按完整编号清理单本并压缩数据库。离线或该本已设为跳过也能清理。健康库会保留其他笔记仍引用的内容。如果已报告 corrupt_index，--clear 会隔离整个损坏的 OCR 库，所有受影响的书目需按需重建。参阅[恢复说明](RELIABILITY.md)。事务和压缩时需要额外临时空间。

可替换识别接口采用 `engine_key()` 与 `recognize_png(data)`。后者每行返回归一化的左边界、下边界、高度、文字和宽度，原点在左下。Mac 默认使用 Vision，单次限时 25 秒。Windows 可选 RapidOCR CPU，在当前进程内运行，使用固定模型摘要。两种适配器至多返回 500 行，每行 240 字符。基础读取和模拟识别测试无需安装 OCR。

## 合成验收

在 macOS 和项目 Python 环境执行。下表为一次进程内计时，样本量不足以衡量真实笔记识别准确率。

```sh
PYTHONPATH=src .venv/bin/python -sB -m unittest discover -s tests -v
PYTHONPATH=src:tests .venv/bin/python -sB tests/benchmark_ocr.py
```

| 检查 | 结果 |
| --- | --- |
| [回归测试](../tests/test_ocr.py) | 全套 123 项通过，含 9 项 OCR 用例。覆盖跨书复用、缺失及占位、增量更新、超限回滚、离线清理和版本锁定 |
| 三页对照 | 原生 TCP 命中第 1 页。指定第 2 页截图与第 3 页扫描局部后，`TCP 窗口` 命中这两处。两张合成页裁图均已目检，命中行和相邻行完整 |
| 截图、扫描局部 | 首次分别 342.34、348.44 ms，重复读取 3.94、4.02 ms。共调用 Vision 两次，识别索引 24576 字节 |
| 识别索引查询 | 2.92 ms，输出 756 字节，搜索不调用识别引擎 |
| 其他回归 | 12 个原生文字目标全部在前五条，输出量减少 94.47%。日期样本 20、60、140 页均命中，扫描目录 3 个目标均命中 |
| 独立探针 | 折线模拟的“入口”和带上标的等式各一例，均未精确识别。手写中文和公式继续以原图为准 |

