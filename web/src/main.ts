import "three-cad-viewer/css";
import "./styles.css";

import { computeAnalyticDistance, formatTopologySummary } from "./geometryMath.js";
import { SketchOverlay } from "./sketchLayer.js";
import type {
  AgentStatus,
  AnnotationItem,
  DimensionAnnotation,
  PinAnnotation,
  SceneBundle,
  SketchAnnotation,
} from "./types.js";
import { CadViewport3D, type PickEvent } from "./viewer3d.js";
import { Views2DPanel } from "./views2d.js";
import { BridgeClient, parseHashConnection, type ConnectionState } from "./wsClient.js";

type ToolMode = "inspect" | "pin" | "dimension";
type LayoutMode = "3d" | "2d" | "split";

class OffshapeApp {
  private client: BridgeClient | null = null;
  private viewer3d!: CadViewport3D;
  private views2d!: Views2DPanel;
  private sketchOverlay = new SketchOverlay();

  private mode: ToolMode = "inspect";
  private layout: LayoutMode = "3d";
  private isOffline = false;
  private connState: ConnectionState = "offline";
  private currentBundle: SceneBundle = {
    rev: 0,
    revs: [],
    scene: null,
    topology: {},
    views_svg: "",
    report: null,
  };
  private status: AgentStatus = { state: "idle", seq: 0, message: "Ready" };
  private annotations: AnnotationItem[] = [];
  private nextAnnId = 1;
  private pendingDimFirstPick: PickEvent | null = null;
  private waitingForAgent = false;

  // DOM refs
  private connDot!: HTMLElement;
  private connLabel!: HTMLElement;
  private modelLabel!: HTMLElement;
  private revSelect!: HTMLSelectElement;
  private healthBadge!: HTMLElement;
  private viewportsEl!: HTMLElement;
  private brepHudText!: HTMLElement;
  private brepHudHint!: HTMLElement;
  private queueCountEl!: HTMLElement;
  private queueListEl!: HTMLElement;
  private globalPromptEl!: HTMLTextAreaElement;
  private commitBtn!: HTMLButtonElement;
  private exportHtmlBtn!: HTMLButtonElement;

  mount(root: HTMLElement): void {
    root.innerHTML = `
      <div class="os-shell">
        <header class="os-topbar">
          <div class="os-top-left">
            <span class="os-brand">◈ Offshape</span>
            <span class="os-conn-pill">
              <span class="os-dot" id="os-conn-dot"></span>
              <span id="os-conn-label">Initializing...</span>
            </span>
            <span id="os-model-label" style="color:var(--os-muted);font-family:monospace;font-size:12px;">—</span>
            <select id="os-rev-select" class="os-select" title="Revision History">
              <option value="0">rev 0</option>
            </select>
            <span id="os-health-badge" class="os-health-badge">No Build</span>
          </div>
          <div class="os-top-center">
            <div class="os-seg-group" id="os-layout-group">
              <button type="button" class="os-seg-btn active" data-layout="3d">3D Assembly</button>
              <button type="button" class="os-seg-btn" data-layout="2d">2D Views</button>
              <button type="button" class="os-seg-btn" data-layout="split">Split</button>
            </div>
          </div>
          <div class="os-top-right">
            <button type="button" class="os-btn-sm" id="os-export-html">Export HTML</button>
          </div>
        </header>

        <div class="os-body">
          <aside class="os-toolbar">
            <button type="button" class="os-mode-btn active" data-mode="inspect" title="Inspect B-Rep geometry (double-click face/edge)">
              <span class="ico">⌖</span>
              <span>Inspect</span>
            </button>
            <button type="button" class="os-mode-btn" data-mode="pin" title="Place topological Pin on Face/Edge">
              <span class="ico">📌</span>
              <span>Pin</span>
            </button>
            <button type="button" class="os-mode-btn" data-mode="dimension" title="Measure exact B-Rep distance between 2 elements">
              <span class="ico">📏</span>
              <span>Dim</span>
            </button>
            <button type="button" class="os-mode-btn" id="os-sketch-trigger" title="Lock camera & draw 2D Konva markup">
              <span class="ico">✏️</span>
              <span>Sketch</span>
            </button>
          </aside>

          <main class="os-center">
            <div class="os-viewports layout-3d" id="os-viewports">
              <div class="os-pane-3d" id="os-pane-3d"></div>
              <div class="os-pane-2d" id="os-pane-2d"></div>
            </div>
            <div class="os-brep-hud">
              <span id="os-brep-text">Double-click any 3D Face or Edge to inspect exact OpenCASCADE B-Rep parameters.</span>
              <span class="os-brep-hint" id="os-brep-hint"></span>
            </div>
          </main>

          <aside class="os-sidebar">
            <div class="os-sidebar-head">
              <span>Annotation Queue (<span id="os-queue-count">0</span>)</span>
              <button type="button" class="os-btn-sm" id="os-clear-queue">Clear</button>
            </div>
            <div class="os-queue-list" id="os-queue-list"></div>
            <div class="os-commit-box">
              <textarea id="os-global-prompt" class="os-global-prompt" placeholder="Global prompt: describe a new part from scratch (0→1) or add overall instructions for your queued annotations..."></textarea>
              <div class="os-commit-footer">
                <span style="font-size:11px;color:var(--os-muted);" id="os-commit-hint">Atomic commit to .offshape/commits/</span>
                <button type="button" class="os-btn-primary" id="os-commit-btn">Commit (0)</button>
              </div>
            </div>
          </aside>
        </div>
      </div>
    `;

    this.connDot = root.querySelector("#os-conn-dot")!;
    this.connLabel = root.querySelector("#os-conn-label")!;
    this.modelLabel = root.querySelector("#os-model-label")!;
    this.revSelect = root.querySelector("#os-rev-select")!;
    this.healthBadge = root.querySelector("#os-health-badge")!;
    this.viewportsEl = root.querySelector("#os-viewports")!;
    this.brepHudText = root.querySelector("#os-brep-text")!;
    this.brepHudHint = root.querySelector("#os-brep-hint")!;
    this.queueCountEl = root.querySelector("#os-queue-count")!;
    this.queueListEl = root.querySelector("#os-queue-list")!;
    this.globalPromptEl = root.querySelector("#os-global-prompt")!;
    this.commitBtn = root.querySelector("#os-commit-btn")!;
    this.exportHtmlBtn = root.querySelector("#os-export-html")!;

    this.viewer3d = new CadViewport3D(root.querySelector("#os-pane-3d")!, (ev) =>
      this.handlePick(ev)
    );
    this.views2d = new Views2DPanel(root.querySelector("#os-pane-2d")!);

    this.bindUiEvents(root);
    this.renderQueue();
    this.bootstrapConnection();
  }

  private bindUiEvents(root: HTMLElement): void {
    root.querySelector("#os-layout-group")!.addEventListener("click", (e) => {
      const btn = (e.target as HTMLElement).closest("[data-layout]") as HTMLElement | null;
      if (!btn) return;
      this.layout = btn.dataset.layout as LayoutMode;
      this.viewportsEl.className = `os-viewports layout-${this.layout}`;
      root.querySelectorAll("[data-layout]").forEach((el) => el.classList.remove("active"));
      btn.classList.add("active");
      if (this.layout !== "3d") {
        window.setTimeout(() => this.views2d.resetTransform(), 30);
      }
    });

    root.querySelectorAll("[data-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.mode = (btn as HTMLElement).dataset.mode as ToolMode;
        this.pendingDimFirstPick = null;
        root.querySelectorAll("[data-mode]").forEach((el) => el.classList.remove("active"));
        btn.classList.add("active");
        this.updateModeHint();
      });
    });

    root.querySelector("#os-sketch-trigger")!.addEventListener("click", () => {
      void this.openSketch2D();
    });

    this.revSelect.addEventListener("change", () => {
      const rev = Number(this.revSelect.value);
      if (rev > 0 && this.client) {
        this.client.requestRev(rev);
      }
    });

    root.querySelector("#os-clear-queue")!.addEventListener("click", () => {
      this.annotations = [];
      this.pendingDimFirstPick = null;
      this.renderQueue();
      this.viewer3d.setAnnotations(this.annotations);
    });

    this.globalPromptEl.addEventListener("input", () => this.updateCommitButton());
    this.commitBtn.addEventListener("click", () => void this.submitCommit());
    this.exportHtmlBtn.addEventListener("click", () => this.exportSingleFileHtml());
  }

  private bootstrapConnection(): void {
    // 1. Offline standalone bundle mode
    if (window.__OFFSHAPE_OFFLINE_DATA__) {
      const data = window.__OFFSHAPE_OFFLINE_DATA__;
      this.isOffline = true;
      this.connState = "offline";
      this.updateTopStatus();
      this.applySceneBundle({
        rev: data.rev || 1,
        revs: [data.rev || 1],
        scene: data.scene,
        topology: data.topology || {},
        views_svg: data.views_svg || "",
        report: data.report,
      });
      this.commitBtn.disabled = true;
      this.commitBtn.textContent = "Offline Preview";
      return;
    }

    // 2. Live WebSocket bridge via URL #hash (local or GitHub Pages)
    const conn = parseHashConnection();
    if (!conn) {
      this.isOffline = true;
      this.connState = "offline";
      this.status = {
        state: "idle",
        seq: 0,
        message: "Static Viewer (pass #token=... or #ws=...&token=... to connect)",
      };
      this.updateTopStatus();
      this.updateCommitButton();
      return;
    }

    this.client = new BridgeClient(conn, {
      onConnectionChange: (st) => {
        this.connState = st;
        this.updateTopStatus();
        this.updateCommitButton();
      },
      onHello: (info) => {
        if (info.status) this.status = info.status;
        this.updateTopStatus();
      },
      onScene: (bundle) => {
        const preserveCam = this.currentBundle.rev > 0 && bundle.rev !== this.currentBundle.rev;
        this.waitingForAgent = false;
        this.applySceneBundle(bundle, preserveCam);
        this.updateTopStatus();
        this.updateCommitButton();
      },
      onStatus: (st) => {
        this.status = st;
        if (st.state === "idle") {
          this.waitingForAgent = false;
        }
        this.updateTopStatus();
        this.updateCommitButton();
      },
      onCommitAck: (ack) => {
        this.annotations = [];
        this.pendingDimFirstPick = null;
        this.globalPromptEl.value = "";
        this.waitingForAgent = true;
        this.status = {
          state: "working",
          seq: ack.seq,
          message: `Commit #${ack.seq} sent — waiting for Agent...`,
        };
        this.renderQueue();
        this.viewer3d.setAnnotations(this.annotations);
        this.updateTopStatus();
        this.updateCommitButton();
      },
      onError: (msg) => {
        this.status = { state: "error", seq: this.status.seq, message: msg };
        this.updateTopStatus();
      },
    });
    this.client.connect();
  }

  private applySceneBundle(bundle: SceneBundle, preserveCamera = false): void {
    this.currentBundle = bundle;
    this.viewer3d.renderScene(bundle.scene, bundle.topology, preserveCamera);
    this.views2d.setSvg(bundle.views_svg);

    const modelName = bundle.report?.model_name || "Bootstrap (empty)";
    this.modelLabel.textContent = modelName;

    const revs = bundle.revs.length > 0 ? bundle.revs : bundle.rev > 0 ? [bundle.rev] : [0];
    this.revSelect.innerHTML = revs
      .slice()
      .reverse()
      .map((r) => `<option value="${r}" ${r === bundle.rev ? "selected" : ""}>rev ${r}</option>`)
      .join("");

    if (!bundle.report) {
      this.healthBadge.className = "os-health-badge";
      this.healthBadge.textContent = "Empty";
    } else if (bundle.report.valid) {
      this.healthBadge.className = "os-health-badge ok";
      this.healthBadge.textContent = `✓ Valid | ${bundle.report.parts.length} parts | 0 collisions`;
    } else {
      this.healthBadge.className = "os-health-badge err";
      this.healthBadge.textContent = `✕ Invalid | Collision: ${bundle.report.total_collision_mm3.toFixed(2)} mm³`;
    }
  }

  private updateTopStatus(): void {
    if (this.isOffline) {
      this.connDot.className = "os-dot offline";
      this.connLabel.textContent = this.status.message || "Offline Static Mode";
      return;
    }
    if (this.connState === "connected") {
      if (this.status.state === "working" || this.waitingForAgent) {
        this.connDot.className = "os-dot working";
        this.connLabel.textContent = `Agent working: ${this.status.message}`;
      } else if (this.status.state === "error") {
        this.connDot.className = "os-dot error";
        this.connLabel.textContent = `Error: ${this.status.message}`;
      } else {
        this.connDot.className = "os-dot connected";
        this.connLabel.textContent = this.status.message || "Connected";
      }
    } else if (this.connState === "connecting") {
      this.connDot.className = "os-dot working";
      this.connLabel.textContent = "Connecting to local bridge...";
    } else {
      this.connDot.className = "os-dot error";
      this.connLabel.textContent = "Disconnected — retrying...";
    }
  }

  private updateModeHint(): void {
    if (this.mode === "pin") {
      this.brepHudHint.textContent = "📌 Pin mode: double-click any Face/Edge to place a numbered pin";
    } else if (this.mode === "dimension") {
      this.brepHudHint.textContent = this.pendingDimFirstPick
        ? `📏 Pick 2nd Face/Edge (1st: ${this.pendingDimFirstPick.entityId})`
        : "📏 Dimension mode: double-click 1st Face/Edge, then 2nd Face/Edge";
    } else {
      this.brepHudHint.textContent = "";
    }
  }

  private handlePick(ev: PickEvent): void {
    const summary = formatTopologySummary(ev.entry);
    this.brepHudText.textContent = `${ev.entityId} | ${summary} | Pick (${ev.pickXyz.map((n) => n.toFixed(1)).join(", ")})`;

    if (this.mode === "pin") {
      const item: PinAnnotation = {
        id: this.nextAnnId++,
        type: "pin",
        entity_id: ev.entityId,
        pick_xyz_mm: ev.pickXyz,
        drag_delta_mm: [0, 0, 0],
        brep_info: ev.entry,
        comment: "",
        camera: this.viewer3d.getCameraSnapshot(),
      };
      this.annotations.push(item);
      this.renderQueue();
      this.viewer3d.setAnnotations(this.annotations);
      this.focusLastCommentInput();
    } else if (this.mode === "dimension") {
      if (!this.pendingDimFirstPick) {
        this.pendingDimFirstPick = ev;
        this.updateModeHint();
      } else {
        const first = this.pendingDimFirstPick;
        this.pendingDimFirstPick = null;
        const meas = computeAnalyticDistance(first.entry, first.pickXyz, ev.entry, ev.pickXyz);
        const item: DimensionAnnotation = {
          id: this.nextAnnId++,
          type: "dimension",
          entity_a: first.entityId,
          entity_b: ev.entityId,
          point_a_mm: meas.point_a_mm,
          point_b_mm: meas.point_b_mm,
          current_mm: meas.distance_mm,
          method: meas.method,
          brep_a: first.entry,
          brep_b: ev.entry,
          comment: `Current ${meas.distance_mm.toFixed(2)} mm -> target: `,
          camera: this.viewer3d.getCameraSnapshot(),
        };
        this.annotations.push(item);
        this.renderQueue();
        this.viewer3d.setAnnotations(this.annotations);
        this.updateModeHint();
        this.focusLastCommentInput();
      }
    }
  }

  private async openSketch2D(): Promise<void> {
    const sourceView: "3d" | "2d" = this.layout === "2d" ? "2d" : "3d";
    const bgPng =
      sourceView === "2d"
        ? await this.views2d.capturePng()
        : await this.viewer3d.captureOverviewPng();

    if (!bgPng) {
      window.alert("No rendered viewport available to sketch on yet.");
      return;
    }

    const cam = sourceView === "3d" ? this.viewer3d.getCameraSnapshot() : null;
    const res = await this.sketchOverlay.open(bgPng);
    if (!res) return;

    const item: SketchAnnotation = {
      id: this.nextAnnId++,
      type: "sketch",
      source_view: sourceView,
      comment: res.comment,
      sketch_png_base64: res.pngDataUrl,
      camera: cam,
    };
    this.annotations.push(item);
    this.renderQueue();
  }

  private focusLastCommentInput(): void {
    const inputs = this.queueListEl.querySelectorAll<HTMLTextAreaElement>(".os-card-input");
    const last = inputs[inputs.length - 1];
    if (last) last.focus();
  }

  private renderQueue(): void {
    this.queueCountEl.textContent = String(this.annotations.length);
    this.updateCommitButton();

    if (this.annotations.length === 0) {
      this.queueListEl.innerHTML = `<div class="os-queue-empty">No queued annotations.<br/>Use <strong>📌 Pin</strong>, <strong>📏 Dim</strong>, or <strong>✏️ Sketch</strong>, or write a Global Prompt below.</div>`;
      return;
    }

    this.queueListEl.innerHTML = "";
    for (const item of this.annotations) {
      const card = document.createElement("div");
      card.className = "os-card";

      const head = document.createElement("div");
      head.className = "os-card-head";
      head.title = "Click to jump back to captured camera view";
      head.innerHTML = `
        <span class="os-card-tag ${item.type}">#${item.id} ${item.type.toUpperCase()}</span>
        <button type="button" class="os-btn-sm" data-del="${item.id}" style="padding:1px 6px;">✕</button>
      `;
      head.addEventListener("click", (e) => {
        if ((e.target as HTMLElement).closest("[data-del]")) {
          this.annotations = this.annotations.filter((a) => a.id !== item.id);
          this.renderQueue();
          this.viewer3d.setAnnotations(this.annotations);
          return;
        }
        if (item.camera) {
          this.viewer3d.restoreCameraSnapshot(item.camera);
        }
      });
      card.appendChild(head);

      const meta = document.createElement("div");
      meta.className = "os-card-meta";
      if (item.type === "pin") {
        meta.textContent = `${item.entity_id} — ${formatTopologySummary(item.brep_info)}`;
      } else if (item.type === "dimension") {
        meta.textContent = `${item.entity_a} ↔ ${item.entity_b} = ${item.current_mm.toFixed(2)} mm (${item.method})`;
      } else {
        meta.textContent = `Locked ${item.source_view.toUpperCase()} Konva markup`;
      }
      card.appendChild(meta);

      if (item.type === "pin") {
        const delta = item.drag_delta_mm ?? [0, 0, 0];
        const deltaRow = document.createElement("div");
        deltaRow.className = "os-delta-row";
        deltaRow.innerHTML = `
          <span>Δmm:</span>
          <input type="number" step="0.5" value="${delta[0]}" data-axis="0" title="Delta X (mm)" />
          <input type="number" step="0.5" value="${delta[1]}" data-axis="1" title="Delta Y (mm)" />
          <input type="number" step="0.5" value="${delta[2]}" data-axis="2" title="Delta Z (mm)" />
        `;
        deltaRow.querySelectorAll("input").forEach((inp) => {
          inp.addEventListener("change", () => {
            const ax = Number(inp.dataset.axis);
            const cur = item.drag_delta_mm ?? [0, 0, 0];
            cur[ax] = Number(inp.value) || 0;
            item.drag_delta_mm = cur;
            this.viewer3d.setAnnotations(this.annotations);
          });
        });
        card.appendChild(deltaRow);
      }

      if (item.type === "sketch") {
        const img = document.createElement("img");
        img.className = "os-sketch-thumb";
        img.src = item.sketch_png_base64;
        card.appendChild(img);
      }

      const ta = document.createElement("textarea");
      ta.className = "os-card-input";
      ta.placeholder = "Describe the requested geometric edit...";
      ta.value = item.comment;
      ta.addEventListener("input", () => {
        item.comment = ta.value;
      });
      card.appendChild(ta);

      this.queueListEl.appendChild(card);
    }
  }

  private updateCommitButton(): void {
    const count = this.annotations.length;
    const hasPrompt = this.globalPromptEl.value.trim().length > 0;
    if (this.isOffline) {
      this.commitBtn.disabled = true;
      return;
    }
    this.commitBtn.textContent = this.waitingForAgent
      ? "Waiting for Agent..."
      : `Commit (${count})`;
    this.commitBtn.disabled =
      this.connState !== "connected" || (count === 0 && !hasPrompt);
  }

  private async submitCommit(): Promise<void> {
    if (!this.client) return;
    this.commitBtn.disabled = true;
    this.commitBtn.textContent = "Capturing & Sending...";

    const overviewPng = await this.viewer3d.captureOverviewPng();
    const ok = this.client.send({
      type: "commit",
      scene_rev: this.currentBundle.rev,
      global_prompt: this.globalPromptEl.value.trim(),
      overview_png_base64: overviewPng,
      camera: this.viewer3d.getCameraSnapshot(),
      annotations: this.annotations,
    });

    if (!ok) {
      this.status = { state: "error", seq: this.status.seq, message: "WebSocket not connected" };
      this.updateTopStatus();
      this.updateCommitButton();
    }
  }

  private exportSingleFileHtml(): void {
    if (this.client && !this.isOffline) {
      window.open(this.client.exportHtmlUrl(this.currentBundle.rev), "_blank");
      return;
    }
    // Offline fallback: clone current document with embedded offline data
    const payload = {
      mode: "offline",
      model_name: this.currentBundle.report?.model_name || "offshape",
      rev: this.currentBundle.rev,
      scene: this.currentBundle.scene,
      topology: this.currentBundle.topology,
      views_svg: this.currentBundle.views_svg,
      report: this.currentBundle.report,
    };
    const blob = new Blob(
      [
        `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Offshape Offline</title>` +
          `<script>window.__OFFSHAPE_OFFLINE_DATA__=${JSON.stringify(payload).replace(/<\//g, "<\\/")};</script>` +
          `</head><body>${this.currentBundle.views_svg}</body></html>`,
      ],
      { type: "text/html;charset=utf-8" }
    );
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "offshape-viewer.html";
    a.click();
    URL.revokeObjectURL(url);
  }
}

const root = document.getElementById("app");
if (root) {
  new OffshapeApp().mount(root);
}
