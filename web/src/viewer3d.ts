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
  if (isInstancedFormat({ shapes: shapesCopy, instances: payload.instances })) {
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
    entityId,
    partName,
    kind,
    index,
    pickXyz,
    entry,
  };
}

export class CadViewport3D {
  private display: Display | null = null;
  private viewer: Viewer | null = null;
  private overlaySvg: SVGSVGElement;
  private topology: Record<string, TopologyEntry> = {};
  private annotations: AnnotationItem[] = [];
  private rafId: number | null = null;
  private resizeObs: ResizeObserver | null = null;
  private hasScene = false;
  private activeCamera: THREE.Camera | null = null;
  private emptyBanner: HTMLElement;

  constructor(
    private readonly hostEl: HTMLElement,
    private readonly onPick: (ev: PickEvent) => void
  ) {
    this.hostEl.classList.add("os-3d-root");

    const canvasWrap = document.createElement("div");
    canvasWrap.className = "os-3d-tcv-host";
    this.hostEl.appendChild(canvasWrap);

    this.overlaySvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    this.overlaySvg.setAttribute("class", "os-3d-overlay");
    this.hostEl.appendChild(this.overlaySvg);

    this.emptyBanner = document.createElement("div");
    this.emptyBanner.className = "os-3d-empty";
    this.emptyBanner.innerHTML = `
      <div class="os-empty-card">
        <h3>Empty Workspace (0 &rarr; 1 Bootstrap)</h3>
        <p>Describe the mechanical part you want to design in the <strong>Global Prompt</strong> panel on the right and press <strong>Commit</strong>, or run <code>offshape build model.py</code>.</p>
      </div>
    `;
    this.hostEl.appendChild(this.emptyBanner);

    const rect = this.hostEl.getBoundingClientRect();
    const cadWidth = Math.max(360, Math.floor((rect.width || 900) - 220));
    const height = Math.max(320, Math.floor(rect.height || 640));

    this.display = new Display(canvasWrap, {
      cadWidth,
      height,
      treeWidth: 220,
      theme: "dark",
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
        treeWidth: 220,
        theme: "dark",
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
      }
    );

    this.resizeObs = new ResizeObserver(() => this.handleResize());
    this.resizeObs.observe(this.hostEl);

    this.startOverlayLoop();
  }

  private handleResize(): void {
    if (!this.viewer || !this.display) return;
    const rect = this.hostEl.getBoundingClientRect();
    if (rect.width < 120 || rect.height < 120) return;
    const treeW = rect.width > 760 ? 220 : 165;
    const cadWidth = Math.max(240, Math.floor(rect.width - treeW));
    const height = Math.max(240, Math.floor(rect.height));
    try {
      (this.viewer as any).resizeCadView?.(cadWidth, treeW, height, false);
    } catch {
      // ignore during transitions
    }
  }

  renderScene(
    payload: ScenePayload | null,
    topology: Record<string, TopologyEntry>,
    preserveCamera = false
  ): void {
    this.topology = topology || {};
    if (!this.viewer) return;

    if (!payload || !payload.shapes) {
      this.hasScene = false;
      this.emptyBanner.style.display = "flex";
      try {
        this.viewer.clear();
      } catch {
        // ignore
      }
      return;
    }

    const prevCam = preserveCamera && this.hasScene ? this.getCameraSnapshot() : null;
    this.emptyBanner.style.display = "none";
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
    if (prevCam) {
      this.restoreCameraSnapshot(prevCam);
    }
  }

  setAnnotations(items: AnnotationItem[]): void {
    this.annotations = items;
    this.drawOverlay();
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

  private startOverlayLoop(): void {
    const tick = () => {
      this.drawOverlay();
      this.rafId = window.requestAnimationFrame(tick);
    };
    this.rafId = window.requestAnimationFrame(tick);
  }

  private drawOverlay(): void {
    const rect = this.hostEl.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    this.overlaySvg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    const elems: string[] = [
      `<defs>
        <marker id="os-dim-end" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#f59e0b"/>
        </marker>
        <marker id="os-dim-start" viewBox="0 0 10 10" refX="1" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M 10 1 L 0 5 L 10 9 z" fill="#f59e0b"/>
        </marker>
      </defs>`,
    ];

    for (const item of this.annotations) {
      if (item.type === "pin") {
        const p = this.projectToOverlay(item.pick_xyz_mm);
        if (!p || !p.visible) continue;
        elems.push(
          `<g class="os-pin-marker">
            <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4.5" fill="#ef4444" stroke="#ffffff" stroke-width="1.5"/>
            <line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="${(p.x + 14).toFixed(1)}" y2="${(p.y - 18).toFixed(1)}" stroke="#ef4444" stroke-width="1.5"/>
            <rect x="${(p.x + 12).toFixed(1)}" y="${(p.y - 32).toFixed(1)}" width="28" height="19" rx="5" fill="#ef4444" stroke="#ffffff" stroke-width="1.2"/>
            <text x="${(p.x + 26).toFixed(1)}" y="${(p.y - 19).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-size="11" font-weight="700" font-family="monospace">#${item.id}</text>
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
              `<line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="${p2.x.toFixed(1)}" y2="${p2.y.toFixed(1)}" stroke="#22c55e" stroke-width="2" stroke-dasharray="4,2" marker-end="url(#os-dim-end)"/>`
            );
          }
        }
      } else if (item.type === "dimension") {
        const pA = this.projectToOverlay(item.point_a_mm);
        const pB = this.projectToOverlay(item.point_b_mm);
        if (!pA || !pB || (!pA.visible && !pB.visible)) continue;
        const mx = (pA.x + pB.x) / 2;
        const my = (pA.y + pB.y) / 2;
        const label = `#${item.id} ${item.current_mm.toFixed(2)}mm`;
        const boxW = Math.max(76, label.length * 6.8 + 12);
        elems.push(
          `<g class="os-dim-marker">
            <line x1="${pA.x.toFixed(1)}" y1="${pA.y.toFixed(1)}" x2="${pB.x.toFixed(1)}" y2="${pB.y.toFixed(1)}" stroke="#f59e0b" stroke-width="2" marker-start="url(#os-dim-start)" marker-end="url(#os-dim-end)"/>
            <rect x="${(mx - boxW / 2).toFixed(1)}" y="${(my - 11).toFixed(1)}" width="${boxW.toFixed(1)}" height="20" rx="4" fill="#0f172a" fill-opacity="0.9" stroke="#f59e0b" stroke-width="1.2"/>
            <text x="${mx.toFixed(1)}" y="${(my + 3).toFixed(1)}" text-anchor="middle" fill="#fde68a" font-size="10.5" font-weight="700" font-family="monospace">${label}</text>
          </g>`
        );
      }
    }

    this.overlaySvg.innerHTML = elems.join("");
  }

  /** Capture raw 3D viewport image as PNG data URL. */
  async captureRawPng(): Promise<string | null> {
    if (this.viewer && this.hasScene) {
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
    if (!baseDataUrl) return null;

    const canvas = this.getCanvasElement();
    const hostRect = this.hostEl.getBoundingClientRect();
    const canvasRect = canvas?.getBoundingClientRect() ?? hostRect;
    const offsetX = canvasRect.left - hostRect.left;
    const offsetY = canvasRect.top - hostRect.top;

    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => {
        const out = document.createElement("canvas");
        out.width = img.width || 1024;
        out.height = img.height || 768;
        const ctx = out.getContext("2d");
        if (!ctx) {
          resolve(baseDataUrl);
          return;
        }
        ctx.drawImage(img, 0, 0, out.width, out.height);

        const sx = canvasRect.width > 0 ? out.width / canvasRect.width : 1;
        const sy = canvasRect.height > 0 ? out.height / canvasRect.height : 1;

        for (const item of this.annotations) {
          if (item.type === "pin") {
            const p = this.projectToOverlay(item.pick_xyz_mm);
            if (!p || !p.visible) continue;
            const x = (p.x - offsetX) * sx;
            const y = (p.y - offsetY) * sy;
            ctx.beginPath();
            ctx.arc(x, y, 6, 0, Math.PI * 2);
            ctx.fillStyle = "#ef4444";
            ctx.fill();
            ctx.lineWidth = 2;
            ctx.strokeStyle = "#ffffff";
            ctx.stroke();

            ctx.beginPath();
            ctx.moveTo(x, y);
            ctx.lineTo(x + 16, y - 22);
            ctx.strokeStyle = "#ef4444";
            ctx.lineWidth = 2;
            ctx.stroke();

            ctx.fillStyle = "#ef4444";
            ctx.fillRect(x + 14, y - 40, 36, 22);
            ctx.strokeStyle = "#ffffff";
            ctx.strokeRect(x + 14, y - 40, 36, 22);
            ctx.fillStyle = "#ffffff";
            ctx.font = "bold 13px monospace";
            ctx.textAlign = "center";
            ctx.fillText(`#${item.id}`, x + 32, y - 24);
          } else if (item.type === "dimension") {
            const pA = this.projectToOverlay(item.point_a_mm);
            const pB = this.projectToOverlay(item.point_b_mm);
            if (!pA || !pB) continue;
            const x1 = (pA.x - offsetX) * sx;
            const y1 = (pA.y - offsetY) * sy;
            const x2 = (pB.x - offsetX) * sx;
            const y2 = (pB.y - offsetY) * sy;
            ctx.beginPath();
            ctx.moveTo(x1, y1);
            ctx.lineTo(x2, y2);
            ctx.strokeStyle = "#f59e0b";
            ctx.lineWidth = 2.5;
            ctx.stroke();

            const mx = (x1 + x2) / 2;
            const my = (y1 + y2) / 2;
            const label = `#${item.id} ${item.current_mm.toFixed(2)}mm`;
            ctx.font = "bold 12px monospace";
            const tw = ctx.measureText(label).width + 14;
            ctx.fillStyle = "rgba(15, 23, 42, 0.92)";
            ctx.fillRect(mx - tw / 2, my - 12, tw, 22);
            ctx.strokeStyle = "#f59e0b";
            ctx.strokeRect(mx - tw / 2, my - 12, tw, 22);
            ctx.fillStyle = "#fde68a";
            ctx.textAlign = "center";
            ctx.fillText(label, mx, my + 4);
          }
        }
        resolve(out.toDataURL("image/png"));
      };
      img.onerror = () => resolve(baseDataUrl);
      img.src = baseDataUrl;
    });
  }

  dispose(): void {
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.resizeObs?.disconnect();
    try {
      this.viewer?.dispose?.();
    } catch {
      // ignore
    }
  }
}
