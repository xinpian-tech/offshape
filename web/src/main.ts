import "three-cad-viewer/css";
import "./styles.css";

import { computeAnalyticDistance, formatTopologySummary } from "./geometryMath.js";
import { SketchOverlay } from "./sketchLayer.js";
import type {
  AnnotationItem,
  AnnotationStatePayload,
  DimensionAnnotation,
  PinAnnotation,
  SceneBundle,
  ScenePayload,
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

interface AnnotationSnapshot {
  items: AnnotationItem[];
  selectedId: number | null;
}

/* Monochrome currentColor template glyphs (<= 19x19 optical bounds, HIG pp. 40, 325-332) */
const ICON_MARK = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" aria-hidden="true"><polygon points="8,1.5 14,4.8 14,11.2 8,14.5 2,11.2 2,4.8"/><path d="M8 8V14.5M8 8L14 4.8M8 8L2 4.8"/></svg>`;
const ICON_POPUP_ARROWS = `<svg viewBox="0 0 10 12" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 4.3L5 1.9L7.5 4.3M2.5 7.7L5 10.1L7.5 7.7"/></svg>`;
/* NSImageNameShareTemplate (HIG pp. 194-195, 331) */
const ICON_SHARE = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 1.8v7.6M5.4 4.3L8 1.8l2.6 2.5"/><path d="M3.5 7.2v6.1h9V7.2"/></svg>`;
/* NSImageNameActionTemplate toothed gear silhouette + pull-down chevron (HIG pp. 192-194, 325, 331) */
const ICON_ACTION_GEAR = `<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path fill-rule="evenodd" clip-rule="evenodd" d="M6.85 1.5h2.3l.32 1.52c.36.13.7.32 1 .56l1.47-.5 1.15 1.99-1.15 1.03c.08.37.12.75.12 1.15 0 .18-.01.36-.04.53l1.19 1.07-1.15 1.99-1.48-.51c-.31.25-.66.45-1.03.59l-.3 1.58h-2.3l-.31-1.56a4.8 4.8 0 01-1.02-.58l-1.49.51-1.15-1.99 1.18-1.06a4.9 4.9 0 01-.04-.58c0-.38.04-.75.12-1.11L2.98 5.09l1.15-1.99 1.48.5c.3-.24.64-.43 1-.56L6.85 1.5zM8 10.2a2.2 2.2 0 100-4.4 2.2 2.2 0 000 4.4z"/></svg>`;
const ICON_CHEVRON_DOWN = `<svg viewBox="0 0 8 6" class="os-caret-down" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1.2 1.5L4 4.3L6.8 1.5"/></svg>`;
/* NSImageNameRemoveTemplate (HIG pp. 184, 332) */
const ICON_REMOVE = `<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M2.5 6h7"/></svg>`;
const ICON_UNDO = `<svg viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5.2 3.2L2.5 5.8l2.7 2.6"/><path d="M3 5.8h5.2a3.3 3.3 0 110 6.6H6.5"/></svg>`;
const ICON_CLOSE = `<svg viewBox="0 0 12 12" width="10" height="10" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6"/></svg>`;

/* Yosemite 12-petal Asynchronous Progress Indicator (NSProgressIndicatorSpinningStyle, HIG pp. 208-209) */
function renderYosemiteSpinner(small = false): string {
  const cls = small ? "os-spinner os-spinner--sm" : "os-spinner";
  const petals: string[] = [];
  for (let i = 0; i < 12; i++) {
    const angle = i * 30;
    const opacity = ((i + 1) / 12).toFixed(2);
    petals.push(
      `<line x1="8" y1="1.6" x2="8" y2="4.4" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" opacity="${opacity}" transform="rotate(${angle} 8 8)"/>`
    );
  }
  return `<svg class="${cls}" viewBox="0 0 16 16" aria-hidden="true">${petals.join("")}</svg>`;
}

const STAGE_LABELS = ["Execute", "Validate", "Tessellate", "2D HLR", "Publish"] as const;

const IS_MAC =
  typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

function isModKey(ev: KeyboardEvent): boolean {
  return IS_MAC ? ev.metaKey && !ev.ctrlKey : ev.ctrlKey && !ev.metaKey;
}

function fmtVec3(v: Vec3): string {
  return `(${v[0].toFixed(2)}, ${v[1].toFixed(2)}, ${v[2].toFixed(2)})`;
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function displayDocumentName(rawName: string | undefined | null): string {
  if (!rawName || !rawName.trim()) return "untitled";
  const base = rawName.trim().replace(/^.*[\\/]/, "");
  return base || "untitled";
}

function formatElapsedSeconds(ms: number): string {
  const sec = Math.max(0, ms) / 1000;
  if (sec < 60) return `${sec.toFixed(1)} s`;
  const mins = Math.floor(sec / 60);
  const rem = Math.floor(sec % 60);
  return `${mins}m ${String(rem).padStart(2, "0")}s`;
}

function isHeavyScenePayload(scene: ScenePayload | null): boolean {
  if (!scene || !Array.isArray(scene.instances)) return false;
  let approxBytes = 0;
  for (const inst of scene.instances) {
    const verts = inst?.vertices;
    if (typeof verts?.data === "string") approxBytes += verts.data.length;
    else if (Array.isArray(verts)) approxBytes += verts.length * 4;
    if (approxBytes > 260_000) return true;
  }
  return false;
}

function cloneAnnotations(items: AnnotationItem[]): AnnotationItem[] {
  return JSON.parse(JSON.stringify(items)) as AnnotationItem[];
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
  private hasInitialSceneSync = false;
  private helloLatestRev = 0;

  private currentBundle: SceneBundle = {
    rev: 0,
    revs: [],
    scene: null,
    topology: {},
    views_svg: "",
    report: null,
  };
  private status: ServerStatus = { state: "idle", message: "Ready" };
  private clientLoadingMessage: string | null = null;
  private clientLoadingStartMs: number | null = null;
  private activeWorkFallbackStartMs: number | null = null;
  private elapsedTimer: number | null = null;
  private lastOverlaySignature = "";
  private lastBannerSignature = "";
  private dismissedErrorKey: string | null = null;
  private errorLogExpanded = false;
  private hasUserPickedEntity = false;
  private renderSeq = 0;

  private annotations: AnnotationItem[] = [];
  private selectedAnnId: number | null = null;
  private nextAnnId = 1;
  private pendingDimFirstPick: PickEvent | null = null;
  private copyFeedbackTimer: number | null = null;
  private annotationSyncTimer: number | null = null;
  private suppressAnnotationSync = false;

  private undoStack: AnnotationSnapshot[] = [];
  private redoStack: AnnotationSnapshot[] = [];

  // DOM refs
  private shellEl!: HTMLElement;
  private connChip!: HTMLElement;
  private connDot!: HTMLElement;
  private connLabel!: HTMLElement;
  private modelLabel!: HTMLElement;
  private revSelect!: HTMLSelectElement;
  private healthBadge!: HTMLElement;
  private viewportsEl!: HTMLElement;
  private stageOverlayEl!: HTMLElement;
  private buildBannerEl!: HTMLElement;
  private brepHudText!: HTMLElement;
  private brepHudHint!: HTMLElement;
  private queueCountEl!: HTMLElement;
  private queueListEl!: HTMLElement;
  private removeSelectedBtn!: HTMLButtonElement;
  private undoAnnBtn!: HTMLButtonElement;
  private clearQueueBtn!: HTMLButtonElement;
  private globalPromptEl!: HTMLTextAreaElement;
  private copyBtn!: HTMLButtonElement;
  private reviewStatusEl!: HTMLElement;
  private sketchTriggerBtn!: HTMLButtonElement;
  private exportHtmlBtn!: HTMLButtonElement;
  private actionBtn!: HTMLButtonElement;
  private actionMenu!: HTMLUListElement;
  private helpBtn!: HTMLButtonElement;
  private helpPopover!: HTMLElement;

  mount(root: HTMLElement): void {
    const modSym = IS_MAC ? "⌘" : "Ctrl+";
    const shiftMod = IS_MAC ? "⇧⌘" : "Ctrl+Shift+";
    const optSym = IS_MAC ? "⌥" : "Alt+";

    root.innerHTML = `
      <div class="os-shell" id="os-shell">
        <header class="os-toolbar" role="toolbar" aria-label="Workspace toolbar">
          <div class="os-bar-left">
            <span class="os-brand">${ICON_MARK}<span>Offshape</span></span>
            <span class="os-vsep" aria-hidden="true"></span>
            <span id="os-model-label" class="os-doc-name" title="Show active CAD document">untitled</span>
            <div class="os-tb-popup" title="Switch to an earlier build revision">
              <select id="os-rev-select" class="os-tb-popup__select" aria-label="Revision">
                <option value="0">Rev 0</option>
              </select>
              <span class="os-tb-popup__arrows" aria-hidden="true">${ICON_POPUP_ARROWS}</span>
            </div>
            <span id="os-health-badge" class="os-status-chip" title="Display solid validity and collision status">No Build</span>
          </div>

          <div class="os-bar-center">
            <div class="os-segmented" id="os-layout-group" role="tablist" aria-label="Viewport layout">
              <button type="button" class="os-seg-btn active" role="tab" aria-selected="true" tabindex="0" data-layout="3d" title="Show interactive 3D CAD assembly">3D Assembly</button>
              <button type="button" class="os-seg-btn" role="tab" aria-selected="false" tabindex="-1" data-layout="2d" title="Show orthographic 1:1 engineering projections">2D Views</button>
              <button type="button" class="os-seg-btn" role="tab" aria-selected="false" tabindex="-1" data-layout="split" title="Show 3D assembly and 2D projections side by side">Split</button>
            </div>
          </div>

          <div class="os-bar-right">
            <div class="os-segmented" id="os-mode-group" role="radiogroup" aria-label="Annotation mode">
              <button type="button" class="os-seg-btn active" role="radio" aria-checked="true" tabindex="0" data-mode="inspect" title="Double-click a face or edge to inspect exact B-Rep geometry">Inspect</button>
              <button type="button" class="os-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-mode="pin" title="Place a numbered pin on a 3D face or edge">Pin</button>
              <button type="button" class="os-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-mode="dimension" title="Measure analytic distance between two elements">Measure</button>
            </div>

            <button type="button" class="os-tb-btn" id="os-sketch-trigger" title="Lock current view and draw 2D markup">Sketch…</button>

            <div class="os-menu-anchor">
              <button type="button" class="os-tb-btn os-tb-btn--action" id="os-action-btn" aria-haspopup="menu" aria-expanded="false" aria-controls="os-action-menu" aria-label="Workspace actions" title="Open workspace commands menu">
                ${ICON_ACTION_GEAR}${ICON_CHEVRON_DOWN}
              </button>
              <ul class="os-menu" id="os-action-menu" role="menu" aria-label="Workspace actions" hidden></ul>
            </div>

            <button type="button" class="os-tb-btn os-tb-btn--icon" id="os-export-html" aria-label="Export HTML" title="Save a standalone offline HTML viewer">
              ${ICON_SHARE}
            </button>

            <span class="os-status-chip os-conn-chip" id="os-conn-chip" title="Display preview server connection status">
              <span class="os-dot" id="os-conn-dot" aria-hidden="true"></span>
              <span id="os-conn-label">Connecting…</span>
            </span>
          </div>
        </header>

        <div class="os-body">
          <main class="os-center">
            <div class="os-viewports layout-3d" id="os-viewports">
              <div class="os-pane-3d" id="os-pane-3d"></div>
              <div class="os-pane-2d" id="os-pane-2d"></div>
              <div class="os-stage-overlay" id="os-stage-overlay" aria-live="polite"></div>
              <div class="os-build-banner" id="os-build-banner" role="status" aria-live="polite" hidden></div>
            </div>
            <footer class="os-statusbar" aria-live="polite">
              <span class="os-status-brep" id="os-brep-text">Double-click a 3D face or edge to inspect exact B-Rep geometry.</span>
              <span class="os-status-hint" id="os-brep-hint"></span>
            </footer>
          </main>

          <aside class="os-sidebar" aria-label="Review annotations">
            <div class="os-sidebar-head">
              <span class="os-sidebar-heading">Annotations</span>
              <span class="os-count-pill" id="os-queue-count">0</span>
            </div>

            <div class="os-queue-list" id="os-queue-list"></div>

            <div class="os-gradient-bar" role="toolbar" aria-label="Annotation list actions">
              <button type="button" class="os-gradient-btn" id="os-remove-selected" aria-label="Remove selected annotation" title="Remove the selected annotation" disabled>${ICON_REMOVE}</button>
              <button type="button" class="os-gradient-btn" id="os-undo-ann" aria-label="Undo annotation change" title="Undo the last annotation change" disabled>${ICON_UNDO}</button>
              <span class="os-gradient-spacer" aria-hidden="true"></span>
              <button type="button" class="os-gradient-btn os-gradient-btn--text" id="os-clear-queue" title="Remove all annotations from the list" disabled>Clear</button>
            </div>

            <div class="os-review-box">
              <label class="os-field-label" for="os-global-prompt">Review notes:</label>
              <textarea id="os-global-prompt" class="os-textarea os-global-prompt" placeholder="Describe a new part or summarize changes for the annotations above…"></textarea>
              <div class="os-review-footer">
                <div class="os-help-anchor">
                  <button type="button" class="os-help-btn" id="os-help-btn" aria-label="Review workflow help" aria-expanded="false" aria-controls="os-help-popover" title="Show CAD review workflow and keyboard shortcuts">?</button>
                  <div class="os-popover os-help-popover" id="os-help-popover" role="dialog" aria-modal="false" aria-label="Review workflow help" hidden>
                    <h4 class="os-popover__title">AI-CAD Review Workflow</h4>
                    <p class="os-popover__copy">Double-click faces or edges in 3D to pin features or measure exact B-Rep distances, or choose <strong>Sketch…</strong> to mark up a locked view. Click <strong>Copy Prompt</strong> to paste structured instructions into your AI assistant.</p>
                    <dl class="os-shortcut-list">
                      <div><dt>${optSym}1 / ${optSym}2 / ${optSym}3</dt><dd>Switch Inspect, Pin, or Measure tool</dd></div>
                      <div><dt>${shiftMod}K</dt><dd>Open Sketch Markup sheet</dd></div>
                      <div><dt>${shiftMod}C</dt><dd>Copy structured AI review prompt</dd></div>
                      <div><dt>${modSym}Z / ${shiftMod}Z</dt><dd>Undo or redo annotation changes</dd></div>
                      <div><dt>Esc / ${modSym}.</dt><dd>Cancel pending pick, menu, or sheet</dd></div>
                    </dl>
                  </div>
                </div>
                <span class="os-review-status" id="os-review-status">Copies prompt for any AI</span>
                <button type="button" class="os-btn os-btn-primary" id="os-copy-btn">Copy Prompt</button>
              </div>
            </div>
          </aside>
        </div>
      </div>
    `;

    this.shellEl = root.querySelector("#os-shell")!;
    this.connChip = root.querySelector("#os-conn-chip")!;
    this.connDot = root.querySelector("#os-conn-dot")!;
    this.connLabel = root.querySelector("#os-conn-label")!;
    this.modelLabel = root.querySelector("#os-model-label")!;
    this.revSelect = root.querySelector("#os-rev-select")!;
    this.healthBadge = root.querySelector("#os-health-badge")!;
    this.viewportsEl = root.querySelector("#os-viewports")!;
    this.stageOverlayEl = root.querySelector("#os-stage-overlay")!;
    this.buildBannerEl = root.querySelector("#os-build-banner")!;
    this.brepHudText = root.querySelector("#os-brep-text")!;
    this.brepHudHint = root.querySelector("#os-brep-hint")!;
    this.queueCountEl = root.querySelector("#os-queue-count")!;
    this.queueListEl = root.querySelector("#os-queue-list")!;
    this.removeSelectedBtn = root.querySelector("#os-remove-selected")!;
    this.undoAnnBtn = root.querySelector("#os-undo-ann")!;
    this.clearQueueBtn = root.querySelector("#os-clear-queue")!;
    this.globalPromptEl = root.querySelector("#os-global-prompt")!;
    this.copyBtn = root.querySelector("#os-copy-btn")!;
    this.reviewStatusEl = root.querySelector("#os-review-status")!;
    this.sketchTriggerBtn = root.querySelector("#os-sketch-trigger")!;
    this.exportHtmlBtn = root.querySelector("#os-export-html")!;
    this.actionBtn = root.querySelector("#os-action-btn")!;
    this.actionMenu = root.querySelector("#os-action-menu")!;
    this.helpBtn = root.querySelector("#os-help-btn")!;
    this.helpPopover = root.querySelector("#os-help-popover")!;

    this.viewer3d = new CadViewport3D(root.querySelector("#os-pane-3d")!, (ev) =>
      this.handlePick(ev)
    );
    this.views2d = new Views2DPanel(root.querySelector("#os-pane-2d")!);

    this.bindUiEvents(root);
    this.renderQueue();
    this.bootstrapConnection();
  }

  private setLayout(layout: LayoutMode, root: ParentNode = document): void {
    this.layout = layout;
    this.viewportsEl.className = `os-viewports layout-${this.layout}`;
    root.querySelectorAll<HTMLButtonElement>("[data-layout]").forEach((el) => {
      const active = el.dataset.layout === layout;
      el.classList.toggle("active", active);
      el.setAttribute("aria-selected", active ? "true" : "false");
      el.tabIndex = active ? 0 : -1;
    });
    if (this.layout !== "3d") {
      window.setTimeout(() => this.views2d.refitCurrentScope(), 30);
    }
  }

  private setMode(mode: ToolMode, root: ParentNode = document): void {
    this.mode = mode;
    this.pendingDimFirstPick = null;
    root.querySelectorAll<HTMLButtonElement>("[data-mode]").forEach((el) => {
      const active = el.dataset.mode === mode;
      el.classList.toggle("active", active);
      el.setAttribute("aria-checked", active ? "true" : "false");
      el.tabIndex = active ? 0 : -1;
    });
    this.updateModeHint();
  }

  private pushUndoState(): void {
    this.undoStack.push({
      items: cloneAnnotations(this.annotations),
      selectedId: this.selectedAnnId,
    });
    if (this.undoStack.length > 40) this.undoStack.shift();
    this.redoStack = [];
  }

  private syncAnnotationsNow(): void {
    if (this.suppressAnnotationSync || this.isOffline || !this.client || this.connState !== "connected") {
      return;
    }
    if (this.annotationSyncTimer !== null) {
      window.clearTimeout(this.annotationSyncTimer);
      this.annotationSyncTimer = null;
    }
    this.client.syncAnnotations({
      annotations: this.annotations,
      global_prompt: this.globalPromptEl.value,
      next_id: this.nextAnnId,
    });
  }

  private scheduleAnnotationSync(immediate = false): void {
    if (this.suppressAnnotationSync || this.isOffline || !this.client || this.connState !== "connected") {
      return;
    }
    if (this.annotationSyncTimer !== null) {
      window.clearTimeout(this.annotationSyncTimer);
      this.annotationSyncTimer = null;
    }
    if (immediate) {
      this.syncAnnotationsNow();
      return;
    }
    this.annotationSyncTimer = window.setTimeout(() => {
      this.annotationSyncTimer = null;
      this.syncAnnotationsNow();
    }, 180);
  }

  private applyServerAnnotationState(
    state: AnnotationStatePayload,
    origin?: string,
    resolvedSummary?: string | null
  ): void {
    if (this.annotationSyncTimer !== null) {
      window.clearTimeout(this.annotationSyncTimer);
      this.annotationSyncTimer = null;
    }
    this.suppressAnnotationSync = true;
    try {
      const nextItems = Array.isArray(state.annotations) ? cloneAnnotations(state.annotations) : [];
      this.annotations = nextItems;
      const maxId = nextItems.reduce((acc, a) => Math.max(acc, a.id), 0);
      this.nextAnnId = Math.max(state.next_id || 1, maxId + 1);
      if (this.selectedAnnId !== null && !this.annotations.some((a) => a.id === this.selectedAnnId)) {
        this.selectedAnnId =
          this.annotations.length > 0 ? this.annotations[this.annotations.length - 1].id : null;
      }
      this.pendingDimFirstPick = null;
      const nextPrompt = typeof state.global_prompt === "string" ? state.global_prompt : "";
      if (this.globalPromptEl.value !== nextPrompt) {
        this.globalPromptEl.value = nextPrompt;
      }
      if (origin === "agent") {
        this.undoStack = [];
        this.redoStack = [];
      }
      this.renderQueue();
      this.viewer3d.setAnnotations(this.annotations);
      this.updateModeHint();
      if (origin === "agent") {
        this.reviewStatusEl.textContent = resolvedSummary
          ? `Agent: ${resolvedSummary}`
          : this.annotations.length === 0
            ? "Annotations cleared by agent"
            : "Annotations updated by agent";
      }
    } finally {
      this.suppressAnnotationSync = false;
    }
  }

  private async handleCaptureOverviewRequest(reqId: string): Promise<void> {
    if (!this.client || this.isOffline) return;
    let png: string | null = null;
    if (this.currentBundle.scene !== null) {
      try {
        png = await this.viewer3d.captureOverviewPng();
      } catch {
        png = null;
      }
    }
    this.client.sendOverviewCapture(reqId, png);
  }

  private undoAnnotations(): void {
    const prev = this.undoStack.pop();
    if (!prev) return;
    this.redoStack.push({
      items: cloneAnnotations(this.annotations),
      selectedId: this.selectedAnnId,
    });
    this.annotations = prev.items;
    this.selectedAnnId = prev.selectedId;
    this.pendingDimFirstPick = null;
    this.renderQueue();
    this.viewer3d.setAnnotations(this.annotations);
    this.updateModeHint();
    this.scheduleAnnotationSync(true);
  }

  private redoAnnotations(): void {
    const next = this.redoStack.pop();
    if (!next) return;
    this.undoStack.push({
      items: cloneAnnotations(this.annotations),
      selectedId: this.selectedAnnId,
    });
    this.annotations = next.items;
    this.selectedAnnId = next.selectedId;
    this.renderQueue();
    this.viewer3d.setAnnotations(this.annotations);
    this.scheduleAnnotationSync(true);
  }

  private removeAnnotationById(id: number): void {
    if (!this.annotations.some((a) => a.id === id)) return;
    this.pushUndoState();
    this.annotations = this.annotations.filter((a) => a.id !== id);
    if (this.selectedAnnId === id) {
      this.selectedAnnId =
        this.annotations.length > 0 ? this.annotations[this.annotations.length - 1].id : null;
    }
    this.renderQueue();
    this.viewer3d.setAnnotations(this.annotations);
    this.scheduleAnnotationSync(true);
  }

  private clearAllAnnotations(): void {
    if (this.annotations.length === 0) return;
    this.pushUndoState();
    this.annotations = [];
    this.selectedAnnId = null;
    this.pendingDimFirstPick = null;
    this.renderQueue();
    this.viewer3d.setAnnotations(this.annotations);
    this.updateModeHint();
    this.scheduleAnnotationSync(true);
  }

  private hasLoadedModel(): boolean {
    return Boolean(this.currentBundle.scene || this.currentBundle.views_svg.trim());
  }

  private canExportHtml(): boolean {
    return this.hasLoadedModel() || Boolean(this.client && !this.isOffline && this.connState === "connected");
  }

  private syncModelDependentButtons(): void {
    const hasModel = this.hasLoadedModel();
    this.sketchTriggerBtn.disabled = !hasModel;
    this.exportHtmlBtn.disabled = !this.canExportHtml();
  }

  private toggleActionMenu(forceOpen?: boolean): void {
    const willOpen = forceOpen ?? this.actionMenu.hidden;
    if (!willOpen) {
      this.actionMenu.hidden = true;
      this.actionBtn.setAttribute("aria-expanded", "false");
      return;
    }
    this.closeHelpPopover();
    const canCopy = !this.copyBtn.disabled;
    const hasModel = this.hasLoadedModel();
    const hasSelected =
      this.selectedAnnId !== null && this.annotations.some((a) => a.id === this.selectedAnnId);

    /* HIG pp. 76, 193: Keep unavailable items visible & dimmed; omit shortcut strings in Action Menu */
    const rows: Array<
      | { sep: true }
      | {
          cmd: string;
          label: string;
          checked?: boolean;
          role?: "menuitem" | "menuitemradio";
          disabled?: boolean;
        }
    > = [
      { cmd: "layout:3d", label: "3D Assembly", checked: this.layout === "3d", role: "menuitemradio" },
      { cmd: "layout:2d", label: "2D Views", checked: this.layout === "2d", role: "menuitemradio" },
      { cmd: "layout:split", label: "Split View", checked: this.layout === "split", role: "menuitemradio" },
      { sep: true },
      { cmd: "mode:inspect", label: "Inspect Geometry", checked: this.mode === "inspect", role: "menuitemradio" },
      { cmd: "mode:pin", label: "Place Pin", checked: this.mode === "pin", role: "menuitemradio" },
      { cmd: "mode:dimension", label: "Measure Distance", checked: this.mode === "dimension", role: "menuitemradio" },
      { cmd: "sketch", label: "Sketch Markup…", disabled: !hasModel },
      { sep: true },
      { cmd: "undo", label: "Undo Annotation Change", disabled: this.undoStack.length === 0 },
      { cmd: "redo", label: "Redo Annotation Change", disabled: this.redoStack.length === 0 },
      { cmd: "remove-selected", label: "Remove Selected Annotation", disabled: !hasSelected },
      { cmd: "clear", label: "Clear All Annotations", disabled: this.annotations.length === 0 },
      { sep: true },
      { cmd: "copy", label: "Copy Review Prompt", disabled: !canCopy },
      { cmd: "export", label: "Export Standalone HTML", disabled: !this.canExportHtml() },
    ];

    this.actionMenu.innerHTML = rows
      .map((r) => {
        if ("sep" in r) {
          return `<li class="os-menu__separator" role="separator"></li>`;
        }
        const role = r.role || "menuitem";
        const checkedAttr =
          role === "menuitemradio" ? ` aria-checked="${r.checked ? "true" : "false"}"` : "";
        const disAttr = r.disabled ? ` aria-disabled="true"` : "";
        const mark = r.checked ? "✓" : "";
        return `<li class="os-menu__item" role="${role}" tabindex="-1" data-cmd="${r.cmd}"${checkedAttr}${disAttr}><span class="os-menu__check" aria-hidden="true">${mark}</span><span class="os-menu__label">${r.label}</span></li>`;
      })
      .join("");

    this.actionMenu.hidden = false;
    this.actionBtn.setAttribute("aria-expanded", "true");
    const firstEnabled = this.actionMenu.querySelector<HTMLElement>(
      '.os-menu__item:not([aria-disabled="true"])'
    );
    firstEnabled?.focus();
  }

  private executeMenuCommand(cmd: string, root: HTMLElement): void {
    this.toggleActionMenu(false);
    if (cmd.startsWith("layout:")) {
      this.setLayout(cmd.slice(7) as LayoutMode, root);
    } else if (cmd.startsWith("mode:")) {
      this.setMode(cmd.slice(5) as ToolMode, root);
    } else if (cmd === "sketch") {
      void this.openSketch2D();
    } else if (cmd === "undo") {
      this.undoAnnotations();
    } else if (cmd === "redo") {
      this.redoAnnotations();
    } else if (cmd === "remove-selected" && this.selectedAnnId !== null) {
      this.removeAnnotationById(this.selectedAnnId);
    } else if (cmd === "clear") {
      this.clearAllAnnotations();
    } else if (cmd === "copy" && !this.copyBtn.disabled) {
      void this.copyReviewPrompt();
    } else if (cmd === "export") {
      this.exportSingleFileHtml();
    }
  }

  private toggleHelpPopover(forceOpen?: boolean): void {
    const willOpen = forceOpen ?? this.helpPopover.hidden;
    if (!willOpen) {
      this.closeHelpPopover();
      return;
    }
    this.toggleActionMenu(false);
    this.helpPopover.hidden = false;
    this.helpBtn.setAttribute("aria-expanded", "true");
  }

  private closeHelpPopover(): void {
    this.helpPopover.hidden = true;
    this.helpBtn.setAttribute("aria-expanded", "false");
  }

  private bindRovingSegmented(
    groupEl: HTMLElement,
    attr: "data-layout" | "data-mode",
    onSelect: (val: string) => void
  ): void {
    groupEl.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
      const buttons = Array.from(groupEl.querySelectorAll<HTMLButtonElement>(`[${attr}]`));
      const current = document.activeElement as HTMLButtonElement | null;
      const curIdx = Math.max(0, buttons.indexOf(current!));
      e.preventDefault();
      let nextIdx = curIdx;
      if (e.key === "ArrowRight") nextIdx = (curIdx + 1) % buttons.length;
      else if (e.key === "ArrowLeft") nextIdx = (curIdx - 1 + buttons.length) % buttons.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = buttons.length - 1;
      const nextBtn = buttons[nextIdx];
      const val = nextBtn.getAttribute(attr);
      if (val) {
        onSelect(val);
        nextBtn.focus();
      }
    });
  }

  private bindUiEvents(root: HTMLElement): void {
    /* Active vs. Inactive Window Chrome Flattening (HIG p. 123) */
    const syncWindowFocus = () => {
      this.shellEl.classList.toggle("is-inactive", !document.hasFocus());
    };
    window.addEventListener("focus", syncWindowFocus);
    window.addEventListener("blur", () => {
      this.shellEl.classList.add("is-inactive");
      this.toggleActionMenu(false);
    });

    const layoutGroup = root.querySelector<HTMLElement>("#os-layout-group")!;
    layoutGroup.addEventListener("click", (e) => {
      const btn = (e.target as HTMLElement).closest("[data-layout]") as HTMLElement | null;
      if (!btn || !btn.dataset.layout) return;
      this.setLayout(btn.dataset.layout as LayoutMode, root);
    });
    this.bindRovingSegmented(layoutGroup, "data-layout", (val) =>
      this.setLayout(val as LayoutMode, root)
    );

    const modeGroup = root.querySelector<HTMLElement>("#os-mode-group")!;
    modeGroup.addEventListener("click", (e) => {
      const btn = (e.target as HTMLElement).closest("[data-mode]") as HTMLElement | null;
      if (!btn || !btn.dataset.mode) return;
      this.setMode(btn.dataset.mode as ToolMode, root);
    });
    this.bindRovingSegmented(modeGroup, "data-mode", (val) =>
      this.setMode(val as ToolMode, root)
    );

    root.querySelector("#os-sketch-trigger")!.addEventListener("click", () => {
      void this.openSketch2D();
    });

    this.actionBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      this.toggleActionMenu();
    });

    this.actionMenu.addEventListener("click", (e) => {
      const item = (e.target as HTMLElement).closest<HTMLElement>(".os-menu__item");
      if (!item || item.getAttribute("aria-disabled") === "true" || !item.dataset.cmd) return;
      this.executeMenuCommand(item.dataset.cmd, root);
    });

    this.actionMenu.addEventListener("keydown", (e) => {
      const items = Array.from(
        this.actionMenu.querySelectorAll<HTMLElement>('.os-menu__item:not([aria-disabled="true"])')
      );
      if (e.key === "Escape" || (isModKey(e) && e.key === ".")) {
        e.preventDefault();
        this.toggleActionMenu(false);
        this.actionBtn.focus();
        return;
      }
      if (items.length === 0) return;
      const idx = items.indexOf(document.activeElement as HTMLElement);
      if (e.key === "ArrowDown") {
        e.preventDefault();
        items[(idx + 1) % items.length].focus();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        items[(idx - 1 + items.length) % items.length].focus();
      } else if (e.key === "Home") {
        e.preventDefault();
        items[0].focus();
      } else if (e.key === "End") {
        e.preventDefault();
        items[items.length - 1].focus();
      } else if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        const active = document.activeElement as HTMLElement | null;
        if (active?.dataset.cmd) {
          this.executeMenuCommand(active.dataset.cmd, root);
        }
      }
    });

    this.helpBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      this.toggleHelpPopover();
    });

    const handleLoadingCardClick = (e: Event) => {
      const toggle = (e.target as HTMLElement).closest("[data-act='toggle-log']");
      if (toggle) {
        this.errorLogExpanded = !this.errorLogExpanded;
        this.lastOverlaySignature = "";
        this.lastBannerSignature = "";
        this.renderLoadingFeedback();
        return;
      }
      const dismiss = (e.target as HTMLElement).closest("[data-act='dismiss-error']");
      if (dismiss) {
        this.dismissedErrorKey = `${this.status.updated_at || ""}:${this.status.message}`;
        this.renderLoadingFeedback();
      }
    };
    this.stageOverlayEl.addEventListener("click", handleLoadingCardClick);
    this.buildBannerEl.addEventListener("click", handleLoadingCardClick);

    document.addEventListener("pointerdown", (e) => {
      const target = e.target as Node;
      if (!this.actionMenu.hidden && !this.actionMenu.contains(target) && !this.actionBtn.contains(target)) {
        this.toggleActionMenu(false);
      }
      if (!this.helpPopover.hidden && !this.helpPopover.contains(target) && !this.helpBtn.contains(target)) {
        this.closeHelpPopover();
      }
    });

    this.revSelect.addEventListener("change", () => {
      const rev = Number(this.revSelect.value);
      if (rev > 0 && this.client) {
        this.clientLoadingMessage = `Loading Rev ${rev}…`;
        this.clientLoadingStartMs = Date.now();
        this.updateTopStatus();
        this.client.requestRev(rev);
      }
    });

    this.removeSelectedBtn.addEventListener("click", () => {
      if (this.selectedAnnId !== null) {
        this.removeAnnotationById(this.selectedAnnId);
      }
    });

    this.undoAnnBtn.addEventListener("click", () => {
      this.undoAnnotations();
    });

    this.clearQueueBtn.addEventListener("click", () => {
      this.clearAllAnnotations();
    });

    this.globalPromptEl.addEventListener("input", () => {
      this.updateCopyButton();
      this.scheduleAnnotationSync(false);
    });
    this.copyBtn.addEventListener("click", () => void this.copyReviewPrompt());
    this.exportHtmlBtn.addEventListener("click", () => this.exportSingleFileHtml());

    window.addEventListener("keydown", (ev) => {
      if (ev.isComposing) return;
      const sketchOpen =
        document.querySelector<HTMLElement>(".os-sketch-modal")?.style.display === "flex";
      if (sketchOpen) return;

      /* Esc or Command-period cancels transient UI or pending 2-point pick (HIG p. 157) */
      if (ev.key === "Escape" || (isModKey(ev) && ev.key === ".")) {
        if (!this.actionMenu.hidden) {
          ev.preventDefault();
          this.toggleActionMenu(false);
          this.actionBtn.focus();
          return;
        }
        if (!this.helpPopover.hidden) {
          ev.preventDefault();
          this.closeHelpPopover();
          this.helpBtn.focus();
          return;
        }
        if (this.pendingDimFirstPick) {
          ev.preventDefault();
          this.pendingDimFirstPick = null;
          this.updateModeHint();
        }
        return;
      }

      const inEditable =
        ev.target instanceof HTMLInputElement ||
        ev.target instanceof HTMLTextAreaElement ||
        ev.target instanceof HTMLSelectElement ||
        (ev.target instanceof HTMLElement && ev.target.isContentEditable);

      if (!inEditable && isModKey(ev) && ev.key.toLowerCase() === "z") {
        ev.preventDefault();
        if (ev.shiftKey) this.redoAnnotations();
        else this.undoAnnotations();
        return;
      }

      if (isModKey(ev) && ev.shiftKey && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        void this.openSketch2D();
        return;
      }

      if (isModKey(ev) && ev.shiftKey && ev.key.toLowerCase() === "c") {
        if (!this.copyBtn.disabled) {
          ev.preventDefault();
          void this.copyReviewPrompt();
        }
        return;
      }

      if (!inEditable && ev.altKey && !ev.metaKey && !ev.ctrlKey) {
        if (ev.code === "Digit1") {
          ev.preventDefault();
          this.setMode("inspect", root);
        } else if (ev.code === "Digit2") {
          ev.preventDefault();
          this.setMode("pin", root);
        } else if (ev.code === "Digit3") {
          ev.preventDefault();
          this.setMode("dimension", root);
        }
      }
    });
  }

  private bootstrapConnection(): void {
    // 1. Offline standalone bundle mode
    if (window.__OFFSHAPE_OFFLINE_DATA__) {
      const data = window.__OFFSHAPE_OFFLINE_DATA__;
      this.isOffline = true;
      this.hasInitialSceneSync = true;
      this.connState = "offline";
      if (data.model_name) this.sessionModelPath = data.model_name;
      this.status = { state: "idle", message: "Offline Preview" };
      this.applySceneBundle({
        rev: data.rev || 1,
        revs: [data.rev || 1],
        scene: data.scene,
        topology: data.topology || {},
        views_svg: data.views_svg || "",
        report: data.report,
      });
      this.updateTopStatus();
      this.reviewStatusEl.textContent = "Copies text prompt (offline)";
      this.updateCopyButton();
      return;
    }

    // 2. Live preview bridge via URL #token=... (local offshape serve)
    const conn = parseHashConnection();
    if (!conn) {
      this.isOffline = true;
      this.hasInitialSceneSync = true;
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
        this.helloLatestRev = info.latest_rev || 0;
        if (info.model_path) {
          this.sessionModelPath = info.model_path;
          if (!this.currentBundle.report) {
            this.modelLabel.textContent = displayDocumentName(info.model_path);
          }
        }
        const srvAnn = info.annotations_state;
        const hasServerAnnotations = Boolean(
          srvAnn && (srvAnn.annotations.length > 0 || srvAnn.global_prompt.trim().length > 0)
        );
        if (hasServerAnnotations && srvAnn && this.annotations.length === 0 && !this.globalPromptEl.value.trim()) {
          this.applyServerAnnotationState(srvAnn, "hello", null);
        } else if (this.annotations.length > 0 || this.globalPromptEl.value.trim().length > 0) {
          this.scheduleAnnotationSync(true);
        }
        if (info.status) this.applyServerStatus(info.status);
        else this.updateTopStatus();
      },
      onScene: (bundle) => {
        this.hasInitialSceneSync = true;
        const preserveCam = this.currentBundle.rev > 0 && bundle.rev !== this.currentBundle.rev;
        this.applySceneBundle(bundle, preserveCam);
      },
      onStatus: (st) => {
        this.applyServerStatus(st);
      },
      onAnnotationsSync: ({ state, origin, resolved_summary }) => {
        this.applyServerAnnotationState(state, origin, resolved_summary);
      },
      onCaptureOverview: (reqId) => {
        void this.handleCaptureOverviewRequest(reqId);
      },
      onError: (msg) => {
        this.applyServerStatus({ state: "error", message: msg });
      },
    });
    this.client.connect();
  }

  private applyServerStatus(st: ServerStatus): void {
    if (st.state === "working") {
      if (this.activeWorkFallbackStartMs === null) {
        this.activeWorkFallbackStartMs = st.started_at_ms || Date.now();
      }
    } else {
      this.activeWorkFallbackStartMs = null;
    }
    if (st.state === "error" && !this.hasLoadedModel()) {
      this.errorLogExpanded = true;
    }
    this.status = st;
    this.updateCopyButton();
    this.updateTopStatus();
  }

  private applySceneBundle(bundle: SceneBundle, preserveCamera = false): void {
    this.currentBundle = bundle;

    const docTitle = displayDocumentName(
      bundle.report?.model_name || this.sessionModelPath || null
    );
    this.modelLabel.textContent = docTitle;
    this.modelLabel.title = bundle.report?.model_path
      ? `Show active CAD document (${bundle.report.model_path})`
      : "Show active CAD document";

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
      const solidCount = bundle.report.parts.filter((p) => !p.is_keepout).length;
      const keepoutCount = bundle.report.parts.length - solidCount;
      const n = solidCount > 0 ? solidCount : bundle.report.parts.length;
      this.healthBadge.className = "os-status-chip is-ok";
      this.healthBadge.textContent = `Valid · ${n} ${n === 1 ? "part" : "parts"}`;
      const keepoutSuffix =
        keepoutCount > 0
          ? ` (+${keepoutCount} keepout ${keepoutCount === 1 ? "envelope" : "envelopes"})`
          : "";
      this.healthBadge.title = `Display solid validity: ${n} valid ${n === 1 ? "part" : "parts"}${keepoutSuffix}, 0 collisions`;
    } else {
      this.healthBadge.className = "os-status-chip is-err";
      this.healthBadge.textContent = `Collision · ${bundle.report.total_collision_mm3.toFixed(1)} mm³`;
      this.healthBadge.title = `Detected ${bundle.report.total_collision_mm3.toFixed(2)} mm³ of part overlap`;
    }

    const seq = ++this.renderSeq;
    if (isHeavyScenePayload(bundle.scene)) {
      /* Yield one paint frame so the browser displays "Rendering 3D assembly…" before
         large synchronous typed-array & Three.js WebGL geometry upload runs. */
      this.clientLoadingMessage = `Rendering 3D assembly (Rev ${bundle.rev})…`;
      this.clientLoadingStartMs ??= Date.now();
      this.updateTopStatus();
      window.requestAnimationFrame(() => {
        window.setTimeout(() => {
          if (seq !== this.renderSeq) return;
          this.viewer3d.renderScene(bundle.scene, bundle.topology, preserveCamera);
          this.views2d.setSvg(bundle.views_svg);
          this.clientLoadingMessage = null;
          this.clientLoadingStartMs = null;
          this.updateTopStatus();
        }, 0);
      });
      return;
    }

    this.viewer3d.renderScene(bundle.scene, bundle.topology, preserveCamera);
    this.views2d.setSvg(bundle.views_svg);
    this.clientLoadingMessage = null;
    this.clientLoadingStartMs = null;
    this.updateTopStatus();
  }

  private getActiveWorkElapsedMs(): number | null {
    const start =
      (this.status.state === "working"
        ? this.status.started_at_ms ?? this.activeWorkFallbackStartMs
        : null) ?? this.clientLoadingStartMs;
    if (start === null) return null;
    return Math.max(0, Date.now() - start);
  }

  private syncElapsedTimer(shouldRun: boolean): void {
    if (shouldRun && this.elapsedTimer === null) {
      this.elapsedTimer = window.setInterval(() => this.tickElapsedReadouts(), 100);
    } else if (!shouldRun && this.elapsedTimer !== null) {
      window.clearInterval(this.elapsedTimer);
      this.elapsedTimer = null;
    }
  }

  private tickElapsedReadouts(): void {
    const elapsedMs = this.getActiveWorkElapsedMs();
    if (elapsedMs === null) return;
    const formatted = formatElapsedSeconds(elapsedMs);
    const stageElapsed = this.stageOverlayEl.querySelector<HTMLElement>("#os-stage-elapsed");
    if (stageElapsed) stageElapsed.textContent = formatted;
    const bannerElapsed = this.buildBannerEl.querySelector<HTMLElement>("#os-banner-elapsed");
    if (bannerElapsed) bannerElapsed.textContent = formatted;
    const stageNote = this.stageOverlayEl.querySelector<HTMLElement>("#os-stage-long-note");
    if (stageNote) {
      stageNote.hidden = elapsedMs < 4500;
    }
    if (!this.isOffline && this.connState === "connected" && this.status.state === "working") {
      const secs = Math.floor(elapsedMs / 1000);
      this.connLabel.textContent = secs >= 1 ? `Building · ${secs}s` : "Building…";
    }
  }

  private updateTopStatus(): void {
    const detail = this.status.message || "";

    this.syncElapsedTimer(
      !this.isOffline && (this.status.state === "working" || this.clientLoadingMessage !== null)
    );

    if (this.isOffline) {
      this.connDot.className = "os-dot offline";
      this.connLabel.textContent = detail === "Static Viewer" ? "Static" : "Offline";
      this.connChip.title = detail ? `Running in ${detail.toLowerCase()} mode` : "Running offline";
      this.renderLoadingFeedback();
      return;
    }

    if (this.connState === "connected") {
      if (this.status.state === "working" || this.clientLoadingMessage !== null) {
        this.connDot.className = "os-dot working";
        const elapsedMs = this.getActiveWorkElapsedMs();
        const secs = elapsedMs !== null ? Math.floor(elapsedMs / 1000) : 0;
        this.connLabel.textContent =
          this.status.state === "working" && secs >= 1
            ? `Building · ${secs}s`
            : this.clientLoadingMessage
              ? "Loading…"
              : "Building…";
        this.connChip.title = this.clientLoadingMessage || detail || "Compiling CAD geometry";
      } else if (this.status.state === "error") {
        this.connDot.className = "os-dot error";
        this.connLabel.textContent = "Build Error";
        this.connChip.title = detail || "Last CAD build failed on local server";
        if (detail) {
          this.brepHudText.textContent = detail;
        }
      } else {
        this.connDot.className = "os-dot connected";
        this.connLabel.textContent = "Live";
        this.connChip.title = detail
          ? `Connected to local preview server — ${detail}`
          : "Connected to local preview server";
      }
    } else if (this.connState === "connecting") {
      this.connDot.className = "os-dot working";
      this.connLabel.textContent = "Connecting…";
      this.connChip.title = "Connecting to local Offshape preview server";
    } else {
      this.connDot.className = "os-dot error";
      this.connLabel.textContent = "Disconnected";
      this.connChip.title = "Lost connection to local Offshape preview server";
    }

    if (!this.isOffline && (this.status.state === "working" || this.clientLoadingMessage !== null)) {
      const activeText = this.clientLoadingMessage || detail;
      if (activeText) this.brepHudText.textContent = activeText;
    } else if (this.status.state !== "error" && !this.hasUserPickedEntity) {
      this.brepHudText.textContent =
        "Double-click a 3D face or edge to inspect exact B-Rep geometry.";
    }

    this.syncModelDependentButtons();
    this.renderLoadingFeedback();
  }

  private computeBuildProgressInfo(): {
    title: string;
    detail: string;
    pct: number | null;
    step: number;
    totalSteps: number;
  } {
    const modelTitle = displayDocumentName(
      this.status.model_name ||
        this.currentBundle.report?.model_name ||
        this.sessionModelPath ||
        null
    );

    if (this.clientLoadingMessage) {
      return {
        title: this.clientLoadingMessage,
        detail: "Preparing WebGL geometry buffers and 2D orthographic views…",
        pct: 97,
        step: 5,
        totalSteps: 5,
      };
    }

    if (this.status.state === "working") {
      const step = typeof this.status.step === "number" ? this.status.step : 1;
      const totalSteps = typeof this.status.total_steps === "number" ? this.status.total_steps : 5;
      const rawPct =
        typeof this.status.progress === "number"
          ? Math.round(Math.min(1, Math.max(0.05, this.status.progress)) * 100)
          : null;
      const stepPrefix = step > 0 ? `Step ${step} of ${totalSteps} — ` : "";
      return {
        title:
          this.currentBundle.rev > 0
            ? `Rebuilding ${modelTitle}…`
            : `Compiling ${modelTitle}…`,
        detail: `${stepPrefix}${this.status.message || "Running OpenCASCADE CAD build…"}`,
        pct: rawPct,
        step,
        totalSteps,
      };
    }

    if (this.connState === "connecting" || !this.hasInitialSceneSync) {
      const fetchingScene = this.connState === "connected" && this.helloLatestRev > 0;
      return {
        title: fetchingScene
          ? `Loading ${modelTitle} (Rev ${this.helloLatestRev})…`
          : "Connecting to preview server…",
        detail: fetchingScene
          ? "Transferring tessellated 3D scene and orthographic views…"
          : "Establishing live WebSocket session with local Offshape server…",
        pct: null,
        step: 0,
        totalSteps: 5,
      };
    }

    return {
      title: "Ready",
      detail: "",
      pct: 100,
      step: 5,
      totalSteps: 5,
    };
  }

  private renderLoadingFeedback(): void {
    const hasModel = this.hasLoadedModel();
    const isWorking =
      !this.isOffline &&
      (this.status.state === "working" ||
        this.clientLoadingMessage !== null ||
        (!hasModel && (this.connState === "connecting" || !this.hasInitialSceneSync)));
    const errorKey = `${this.status.updated_at || ""}:${this.status.message}`;
    const hasError = this.status.state === "error";

    /* 1. Full-stage centered Yosemite card when no model is loaded yet */
    if (!hasModel) {
      this.buildBannerEl.hidden = true;
      this.lastBannerSignature = "";
      this.stageOverlayEl.hidden = false;

      if (isWorking) {
        const info = this.computeBuildProgressInfo();
        const sig = `work:${info.title}:${info.detail}:${info.pct}:${info.step}`;
        if (this.lastOverlaySignature !== sig) {
          this.lastOverlaySignature = sig;
          const elapsedMs = this.getActiveWorkElapsedMs();
          const elapsedStr = elapsedMs !== null ? formatElapsedSeconds(elapsedMs) : "";
          const indet = info.pct === null;
          const barWidth = info.pct ?? 100;
          const stepsHtml =
            this.status.state === "working"
              ? `<div class="os-stage-steps" aria-hidden="true">${STAGE_LABELS.map((lbl, idx) => {
                  const sNum = idx + 1;
                  const stClass =
                    info.step > sNum ? " is-done" : info.step === sNum ? " is-active" : "";
                  const prefix = info.step > sNum ? "✓ " : `${sNum}. `;
                  return `<span class="os-stage-step${stClass}">${prefix}${lbl}</span>`;
                }).join("")}</div>`
              : "";

          this.stageOverlayEl.innerHTML = `
            <div class="os-stage-card">
              <div class="os-progress-head">
                <div class="os-progress-title-group">
                  ${renderYosemiteSpinner(false)}
                  <h3 class="os-stage-title" id="os-stage-prog-lbl">${escapeHtml(info.title)}</h3>
                </div>
                ${elapsedStr ? `<span class="os-elapsed-pill" id="os-stage-elapsed">${elapsedStr}</span>` : ""}
              </div>
              <div class="os-progress${indet ? " is-indeterminate" : ""}" role="progressbar" aria-labelledby="os-stage-prog-lbl"${indet ? ' aria-busy="true"' : ` aria-valuemin="0" aria-valuemax="100" aria-valuenow="${barWidth}"`}>
                <div class="os-progress__fill" style="width:${barWidth}%"></div>
              </div>
              <div class="os-progress-meta">
                <span>${escapeHtml(info.detail)}</span>
              </div>
              ${stepsHtml}
              <div class="os-stage-note" id="os-stage-long-note" ${elapsedMs !== null && elapsedMs >= 4500 ? "" : "hidden"}>
                Complex OpenCASCADE boolean operations and 2D hidden-line projections can take tens of seconds on large assemblies.
              </div>
            </div>
          `;
        } else {
          const fill = this.stageOverlayEl.querySelector<HTMLElement>(".os-progress__fill");
          if (fill && info.pct !== null) fill.style.width = `${info.pct}%`;
        }
        return;
      }

      if (hasError) {
        const docName = displayDocumentName(
          this.status.model_name || this.sessionModelPath || "model.py"
        );
        const sig = `err:${errorKey}:${this.errorLogExpanded}`;
        if (this.lastOverlaySignature !== sig) {
          this.lastOverlaySignature = sig;
          const tb = this.status.traceback?.trim() || "";
          this.stageOverlayEl.innerHTML = `
            <div class="os-stage-card is-error">
              <div class="os-error-head">
                <span class="os-error-badge"><span class="os-dot error" aria-hidden="true"></span><span>Can’t build ${escapeHtml(docName)}</span></span>
              </div>
              <p class="os-stage-desc" style="margin-top:6px">${escapeHtml(this.status.message || "The CAD script raised an error during compilation.")}</p>
              <p class="os-stage-desc" style="margin-top:4px">Save fixes to <code>${escapeHtml(docName)}</code> to rebuild automatically, or click <strong>Copy Prompt</strong> to send this build log to your AI assistant.</p>
              ${
                tb
                  ? `<button type="button" class="os-disclosure-toggle" data-act="toggle-log" aria-expanded="${this.errorLogExpanded ? "true" : "false"}">
                      <span class="os-disclosure-tri" aria-hidden="true">▶</span>
                      <span>${this.errorLogExpanded ? "Hide build log" : "Show build log"}</span>
                    </button>
                    ${this.errorLogExpanded ? `<pre class="os-traceback-box">${escapeHtml(tb)}</pre>` : ""}`
                  : ""
              }
            </div>
          `;
        }
        return;
      }

      /* Idle empty workspace */
      if (this.lastOverlaySignature !== "empty") {
        this.lastOverlaySignature = "empty";
        this.stageOverlayEl.innerHTML = `
          <div class="os-empty-card">
            <h3>No Model Loaded</h3>
            <p>Describe the mechanical part you want to design in <strong>Review notes</strong> on the right and click <strong>Copy Prompt</strong> to paste into your AI assistant, or run <code>offshape build model.py</code>.</p>
          </div>
        `;
      }
      return;
    }

    /* 2. Model IS loaded on screen: hide full-stage overlay and use non-blocking floating banner */
    this.stageOverlayEl.hidden = true;
    this.lastOverlaySignature = "";

    if (isWorking) {
      const info = this.computeBuildProgressInfo();
      const sig = `bwork:${info.title}:${info.detail}:${info.pct}`;
      this.buildBannerEl.hidden = false;
      this.buildBannerEl.classList.remove("is-error");
      if (this.lastBannerSignature !== sig) {
        this.lastBannerSignature = sig;
        const elapsedMs = this.getActiveWorkElapsedMs();
        const elapsedStr = elapsedMs !== null ? formatElapsedSeconds(elapsedMs) : "";
        const indet = info.pct === null;
        const barWidth = info.pct ?? 100;
        this.buildBannerEl.innerHTML = `
          <div class="os-progress-head" style="margin-bottom:0">
            <div class="os-progress-title-group">
              ${renderYosemiteSpinner(true)}
              <span class="os-stage-title" id="os-banner-prog-lbl" style="font-size:12px">${escapeHtml(info.title)}</span>
            </div>
            ${elapsedStr ? `<span class="os-elapsed-pill" id="os-banner-elapsed">${elapsedStr}</span>` : ""}
          </div>
          <div class="os-progress${indet ? " is-indeterminate" : ""}" role="progressbar" aria-labelledby="os-banner-prog-lbl"${indet ? ' aria-busy="true"' : ` aria-valuemin="0" aria-valuemax="100" aria-valuenow="${barWidth}"`}>
            <div class="os-progress__fill" style="width:${barWidth}%"></div>
          </div>
          <div class="os-stage-desc">${escapeHtml(info.detail)}</div>
        `;
      }
      return;
    }

    if (hasError && this.dismissedErrorKey !== errorKey) {
      const sig = `berr:${errorKey}:${this.errorLogExpanded}`;
      this.buildBannerEl.hidden = false;
      this.buildBannerEl.classList.add("is-error");
      if (this.lastBannerSignature !== sig) {
        this.lastBannerSignature = sig;
        const tb = this.status.traceback?.trim() || "";
        this.buildBannerEl.innerHTML = `
          <div class="os-error-head">
            <span class="os-error-badge"><span class="os-dot error" aria-hidden="true"></span><span>Build failed — keeping Rev ${this.currentBundle.rev} visible</span></span>
            <button type="button" class="os-icon-close" data-act="dismiss-error" aria-label="Dismiss build error notice" title="Dismiss this build error notice">${ICON_CLOSE}</button>
          </div>
          <div class="os-stage-desc">${escapeHtml(this.status.message)}</div>
          ${
            tb
              ? `<button type="button" class="os-disclosure-toggle" data-act="toggle-log" aria-expanded="${this.errorLogExpanded ? "true" : "false"}">
                  <span class="os-disclosure-tri" aria-hidden="true">▶</span>
                  <span>${this.errorLogExpanded ? "Hide build log" : "Show build log"}</span>
                </button>
                ${this.errorLogExpanded ? `<pre class="os-traceback-box">${escapeHtml(tb)}</pre>` : ""}`
              : ""
          }
        `;
      }
      return;
    }

    this.buildBannerEl.hidden = true;
    this.lastBannerSignature = "";
  }

  private updateModeHint(): void {
    if (this.mode === "pin") {
      this.brepHudHint.textContent = "Pin mode — double-click a face or edge";
    } else if (this.mode === "dimension") {
      this.brepHudHint.textContent = this.pendingDimFirstPick
        ? `Select second element (first: ${this.pendingDimFirstPick.entityId})`
        : "Measure mode — double-click two elements";
    } else {
      this.brepHudHint.textContent = "";
    }
  }

  private handlePick(ev: PickEvent): void {
    this.hasUserPickedEntity = true;
    const summary = formatTopologySummary(ev.entry);
    this.brepHudText.textContent = `${ev.entityId} · ${summary} · (${ev.pickXyz.map((n) => n.toFixed(1)).join(", ")}) mm`;

    if (this.mode === "pin") {
      this.pushUndoState();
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
      this.scheduleAnnotationSync(true);
      this.focusLastCommentInput();
    } else if (this.mode === "dimension") {
      if (!this.pendingDimFirstPick) {
        this.pendingDimFirstPick = ev;
        this.updateModeHint();
      } else {
        const first = this.pendingDimFirstPick;
        this.pendingDimFirstPick = null;
        this.pushUndoState();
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
        this.scheduleAnnotationSync(true);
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

    this.pushUndoState();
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
    this.scheduleAnnotationSync(true);
  }

  private focusLastCommentInput(): void {
    const inputs = this.queueListEl.querySelectorAll<HTMLTextAreaElement>(".os-card-note");
    const last = inputs[inputs.length - 1];
    if (last) last.focus();
  }

  private updateListActionButtons(): void {
    const hasSelected =
      this.selectedAnnId !== null && this.annotations.some((a) => a.id === this.selectedAnnId);
    this.removeSelectedBtn.disabled = !hasSelected;
    this.undoAnnBtn.disabled = this.undoStack.length === 0;
    this.clearQueueBtn.disabled = this.annotations.length === 0;
  }

  private renderQueue(): void {
    this.queueCountEl.textContent = String(this.annotations.length);
    this.updateCopyButton();
    this.updateListActionButtons();

    if (this.annotations.length === 0) {
      this.queueListEl.innerHTML = `<div class="os-queue-empty">No annotations yet.<br/>Choose <strong>Pin</strong>, <strong>Measure</strong>, or <strong>Sketch…</strong> in the toolbar, or enter review notes below.</div>`;
      return;
    }

    this.queueListEl.innerHTML = "";
    for (const item of this.annotations) {
      const card = document.createElement("div");
      card.className = `os-card${item.id === this.selectedAnnId ? " is-selected" : ""}`;

      const typeLabel =
        item.type === "pin" ? "Pin" : item.type === "dimension" ? "Measure" : "Sketch";

      const head = document.createElement("div");
      head.className = "os-card-head";
      head.tabIndex = 0;
      head.setAttribute("role", "button");
      head.setAttribute(
        "aria-label",
        `Select annotation #${item.id} (${typeLabel}) and restore camera view`
      );
      head.title = "Restore the camera angle captured for this annotation";
      head.innerHTML = `
        <span class="os-card-title">
          <span class="os-type-dot ${item.type}" aria-hidden="true"></span>
          <span>#${item.id} ${typeLabel}</span>
        </span>
        <button type="button" class="os-icon-close" data-del="${item.id}" aria-label="Remove annotation #${item.id}" title="Remove this annotation">${ICON_CLOSE}</button>
      `;

      const selectCard = () => {
        this.selectedAnnId = item.id;
        this.renderQueue();
        if (item.camera) {
          this.viewer3d.restoreCameraSnapshot(item.camera);
        }
      };

      head.addEventListener("click", (e) => {
        if ((e.target as HTMLElement).closest("[data-del]")) {
          this.removeAnnotationById(item.id);
          return;
        }
        selectCard();
      });

      head.addEventListener("keydown", (e) => {
        if (e.target !== head) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          selectCard();
        } else if (e.key === "Backspace" || e.key === "Delete") {
          e.preventDefault();
          this.removeAnnotationById(item.id);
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
        deltaRow.className = "os-inspector-row";
        deltaRow.innerHTML = `
          <span class="os-inspector-label">Offset:</span>
          <div class="os-xyz-grid" role="group" aria-label="Requested offset in millimeters">
            <label class="os-xyz-cell">
              <input type="number" class="os-input" step="0.5" value="${delta[0]}" data-axis="0" aria-label="Offset X in millimeters" />
              <span>X (mm)</span>
            </label>
            <label class="os-xyz-cell">
              <input type="number" class="os-input" step="0.5" value="${delta[1]}" data-axis="1" aria-label="Offset Y in millimeters" />
              <span>Y (mm)</span>
            </label>
            <label class="os-xyz-cell">
              <input type="number" class="os-input" step="0.5" value="${delta[2]}" data-axis="2" aria-label="Offset Z in millimeters" />
              <span>Z (mm)</span>
            </label>
          </div>
        `;
        deltaRow.querySelectorAll("input").forEach((inp) => {
          inp.addEventListener("change", () => {
            this.pushUndoState();
            const ax = Number(inp.dataset.axis);
            const cur: Vec3 = [...(item.drag_delta_mm ?? [0, 0, 0])] as Vec3;
            cur[ax] = Number(inp.value) || 0;
            item.drag_delta_mm = cur;
            this.updateListActionButtons();
            this.viewer3d.setAnnotations(this.annotations);
            this.scheduleAnnotationSync(true);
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
      ta.setAttribute("aria-label", `Annotation #${item.id} request notes`);
      ta.placeholder = "Describe the requested geometric edit…";
      ta.value = item.comment;
      ta.addEventListener("focus", () => {
        if (this.selectedAnnId !== item.id) {
          this.selectedAnnId = item.id;
          this.queueListEl.querySelectorAll(".os-card").forEach((el, idx) => {
            el.classList.toggle("is-selected", this.annotations[idx]?.id === item.id);
          });
          this.updateListActionButtons();
        }
      });
      ta.addEventListener("input", () => {
        item.comment = ta.value;
        this.scheduleAnnotationSync(false);
      });
      body.appendChild(ta);

      card.appendChild(body);
      this.queueListEl.appendChild(card);
    }
  }

  private updateCopyButton(): void {
    const count = this.annotations.length;
    const hasPrompt = this.globalPromptEl.value.trim().length > 0;
    const hasBuildError = this.status.state === "error";
    this.copyBtn.textContent = count > 0 ? `Copy Prompt (${count})` : "Copy Prompt";
    this.copyBtn.disabled = count === 0 && !hasPrompt && !hasBuildError;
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

    if (this.status.state === "error") {
      lines.push(`- **Latest Build Error:** ${this.status.message}`);
      if (this.status.traceback?.trim()) {
        lines.push("");
        lines.push("### Build Traceback");
        lines.push("```text");
        lines.push(this.status.traceback.trim());
        lines.push("```");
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
