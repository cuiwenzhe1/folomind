# 依赖、模型与许可核对

拾页原创代码采用 [AGPL-3.0-only](../LICENSE)。第三方依赖保留原有许可。下表按 CPython 3.12 环境及固定版本 wheel 的元数据整理。源码候选不附 Python、二进制依赖或模型。不得据此推断已获得任意再分发许可。

| 用途 | 组件 | 元数据标注与后续核对 |
|---|---|---|
| PDF | PyMuPDF | [AGPL 或商业许可](https://pymupdf.readthedocs.io/en/latest/about.html)，本源码方案采用 AGPL 路径 |
| 绘制与图像 | ReportLab、Pillow、charset-normalizer | BSD、MIT-CMU、MIT，发布前保留相应声明 |
| 可选推理 | rapidocr-onnxruntime、ONNX Runtime、OpenCV | Apache-2.0、MIT、Apache-2.0，另核对模型、编解码器与随包组件 |
| 数值与几何 | NumPy、Shapely、pyclipper | 多项许可、BSD-3-Clause、MIT，另核对二进制内含库 |
| 支持库 | PyYAML、six、flatbuffers、protobuf、packaging、colorama、tqdm | 元数据含 MIT、BSD、Apache、MPL 等，具体以固定发行物的 LICENSE 和 NOTICE 为准 |

基础与可选版本分别见 [requirements-dev.txt](../requirements-dev.txt) 和 [requirements-ocr.txt](../requirements-ocr.txt)。Vision 由 macOS 提供。RapidOCR 使用旧版独立 ONNX wheel 内附的三份模型。以 [RapidOCR 模型说明](https://github.com/RapidAI/RapidOCR/blob/main/python/MODEL_LICENSES.md) 为核对起点，仍须逐一比对旧 wheel 的上游模型版本、训练来源、字典和署名要求。以下 SHA-256 在运行前与固定值比对。

- `ch_PP-OCRv4_det_infer.onnx` · `d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9`
- `ch_PP-OCRv4_rec_infer.onnx` · `48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b`
- `ch_ppocr_mobile_v2.0_cls_infer.onnx` · `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c`

## 分发范围与后续核查

1. 此源码包只列出安装依赖，用户另行安装。PyMuPDF / MuPDF 由 Artifex 提供。若分发含依赖的二进制或容器，另行核查各组件对应源码、LICENSE、NOTICE 和随附库要求。
2. [RapidOCR 1.4.4 的 Python 包](https://pypi.org/project/rapidocr-onnxruntime/1.4.4/)标注 Apache-2.0。RapidOCR 工程代码与 PaddleOCR 上游权重需分开核查。已比对固定 wheel 的模型摘要，摘要仅标识文件。源码包不附模型、字典或运行库，打包这些资产前须按其具体来源另行复核。
3. 使用自己的笔记、课件或其他教材时，请确保有权处理及分享相关内容。项目许可不授予第三方资料的再分发权。
