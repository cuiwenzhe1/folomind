# 从源码安装拾页

使用官方 [CPython 3.12](https://www.python.org/downloads/) 和完整源码。解压到本人可写的普通本地目录，保留 src、tests、examples 和启动器。资料和源码分开放置。安装依赖需要访问 Python 包源。演示和本机普通检索离线运行。

## macOS arm64

在源码根目录打开终端。

~~~sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
./folomind doctor --self-test --json
./folomind demo
~~~

如解压工具丢失执行位，核对来源后执行 `chmod +x folomind reader`。系统有 Vision 时默认使用它。

## Windows 11 x64

在解压后的源码目录打开 PowerShell。使用普通权限，无需激活脚本或修改执行策略。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\folomind.cmd doctor --self-test --json
.\folomind.cmd demo
~~~

若没有 py，先用 `python --version` 确认 3.12 x64，再用 `python -m venv .venv`。依赖装好后也可双击 self-test.cmd。诊断输出含当前能力与失败类别。不要把其他平台的虚拟环境复制过来。

## 可选印刷体 OCR

Windows 在上述基础上运行以下命令。安装会下载额外的 CPU 推理库及随包模型，普通阅读无需这些依赖。

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-ocr.txt
.\folomind.cmd doctor --json
~~~

macOS 对照测试用 `.venv/bin/python -m pip install -r requirements-ocr.txt`，再用 `FOLOMIND_OCR=rapid ./folomind doctor --json`。只对当前进程选择后端，后续对照命令同样带此前缀。Windows 默认检测 RapidOCR，Mac 默认选 Vision。模型校验失败时重新核对固定依赖，不跳过摘要检查。

## 判断是否成功

- `status=ok`、`failed=0` 表示自检通过。核实 `ocr` 为 vision、rapid 或 unavailable。最后一种可继续读图和查 PDF 原生文字。broken 表示引擎加载失败。
- 缺包时确认 pip 属于源码旁边的 .venv。Windows DLL 异常请先核对 x64、Python 版本和 doctor 的依赖项，避免从非官方站点单独下载 DLL。
- 找不到笔记时检查根目录是否直接包含 .frnote 子目录，确认清单、目录与布局已在本机。遇到 busy 等待前一任务结束。无需关闭防护或管理员权限。
- 更新用新的源码文件夹创建新环境。确认新版本可读前保留旧目录。切回时运行旧目录的启动器。删除前按[隐私说明](docs/PRIVACY.md)核对本地副本和个人批注。

下一步见[首次阅读](docs/QUICKSTART.md)。
