# FoloMind 拾页

[中文](README.md) · 1.4.4-beta.1 · Source preview candidate · [AGPL-3.0-only](LICENSE)

I built FoloMind to ask a simple question after class. “Did I draw this diagram backwards?” The diagram, my calculations and my answer were often on different pages. FoloMind finds local source pages and renders the relevant handwriting, slides and annotations for inspection. You can use the CLI directly or let an agent read the evidence.

[![A synthetic TCP exercise with date highlights and the circled answer](docs/brand/demo.png)](examples/demo.html)

Download [demo.html](examples/demo.html) and open it locally. Select 原页 for the original or 高亮 for the selected day. Expand the panels to check the question and answer. This self-contained Chinese example uses generated notes and a scripted explanation. No account or model is required.

## Run from source

Use the complete tree and CPython 3.12. This build was tested on macOS arm64. The maintainer reports a successful Windows 11 x64 check. See the [validation scope](docs/ACCEPTANCE.md). Examples below use the repository root.

~~~sh
# macOS
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
./folomind doctor --self-test --json
./folomind demo
~~~

~~~powershell
# Windows PowerShell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\folomind.cmd doctor --self-test --json
.\folomind.cmd demo
~~~

The [study guide](docs/STUDY.md) covers date-specific ink summaries, limited previews and opt-in OCR for scanned exercises. Check the source crop before grading.

Open the printed HTML path. On Windows replace `./folomind` below with `.\folomind.cmd`. CLI messages and most guides are currently in Chinese.

~~~sh
./folomind init file "lecture.pdf"
./folomind file search "lecture.pdf" "TCP" --pages 2-12
./folomind file page "lecture.pdf" 4 --width 800
~~~

For Android Freenotes, run `init notes "notes-root"` to preview local packages. Repeat with `--folder "Course"` or `--id ID` to index visible ink dates. Use `trial search --recent 3 --priority`, then `trial page ID 1 --json`. For a reusable collection use `init library "slides" --name Course`, `library refresh Course`, `library index Course lecture.pdf --pages 1-8` and `library search TCP`.

## Evidence and limits

- Native PDF search defaults to the first 32 pages and five candidates. Collections use selected indexes. PNG, JPEG and scanned pages support explicit printed OCR via Apple Vision or optional CPU RapidOCR. Install the latter with the virtual environment's Python and `-m pip install -r requirements-ocr.txt`.
- Ink timestamps describe surviving strokes. A missing hit can reflect incomplete sync, unknown dates or unindexed pages. Check original pages for handwriting, equations, unusual crops and ambiguous layouts. Cloud access depends on the provider. There is no note writeback or bundled LLM.
- The CLI stores private indexes, OCR results and previews under `.local`. Keep them private. External agents may transmit selected material to their model providers. See [privacy](docs/PRIVACY.md) and the [agent guide](docs/AGENT.md).
- In the previous dual-platform run on macOS arm64 and Windows 11 x64 with Python 3.12, all 36 synthetic native PDF targets across three sources ranked in the first five. This measures retrieval of typeset text. See [architecture](docs/ARCHITECTURE.md), [platforms](docs/COMPATIBILITY.md), [tests](docs/ACCEPTANCE.md), [contributing](CONTRIBUTING.md), [security](SECURITY.md) and [roadmap](docs/ROADMAP.md).

## License

Copyright © 2026 FoloMind contributors

FoloMind’s original code is licensed under the [GNU Affero General Public License, version 3 only](LICENSE) (`AGPL-3.0-only`), without warranty. You may run, modify and commercially use it. Preserve applicable notices and follow the license when distributing copies or modifications. If you modify the program and users interact with that version remotely over a network, prominently offer those users access to its Corresponding Source at no charge as specified in section 13.

Using the program does not automatically license your notes under the AGPL. [Third-party dependencies and models](docs/DEPENDENCIES.md) retain their own terms. FoloMind is an independent project unaffiliated with Freenotes.
