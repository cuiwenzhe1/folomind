# 复现和贡献

先按 [INSTALL.md](INSTALL.md) 在全新目录准备环境。只用生成的数据复现。报告问题时给出版本、系统、预期行为、实际行为和最小步骤，遵守[安全说明](SECURITY.md)。

## 贡献与授权

本项目使用 [AGPL-3.0-only](LICENSE)。提交贡献前请确保你有权按该许可提供改动。保留原有版权、许可和免责声明，注明修改和日期。引入外部代码、素材或模型前请列出来源、版本、许可及兼容性，不要直接提交第三方二进制文件。提交前检查 Git 作者和提交者邮箱，必要时使用 GitHub 隐私邮箱。

## 本地测试

macOS 在项目根目录运行以下命令。

~~~sh
export PYTHONPATH=src:tests
.venv/bin/python -sB tests/smoke.py
.venv/bin/python -sB -m unittest discover -s tests -v
.venv/bin/python -sB tests/benchmark_cross_source.py
.venv/bin/python -sB tests/benchmark_extended.py
.venv/bin/python -sB tests/benchmark_study.py
~~~

Windows PowerShell 用 `$env:PYTHONPATH="src;tests"`，将 Python 路径替换为 `.\.venv\Scripts\python.exe`。启用 OCR 后额外运行 tests/benchmark_print.py 和 tests/benchmark_ocr.py。日常先跑快速样例和受影响模块，里程碑运行全量。分别报告通过、跳过和未测范围。

涉及渲染时检查演示中的原页、日期高亮和裁剪。涉及同步时验证缺页、离线、旧副本、路径替换、占位和并发锁。确认模拟输入摘要不变。不要在公共测试中引用本机目录、个人配置或真实资料。跨平台改动需要各自系统实测。

## 源码候选的集中验收

按[安装说明](INSTALL.md)准备源码旁的 .venv。若要验证可选 OCR，先安装相应依赖。以下命令用独立进程串行运行程序自检、快速集、完整合成回归、扩展检索、跨来源检索、习题和可选识别。日常只需运行受影响的测试。

~~~sh
.venv/bin/python -IsB tests/source_check.py --ocr
~~~

~~~powershell
.\.venv\Scripts\python.exe -IsB tests\source_check.py --ocr
~~~

省略末尾的 --ocr 可测试基础环境。返回 automated=ok 只表示已运行的自动项目达标。手工检查中文账户、双击入口、网页效果和实际同步客户端的文件模式。手写或公式的识别准确性不在通过条件中。失败时单独运行对应模块排查。不要外发含路径的原始日志。

## 源码范围

验证包包含启动器、完整运行模块、依赖清单、通用 Skill、合成数据生成器、静态演示、源码测试和配套文档。packaging/windows/changes.py 用于测试差异打包的边界。旧便携包的构建环境、研究探针、个人规则和旧版 Skill 不属于源码试用流程。源码包不附带笔记、模型、虚拟环境或内部运行库。

发布前需核对清单、第三方授权和隐私，从获准的提交重新生成候选并复测。版本字符串与 doctor 的 source 只能辅助定位运行模块，不能替代完整发布物的摘要和 Git 记录。

## 复核扫描查题

装好对应平台的本地 OCR 后，在项目目录运行虚拟环境中的 Python 加 `-IsB tests/source_check.py --ocr`。报告的 scans 应命中并复用三个合成目标。需要目视检查时，创建一个空的本地输出目录，将 PYTHONPATH 设为 `src:tests`（Windows 为 `src;tests`），用同一虚拟环境的 Python 运行 `-sB tests/benchmark_scans.py 输出目录`。检查第 2 和第 5 页的第 08 题、第 4 页的第 16 题。只用模拟资料，不提交生成的图片。
