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
  private color = "#D93025";
  private strokeWidth = 3.5;
  private shapesStack: Konva.Node[] = [];
  private activeNode: Konva.Node | null = null;
  private startPos: { x: number; y: number } | null = null;
  private resolver: ((res: SketchResult | null) => void) | null = null;
  private keyHandler: ((e: KeyboardEvent) => void) | null = null;

  constructor() {
    this.modal = document.createElement("div");
    this.modal.className = "os-sketch-modal";
    this.modal.setAttribute("role", "dialog");
    this.modal.setAttribute("aria-modal", "true");
    this.modal.setAttribute("aria-label", "Sketch Markup");
    this.modal.style.display = "none";
    this.modal.innerHTML = `
      <div class="os-sketch-sheet">
        <div class="os-sketch-toolbar">
          <span class="os-sketch-title">Sketch Markup</span>
          <div class="os-segmented os-segmented--auto" role="radiogroup" aria-label="Drawing tools">
            <button type="button" class="os-seg-btn active" role="radio" aria-checked="true" data-tool="arrow">
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 13L13 3M7 3h6v6"/></svg>
              <span>Arrow</span>
            </button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" data-tool="freehand">
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 13.5l2.5-.7 8-8-1.8-1.8-8 8-.7 2.5z"/></svg>
              <span>Pen</span>
            </button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" data-tool="rect">
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="2.5" y="3.5" width="11" height="9" rx="1"/></svg>
              <span>Box</span>
            </button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" data-tool="ellipse">
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="8" cy="8" r="5"/></svg>
              <span>Circle</span>
            </button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" data-tool="label">
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 3.5h11v7.5H7l-2.5 2v-2h-2z"/></svg>
              <span>Callout</span>
            </button>
          </div>
          <div class="os-sketch-colors" role="radiogroup" aria-label="Ink color">
            <button type="button" class="os-swatch active" data-color="#D93025" aria-label="Red ink" style="background:#D93025"></button>
            <button type="button" class="os-swatch" data-color="#C97A00" aria-label="Amber ink" style="background:#C97A00"></button>
            <button type="button" class="os-swatch" data-color="#1E8E3E" aria-label="Green ink" style="background:#1E8E3E"></button>
            <button type="button" class="os-swatch" data-color="#0A64FF" aria-label="Blue ink" style="background:#0A64FF"></button>
          </div>
          <div class="os-sketch-actions">
            <button type="button" class="os-tb-btn" data-act="undo">Undo</button>
            <button type="button" class="os-tb-btn" data-act="clear">Clear</button>
            <input type="text" class="os-input os-sketch-comment" aria-label="Sketch note" placeholder="Describe the requested change…" />
            <button type="button" class="os-btn" data-act="cancel">Cancel</button>
            <button type="button" class="os-btn os-btn-primary" data-act="save">Add Sketch</button>
          </div>
        </div>
        <div class="os-sketch-canvas-host"></div>
      </div>
    `;
    document.body.appendChild(this.modal);

    this.stageWrap = this.modal.querySelector(".os-sketch-canvas-host") as HTMLDivElement;
    this.commentInput = this.modal.querySelector(".os-sketch-comment") as HTMLInputElement;

    this.modal.addEventListener("click", (e) => {
      const target = e.target as HTMLElement;
      const toolBtn = target.closest("[data-tool]") as HTMLElement | null;
      if (toolBtn) {
        this.tool = toolBtn.dataset.tool as SketchTool;
        this.modal.querySelectorAll("[data-tool]").forEach((el) => {
          el.classList.remove("active");
          el.setAttribute("aria-checked", "false");
        });
        toolBtn.classList.add("active");
        toolBtn.setAttribute("aria-checked", "true");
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

    this.keyHandler = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        this.close(null);
      }
    };
    window.addEventListener("keydown", this.keyHandler);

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
    if (this.keyHandler) {
      window.removeEventListener("keydown", this.keyHandler);
      this.keyHandler = null;
    }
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
