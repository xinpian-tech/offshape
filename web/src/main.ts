import "three-cad-viewer/css";
import "./styles.css";

import { computeAnalyticDistance, formatTopologySummary } from "./geometryMath.js";
import { SketchOverlay } from "./sketchLayer.js";
import type {
  AnnotationItem,
  DimensionAnnotation,
  PinAnnotation,
  SceneBundle,
  ServerStatus,
  SketchAnnotation,
  Vec3,
} from "./types.js";
import { CadViewport3D, type PickEvent } from "./viewer3d.js";
import { Views2DPanel } from "./views2d.js";
import {
  BridgeClient,
  parseHashConnection,
  type ConnectionState,
  type SavedSnapshots,
} from "./wsClient.js";

type ToolMode = "inspect" | "pin" | "dimension";
type LayoutMode = "3d" | "2d" | "split";

const ICON_MARK = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" aria-hidden="true"><polygon points="8,1.5 14,4.8 14,11.2 8,14.5 2,11.2 2,4.8"/><path d="M8 8V14.5M8 8L14 4.8M8 8L2 4.8"/></svg>`;
const ICON_POPUP_ARROWS = `<svg viewBox="0 0 10 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 4.2L5 1.8L7.5 4.2M2.5 7.8L5 10.2L7.5 7.8"/></svg>`;
const ICON_INSPECT = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="4.5"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2"/></svg>`;
const ICON_PIN = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 14s4.2-4.2 4.2-7.5a4.2 4.2 0 10-8.4 0C3.8 9.8 8 14 8 14z"/><circle cx="8" cy="6.5" r="1.4"/></svg>`;
const ICON_MEASURE = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 10.5L10.5 2.5L13.5 5.5L5.5 13.5z"/><path d="M5.5 7.5l1.2 1.2M7.8 5.2L9 6.4"/></svg>`;
const ICON_SKETCH = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 13.5l2.6-.7 7.8-7.8-1.9-1.9-7.8 7.8-.7 2.6z"/></svg>`;
const ICON_SHARE = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2.2v7.3M5.3 4.8L8 2.2l2.7 2.6"/><path d="M3.5 7.8v4.7h9V7.8"/></svg>`;
const ICON_CLOSE = `<svg viewBox="0 0 12 12" width="10" height="10" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6"/></svg>`;

function fmtVec3(v: Vec3): string {
  return `(${v[0].toFixed(2)}, ${v[1].toFixed(2)}, ${v[2].toFixed(2)})`;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to textarea fallback
    }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  document.body.removeChild(ta);
  return ok;
}

class OffshapeApp {
  private client: BridgeClient | null = null;
  private viewer3d!: CadViewport3D;
  private views2d!: Views2DPanel;
  private sketchOverlay = new SketchOverlay();

  private mode: ToolMode = "inspect";
  private layout: LayoutMode = "3d";
  private isOffline = false;
  private connState: ConnectionState = "offline";
  private sessionModelPath = "";
  private currentBundle: SceneBundle = {
    rev: 0,
    revs: [],
    scene: null,
    topology: {},
    views_svg: "",
    report: null,
  };
  private status: ServerStatus = { state: "idle", message: "Ready" };
  private annotations: AnnotationItem[] = [];
  private selectedAnnId: number | null = null;
  private nextAnnId = 1;
  private pendingDimFirstPick: PickEvent | null = null;
  private copyFeedbackTimer: number | null = null;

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
  private copyBtn!: HTMLButtonElement;
  private reviewStatusEl!: HTMLElement;
  private exportHtmlBtn!: HTMLButtonElement;

  mount(root: HTMLElement): void {
    root.innerHTML = `
      <div class="os-shell">
        <header class="os-toolbar" role="toolbar" aria-label="Workspace toolbar">
          <div class="os-bar-left">
            <span class="os-brand">${ICON_MARK}<span>Offshape</span></span>
            <span class="os-vsep" aria-hidden="true"></span>
            <span id="os-model-label" class="os-doc-name" title="Active CAD model">Untitled</span>
            <div class="os-popup-wrap" title="Switch revision">
              <select id="os-rev-select" class="os-popup-select" aria-label="Revision">
                <option value="0">Rev 0</option>
              </select>
              <span class="os-popup-cap" aria-hidden="true">${ICON_POPUP_ARROWS}</span>
            </div>
            <span id="os-health-badge" class="os-status-chip">No Build</span>
          </div>

          <div class="os-bar-center">
            <div class="os-segmented" id="os-layout-group" role="tablist" aria-label="Viewport layout">
              <button type="button" class="os-seg-btn active" role="tab" aria-selected="true" data-layout="3d">3D Assembly</button>
              <button type="button" class="os-seg-btn" role="tab" aria-selected="false" data-layout="2d">2D Views</button>
              <button type="button" class="os-seg-btn" role="tab" aria-selected="false" data-layout="split">Split</button>
            </div>
          </div>

          <div class="os-bar-right">
            <div class="os-segmented os-segmented--auto" id="os-mode-group" role="radiogroup" aria-label="Annotation mode">
              <button type="button" class="os-seg-btn active" role="radio" aria-checked="true" data-mode="inspect" title="Double-click a face or edge to inspect exact geometry">
                ${ICON_INSPECT}<span>Inspect</span>
              </button>
              <button type="button" class="os-seg-btn" role="radio" aria-checked="false" data-mode="pin" title="Place a numbered pin on a face or edge">
                ${ICON_PIN}<span>Pin</span>
              </button>
              <button type="button" class="os-seg-btn" role="radio" aria-checked="false" data-mode="dimension" title="Measure exact distance between two elements">
                ${ICON_MEASURE}<span>Measure</span>
              </button>
            </div>

            <button type="button" class="os-tb-btn" id="os-sketch-trigger" title="Lock view and draw 2D markup">
              ${ICON_SKETCH}<span>Sketch…</span>
            </button>

            <button type="button" class="os-tb-btn" id="os-export-html" title="Download standalone offline HTML viewer">
              ${ICON_SHARE}<span>Export HTML</span>
            </button>

            <span class="os-status-chip" title="Local server connection status">
              <span class="os-dot" id="os-conn-dot"></span>
              <span id="os-conn-label">Connecting…</span>
            </span>
          </div>
        </header>

        <div class="os-body">
          <main class="os-center">
            <div class="os-viewports layout-3d" id="os-viewports">
              <div class="os-pane-3d" id="os-pane-3d"></div>
              <div class="os-pane-2d" id="os-pane-2d"></div>
            </div>
            <footer class="os-statusbar" aria-live="polite">
              <span class="os-status-brep" id="os-brep-text">Double-click a 3D face or edge to inspect exact B-Rep geometry.</span>
              <span class="os-status-hint" id="os-brep-hint"></span>
            </footer>
          </main>

          <aside class="os-sidebar" aria-label="Review annotations">
            <div class="os-sidebar-head">
              <div class="os-sidebar-title-wrap">
                <span class="os-sidebar-heading">Annotations</span>
                <span class="os-count-pill" id="os-queue-count">0</span>
              </div>
              <button type="button" class="os-btn os-btn--small" id="os-clear-queue">Clear</button>
            </div>

            <div class="os-queue-list" id="os-queue-list"></div>

            <div class="os-review-box">
              <label class="os-field-label" for="os-global-prompt">Review notes:</label>
              <textarea id="os-global-prompt" class="os-textarea os-global-prompt" placeholder="Describe a new part or summarize changes for the annotations above…"></textarea>
              <div class="os-review-footer">
                <span class="os-review-status" id="os-review-status">Copies prompt for any AI</span>
                <button type="button" class="os-btn os-btn-primary" id="os-copy-btn">Copy Prompt</button>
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
    this.copyBtn = root.querySelector("#os-copy-btn")!;
    this.reviewStatusEl = root.querySelector("#os-review-status")!;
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
      root.querySelectorAll("[data-layout]").forEach((el) => {
        el.classList.remove("active");
        el.setAttribute("aria-selected", "false");
      });
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      if (this.layout !== "3d") {
        window.setTimeout(() => this.views2d.resetTransform(), 30);
      }
    });

    root.querySelector("#os-mode-group")!.addEventListener("click", (e) => {
      const btn = (e.target as HTMLElement).closest("[data-mode]") as HTMLElement | null;
      if (!btn) return;
      this.mode = btn.dataset.mode as ToolMode;
      this.pendingDimFirstPick = null;
      root.querySelectorAll("[data-mode]").forEach((el) => {
        el.classList.remove("active");
        el.setAttribute("aria-checked", "false");
      });
      btn.classList.add("active");
      btn.setAttribute("aria-checked", "true");
      this.updateModeHint();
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
      this.selectedAnnId = null;
      this.pendingDimFirstPick = null;
      this.renderQueue();
      this.viewer3d.setAnnotations(this.annotations);
    });

    this.globalPromptEl.addEventListener("input", () => this.updateCopyButton());
    this.copyBtn.addEventListener("click", () => void this.copyReviewPrompt());
    this.exportHtmlBtn.addEventListener("click", () => this.exportSingleFileHtml());

    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && this.pendingDimFirstPick) {
        this.pendingDimFirstPick = null;
        this.updateModeHint();
      }
    });
  }

  private bootstrapConnection(): void {
    // 1. Offline standalone bundle mode
    if (window.__OFFSHAPE_OFFLINE_DATA__) {
      const data = window.__OFFSHAPE_OFFLINE_DATA__;
      this.isOffline = true;
      this.connState = "offline";
      this.status = { state: "idle", message: "Offline Preview" };
      this.updateTopStatus();
      this.applySceneBundle({
        rev: data.rev || 1,
        revs: [data.rev || 1],
        scene: data.scene,
        topology: data.topology || {},
        views_svg: data.views_svg || "",
        report: data.report,
      });
      this.reviewStatusEl.textContent = "Copies text prompt (offline)";
      this.updateCopyButton();
      return;
    }

    // 2. Live preview bridge via URL #hash (local or GitHub Pages)
    const conn = parseHashConnection();
    if (!conn) {
      this.isOffline = true;
      this.connState = "offline";
      this.status = { state: "idle", message: "Static Viewer" };
      this.updateTopStatus();
      this.updateCopyButton();
      this.reviewStatusEl.textContent = "Copies text prompt";
      return;
    }

    this.client = new BridgeClient(conn, {
      onConnectionChange: (st) => {
        this.connState = st;
        this.updateTopStatus();
      },
      onHello: (info) => {
        if (info.model_path) this.sessionModelPath = info.model_path;
        if (info.status) this.status = info.status;
        this.updateTopStatus();
      },
      onScene: (bundle) => {
        const preserveCam = this.currentBundle.rev > 0 && bundle.rev !== this.currentBundle.rev;
        this.applySceneBundle(bundle, preserveCam);
        this.updateTopStatus();
      },
      onStatus: (st) => {
        this.status = st;
        this.updateTopStatus();
      },
      onError: (msg) => {
        this.status = { state: "error", message: msg };
        this.updateTopStatus();
      },
    });
    this.client.connect();
  }

  private applySceneBundle(bundle: SceneBundle, preserveCamera = false): void {
    this.currentBundle = bundle;
    this.viewer3d.renderScene(bundle.scene, bundle.topology, preserveCamera);
    this.views2d.setSvg(bundle.views_svg);

    const modelName = bundle.report?.model_name || "Untitled";
    this.modelLabel.textContent = modelName;
    this.modelLabel.title = bundle.report?.model_path || modelName;

    const revs = bundle.revs.length > 0 ? bundle.revs : bundle.rev > 0 ? [bundle.rev] : [0];
    this.revSelect.innerHTML = revs
      .slice()
      .reverse()
      .map((r) => `<option value="${r}" ${r === bundle.rev ? "selected" : ""}>Rev ${r}</option>`)
      .join("");

    if (!bundle.report) {
      this.healthBadge.className = "os-status-chip";
      this.healthBadge.textContent = "No Build";
    } else if (bundle.report.valid) {
      this.healthBadge.className = "os-status-chip is-ok";
      this.healthBadge.textContent = `Valid · ${bundle.report.parts.length} parts · 0 collisions`;
    } else {
      this.healthBadge.className = "os-status-chip is-err";
      this.healthBadge.textContent = `Invalid · ${bundle.report.total_collision_mm3.toFixed(2)} mm³ overlap`;
    }
  }

  private updateTopStatus(): void {
    if (this.isOffline) {
      this.connDot.className = "os-dot offline";
      this.connLabel.textContent = this.status.message || "Offline Preview";
      return;
    }
    if (this.connState === "connected") {
      if (this.status.state === "working") {
        this.connDot.className = "os-dot working";
        this.connLabel.textContent = this.status.message || "Building…";
      } else if (this.status.state === "error") {
        this.connDot.className = "os-dot error";
        this.connLabel.textContent = this.status.message || "Build failed";
      } else {
        this.connDot.className = "os-dot connected";
        this.connLabel.textContent = this.status.message || "Connected";
      }
    } else if (this.connState === "connecting") {
      this.connDot.className = "os-dot working";
      this.connLabel.textContent = "Connecting…";
    } else {
      this.connDot.className = "os-dot error";
      this.connLabel.textContent = "Disconnected";
    }
  }

  private updateModeHint(): void {
    if (this.mode === "pin") {
      this.brepHudHint.textContent = "Pin mode: double-click a face or edge";
    } else if (this.mode === "dimension") {
      this.brepHudHint.textContent = this.pendingDimFirstPick
        ? `Select second element (first: ${this.pendingDimFirstPick.entityId})`
        : "Measure mode: double-click two elements";
    } else {
      this.brepHudHint.textContent = "";
    }
  }

  private handlePick(ev: PickEvent): void {
    const summary = formatTopologySummary(ev.entry);
    this.brepHudText.textContent = `${ev.entityId} · ${summary} · (${ev.pickXyz.map((n) => n.toFixed(1)).join(", ")}) mm`;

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
      this.selectedAnnId = item.id;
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
          comment: `Current ${meas.distance_mm.toFixed(2)} mm → target: `,
          camera: this.viewer3d.getCameraSnapshot(),
        };
        this.annotations.push(item);
        this.selectedAnnId = item.id;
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
      this.brepHudHint.textContent = "Load a model before creating a sketch";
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
    this.selectedAnnId = item.id;
    this.renderQueue();
  }

  private focusLastCommentInput(): void {
    const inputs = this.queueListEl.querySelectorAll<HTMLTextAreaElement>(".os-card-note");
    const last = inputs[inputs.length - 1];
    if (last) last.focus();
  }

  private renderQueue(): void {
    this.queueCountEl.textContent = String(this.annotations.length);
    this.updateCopyButton();

    if (this.annotations.length === 0) {
      this.queueListEl.innerHTML = `<div class="os-queue-empty">No annotations yet.<br/>Use <strong>Pin</strong>, <strong>Measure</strong>, or <strong>Sketch…</strong> in the toolbar, or write review notes below.</div>`;
      return;
    }

    this.queueListEl.innerHTML = "";
    for (const item of this.annotations) {
      const card = document.createElement("div");
      card.className = `os-card${item.id === this.selectedAnnId ? " is-selected" : ""}`;

      const typeLabel =
        item.type === "pin" ? "Pin" : item.type === "dimension" ? "Dimension" : "Sketch";

      const head = document.createElement("div");
      head.className = "os-card-head";
      head.title = "Click to restore captured camera angle";
      head.innerHTML = `
        <span class="os-card-title">
          <span class="os-type-dot ${item.type}" aria-hidden="true"></span>
          <span>#${item.id} ${typeLabel}</span>
        </span>
        <button type="button" class="os-icon-close" data-del="${item.id}" aria-label="Remove annotation #${item.id}" title="Remove annotation">${ICON_CLOSE}</button>
      `;
      head.addEventListener("click", (e) => {
        if ((e.target as HTMLElement).closest("[data-del]")) {
          this.annotations = this.annotations.filter((a) => a.id !== item.id);
          if (this.selectedAnnId === item.id) this.selectedAnnId = null;
          this.renderQueue();
          this.viewer3d.setAnnotations(this.annotations);
          return;
        }
        this.selectedAnnId = item.id;
        this.renderQueue();
        if (item.camera) {
          this.viewer3d.restoreCameraSnapshot(item.camera);
        }
      });
      card.appendChild(head);

      const body = document.createElement("div");
      body.className = "os-card-body";

      const meta = document.createElement("div");
      meta.className = "os-card-meta";
      if (item.type === "pin") {
        meta.textContent = `${item.entity_id} — ${formatTopologySummary(item.brep_info)}`;
      } else if (item.type === "dimension") {
        meta.textContent = `${item.entity_a} ↔ ${item.entity_b} = ${item.current_mm.toFixed(2)} mm (${item.method})`;
      } else {
        meta.textContent = `Locked ${item.source_view.toUpperCase()} markup`;
      }
      body.appendChild(meta);

      if (item.type === "pin") {
        const delta = item.drag_delta_mm ?? [0, 0, 0];
        const deltaRow = document.createElement("div");
        deltaRow.className = "os-delta-row";
        deltaRow.innerHTML = `
          <span>Offset:</span>
          <span class="os-delta-field"><label>X:</label><input type="number" class="os-input" step="0.5" value="${delta[0]}" data-axis="0" aria-label="Delta X in millimeters" /></span>
          <span class="os-delta-field"><label>Y:</label><input type="number" class="os-input" step="0.5" value="${delta[1]}" data-axis="1" aria-label="Delta Y in millimeters" /></span>
          <span class="os-delta-field"><label>Z:</label><input type="number" class="os-input" step="0.5" value="${delta[2]}" data-axis="2" aria-label="Delta Z in millimeters" /></span>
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
        body.appendChild(deltaRow);
      }

      if (item.type === "sketch") {
        const img = document.createElement("img");
        img.className = "os-sketch-thumb";
        img.alt = `Sketch #${item.id}`;
        img.src = item.sketch_png_base64;
        body.appendChild(img);
      }

      const ta = document.createElement("textarea");
      ta.className = "os-textarea os-card-note";
      ta.placeholder = "Describe the requested geometric edit…";
      ta.value = item.comment;
      ta.addEventListener("input", () => {
        item.comment = ta.value;
      });
      body.appendChild(ta);

      card.appendChild(body);
      this.queueListEl.appendChild(card);
    }
  }

  private updateCopyButton(): void {
    const count = this.annotations.length;
    const hasPrompt = this.globalPromptEl.value.trim().length > 0;
    this.copyBtn.textContent = count > 0 ? `Copy Prompt (${count})` : "Copy Prompt";
    this.copyBtn.disabled = count === 0 && !hasPrompt;
  }

  private formatReviewPrompt(snapshots: SavedSnapshots | null): string {
    const modelPath =
      this.currentBundle.report?.model_path ||
      this.sessionModelPath ||
      this.currentBundle.report?.model_name ||
      "model.py";
    const rev = this.currentBundle.rev;
    const report = this.currentBundle.report;
    const notes = this.globalPromptEl.value.trim();

    const lines: string[] = [];
    lines.push("## Offshape CAD Review Request");
    lines.push(`- **Model:** \`${modelPath}\`${rev > 0 ? ` (Rev ${rev})` : " (new model)"}`);

    if (report) {
      const partList = report.parts.map((p) => p.name).join(", ");
      const statusStr = report.valid
        ? `Valid (${report.parts.length} parts, 0 collisions)`
        : `Invalid (total collision: ${report.total_collision_mm3.toFixed(4)} mm³)`;
      lines.push(`- **Build Status:** ${statusStr}`);
      if (partList) lines.push(`- **Parts:** ${partList}`);
      if (report.collisions.length > 0) {
        const cols = report.collisions
          .map((c) => `${c.part_a} ↔ ${c.part_b}: ${c.volume_mm3.toFixed(4)} mm³`)
          .join("; ");
        lines.push(`- **Collisions:** ${cols}`);
      }
    }

    if (snapshots?.overview_path) {
      lines.push(`- **Annotated 3D Overview:** \`${snapshots.overview_path}\``);
    }

    if (notes) {
      lines.push("");
      lines.push("### Review Notes");
      lines.push(notes);
    }

    if (this.annotations.length > 0) {
      lines.push("");
      lines.push("### Annotations");
      for (const item of this.annotations) {
        if (item.type === "pin") {
          const summary = formatTopologySummary(item.brep_info);
          const delta = item.drag_delta_mm;
          const hasDelta = delta && delta.some((v) => Math.abs(v) > 1e-4);
          lines.push(`- **#${item.id} Pin** on \`${item.entity_id}\` (${summary})`);
          lines.push(`  - Pick point: ${fmtVec3(item.pick_xyz_mm)} mm`);
          if (hasDelta && delta) {
            lines.push(`  - Requested offset: Δ=${fmtVec3(delta)} mm`);
          }
          if (item.comment.trim()) {
            lines.push(`  - Request: ${item.comment.trim()}`);
          }
        } else if (item.type === "dimension") {
          lines.push(
            `- **#${item.id} Measure** \`${item.entity_a}\` ↔ \`${item.entity_b}\`: **${item.current_mm.toFixed(2)} mm** (${item.method})`
          );
          lines.push(
            `  - Points: A=${fmtVec3(item.point_a_mm)} mm, B=${fmtVec3(item.point_b_mm)} mm`
          );
          if (item.comment.trim()) {
            lines.push(`  - Request: ${item.comment.trim()}`);
          }
        } else {
          const sketchPath = snapshots?.sketch_paths?.[String(item.id)];
          lines.push(`- **#${item.id} Sketch** (${item.source_view.toUpperCase()} view)`);
          if (sketchPath) {
            lines.push(`  - Image: \`${sketchPath}\``);
          }
          if (item.comment.trim()) {
            lines.push(`  - Request: ${item.comment.trim()}`);
          }
        }
      }
    }

    lines.push("");
    lines.push("### Verification");
    lines.push(
      `Please edit \`${modelPath}\` (using \`build123d\`) to address the request above, then run \`offshape build ${modelPath}\` and verify \`valid == true\` with \`0.0 mm³\` collisions.`
    );
    return lines.join("\n");
  }

  private async copyReviewPrompt(): Promise<void> {
    this.copyBtn.disabled = true;
    this.copyBtn.textContent = "Copying…";

    let saved: SavedSnapshots | null = null;
    if (this.client && !this.isOffline && this.connState === "connected") {
      const has3d = this.currentBundle.scene !== null;
      const sketches = this.annotations
        .filter((a): a is SketchAnnotation => a.type === "sketch")
        .map((a) => ({ id: a.id, png_base64: a.sketch_png_base64 }));
      const overviewPng = has3d ? await this.viewer3d.captureOverviewPng() : null;
      if (overviewPng || sketches.length > 0) {
        try {
          saved = await this.client.saveSnapshots({
            overview_png_base64: overviewPng,
            sketches,
          });
        } catch {
          saved = null;
        }
      }
    }

    const promptText = this.formatReviewPrompt(saved);
    const copied = await copyTextToClipboard(promptText);

    if (this.copyFeedbackTimer !== null) {
      window.clearTimeout(this.copyFeedbackTimer);
    }

    if (copied) {
      this.reviewStatusEl.textContent = saved?.snapshot_dir
        ? "Prompt copied (snapshots saved)"
        : "Prompt copied to clipboard";
      this.copyBtn.textContent = "Copied";
    } else {
      this.reviewStatusEl.textContent = "Clipboard access blocked";
    }

    this.copyFeedbackTimer = window.setTimeout(() => {
      this.copyFeedbackTimer = null;
      this.updateCopyButton();
    }, 1800);
  }

  private exportSingleFileHtml(): void {
    if (this.client && !this.isOffline) {
      window.open(this.client.exportHtmlUrl(this.currentBundle.rev), "_blank");
      return;
    }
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
