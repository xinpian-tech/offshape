# Offshape (`offshape`) — 轻量本地 AI-CAD 协同工作台需求与技术实现规格书

## 1. 项目定位与硬性工程约束

**Offshape** 是一个面向 AI Coding Agent 的开源本地参数化 CAD 协同工作台（基于 `build123d` OpenCASCADE B-Rep 内核 + 纯静态 Web 3D/工程图检视批注器）。

### 1.1 硬性约束（最高优先级）
1. **100% 纯源码构建（严禁 `nixpkgs` 之外的任何二进制依赖）**：
   - **唯一允许的二进制缓存来源**：官方 `nixpkgs`（`cache.nixos.org` 标准包，如 `gcc`、`cmake`、`ninja`、`python312`、`opencascade-occt`、`lib3mf`、`typst`、`nodejs` 等）。
   - **严禁行为**：
     - 严禁从 PyPI、GitHub Releases 或任何第三方源下载 `.whl` 二进制 Wheel、预编译 `.so` / `.dylib` / ELF 可执行文件；
     - 严禁使用 `autoPatchelfHook` 去修补外部下载的预编译二进制；
     - 严禁在运行时调用 `pip install` / `uv` 动态拉包；
     - 前端资源同样必须通过 Nix `buildNpmPackage` 从源码构建打包，严禁直接下载无构建链的第三方预编译二进制产物。
2. **100% 精确 B-Rep 几何与投影（0 LLM 手搓几何）**：
   - 所有三维实体建模、合法性检查、装配体两两干涉检查、圆孔轴距/面间距测量、工程三视图投影消隐 **全部由 OpenCASCADE C++ B-Rep 内核解算**。
3. **零 AI SDK 耦合**：
   - `offshape` 不内置任何 LLM SDK，也不通过 `subprocess` 启动任何特定 AI CLI；通配所有用户自行打开的 Agent Harness（`pi`、`agy`、`Claude Code`、`Codex` 或自研脚本）。
4. **文件系统队列解耦（零孤儿进程 & 零沙箱网络冲突）**：
   - 面向浏览器的 `offshape serve` 与面向 Agent 的 `offshape onboard / wait / build / progress` 之间 **完全通过工作区 `.offshape/` 原子文件队列 + 内核级文件监听（`watchfiles` `inotify`/`FSEvents`）通信**。
   - 用户可在独立终端前台运行 `offshape serve`（`Ctrl+C` 即 100% 干净退出，零残留进程），而 Agent 在完全断网的默认严格沙箱中即可流畅完成 `wait` 与 `build`。
5. **纯静态前端双入口**：
   - `web/` 编译产物为纯静态文件（HTML/JS/CSS），既可部署到 **GitHub Pages**（`https://<org>.github.io/offshape/`，免本地前端安装，支持离线分享包预览），也内置于 `offshape serve` 本地静态托管（`http://127.0.0.1:<port>/`，兜底兼容 Safari / Brave / 无外网环境）。

---

## 2. 系统架构与数据流

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ 纯静态 Web 前端 (GitHub Pages https://... 或 本地 http://127.0.0.1)       │
│  • three-cad-viewer (3D B-Rep 面/边精确拾取、双箭头三维测距、剖切、爆炸)  │
│  • 精确工程三视图面板 (内嵌 OCCT HLRBRep_Algo 1:1 矢量 SVG)              │
│  • Konva.js 2D 涂鸦叠层 (锁视角画箭头/框选/气泡) + 全局需求输入框         │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ WebSocket ws://127.0.0.1:8765/ws/ui
                                    │ (URL #hash 携带随机 token 鉴权)
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ offshape serve (轻量常驻 ~35MB: uvicorn + watchfiles，不常驻 OCCT 内存)  │
│  • 监听 .offshape/scene/latest.json ➔ 热推送 3D 拓扑模型与三视图至浏览器  │
│  • 监听 .offshape/status.json       ➔ 实时推送 Agent 工作状态横幅        │
│  • 接收网页单次原子 Commit          ➔ 落盘写入 .offshape/commits/seq_NNNN│
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ 文件系统 IPC (.offshape/ 原子目录 + inotify)
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ 任意已打开的 Agent Harness (pi / agy / Claude Code / Codex / 自研脚本)  │
│  • offshape onboard          ➔ 输出当前会话信息与 10 行 Agent 循环 SOP   │
│  • offshape wait --after N   ➔ 零轮询阻塞监听新 Commit，落盘即退出唤醒   │
│  • offshape progress "..."   ➔ 更新网页顶部实时进度文案                  │
│  • offshape build model.py   ➔ 独立干净子进程跑 build123d + 干涉 + 三视图│
│  • offshape export model.py  ➔ 导出 STEP / STL / 3MF / DXF / PDF / HTML │
└─────────────────────────────────────────────────────────────────────────┘
```

> **为什么 `build123d` 放在独立 `offshape build` 子进程中运行**：
> 避免长驻服务 `importlib.reload()` 带来的跨文件模块缓存污染以及 OpenCASCADE C++ 堆内存累积泄漏；同时保证 `offshape serve` 本身极度轻量（~35MB）。

---

## 3. 纯源码 Nix 打包方案与依赖清单（`flake.nix`）

### 3.1 核心难点与纯源码构建策略

1. **`opencascade-occt` 与 `OCP`（`cadquery-ocp-novtk`）纯源码对齐**：
   - `build123d 0.14.0` 依赖 `cadquery-ocp-novtk >= 8.0, < 8.1`（对应 OpenCASCADE `8.0.x`）。
   - **步骤 A（确认/构建 OCCT `8.0.x`）**：
     - 先检查锁定的 `nixpkgs` 中 `pkgs.opencascade-occt.version`：
     - 若已是 `8.0.x`，直接复用 `pkgs.opencascade-occt`；
     - 若 `nixpkgs` 中仍为 `7.8.x` / `7.9.x`，则用 `pkgs.opencascade-occt.overrideAttrs` 将 `src` 指向 `fetchFromGitHub { owner = "Open-Cascade-SAS"; repo = "OCCT"; rev = "V8_0_1"; ... }` 从 C++ 源码编译（开启 `-DUSE_VTK=OFF` 砍掉 VTK）。
   - **步骤 B（从 C++ 源码编译 `OCP` `novtk` 变体）**：
     - 从 `CadQuery/OCP` 对应 `8.0.x` Release 获取纯 C++ pybind11 绑定源码包（如官方 Release 提供的预生成 C++ 源码包 `OCP_src_stubs_Linux.zip`，内含纯 `.cpp/.h/.pyi/CMakeLists.txt` 文本源码、**无任何二进制**；或使用 `CadQuery/pywrap` + `libclang` 现场生成 C++ 绑定源码）。
     - **剥离 VTK（`novtk` 关键补丁）**：在 `CMakeLists.txt` 中移除 `find_package(VTK ...)` 及 VTK 链接项，并在 `OCP/OCP.cpp`（及对应源文件列表）中剔除 `IVtk`、`IVtkOCC`、`IVtkTools`、`IVtkVTK` 四个模块的编译与注册调用。
     - 使用 `cmake` + `ninja` + `pkgs.python312Packages.pybind11` 编译生成 `OCP` Python 扩展模块，并生成标准 `cadquery_ocp_novtk-8.0.x.dist-info/METADATA`（确保 `importlib.metadata` 满足 `build123d` 的依赖检查）。
     - *注意内存控制*：`OCP` 拥有约 200 个大型 pybind11 `.cpp` 单元，编译时注意合理控制并行度或关注内存占用。

2. **`lib3mf` Python 绑定的纯源码处理（避坑！）**：
   - **坑点**：PyPI 上的 `lib3mf` 包只提供内嵌了预编译 `lib3mf.so` 的二进制 Wheel，**严禁使用**。
   - **纯源码方案**：C++ 核心库直接使用 `nixpkgs` 的 `pkgs.lib3mf`；Python 侧从 `fetchFromGitHub { owner = "3MFConsortium"; repo = "lib3mf"; ... }` 提取其官方纯 Python `ctypes` 绑定源码（`Bindings/Python/Lib3MF.py`），将动态库加载路径固定指向 `${pkgs.lib3mf}/lib/lib3mf.so`，打包为提供 `lib3mf`（及 `py-lib3mf`）`>= 2.4.1` 元数据的纯 Python 包。

3. **其余非 `nixpkgs` 纯 Python CAD 依赖（全部走 `fetchFromGitHub` / 源码 sdist + `buildPythonPackage`）**：
   - `build123d`（`github:gumyr/build123d`，`v0.14.0`）
   - `ocpsvg`（`github:gumyr/ocpsvg`，`>=0.7,<0.8`，三视图 SVG 导出底层）
   - `ocp-gordon`（`github:bernhard-42/ocp-gordon`，`>=0.3.1,<0.4`，Gordon 曲面插值）
   - `trianglesolver`（纯 Python 草图三角解算源码包）
   - `bd-materials`（`github:gumyr/bd_materials`，`>=0.2.0,<0.3.0`）
   - `threejs-materials`（纯 Python 材质定义源码包，`>=1.2.1,<1.3.0`）
   - `ocp-tessellate`（`github:bernhard-42/ocp-tessellate`，Apache-2.0，将 B-Rep 实体及 Face/Edge 拓扑序列化给 `three-cad-viewer`）

4. **`nixpkgs` 现成直接引用的依赖**：
   - **`python312Packages`**：
     - CAD 计算/IO：`numpy`（`>=2,<3`）、`scipy`、`typing-extensions`、`anytree`、`ezdxf`、`svgpathtools`、`fonttools`、`ipython`、`webcolors`、`requests`、`cachetools`、`orjson`、（可选网格辅助：`trimesh`、`manifold3d`）
     - 服务端与 CLI：`starlette`（或 `fastapi`）、`uvicorn`、`websockets`、`watchfiles`、`pydantic`、`pillow`、`typer`、`pytest`
   - **系统工具 (`pkgs`)**：`opencascade-occt`、`lib3mf`、`typst`（编译矢量工程图 PDF）、`git`、`nodejs`（仅构建期供 `buildNpmPackage` 编译前端源码）

5. **前端纯源码构建（`web/`）**：
   - 使用 TypeScript + Vite（或 Rollup/esbuild）组织前端源码，依赖 `three-cad-viewer`（MIT）、`three`（MIT）、`konva`（MIT，零水印 2D 批注画板）。
   - 在 `flake.nix` 中通过 `pkgs.buildNpmPackage` 从源码编译产出纯静态 `dist/` 目录，并将 `dist/` 注入 `offshape` Python 包作为内置静态资源，同时支持直接部署到 GitHub Pages。

---

## 4. `.offshape/` 文件队列结构与 CLI 详细规范

### 4.1 `.offshape/` 目录协议（所有写入必须先写同目录 `.tmp_*` 再 `os.replace` 原子替换）
```text
.offshape/
├── server.lock            # fcntl.flock 排他锁，防止同目录多开僵尸实例
├── session.json           # { pid, port, token, model_path, started_at, github_pages_url }
├── status.json            # { state: "idle"|"working"|"error", seq, message, updated_at }
├── scene/
│   ├── latest.json        # { rev: 3, commit_seq: 2, updated_at: "..." }
│   └── rev_0003/
│       ├── scene.json     # ocp-tessellate 输出的带 Face/Edge 拓扑的三角面与边数据
│       ├── topology.json  # { "PartA:Face_01": { surface_type, center_mm, normal, axis, diameter_mm, area_mm2 }, ... }
│       ├── views.svg      # OCCT HLRBRep_Algo 精确四视图 (主/俯/右/轴测，粗实线+细虚线+总包络尺寸)
│       └── report.json    # { valid: true, parts: [...], collisions: [], total_collision_mm3: 0.0 }
└── commits/
    └── seq_0001/
        ├── commit.json    # 结构化批注清单 + 全局 Prompt + 基准 scene_rev
        ├── overview.png   # 提交瞬间的 3D 视口全局截图（合成 #1..#N 标签）
        └── sketch_NN.png  # Sketch 2D 锁视角高对比度合成涂鸦截图
```

### 4.2 `model.py` 脚本约定
支持两种自然写法（按优先级自动识别）：
1. 脚本定义了 `build()` 函数：返回 `dict[str, bd.Part | bd.Solid | bd.Compound]`（推荐，键即零件名）或单个 `bd.Part / bd.Compound`（若子子节点有 `.label` 则按 `.label` 拆零件树）。
2. 脚本顶层暴露 `__offshape_parts__: dict[str, bd.Shape]`。
3. 可选暴露 `__offshape_keepouts__: dict[str, bd.Shape]`（外部参考环境件，如铝型材、电路板：在前端半透明显示并**参与两两碰撞干涉检测**，但不计入打印/制造导出 BOM）。

### 4.3 CLI 子命令行为定义

1. **`offshape serve [MODEL_PATH]`**
   - 参数：`--host 127.0.0.1`、`--port 8765`（端口占用可自动递增或报错提示）、`--watch-model / --no-watch-model`（默认开启：当用户手动在编辑器保存 `model.py` 时也自动触发 `offshape build`）、`--watch-parent <PID>`（可选：每 2s 用 `os.kill(pid, 0)` 探活指定父/Harness 进程，父死则 1s 内自动退出清理）、`--idle-timeout <MINUTES>`（可选空闲超时自退）。
   - 启动时获取 `.offshape/server.lock`，生成 32 字节高熵随机 `token` 写入 `session.json`；若 `MODEL_PATH` 已存在则先执行一次初始 `build`（若文件尚不存在则以空白 `0 -> 1` Bootstrap 状态启动）。
   - 终端清晰打印：
     - 本地直连 URL：`http://127.0.0.1:8765/#token=<TOKEN>`
     - GitHub Pages URL：`https://<org>.github.io/offshape/#ws=ws://127.0.0.1:8765/ws/ui&token=<TOKEN>`
     - Agent 接入提示：`在你的 AI Agent 中输入：运行 offshape onboard`
   - 安全与浏览器兼容：
     - WebSocket `/ws/ui` 强制校验 `token`（Query/首包握手）及 `Origin`（仅允许 `http://127.0.0.1:*`、`http://localhost:*` 及配置的 `https://*.github.io` 或 `--allow-origin`）。
     - 所有 HTTP / CORS 预检响应携带 `Access-Control-Allow-Private-Network: true` 以兼容 Chromium Local Network Access (LNA)。

2. **`offshape onboard`**
   - 纯本地读取 `.offshape/session.json` 与 `scene/latest.json`（无需网络权限），向 `stdout` 打印：
     - 当前绑定的 `model_path`、当前 `scene_rev`、最新已提交/待处理 `commit_seq`、Web UI 链接；
     - **给 Agent 的标准工作流 SOP**：
       1. 立即调用 `offshape wait --after <current_seq>` 阻塞等待用户在网页提交批注；
       2. 收到 `commit.json` 输出后，先运行 `offshape progress "正在根据批注修改模型..."`，结合截图（`overview.png` / `sketch_NN.png`）与 `annotations` 中的精确 B-Rep 解析数据修改 `model.py`；
       3. 运行 `offshape build <model_path>`，必须确认所有实体 `valid == true` 且 `total_collision_mm3 == 0.0`（若失败则修复至全绿）；
       4. 再次调用 `offshape wait --after <resolved_seq>` 进入下一轮待命。

3. **`offshape wait --after <SEQ> [--timeout <SECONDS>]`**
   - 若 `.offshape/commits/` 下已存在 `seq > SEQ` 的完整提交目录，立即按序输出最小未处理 `seq` 的 `commit.json` 内容至 `stdout` 并 `exit 0`。
   - 否则使用 `watchfiles.watch` 阻塞监听 `.offshape/commits/`，一旦新 `seq_NNNN` 原子落盘，立即读取输出并 `exit 0`。全程 0 轮询 CPU 开销，0 网络调用。

4. **`offshape progress "<MESSAGE>" [--state working|idle|error]`**
   - 原子写入 `.offshape/status.json`，供 `offshape serve` 实时广播到前端顶部状态条。

5. **`offshape build [MODEL_PATH]`**
   - 在独立 Python 进程内执行 `MODEL_PATH`，提取零件字典与 `keepouts`：
     1. **B-Rep 合法性检查**：对每个零件执行 `shape.is_valid`（OpenCASCADE `BRepCheck_Analyzer`）、体积 `> 0`、包围盒提取；
     2. **精确两两干涉检测**：先用 AABB 包围盒快速过滤，再对包围盒重叠的零件对（含 `keepouts`）做精确 B-Rep 布尔交集 `(A & B).volume`，任何交集体积 `>= 1e-4 mm³` 记入 `collisions` 并令命令返回非零退出码；
     3. **拓扑索引与网格化**：遍历每个零件的 `faces()` 与 `edges()`，提取解析几何特征（`PLANE` 法向/中心/面积、`CYLINDER` 直径 `Ø`/轴向/中心、`CONE`、`TORUS`、`LINE` 长度/端点、`CIRCLE` 直径/圆心等）写入 `topology.json`，并用 `ocp-tessellate` 生成 `scene.json`（确保前端拾取的拓扑索引与 `topology.json` 一一对应）；
     4. **精确工程四视图生成（`HLRBRep_Algo`）**：使用 `build123d` 的 `project_to_viewport` 分别计算主视 `(0, -1, 0)`、俯视 `(0, 0, 1)`、右视 `(1, 0, 0)`、等轴测 `(1, -1, 1)` 的 `(visible_edges, hidden_edges)`，通过 `ExportSVG` 分层输出实线与 `ISO_DASH` 虚线及三轴总包络尺寸标注至 `views.svg`；
     5. 原子更新 `.offshape/scene/latest.json` 并将 `status.json` 设为 `idle`（失败则设为 `error` 并附带 traceback）。

6. **`offshape export [MODEL_PATH] -o <OUT_DIR> [--formats step,stl,3mf,dxf,pdf,html]`**
   - `step`：导出各单件 `.step` 及带命名层级的多体总成 `assembly.step`；
   - `stl` / `3mf`：导出 3D 打印网格与原生 `.3mf`；
   - `dxf`：用 `ExportDXF` 导出 1:1 mm 精确二维投影 `.dxf`；
   - `pdf`：基于内置 A3/A4 标准机械工程图框 `.typ` 模板（嵌入 `views.svg` + 自动生成的零件尺寸/体积 BOM 表），调用 `typst compile` 生成印刷级矢量工程图 `drawing.pdf`；
   - `html`：将前端静态资源与当前 `scene.json` + `views.svg` 内联打包为**单文件零依赖离线可打开**的 `viewer.html`（方便直接发文件或静态网盘分享）。

---

## 5. 前端交互详细要求（`web/`）

1. **主界面布局**：
   - **顶部栏**：连接状态指示灯（已连接 / Agent 修改中：`status.message` / 离线静态模式）、当前模型名与修订号 `rev`、`[3D 装配视图]` / `[2D 精确三视图]` / `[双栏分屏]` 切换按钮、导出单文件 HTML 按钮、历史版本回滚下拉框。
   - **主视口区**：
     - 3D 视口：封装 `three-cad-viewer`，支持零件树显隐、爆炸视图滑块、XYZ 剖切面、正交/透视切换，以及点击/悬停拾取 `Face` / `Edge` 并在底部浮层显示解析几何数据（如 `Cylinder Ø5.20 mm | Center (42.0, 15.0, 3.0)`）。
     - 2D 三视图视口：矢量渲染 `views.svg`（支持滚轮缩放与拖拽平移）。
   - **批注工具栏（3 种模式）**：
     - **📌 `Pin`（拓扑图钉）**：点击任意 3D `Face` 或 `Edge` 放置 `#N` 三维跟随气泡标签，自动抓取 `entity_id`、`pick_xyz_mm` 与 `brep_info`，弹出轻量输入框填写修改意见（可选开启三轴位移拖拽手柄记录 `drag_delta_mm`）。
     - **📏 `Dimension`（测距批注）**：依次点击两个拓扑元素（两个平面、两个圆孔圆柱面或两条边），精确计算并渲染三维双箭头尺寸线（圆孔自动取轴线间距/圆心距，平行面取法向间距），记录 `current_mm` 与用户目标尺寸说明。
     - **✏️ `Sketch 2D`（锁视角画板）**：一键锁定当前 3D 相机（或 2D 三视图视口），激活全屏透明 `Konva.js` 画布，提供 **箭头 (`Konva.Arrow`)、文字气泡 (`Konva.Label`)、圆圈/矩形框、自由红笔、撤销/删除**；确认后自动截取底图 + 涂鸦叠层生成高对比度 PNG 存入当前待提交条目。
   - **右侧批注队列与原子 Commit 面板**：
     - 展示已累积的 `#1 .. #N` 批注卡片（点击卡片可回跳到对应相机视角、支持单条编辑或删除）；
     - 底部 **全局需求输入框（Global Prompt）**：支持空场景 `0 -> 1` 从零描述建模需求，或补充全局修改说明；
     - **`[Commit (N)]` 主按钮**：一次性将所有批注、全局视口截图与各涂鸦分镜 PNG 打包通过 `/ws/ui` 发送给 `offshape serve` 原子写入 `.offshape/commits/seq_NNNN/`，随后清空草稿队列并进入 *“等待 Agent 响应...”* 状态。

---

## 6. 开发里程碑与验收标准（M1 → M4）

请按以下 4 个里程碑顺序推进，**每个里程碑完成后必须运行自动化验收测试并提交一次清晰的 `git commit`**：

### Milestone 1 (M1)：纯源码 `flake.nix` 与 OpenCASCADE + `build123d` 几何冒烟测试
- 完成 `flake.nix`（锁 `flake.lock`），100% 纯源码构建 `OCP (novtk)`、`py-lib3mf`、`ocpsvg`、`ocp-gordon`、`trianglesolver`、`bd-materials`、`threejs-materials`、`build123d 0.14.0`、`ocp-tessellate`，并集成 `nixpkgs` 的 `typst`、`watchfiles`、`uvicorn`、`fastapi/starlette` 等。
- **验收测试**：在 `nix develop` / `nix build` 下运行无头测试脚本，构建一个含沉头孔与圆角的测试装配体，验证：
  1. 零外部二进制下载（全部 derivation 均由源码或 `nixpkgs` 构建）；
  2. 成功导出 `.step`、`.3mf`、`ocp-tessellate` JSON；
  3. 成功跑通 `HLRBRep_Algo` 输出含实线+虚线的 `views.svg`，并用 `typst` 编译出 `drawing.pdf`。

### Milestone 2 (M2)：`.offshape/` 原子队列与核心 CLI（`build / export / onboard / wait / progress`）
- 建立 `src/offshape/` Python 包结构与 `pyproject.toml`，实现 `model.py` 加载器、B-Rep 合法性校验、AABB+精确布尔两两碰撞检测、解析拓扑特征提取（`topology.json`）、四视图 SVG 生成、Typst PDF 工程图导出及 `watchfiles` 阻塞式 `wait`。
- **验收测试**：`pytest` 覆盖：
  1. 正常装配体 `offshape build` 返回 `0` 且 `topology.json` 准确识别圆柱孔直径与平面法向；
  2. 故意制造两个零件重叠时 `offshape build` 准确报出干涉体积 `mm³` 并返回非 `0`；
  3. 后台启动 `offshape wait --after 0`，写入模拟 `seq_0001/commit.json` 后进程在 `<500ms` 内输出 JSON 并 `exit 0`。

### Milestone 3 (M3)：`offshape serve` 轻量桥接服务与进程安全生命周期
- 实现 HTTP 静态服务 + `/ws/ui` 双向协议（初始场景同步、热更新推送、状态推送、Commit 接收与 PNG Base64 解码原子落盘）、`#token` + `Origin` 安全校验、LNA CORS 响应头、`server.lock` 单实例锁、`--watch-parent` 父进程殉职看门狗与 `--watch-model` 自动重编。
- **验收测试**：`pytest` 启动 `offshape serve` 集成测试：
  1. 无 Token 或非法 `Origin` 连接 `/ws/ui` 被拒绝；
  2. 合法 WebSocket 连入即收到最新 `scene` + `views.svg`；模拟发送含 `Pin + Dimension + Sketch 2D` 的 Commit 消息后，`.offshape/commits/seq_0001/` 完整落盘且 `offshape wait` 被瞬间唤醒；
  3. `--watch-parent` 目标进程退出后，`offshape serve` 在 2 秒内自动干净退出并释放锁。

### Milestone 4 (M4)：纯静态前端 `web/`、`buildNpmPackage` 集成与端到端闭环
- 完成 `web/` 前端源码（`three-cad-viewer` + `views.svg` 面板 + `Konva.js` 涂鸦层 + `Pin / Dimension / Sketch 2D` 批注交互 + URL `#hash` 免配置重连 + 单文件离线 `.html` 导出），接入 `flake.nix` 的 `buildNpmPackage` 并打包进 `offshape` Python wheel 静态目录，同时添加 `.github/workflows/pages.yml`（GitHub Pages 部署工作流）与 `README.md`、`examples/bracket.py` 示例模型。
- **最终端到端验收**：`nix build` 整包构建通过，`pytest` 全绿，示例模型 `offshape build examples/bracket.py` 与 `offshape export examples/bracket.py` 全格式产物齐全。
