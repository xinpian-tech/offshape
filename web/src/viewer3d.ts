import * as THREE from "three";
import {
  Display,
  Viewer,
  decodeInstancedFormat,
  isInstancedFormat,
  resolveInstances,
  type PickInfo,
  type Shape,
  type Shapes,
} from "three-cad-viewer";
import type {
  AnnotationItem,
  CameraSnapshot,
  ScenePayload,
  TopologyEntry,
  Vec3,
} from "./types.js";

export interface PickEvent {
  entityId: string;
  partName: string;
  kind: "face" | "edge" | "solid";
  index: number | null;
  pickXyz: Vec3;
  entry: TopologyEntry | null;
}

function toFloat32(v: any): Float32Array {
  return v instanceof Float32Array ? v : new Float32Array(v || []);
}

function toUint32(v: any): Uint32Array {
  return v instanceof Uint32Array ? v : new Uint32Array(v || []);
}

function decodeSceneToShapes(payload: ScenePayload): Shapes {
  // Deep-clone shapes tree so resolveInstances never mutates stored revision data
  const shapesCopy = JSON.parse(JSON.stringify(payload.shapes));
  if (isInstancedFormat(payload) &&
      (!payload.instances.length || payload.instances[0].vertices?.codec === "b64")) {
    return decodeInstancedFormat({ shapes: shapesCopy, instances: payload.instances });
  }
  const typedInstances: Shape[] = (payload.instances || []).map((inst: any) => ({
    vertices: toFloat32(inst.vertices),
    triangles: toUint32(inst.triangles),
    normals: toFloat32(inst.normals),
    edges: toFloat32(inst.edges),
    obj_vertices: toFloat32(inst.obj_vertices),
    face_types: toUint32(inst.face_types),
    edge_types: toUint32(inst.edge_types),
    triangles_per_face: toUint32(inst.triangles_per_face),
    segments_per_edge: toUint32(inst.segments_per_edge),
  }));
  return resolveInstances(shapesCopy, typedInstances);
}

function parsePick(
  pick: PickInfo,
  topology: Record<string, TopologyEntry>
): PickEvent | null {
  const partName = (pick.name || "").replace(/^.*\//, "");
  const comp = pick.component || "";
  let kind: "face" | "edge" | "solid" = "solid";
  let index: number | null = null;
  let entityId = partName;

  const faceMatch = comp.match(/faces_(\d+)$/i);
  const edgeMatch = comp.match(/edges_(\d+)$/i);
  if (faceMatch) {
    kind = "face";
    index = Number(faceMatch[1]);
    entityId = `${partName}:Face_${index}`;
  } else if (edgeMatch) {
    kind = "edge";
    index = Number(edgeMatch[1]);
    entityId = `${partName}:Edge_${index}`;
  }

  const entry = topology[entityId] ?? null;
  const fallbackPt: Vec3 = pick.boundingSphere?.center
    ? [
        pick.boundingSphere.center.x,
        pick.boundingSphere.center.y,
        pick.boundingSphere.center.z,
      ]
    : [0, 0, 0];
  const rawPt = pick.point ?? entry?.center_mm ?? entry?.midpoint_mm ?? fallbackPt;
  const pickXyz: Vec3 = [
    Math.round(rawPt[0] * 1000) / 1000,
    Math.round(rawPt[1] * 1000) / 1000,
    Math.round(rawPt[2] * 1000) / 1000,
  ];

  return {
    entityId: entry?.id ?? entityId,
    partName,
    kind,
    index: entry?.index ?? index,
    pickXyz,
    entry,
  };
}

export class CadViewport3D {
  private display: Display | null = null;
  private viewer: Viewer | null = null;
  private canvasWrap: HTMLDivElement;
  private overlaySvg: SVGSVGElement;
  private topology: Record<string, TopologyEntry> = {};
  private annotations: AnnotationItem[] = [];
  private resizeObs: ResizeObserver | null = null;
  private animMutObs: MutationObserver | null = null;
  private explodeSliderEl: HTMLInputElement | null = null;
  private explodePctEl: HTMLSpanElement | null = null;
  private splitterXEl: HTMLDivElement | null = null;
  private splitterYEl: HTMLDivElement | null = null;
  private userTreeWidth: number | null = null;
  private userTreeHeightRatio: number | null = null;
  private lastComputedTreeW = 220;
  private lastComputedTreeH = 340;
  private lastComputedBodyH = 600;
  private hasScene = false;
  private activeCamera: THREE.Camera | null = null;

  constructor(
    private readonly hostEl: HTMLElement,
    private readonly onPick: (ev: PickEvent) => void
  ) {
    this.hostEl.classList.add("os-3d-root");

    this.canvasWrap = document.createElement("div");
    this.canvasWrap.className = "os-3d-tcv-host is-empty";
    this.hostEl.appendChild(this.canvasWrap);

    this.overlaySvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    this.overlaySvg.setAttribute("class", "os-3d-overlay");
    this.hostEl.appendChild(this.overlaySvg);

    const rect = this.hostEl.getBoundingClientRect();
    const treeWidth = 220;
    const cadWidth = Math.max(360, Math.floor((rect.width || 900) - treeWidth - 1));
    const height = Math.max(280, Math.floor((rect.height || 640) - 32));
    const treeHeight = Math.round(height * 0.56);

    this.display = new Display(this.canvasWrap, {
      cadWidth,
      height,
      treeWidth,
      treeHeight,
      theme: "light",
      glass: false,
      tools: true,
      pinning: false,
      measureTools: true,
      externalMeasurementBackend: false,
      selectTool: true,
      explodeTool: true,
      zscaleTool: false,
      zebraTool: false,
      studioTool: false,
    });

    this.viewer = new Viewer(
      this.display,
      {
        cadWidth,
        height,
        treeWidth,
        treeHeight,
        theme: "light",
        tools: true,
      } as any,
      (change) => {
        const pick = change?.lastPick?.new;
        if (pick) {
          const parsed = parsePick(pick, this.topology);
          if (parsed) {
            this.onPick(parsed);
          }
        }
        if (change?.animationSliderValue !== undefined) {
          this.syncExplodeSliderUi(Number(change.animationSliderValue.new));
        }
        if (change?.animationMode !== undefined) {
          this.syncExplodeSliderUi();
          window.requestAnimationFrame(() => this.positionExplodePopover());
        }
      }
    );

    this.installSidebarSplitters();
    this.enhanceExplodePopover();
    this.resizeObs = new ResizeObserver(() => this.handleResize());
    this.resizeObs.observe(this.hostEl);
  }

  /**
   * Install OS X Yosemite NSSplitView 1px thin dividers (6px grab hot-zones) on the left sidebar:
   * - Vertical splitter (.os-tcv-splitter-x): resizes left sidebar width vs. 3D viewport
   * - Horizontal splitter (.os-tcv-splitter-y): resizes upper Assembly Tree vs. bottom Info pane
   */
  private installSidebarSplitters(): void {
    const navEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_navigation");
    const treeEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_tree");
    if (!navEl || !treeEl) return;

    const splitX = document.createElement("div");
    splitX.className = "os-tcv-splitter-x";
    splitX.tabIndex = 0;
    splitX.setAttribute("role", "separator");
    splitX.setAttribute("aria-orientation", "vertical");
    splitX.setAttribute("aria-label", "Resize assembly tree sidebar width");
    splitX.title = "Drag to resize sidebar width (double-click to reset)";
    navEl.appendChild(splitX);
    this.splitterXEl = splitX;

    let draggingX = false;
    let startClientX = 0;
    let startTreeW = 220;

    splitX.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      draggingX = true;
      startClientX = e.clientX;
      startTreeW = this.lastComputedTreeW;
      splitX.dataset.dragging = "true";
      document.body.classList.add("os-is-resizing-col");
      splitX.setPointerCapture(e.pointerId);
    });

    splitX.addEventListener("pointermove", (e) => {
      if (!draggingX) return;
      this.userTreeWidth = Math.round(startTreeW + (e.clientX - startClientX));
      this.handleResize();
    });

    const endDragX = () => {
      if (!draggingX) return;
      draggingX = false;
      delete splitX.dataset.dragging;
      document.body.classList.remove("os-is-resizing-col");
      splitX.blur();
    };
    splitX.addEventListener("pointerup", endDragX);
    splitX.addEventListener("pointercancel", endDragX);

    splitX.addEventListener("dblclick", (e) => {
      e.preventDefault();
      this.userTreeWidth = null;
      this.handleResize();
    });

    splitX.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 32 : 12;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        this.userTreeWidth = this.lastComputedTreeW - step;
        this.handleResize();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        this.userTreeWidth = this.lastComputedTreeW + step;
        this.handleResize();
      } else if (e.key === "Home") {
        e.preventDefault();
        this.userTreeWidth = 148;
        this.handleResize();
      }
    });

    const splitY = document.createElement("div");
    splitY.className = "os-tcv-splitter-y";
    splitY.tabIndex = 0;
    splitY.setAttribute("role", "separator");
    splitY.setAttribute("aria-orientation", "horizontal");
    splitY.setAttribute("aria-label", "Resize assembly tree height");
    splitY.title = "Drag to resize tree and info panes (double-click to reset)";
    treeEl.appendChild(splitY);
    this.splitterYEl = splitY;

    let draggingY = false;
    let startClientY = 0;
    let startTreeH = 340;

    splitY.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      draggingY = true;
      startClientY = e.clientY;
      startTreeH = this.lastComputedTreeH;
      splitY.dataset.dragging = "true";
      document.body.classList.add("os-is-resizing-row");
      splitY.setPointerCapture(e.pointerId);
    });

    splitY.addEventListener("pointermove", (e) => {
      if (!draggingY) return;
      const nextH = Math.round(startTreeH + (e.clientY - startClientY));
      this.userTreeHeightRatio = nextH / Math.max(1, this.lastComputedBodyH);
      this.handleResize();
    });

    const endDragY = () => {
      if (!draggingY) return;
      draggingY = false;
      delete splitY.dataset.dragging;
      document.body.classList.remove("os-is-resizing-row");
      splitY.blur();
    };
    splitY.addEventListener("pointerup", endDragY);
    splitY.addEventListener("pointercancel", endDragY);

    splitY.addEventListener("dblclick", (e) => {
      e.preventDefault();
      this.userTreeHeightRatio = null;
      this.handleResize();
    });

    splitY.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 32 : 12;
      if (e.key === "ArrowUp") {
        e.preventDefault();
        this.userTreeHeightRatio =
          (this.lastComputedTreeH - step) / Math.max(1, this.lastComputedBodyH);
        this.handleResize();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        this.userTreeHeightRatio =
          (this.lastComputedTreeH + step) / Math.max(1, this.lastComputedBodyH);
        this.handleResize();
      }
    });
  }

  private enhanceExplodePopover(): void {
    const animEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_animation");
    if (!animEl) return;

    animEl.setAttribute("role", "dialog");
    animEl.setAttribute("aria-modal", "false");
    animEl.setAttribute("aria-label", "Explode assembly");

    const titleEl = document.createElement("span");
    titleEl.className = "os-explode-label";
    titleEl.textContent = "Explode:";
    animEl.insertBefore(titleEl, animEl.firstChild);

    const slider = animEl.querySelector<HTMLInputElement>(".tcv_animation_slider");
    this.explodeSliderEl = slider;
    if (slider) {
      slider.setAttribute("aria-label", "Explode distance");
      slider.addEventListener("input", () => this.syncExplodeSliderUi());

      const pctEl = document.createElement("span");
      pctEl.className = "os-explode-pct";
      pctEl.textContent = "0%";
      this.explodePctEl = pctEl;
      const sliderWrap = slider.parentElement;
      if (sliderWrap && sliderWrap.parentElement === animEl) {
        sliderWrap.classList.add("os-explode-slider-wrap");
        animEl.insertBefore(pctEl, sliderWrap.nextSibling);
      } else {
        animEl.appendChild(pctEl);
      }
    }

    const transportGroup = document.createElement("span");
    transportGroup.className = "os-explode-transport";
    transportGroup.setAttribute("role", "group");
    transportGroup.setAttribute("aria-label", "Explode animation playback");
    for (const cls of [".tcv_play", ".tcv_pause", ".tcv_stop"]) {
      const btn = animEl.querySelector<HTMLElement>(cls);
      const wrap = btn?.parentElement?.parentElement === animEl ? btn.parentElement : btn;
      if (wrap) transportGroup.appendChild(wrap);
    }
    if (transportGroup.childNodes.length > 0) {
      animEl.appendChild(transportGroup);
    }

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "os-explode-close";
    closeBtn.setAttribute("aria-label", "Close explode popover");
    closeBtn.title = "Exit explode view and reassemble parts";
    closeBtn.innerHTML = `<svg viewBox="0 0 12 12" width="10" height="10" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6"/></svg>`;
    closeBtn.addEventListener("click", () => {
      this.canvasWrap.querySelector<HTMLElement>(".tcv_button_explode")?.click();
    });
    animEl.appendChild(closeBtn);

    this.syncExplodeSliderUi();

    this.animMutObs = new MutationObserver(() => {
      if (animEl.style.display !== "none") {
        this.syncExplodeSliderUi();
        this.positionExplodePopover();
      }
    });
    this.animMutObs.observe(animEl, { attributes: true, attributeFilter: ["style"] });
  }

  private syncExplodeSliderUi(overrideVal?: number): void {
    const slider = this.explodeSliderEl;
    if (!slider) return;
    const raw =
      typeof overrideVal === "number" && !Number.isNaN(overrideVal)
        ? overrideVal
        : Number(slider.value || 0);
    const max = Number(slider.max || 1000) || 1000;
    const pct = Math.min(100, Math.max(0, Math.round((raw / max) * 100)));
    slider.style.setProperty("--os-slider-pct", `${pct}%`);
    if (this.explodePctEl) {
      this.explodePctEl.textContent = `${pct}%`;
    }
  }

  private positionExplodePopover(): void {
    const animEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_animation");
    const viewEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_view");
    if (!animEl || !viewEl || animEl.style.display === "none") return;

    let anchorEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_button_explode");
    if (!anchorEl || anchorEl.getBoundingClientRect().width === 0) {
      anchorEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_more-btn");
    }
    if (!anchorEl) return;

    const hostRect = this.hostEl.getBoundingClientRect();
    const viewRect = viewEl.getBoundingClientRect();
    const btnRect = anchorEl.getBoundingClientRect();
    if (viewRect.width <= 0 || btnRect.width <= 0) return;

    const popW = animEl.offsetWidth || 308;
    const btnCenterInView = btnRect.left + btnRect.width / 2 - viewRect.left;
    /* Keep popover clear of the left Tree/Clip/Material tabs whenever the button sits over the 3D canvas */
    const minLeft = btnCenterInView >= 20 ? 6 : hostRect.left - viewRect.left + 8;
    const maxLeft = hostRect.right - viewRect.left - popW - 8;
    const clampedLeft = Math.round(
      Math.min(Math.max(minLeft, btnCenterInView - popW / 2), Math.max(minLeft, maxLeft))
    );
    const arrowX = Math.round(
      Math.min(Math.max(12, btnCenterInView - clampedLeft - 5), popW - 22)
    );

    animEl.style.setProperty("--os-explode-left", `${clampedLeft}px`);
    animEl.style.setProperty("--os-explode-arrow-x", `${arrowX}px`);
  }

  private handleResize(): void {
    if (!this.viewer || !this.display) return;
    const rect = this.hostEl.getBoundingClientRect();
    if (rect.width < 120 || rect.height < 120) return;
    const toolbarEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_toolbar");
    const toolbarH = toolbarEl ? Math.ceil(toolbarEl.getBoundingClientRect().height) || 32 : 32;

    const minTreeW = 148;
    const minCadW = 220;
    const maxTreeW = Math.max(minTreeW, Math.min(460, Math.floor(rect.width - minCadW - 1)));
    const defaultTreeW = rect.width > 760 ? 220 : 168;
    const rawTreeW = this.userTreeWidth ?? defaultTreeW;
    const treeW = Math.min(maxTreeW, Math.max(minTreeW, Math.round(rawTreeW)));

    const cadWidth = Math.max(minCadW, Math.floor(rect.width - treeW - 1));
    const height = Math.max(200, Math.floor(rect.height - toolbarH));

    const minTreeH = 110;
    const minInfoH = 76;
    const maxTreeH = Math.max(minTreeH, height - minInfoH);
    const ratio = this.userTreeHeightRatio ?? 0.56;
    const treeH = Math.min(maxTreeH, Math.max(minTreeH, Math.round(height * ratio)));
    const infoH = Math.max(minInfoH, height - treeH);

    this.lastComputedTreeW = treeW;
    this.lastComputedTreeH = treeH;
    this.lastComputedBodyH = height;

    try {
      (this.viewer as any).state?.set?.("treeHeight", treeH);
      (this.viewer as any).resizeCadView?.(cadWidth, treeW, height, false);
    } catch {
      // ignore during transitions
    }

    const navEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_navigation");
    const treeEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_tree");
    const infoWrapEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_info_wrapper");
    const infoEl = this.canvasWrap.querySelector<HTMLElement>(".tcv_cad_info");
    if (navEl) navEl.style.width = `${treeW}px`;
    if (treeEl) treeEl.style.height = `${treeH}px`;
    if (infoWrapEl) infoWrapEl.style.height = `${infoH}px`;
    if (infoEl) infoEl.style.height = `${infoH}px`;

    if (this.splitterXEl) {
      this.splitterXEl.setAttribute("aria-valuemin", String(minTreeW));
      this.splitterXEl.setAttribute("aria-valuemax", String(maxTreeW));
      this.splitterXEl.setAttribute("aria-valuenow", String(treeW));
      this.splitterXEl.dataset.atMin = String(treeW <= minTreeW);
      this.splitterXEl.dataset.atMax = String(treeW >= maxTreeW);
    }
    if (this.splitterYEl) {
      this.splitterYEl.setAttribute("aria-valuemin", String(minTreeH));
      this.splitterYEl.setAttribute("aria-valuemax", String(maxTreeH));
      this.splitterYEl.setAttribute("aria-valuenow", String(treeH));
      this.splitterYEl.dataset.atMin = String(treeH <= minTreeH);
      this.splitterYEl.dataset.atMax = String(treeH >= maxTreeH);
    }

    this.positionExplodePopover();
    if (this.annotations.some((item) => item.type === "pin" || item.type === "dimension")) {
      this.drawOverlay();
    }
  }

  renderScene(
    payload: ScenePayload | null,
    topology: Record<string, TopologyEntry>,
    preserveCamera = false
  ): void {
    this.topology = {};
    for (const [id, entry] of Object.entries(topology || {})) {
      const meshId = entry.mesh_index === undefined ? id : `${entry.part}:Edge_${entry.mesh_index}`;
      this.topology[meshId] = entry;
    }
    if (!this.viewer) return;

    if (!payload || !payload.shapes) {
      this.hasScene = false;
      this.overlaySvg.replaceChildren();
      this.canvasWrap.classList.add("is-empty");
      try {
        this.viewer.clear();
      } catch {
        // ignore
      }
      return;
    }

    const prevCam = preserveCamera && this.hasScene ? this.getCameraSnapshot() : null;
    this.canvasWrap.classList.remove("is-empty");
    const shapes = decodeSceneToShapes(payload);

    try {
      this.viewer.clear();
    } catch {
      // ignore if nothing rendered yet
    }

    this.viewer.render(
      shapes,
      {
        ambientIntensity: 1.0,
        directIntensity: 1.15,
        metalness: 0.25,
        roughness: 0.6,
        edgeColor: 0x334155,
        defaultOpacity: 0.5,
        normalLen: 0,
      },
      {
        axes: true,
        axes0: true,
        grid: [true, false, false],
        ortho: true,
        transparent: false,
        blackEdges: false,
        control: "orbit",
        up: "Z",
        ticks: 10,
        centerGrid: false,
        collapse: 0,
        clipIntersection: false,
        clipPlaneHelpers: false,
        clipObjectColors: true,
      }
    );

    this.hasScene = true;
    this.activeCamera = (this.viewer as any)?.camera?.getCamera?.() ?? null;
    this.handleResize();
    if (prevCam) {
      this.restoreCameraSnapshot(prevCam);
    }
    this.viewer.onAfterRender?.();
  }

  setAnnotations(items: AnnotationItem[]): void {
    this.annotations = items;
    if (!this.viewer) return;
    if (items.some((item) => item.type === "pin" || item.type === "dimension")) {
      this.viewer.onAfterRender = () => this.drawOverlay();
      this.drawOverlay();
    } else {
      this.viewer.onAfterRender = null;
      this.overlaySvg.replaceChildren();
    }
  }

  getCameraSnapshot(): CameraSnapshot | null {
    if (!this.viewer || !this.hasScene) return null;
    try {
      const s = this.viewer.getCameraLocationSettings();
      if (!s || !s.position || !s.quaternion || !s.target) return null;
      return {
        position: [s.position[0], s.position[1], s.position[2]],
        quaternion: [s.quaternion[0], s.quaternion[1], s.quaternion[2], s.quaternion[3]],
        target: [s.target[0], s.target[1], s.target[2]],
        zoom: typeof s.zoom === "number" ? s.zoom : 1,
      };
    } catch {
      return null;
    }
  }

  restoreCameraSnapshot(cam: CameraSnapshot | null | undefined): void {
    if (!this.viewer || !this.hasScene || !cam) return;
    try {
      this.viewer.setCameraLocationSettings(cam.position, cam.quaternion, cam.target, cam.zoom, true);
    } catch {
      // ignore
    }
  }

  private getCanvasElement(): HTMLCanvasElement | null {
    return this.hostEl.querySelector("canvas");
  }

  private projectToOverlay(pt: Vec3): { x: number; y: number; visible: boolean } | null {
    if (!this.viewer || !this.hasScene) return null;
    const cam: THREE.Camera | null =
      (this.viewer as any)?.camera?.getCamera?.() ?? this.activeCamera;
    const canvas = this.getCanvasElement();
    if (!cam || !canvas) return null;

    const hostRect = this.hostEl.getBoundingClientRect();
    const canvasRect = canvas.getBoundingClientRect();
    if (canvasRect.width <= 0 || canvasRect.height <= 0) return null;

    const v = new THREE.Vector3(pt[0], pt[1], pt[2]);
    v.project(cam);
    const visible = v.z >= -1.05 && v.z <= 1.05;
    const x = canvasRect.left - hostRect.left + ((v.x + 1) / 2) * canvasRect.width;
    const y = canvasRect.top - hostRect.top + ((1 - v.y) / 2) * canvasRect.height;
    return { x, y, visible };
  }

  private drawOverlay(): void {
    const rect = this.hostEl.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    this.overlaySvg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    const elems: string[] = [
      `<defs>
        <marker id="os-dim-end" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#C97A00"/>
        </marker>
        <marker id="os-dim-start" viewBox="0 0 10 10" refX="1" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M 10 1 L 0 5 L 10 9 z" fill="#C97A00"/>
        </marker>
      </defs>`,
    ];

    for (const item of this.annotations) {
      if (item.type === "pin") {
        const p = this.projectToOverlay(item.pick_xyz_mm);
        if (!p || !p.visible) continue;
        elems.push(
          `<g class="os-pin-marker">
            <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4.5" fill="#D93025" stroke="#ffffff" stroke-width="1.5"/>
            <line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="${(p.x + 14).toFixed(1)}" y2="${(p.y - 18).toFixed(1)}" stroke="#D93025" stroke-width="1.5"/>
            <rect x="${(p.x + 12).toFixed(1)}" y="${(p.y - 32).toFixed(1)}" width="28" height="19" rx="4" fill="#D93025" stroke="#ffffff" stroke-width="1.2"/>
            <text x="${(p.x + 26).toFixed(1)}" y="${(p.y - 19).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-size="11" font-weight="700" font-family="Menlo, Monaco, monospace">#${item.id}</text>
          </g>`
        );
        if (item.drag_delta_mm && item.drag_delta_mm.some((v) => Math.abs(v) > 1e-4)) {
          const targetPt: Vec3 = [
            item.pick_xyz_mm[0] + item.drag_delta_mm[0],
            item.pick_xyz_mm[1] + item.drag_delta_mm[1],
            item.pick_xyz_mm[2] + item.drag_delta_mm[2],
          ];
          const p2 = this.projectToOverlay(targetPt);
          if (p2 && p2.visible) {
            elems.push(
              `<line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="${p2.x.toFixed(1)}" y2="${p2.y.toFixed(1)}" stroke="#1E8E3E" stroke-width="2" stroke-dasharray="4,2" marker-end="url(#os-dim-end)"/>`
            );
          }
        }
      } else if (item.type === "dimension") {
        const pA = this.projectToOverlay(item.point_a_mm);
        const pB = this.projectToOverlay(item.point_b_mm);
        if (!pA || !pB || (!pA.visible && !pB.visible)) continue;
        const mx = (pA.x + pB.x) / 2;
        const my = (pA.y + pB.y) / 2;
        const label = `#${item.id} ${item.current_mm.toFixed(2)} mm`;
        const boxW = Math.max(82, label.length * 6.8 + 14);
        elems.push(
          `<g class="os-dim-marker">
            <line x1="${pA.x.toFixed(1)}" y1="${pA.y.toFixed(1)}" x2="${pB.x.toFixed(1)}" y2="${pB.y.toFixed(1)}" stroke="#C97A00" stroke-width="2" marker-start="url(#os-dim-start)" marker-end="url(#os-dim-end)"/>
            <rect x="${(mx - boxW / 2).toFixed(1)}" y="${(my - 11).toFixed(1)}" width="${boxW.toFixed(1)}" height="20" rx="4" fill="#FFFFFF" fill-opacity="0.96" stroke="#C97A00" stroke-width="1.2"/>
            <text x="${mx.toFixed(1)}" y="${(my + 3).toFixed(1)}" text-anchor="middle" fill="#1F2937" font-size="10.5" font-weight="700" font-family="Menlo, Monaco, monospace">${label}</text>
          </g>`
        );
      }
    }

    this.overlaySvg.innerHTML = elems.join("");
  }

  /** Capture raw 3D viewport image as PNG data URL. */
  async captureRawPng(): Promise<string | null> {
    if (!this.hasScene) return null;
    if (this.viewer) {
      try {
        const res = await this.viewer.captureView({ view: "current" } as any);
        if (res?.dataUrl) return res.dataUrl;
      } catch {
        // fallback to WebGL canvas
      }
    }
    const canvas = this.getCanvasElement();
    if (!canvas) return null;
    try {
      return canvas.toDataURL("image/png");
    } catch {
      return null;
    }
  }

  /** Capture 3D viewport composited with #1..#N annotation badges & dimension arrows. */
  async captureOverviewPng(): Promise<string | null> {
    const baseDataUrl = await this.captureRawPng();
    if (!baseDataUrl || !this.annotations.some((item) => item.type !== "sketch")) return baseDataUrl;

    const canvas = this.getCanvasElement()?.getBoundingClientRect();
    if (!canvas?.width || !canvas.height) return baseDataUrl;
    this.drawOverlay();
    const host = this.hostEl.getBoundingClientRect();
    const svg = this.overlaySvg.cloneNode(true) as SVGSVGElement;
    svg.setAttribute("width", String(host.width));
    svg.setAttribute("height", String(host.height));

    const overlay = new Image();
    overlay.src = "data:image/svg+xml;charset=utf-8," +
      encodeURIComponent(new XMLSerializer().serializeToString(svg));
    const base = new Image();
    base.src = baseDataUrl;
    try {
      await Promise.all([base.decode(), overlay.decode()]);
      const out = document.createElement("canvas");
      out.width = base.naturalWidth;
      out.height = base.naturalHeight;
      const ctx = out.getContext("2d");
      if (!ctx) return baseDataUrl;
      ctx.drawImage(base, 0, 0);
      ctx.scale(out.width / canvas.width, out.height / canvas.height);
      ctx.drawImage(overlay, host.left - canvas.left, host.top - canvas.top, host.width, host.height);
      return out.toDataURL("image/png");
    } catch {
      return baseDataUrl;
    }
  }

  dispose(): void {
    if (this.viewer) this.viewer.onAfterRender = null;
    this.animMutObs?.disconnect();
    this.resizeObs?.disconnect();
    try {
      this.viewer?.dispose?.();
    } catch {
      // ignore
    }
  }
}
