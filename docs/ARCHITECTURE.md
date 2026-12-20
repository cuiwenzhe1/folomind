# 一次查询如何回到原页

~~~mermaid
flowchart TD
    User[使用者或本地 Agent] --> CLI[命令行]
    CLI --> Selection[资料选择与版本核对]
    Selection --> Native[原生分页和 FNBlocks]
    Selection --> Files[PDF 与图片]
    Native --> Index[SQLite 日期、正文和变化索引]
    Files --> Index
    Native --> View[区域与页图]
    Files --> View
    View -->|显式识别| OCR[Vision 或 RapidOCR]
    OCR --> Index
    Index --> Hit[页码、来源、覆盖与版本]
    Hit -->|按需| View
~~~

- file 只读用户选择的单份文件。library refresh 更新目录快照，index 处理指定页段。trial 将原生目录与笔迹关联。策略默认限制新工作区的主动读取。
- 日期来自当前渲染器可确认的有效轨迹。变化使用原始记录数及两次成功检查之间的差异。已完全擦除的轨迹不参与日期命中。
- 正文按规范化子串、词间距离与频次匹配。查询复用既有文字，版本失效时保留覆盖提示。选页取回后只更新已经索引且映射有效的对应页日期。背景变化时停止复用。
- 文件访问、锁、原子替换集中在 host、storage、win_io。平台识别器经 contents_ocr 输出归一化行框。检索结果通过来源版本和页码关联原图。读图裁剪用显示方向左上角为原点的 x、y、宽、高比例。
- OCR 缓存区分引擎、模型和图像摘要。缓存及索引随工作区隔离。UI 解释、出题、判断正误由调用方承担。

参见[选择策略](SELECTION.md)、[检索实验](CROSS_SOURCE.md)和[可靠性](RELIABILITY.md)。
