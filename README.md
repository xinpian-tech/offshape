# Offshape

Lightweight local **AI-CAD collaborative workbench** powered by OpenCASCADE (`build123d` B-Rep kernel) and a pure-static Web 3D/2D review & annotation UI (`three-cad-viewer` + OCCT `HLRBRep_Algo` vector views + `Konva.js`).

## Key Principles

- **100% Pure-Source Nix Build**: OpenCASCADE 8.0.1, `OCP` (`novtk`), `py-lib3mf` (backed by `nixpkgs.lib3mf`), `build123d 0.14.0`, `ocp-tessellate`, and the static TypeScript Web bundle (`buildNpmPackage` + `nixpkgs.esbuild`) are built strictly from source or official `nixpkgs`. Zero third-party `.whl` or prebuilt `.so` downloads.
- **Exact B-Rep Geometry & Engineering Views**: All solid modeling, `BRepCheck_Analyzer` validation, AABB + exact B-Rep boolean collision checks, analytic cylinder/plane feature extraction, and hidden-line-removal (HLR) 4-view orthographic drawings are computed by OpenCASCADE C++.
- **Zero AI SDK Coupling (Copy-Prompt Workflow)**: Works with **any** AI assistant (Claude Code, `pi`, Codex, Cursor, or web chat). Annotate directly in the 3D/2D browser UI with exact B-Rep coordinates, measurements, and 2D sketches, click **Copy Prompt**, and paste straight into your AI chat. Whenever `model.py` is updated, `offshape serve` automatically rebuilds and hot-reloads the viewport.
- **Self-Contained Local & Offline Web UI**: Served locally by `offshape serve` (`http://127.0.0.1:8765/#token=...`), plus zero-dependency single-file offline `viewer.html` exports.

---

## Quick Start

### Install or Run with Nix

```bash
# run directly without installing
nix run github:xinpian-tech/offshape -- --help

# Local development & full test suite
nix build
nix develop -c pytest -v
```

### Build & Export the Example Assembly

```bash
# Validate B-Rep & collisions, tessellate, and generate 4-view HLR SVG
offshape build examples/bracket.py

# Export STEP, STL, 3MF, DXF, Typst vector PDF engineering drawing, and single-file offline HTML
offshape export examples/bracket.py -o exports/bracket --formats step,stl,3mf,dxf,pdf,html

# Start live hot-reload 3D/2D review server
offshape serve examples/bracket.py
```

---

## 从零开始与 AI 协作（范例 Prompt）

### 第 1 步：初始化空目录并启动本地预览

```bash
mkdir my-cad-project && cd my-cad-project
echo ".offshape/" >> .gitignore
offshape serve
```

浏览器打开终端打印的 **Local UI URL**（如 `http://127.0.0.1:8765/#token=...`）。`offshape serve` 默认开启 `--watch-model`，AI 一旦创建或修改 `model.py`，页面就会自动重编并刷新 3D 装配体与四视图工程图。

### 第 2 步：给 AI 的首轮开场 Prompt（0 → 1 范例）

将下面这段模板复制到你的 AI 编程助手（如 `pi`、Claude Code、Codex、Cursor 等），把「设计需求」替换成你的实际零件要求即可：

```markdown
请在当前目录使用 `build123d` 编写参数化 CAD 脚本 `model.py`，供 `offshape` 构建与预览。

### 规范要求
1. 导出 `def build() -> dict[str, bd.Part]:` 函数，返回一个 `{零件名: Part}` 字典（所有尺寸统一用毫米 mm，并在文件顶部集中定义参数常量方便后续微调）。
2. 如果有仅用于检查干涉、不导出到制造 BOM 的参考装配体/限位空间（例如铝型材、电机本体、PCB 占板空间），请放在 `__offshape_keepouts__ = {"ref_name": shape}` 中。
3. 每次写完或修改 `model.py` 后，请运行：
   `offshape build model.py`
   确认终端输出 `valid=true` 且 `total_collision_mm3=0.0000`。如果出现几何错误或零件干涉，请直接修复并重新运行 `offshape build model.py` 直到全绿。

### 本次设计需求（示例，请按需替换）
请设计一个 NEMA-17 步进电机 L 型安装支架装配体：
- 底座尺寸 64 × 48 mm，壁厚 6 mm，底部开 4 个 M5 沉头安装孔（通孔 Ø5.4 mm，沉孔 Ø9.5 mm 深 3.2 mm）；
- 竖直安装面板总高 56 mm，中心距顶边 24 mm 处开 NEMA-17 止口孔（Ø22.4 mm）和 4 个 31 × 31 mm 分布的 M3 通孔（Ø3.4 mm）；
- 两侧加 6 mm 厚三角形加强筋，底座前外角倒 R4 圆角；
- 前面板外侧配一块 3 mm 厚的防振垫片（`motor_spacer`），孔位与面板对齐且零干涉；
- 在 `__offshape_keepouts__` 里放一根位于底座下方 Z = -20..0 mm 的 2020 铝型材参考体确认无穿透。
```

### 第 3 步：可视化批注 → 一键 Copy Prompt → 多轮精准迭代

1. AI 写完 `model.py` 并跑通 `offshape build model.py` 后，浏览器会自动渲染 3D 装配体与 2D 正交工程图。
2. 在浏览器工具栏中选择：
   - **Inspect**：双击任意 3D 面/边，在底部状态栏查看精确 OpenCASCADE B-Rep 参数（孔径、轴线、法向、面积等）；
   - **Pin**：双击面/边打编号图钉 `#1..#N`，写修改说明并可填 `X/Y/Z` 目标偏移量；
   - **Measure**：依次双击两个面/边，计算精确解析间距（如圆孔轴距、平行面法向距离）；
   - **Sketch…**：锁定当前 3D 或 2D 视角，用箭头、框选、文字气泡直接在画面上标注。
3. 点击右下角 **Copy Prompt**：
   - 本地服务会自动把带 `#1..#N` 标号的 3D 概览图与 2D 涂鸦图保存到 `.offshape/snapshots/`；
   - 剪贴板会自动生成包含 `model.py` 路径、当前 B-Rep 校验状态、每条批注精确三维坐标/拓扑特征与截图路径的结构化 Markdown Prompt。
4. 直接在 AI 对话框里 `Ctrl+V` / `Cmd+V` 粘贴发送，AI 修改并重跑 `offshape build` 后浏览器立即热更新。

### 第 4 步：导出制造与分享交付物

确认定稿后，一条命令导出全套文件：

```bash
offshape export model.py -o exports --formats step,stl,3mf,dxf,pdf,html
```

---

### Unix Socket 闭环协作（`offshape fetch`，零配置免复制粘贴）

`offshape serve` 在工作区自动监听本地 Unix Domain Socket（`.offshape/s.sock`，免端口/Token 配置），任意 Coding Agent 通过 `offshape fetch <command>` 直接拉取与清空浏览器批注：

```bash
# 拉取人类在浏览器标注的 Pin / Measure / Sketch / Notes，并自动保存 3D 概览与涂鸦 PNG
offshape fetch annotations          # JSON 输出（或 --format md；--wait 阻塞等待新批注）

# 更新浏览器顶部状态提示
offshape fetch status "正在修改孔径与壁厚…"

# 编辑 model.py 或其导入的本地 .py 模块后自动热重载，也可同步等待并检查结果 / 拓扑
offshape fetch build
offshape fetch topology --part bracket --surface CYLINDER

# 清空已处理的浏览器批注（仅清除指定 ID，不误删期间新增的批注）
offshape fetch resolve --ids 1,2 --summary "已调整孔径为 Ø8 mm"
```

---

## CLI Reference

| Command | Description |
| --- | --- |
| `offshape serve [MODEL]` | Start local HTTP static UI + live hot-reload WebSocket + local Unix socket IPC (`--port`, `--watch-model`, `--watch-parent`, `--idle-timeout`) |
| `offshape fetch <cmd>` | Talk to the running `offshape serve` over its local Unix socket: `state`, `annotations`, `resolve`, `topology`, `build`, `status` |
| `offshape build [MODEL]` | Run `model.py` in an isolated process, validate B-Rep & pairwise collisions, publish `.offshape/scene/rev_NNNN` (`--if-changed`) |
| `offshape export [MODEL]` | Export `step`, `stl`, `3mf`, `dxf`, `pdf` (Typst A4/A3 drawing + BOM), and standalone offline `html` |
