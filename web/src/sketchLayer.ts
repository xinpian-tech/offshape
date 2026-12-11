import Konva from "konva";

export type SketchTool = "arrow" | "freehand" | "rect" | "ellipse" | "label";

export interface SketchResult {
  pngDataUrl: string;
  comment: string;
}

/**
 * Full-viewport Konva.js 2D markup overlay locked to a captured 3D or 2D snapshot.
 * Supports Konva.Arrow, Konva.Label callouts, Rect, Ellipse, Freehand pen, Undo, Clear.
 */
export class SketchOverlay {
  private modal: HTMLDivElement;
  private stageWrap: HTMLDivElement;
  private commentInput: HTMLInputElement;
  private stage: Konva.Stage | null = null;
  private bgLayer: Konva.Layer | null = null;
  private drawLayer: Konva.Layer | null = null;
  private tool: SketchTool = "arrow";
  private color = "#ef4444";
  private strokeWidth = 3.5;
  private shapesStack: Konva.Node[] = [];
  private activeNode: Konva.Node | null = null;
  private startPos: { x: number; y: number } | null = null;
  private resolver: ((res: SketchResult | null) => void) | null = null;

  constructor() {
    this.modal = document.createElement("div");
    this.modal.className = "os-sketch-modal";
    this.modal.style.display = "none";
    this.modal.innerHTML = `
      <div class="os-sketch-toolbar">
        <span class="os-sketch-title">✏️ Sketch 2D (Locked Camera)</span>
        <div class="os-sketch-tools">
          <button type="button" class="os-tool-btn active" data-tool="arrow">↗ Arrow</button>
          <button type="button" class="os-tool-btn" data-tool="freehand">✎ Pen</button>
          <button type="button" class="os-tool-btn" data-tool="rect">▭ Box</button>
          <button type="button" class="os-tool-btn" data-tool="ellipse">◯ Circle</button>
          <button type="button" class="os-tool-btn" data-tool="label">💬 Label</button>
        </div>
        <div class="os-sketch-colors">
          <button type="button" class="os-swatch active" data-color="#ef4444" style="background:#ef4444"></button>
          <button type="button" class="os-swatch" data-color="#f59e0b" style="background:#f59e0b"></button>
          <button type="button" class="os-swatch" data-color="#22c55e" style="background:#22c55e"></button>
          <button type="button" class="os-swatch" data-color="#38bdf8" style="background:#38bdf8"></button>
        </div>
        <div class="os-sketch-actions">
          <button type="button" class="os-btn-sm" data-act="undo">Undo</button>
          <button type="button" class="os-btn-sm" data-act="clear">Clear</button>
          <input type="text" class="os-sketch-comment" placeholder="Describe what this sketch asks the Agent to change..." />
          <button type="button" class="os-btn-primary" data-act="save">Save Sketch</button>
          <button type="button" class="os-btn-sm" data-act="cancel">Cancel</button>
        </div>
      </div>
      <div class="os-sketch-canvas-host"></div>
    `;
    document.body.appendChild(this.modal);

    this.stageWrap = this.modal.querySelector(".os-sketch-canvas-host") as HTMLDivElement;
    this.commentInput = this.modal.querySelector(".os-sketch-comment") as HTMLInputElement;

    this.modal.addEventListener("click", (e) => {
      const target = e.target as HTMLElement;
      const toolBtn = target.closest("[data-tool]") as HTMLElement | null;
      if (toolBtn) {
        this.tool = toolBtn.dataset.tool as SketchTool;
        this.modal.querySelectorAll("[data-tool]").forEach((el) => el.classList.remove("active"));
        toolBtn.classList.add("active");
        return;
      }

      const colorBtn = target.closest("[data-color]") as HTMLElement | null;
      if (colorBtn && colorBtn.dataset.color) {
        this.color = colorBtn.dataset.color;
        this.modal.querySelectorAll("[data-color]").forEach((el) => el.classList.remove("active"));
        colorBtn.classList.add("active");
        return;
      }

      const actBtn = target.closest("[data-act]") as HTMLElement | null;
      const act = actBtn?.dataset.act;
      if (act === "undo") this.undo();
      else if (act === "clear") this.clear();
      else if (act === "cancel") this.close(null);
      else if (act === "save") this.save();
    });
  }

  open(backgroundPngDataUrl: string): Promise<SketchResult | null> {
    this.modal.style.display = "flex";
    this.commentInput.value = "";
    this.shapesStack = [];
    this.stageWrap.innerHTML = "";

    return new Promise((resolve) => {
      this.resolver = resolve;

      const img = new Image();
      img.onload = () => {
        const hostRect = this.stageWrap.getBoundingClientRect();
        const maxW = Math.max(480, hostRect.width - 24);
        const maxH = Math.max(360, hostRect.height - 24);
        const ratio = Math.min(maxW / img.width, maxH / img.height, 1.5);
        const stageW = Math.round(img.width * ratio);
        const stageH = Math.round(img.height * ratio);

        const container = document.createElement("div");
        container.className = "os-sketch-stage-box";
        this.stageWrap.appendChild(container);

        const stage = new Konva.Stage({
          container,
          width: stageW,
          height: stageH,
        });
        this.stage = stage;

        const bgLayer = new Konva.Layer();
        const drawLayer = new Konva.Layer();
        this.bgLayer = bgLayer;
        this.drawLayer = drawLayer;

        const bgImg = new Konva.Image({
          image: img,
          x: 0,
          y: 0,
          width: stageW,
          height: stageH,
        });
        bgLayer.add(bgImg);
        stage.add(bgLayer);
        stage.add(drawLayer);

        this.bindPointerEvents(stage, drawLayer);
      };
      img.onerror = () => {
        this.close(null);
      };
      img.src = backgroundPngDataUrl;
    });
  }

  private bindPointerEvents(stage: Konva.Stage, layer: Konva.Layer): void {
    stage.on("mousedown touchstart", () => {
      const pos = stage.getPointerPosition();
      if (!pos) return;

      if (this.tool === "label") {
        const text = window.prompt("Callout label text:", "Modify here");
        if (!text || !text.trim()) return;
        const label = new Konva.Label({ x: pos.x, y: pos.y, draggable: true });
        label.add(
          new Konva.Tag({
            fill: this.color,
            pointerDirection: "down",
            pointerWidth: 10,
            pointerHeight: 10,
            cornerRadius: 4,
            stroke: "#ffffff",
            strokeWidth: 1.2,
          })
        );
        label.add(
          new Konva.Text({
            text: text.trim(),
            fontFamily: "monospace",
            fontSize: 13,
            fontStyle: "bold",
            padding: 6,
            fill: "#ffffff",
          })
        );
        layer.add(label);
        this.shapesStack.push(label);
        layer.batchDraw();
        return;
      }

      this.startPos = pos;
      let node: Konva.Node | null = null;
      if (this.tool === "arrow") {
        node = new Konva.Arrow({
          points: [pos.x, pos.y, pos.x, pos.y],
          pointerLength: 14,
          pointerWidth: 12,
          fill: this.color,
          stroke: this.color,
          strokeWidth: this.strokeWidth,
          lineCap: "round",
        });
      } else if (this.tool === "freehand") {
        node = new Konva.Line({
          points: [pos.x, pos.y],
          stroke: this.color,
          strokeWidth: this.strokeWidth,
          tension: 0.4,
          lineCap: "round",
          lineJoin: "round",
        });
      } else if (this.tool === "rect") {
        node = new Konva.Rect({
          x: pos.x,
          y: pos.y,
          width: 1,
          height: 1,
          stroke: this.color,
          strokeWidth: this.strokeWidth,
          cornerRadius: 2,
        });
      } else if (this.tool === "ellipse") {
        node = new Konva.Ellipse({
          x: pos.x,
          y: pos.y,
          radiusX: 1,
          radiusY: 1,
          stroke: this.color,
          strokeWidth: this.strokeWidth,
        });
      }

      if (node) {
        this.activeNode = node;
        layer.add(node as any);
        this.shapesStack.push(node);
        layer.batchDraw();
      }
    });

    stage.on("mousemove touchmove", () => {
      if (!this.activeNode || !this.startPos) return;
      const pos = stage.getPointerPosition();
      if (!pos) return;

      if (this.tool === "arrow" && this.activeNode instanceof Konva.Arrow) {
        this.activeNode.points([this.startPos.x, this.startPos.y, pos.x, pos.y]);
      } else if (this.tool === "freehand" && this.activeNode instanceof Konva.Line) {
        this.activeNode.points(this.activeNode.points().concat([pos.x, pos.y]));
      } else if (this.tool === "rect" && this.activeNode instanceof Konva.Rect) {
        this.activeNode.x(Math.min(this.startPos.x, pos.x));
        this.activeNode.y(Math.min(this.startPos.y, pos.y));
        this.activeNode.width(Math.abs(pos.x - this.startPos.x));
        this.activeNode.height(Math.abs(pos.y - this.startPos.y));
      } else if (this.tool === "ellipse" && this.activeNode instanceof Konva.Ellipse) {
        this.activeNode.x((this.startPos.x + pos.x) / 2);
        this.activeNode.y((this.startPos.y + pos.y) / 2);
        this.activeNode.radiusX(Math.max(1, Math.abs(pos.x - this.startPos.x) / 2));
        this.activeNode.radiusY(Math.max(1, Math.abs(pos.y - this.startPos.y) / 2));
      }
      layer.batchDraw();
    });

    stage.on("mouseup touchend", () => {
      this.activeNode = null;
      this.startPos = null;
    });
  }

  private undo(): void {
    const last = this.shapesStack.pop();
    if (last) {
      last.destroy();
      this.drawLayer?.batchDraw();
    }
  }

  private clear(): void {
    while (this.shapesStack.length > 0) {
      this.shapesStack.pop()?.destroy();
    }
    this.drawLayer?.batchDraw();
  }

  private save(): void {
    if (!this.stage) {
      this.close(null);
      return;
    }
    const pngDataUrl = this.stage.toDataURL({ pixelRatio: 1.5, mimeType: "image/png" });
    const comment = this.commentInput.value.trim() || "2D markup sketch";
    this.close({ pngDataUrl, comment });
  }

  private close(result: SketchResult | null): void {
    this.modal.style.display = "none";
    this.stage?.destroy();
    this.stage = null;
    this.bgLayer = null;
    this.drawLayer = null;
    const fn = this.resolver;
    this.resolver = null;
    fn?.(result);
  }
}
