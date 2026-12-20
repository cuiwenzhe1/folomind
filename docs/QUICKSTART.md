# 第一次用拾页，先找回一道题

下载 [demo.html](../examples/demo.html) 后在浏览器打开，无需安装。先切到「原页」，再选「高亮 1 月 2 日」。勾、第一条下划线和选项 B 的圈变成粉色。标题下的一笔写于前一天，第二条下划线日期不明。右侧展开答案，核对上方窗口图。三个笔迹区域可能属于同一道题。

要在自己的电脑重新生成演示，按[安装说明](../INSTALL.md)配置 Python，再运行 `./folomind demo`。输出在 preview 目录。以下命令在源码根目录执行，Windows PowerShell 将 `./folomind` 换成 `.\folomind.cmd`。示例路径和 ID 都需要替换。

## 一份文件

~~~sh
./folomind init file "讲义.pdf"
./folomind file outline "讲义.pdf" "传输层"
./folomind file search "讲义.pdf" "TCP 窗口" --pages 1-12
./folomind file page "讲义.pdf" 3 --width 800
~~~

选择实际存在的页码。无文字层时可打开原页，有本机识别能力时显式执行 `file ocr "讲义.pdf" --page 3`。截图用 `file ocr "课堂截图.png" --clip 0 0 1 0.5` 识别上半部分。查看[文件命令](FILES.md)。

## 自由笔记

选择直接包含 .frnote 子目录的本地根目录。先确认客户端已同步清单和布局，再按实际返回的目录或编号选择。第一次仅预览，每批 12 项，用 `--offset 12` 继续。

~~~sh
./folomind init notes "笔记根目录"
./folomind init notes "笔记根目录" --folder "课程/网络"
./folomind status --brief
./folomind trial search --recent 3 --priority
~~~

选单本时将第二行的目录选项换为 `--id ID`。新工作区仅为优先笔记建立日期索引，其余按需。已有策略保留，单本规则优先。一个工作区绑定一个根目录。最近三天没有结果时先查 `trial search --priority` 和覆盖原因。

~~~sh
./folomind trial inspect ID --page 1
./folomind trial page ID 1 --json --width 800
./folomind trial index ID --pages 1-3
./folomind trial search --body "TCP" --day 2026-01-02
~~~

`page` 返回的 path 指向本地页图。日期按 UTC+8 统计。正文仅覆盖已索引 PDF 文字。完整性和日期缺口见[状态说明](STUDY.md)。白板使用[专用入口](SKETCH.md)。

## 几个资料目录

~~~sh
./folomind init library "课件目录" --name 课件
./folomind library refresh 课件
./folomind library index 课件 "讲义.pdf" --pages 1-8
./folomind library search "TCP 窗口"
~~~

文件名相对已登记的目录。普通查询只查上次建立的索引。新文件需再次刷新。详见[资料库](LIBRARY.md)。

愿意将选定内容交给 AI 后，再按[Agent 指南](AGENT.md)接入。
