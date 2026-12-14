import Konva from "konva";

export type SketchTool = "arrow" | "freehand" | "rect" | "ellipse" | "label";

export interface SketchResult {
  pngDataUrl: string;
  comment: string;
}

function isModKey(ev: KeyboardEvent): boolean {
  const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
  return isMac ? ev.metaKey && !ev.ctrlKey : ev.ctrlKey && !ev.metaKey;
}

/**
 * OS X Yosemite Document-Modal Sheet for 2D Konva.js markup locked to a captured 3D or 2D snapshot.
 * Emerges borderlessly beneath the window's unified toolbar (HIG pp. 152-157) and uses an anchored
 * Yosemite Popover (HIG p. 217) for placing Callout tags without native browser prompt() dialogs.
 */
export class SketchOverlay {
  private modal: HTMLDivElement;
  private stageWrap: HTMLDivElement;
  private commentInput: HTMLInputElement;
  private undoBtn: HTMLButtonElement;
  private redoBtn: HTMLButtonElement;
  private clearBtn: HTMLButtonElement;
  private calloutPopover: HTMLDivElement;
  private calloutInput: HTMLInputElement;
  private pendingCalloutPos: { x: number; y: number } | null = null;

  private stage: Konva.Stage | null = null;
  private bgLayer: Konva.Layer | null = null;
  private drawLayer: Konva.Layer | null = null;
  private tool: SketchTool = "arrow";
  private color = "#D93025";
  private strokeWidth = 3.5;
  private shapesStack: Konva.Node[] = [];
  private redoStack: Konva.Node[] = [];
  private activeNode: Konva.Node | null = null;
  private startPos: { x: number; y: number } | null = null;
  private resolver: ((res: SketchResult | null) => void) | null = null;
  private keyHandler: ((e: KeyboardEvent) => void) | null = null;
  private previouslyFocused: HTMLElement | null = null;

  constructor() {
    this.modal = document.createElement("div");
    this.modal.className = "os-sketch-modal";
    this.modal.setAttribute("role", "dialog");
    this.modal.setAttribute("aria-modal", "true");
    this.modal.setAttribute("aria-labelledby", "os-sketch-sheet-title");
    this.modal.style.display = "none";
    this.modal.innerHTML = `
      <div class="os-sketch-sheet">
        <div class="os-sketch-toolbar" role="toolbar" aria-label="Markup tools">
          <span class="os-sketch-title" id="os-sketch-sheet-title">Sketch Markup</span>
          <span class="os-vsep" aria-hidden="true"></span>
          <div class="os-segmented" id="os-sketch-tools" role="radiogroup" aria-label="Drawing tool">
            <button type="button" class="os-seg-btn active" role="radio" aria-checked="true" tabindex="0" data-tool="arrow" title="Draw a directional pointer arrow">Arrow</button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-tool="freehand" title="Sketch a freehand ink stroke">Pen</button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-tool="rect" title="Outline a rectangular region">Box</button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-tool="ellipse" title="Outline a circular or elliptical feature">Circle</button>
            <button type="button" class="os-seg-btn" role="radio" aria-checked="false" tabindex="-1" data-tool="label" title="Place a text callout tag on the view">Callout</button>
          </div>
          <div class="os-sketch-ink-group">
            <span class="os-toolbar-caption">Ink:</span>
            <div class="os-sketch-colors" role="radiogroup" aria-label="Ink color">
              <button type="button" class="os-color-well active" role="radio" aria-checked="true" data-color="#D93025" aria-label="Red ink" title="Select red markup ink"><span class="os-color-well__swatch" style="background:#D93025"></span></button>
              <button type="button" class="os-color-well" role="radio" aria-checked="false" data-color="#C97A00" aria-label="Amber ink" title="Select amber markup ink"><span class="os-color-well__swatch" style="background:#C97A00"></span></button>
              <button type="button" class="os-color-well" role="radio" aria-checked="false" data-color="#1E8E3E" aria-label="Green ink" title="Select green markup ink"><span class="os-color-well__swatch" style="background:#1E8E3E"></span></button>
              <button type="button" class="os-color-well" role="radio" aria-checked="false" data-color="#0A64FF" aria-label="Blue ink" title="Select blue markup ink"><span class="os-color-well__swatch" style="background:#0A64FF"></span></button>
            </div>
          </div>
          <div class="os-sketch-history">
            <button type="button" class="os-tb-btn" data-act="undo" title="Undo last markup stroke" disabled>Undo</button>
            <button type="button" class="os-tb-btn" data-act="redo" title="Redo undone markup stroke" disabled>Redo</button>
          </div>
        </div>

        <div class="os-sketch-canvas-host">
          <div class="os-popover os-callout-popover" role="dialog" aria-modal="false" aria-label="Callout text" style="display:none">
            <div class="os-form-inline">
              <label class="os-form-label" for="os-callout-input">Callout:</label>
              <input type="text" id="os-callout-input" class="os-input" placeholder="Modify feature here" />
            </div>
            <div class="os-popover-actions">
              <button type="button" class="os-btn os-btn--small" data-act="callout-cancel">Cancel</button>
              <button type="button" class="os-btn os-btn--small os-btn-primary" data-act="callout-commit">Place Callout</button>
            </div>
          </div>
        </div>

        <div class="os-sketch-footer">
          <button type="button" class="os-btn os-btn--destructive-gap" data-act="clear" disabled>Clear Sketch</button>
          <div class="os-sketch-note-field">
            <label class="os-form-label" for="os-sketch-note-input">Note:</label>
            <input type="text" id="os-sketch-note-input" class="os-input os-sketch-comment" aria-label="Sketch note" placeholder="Describe the requested geometric change…" />
          </div>
          <div class="os-dialog-actions">
            <button type="button" class="os-btn" data-act="cancel">Cancel</button>
            <button type="button" class="os-btn os-btn-primary" data-act="save">Add Sketch</button>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(this.modal);

    this.stageWrap = this.modal.querySelector(".os-sketch-canvas-host") as HTMLDivElement;
    this.commentInput = this.modal.querySelector(".os-sketch-comment") as HTMLInputElement;
    this.undoBtn = this.modal.querySelector('[data-act="undo"]') as HTMLButtonElement;
    this.redoBtn = this.modal.querySelector('[data-act="redo"]') as HTMLButtonElement;
    this.clearBtn = this.modal.querySelector('[data-act="clear"]') as HTMLButtonElement;
    this.calloutPopover = this.modal.querySelector(".os-callout-popover") as HTMLDivElement;
    this.calloutInput = this.modal.querySelector("#os-callout-input") as HTMLInputElement;

    this.modal.addEventListener("click", (e) => {
      const target = e.target as HTMLElement;
      const toolBtn = target.closest("[data-tool]") as HTMLButtonElement | null;
      if (toolBtn) {
        this.selectTool(toolBtn.dataset.tool as SketchTool);
        return;
      }

      const colorBtn = target.closest("[data-color]") as HTMLButtonElement | null;
      if (colorBtn && colorBtn.dataset.color) {
        this.color = colorBtn.dataset.color;
        this.modal.querySelectorAll<HTMLButtonElement>("[data-color]").forEach((el) => {
          const active = el === colorBtn;
          el.classList.toggle("active", active);
          el.setAttribute("aria-checked", active ? "true" : "false");
        });
        return;
      }

      const actBtn = target.closest("[data-act]") as HTMLElement | null;
      const act = actBtn?.dataset.act;
      if (act === "undo") this.undo();
      else if (act === "redo") this.redo();
      else if (act === "clear") this.clear();
      else if (act === "cancel") this.close(null);
      else if (act === "save") this.save();
      else if (act === "callout-cancel") this.hideCalloutPopover();
      else if (act === "callout-commit") this.commitCalloutPopover();
    });

    const toolsGroup = this.modal.querySelector("#os-sketch-tools") as HTMLElement;
    toolsGroup.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
      const buttons = Array.from(toolsGroup.querySelectorAll<HTMLButtonElement>("[data-tool]"));
      const curIdx = buttons.findIndex((b) => b.dataset.tool === this.tool);
      if (curIdx < 0) return;
      e.preventDefault();
      let nextIdx = curIdx;
      if (e.key === "ArrowRight") nextIdx = (curIdx + 1) % buttons.length;
      else if (e.key === "ArrowLeft") nextIdx = (curIdx - 1 + buttons.length) % buttons.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = buttons.length - 1;
      const nextBtn = buttons[nextIdx];
      this.selectTool(nextBtn.dataset.tool as SketchTool);
      nextBtn.focus();
    });

    this.calloutInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        this.commitCalloutPopover();
      } else if (e.key === "Escape" || (isModKey(e) && e.key === ".")) {
        e.preventDefault();
        e.stopPropagation();
        this.hideCalloutPopover();
      }
    });
  }

  private selectTool(tool: SketchTool): void {
    this.tool = tool;
    this.hideCalloutPopover();
    this.modal.querySelectorAll<HTMLButtonElement>("[data-tool]").forEach((el) => {
      const active = el.dataset.tool === tool;
      el.classList.toggle("active", active);
      el.setAttribute("aria-checked", active ? "true" : "false");
      el.tabIndex = active ? 0 : -1;
    });
  }

  private updateHistoryButtons(): void {
    this.undoBtn.disabled = this.shapesStack.length === 0;
    this.redoBtn.disabled = this.redoStack.length === 0;
    this.clearBtn.disabled = this.shapesStack.length === 0;
  }

  open(backgroundPngDataUrl: string): Promise<SketchResult | null> {
    this.previouslyFocused =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    this.modal.style.display = "flex";
    this.commentInput.value = "";
    this.shapesStack = [];
    this.redoStack = [];
    this.hideCalloutPopover(false);
    this.updateHistoryButtons();

    this.stageWrap.querySelectorAll(".os-sketch-stage-box").forEach((el) => el.remove());

    this.keyHandler = (ev: KeyboardEvent) => {
      if (ev.isComposing) return;
      const calloutOpen = this.calloutPopover.style.display !== "none";
      if (ev.key === "Tab") {
        const container = calloutOpen ? this.calloutPopover : this.modal;
        const focusables = Array.from(
          container.querySelectorAll<HTMLElement>(
            'button:not(:disabled), input:not(:disabled), [tabindex="0"]'
          )
        ).filter((el) => el.offsetParent !== null);
        if (focusables.length > 0) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          const active = document.activeElement as HTMLElement | null;
          if (ev.shiftKey && (active === first || !container.contains(active))) {
            ev.preventDefault();
            last.focus();
          } else if (!ev.shiftKey && (active === last || !container.contains(active))) {
            ev.preventDefault();
            first.focus();
          }
        }
        return;
      }
      if (ev.key === "Escape" || (isModKey(ev) && ev.key === ".")) {
        ev.preventDefault();
        if (calloutOpen) {
          this.hideCalloutPopover(true);
        } else {
          this.close(null);
        }
        return;
      }
      if (!calloutOpen && ev.key === "Enter" && document.activeElement === this.commentInput) {
        ev.preventDefault();
        this.save();
        return;
      }
      const inText =
        document.activeElement instanceof HTMLInputElement ||
        document.activeElement instanceof HTMLTextAreaElement;
      if (!inText && isModKey(ev) && ev.key.toLowerCase() === "z") {
        ev.preventDefault();
        if (ev.shiftKey) this.redo();
        else this.undo();
      }
    };
    window.addEventListener("keydown", this.keyHandler);

    return new Promise((resolve) => {
      this.resolver = resolve;

      const img = new Image();
      img.onload = () => {
        const hostRect = this.stageWrap.getBoundingClientRect();
        const maxW = Math.max(480, hostRect.width - 32);
        const maxH = Math.max(320, hostRect.height - 32);
        const ratio = Math.min(maxW / img.width, maxH / img.height, 1.5);
        const stageW = Math.round(img.width * ratio);
        const stageH = Math.round(img.height * ratio);

        const container = document.createElement("div");
        container.className = "os-sketch-stage-box";
        this.stageWrap.insertBefore(container, this.calloutPopover);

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

        this.bindPointerEvents(stage, drawLayer, container);
        this.commentInput.focus();
      };
      img.onerror = () => {
        this.close(null);
      };
      img.src = backgroundPngDataUrl;
    });
  }

  private showCalloutPopover(pos: { x: number; y: number }, stageBox: HTMLElement): void {
    this.pendingCalloutPos = pos;
    const hostRect = this.stageWrap.getBoundingClientRect();
    const boxRect = stageBox.getBoundingClientRect();
    const left = Math.min(
      Math.max(12, boxRect.left - hostRect.left + pos.x - 26),
      Math.max(12, hostRect.width - 280)
    );
    const top = Math.min(
      Math.max(12, boxRect.top - hostRect.top + pos.y + 12),
      Math.max(12, hostRect.height - 96)
    );
    this.calloutPopover.style.left = `${Math.round(left)}px`;
    this.calloutPopover.style.top = `${Math.round(top)}px`;
    this.calloutPopover.style.display = "flex";
    this.calloutInput.value = "";
    this.calloutInput.focus();
  }

  private hideCalloutPopover(restoreFocus = true): void {
    const wasOpen = this.calloutPopover.style.display !== "none";
    this.pendingCalloutPos = null;
    this.calloutPopover.style.display = "none";
    if (wasOpen && restoreFocus && this.modal.style.display === "flex") {
      this.commentInput.focus();
    }
  }

  private commitCalloutPopover(): void {
    const pos = this.pendingCalloutPos;
    const text = this.calloutInput.value.trim();
    this.hideCalloutPopover();
    if (!pos || !text || !this.drawLayer) return;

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
        text,
        fontFamily: '"Helvetica Neue", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
        fontSize: 12,
        fontStyle: "bold",
        padding: 6,
        fill: "#ffffff",
      })
    );
    this.drawLayer.add(label);
    this.shapesStack.push(label);
    this.redoStack = [];
    this.updateHistoryButtons();
    this.drawLayer.batchDraw();
  }

  private bindPointerEvents(stage: Konva.Stage, layer: Konva.Layer, stageBox: HTMLElement): void {
    stage.on("mousedown touchstart", () => {
      const pos = stage.getPointerPosition();
      if (!pos) return;

      if (this.tool === "label") {
        this.showCalloutPopover(pos, stageBox);
        return;
      }

      this.hideCalloutPopover();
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
        this.redoStack = [];
        this.updateHistoryButtons();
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
      last.remove();
      this.redoStack.push(last);
      this.updateHistoryButtons();
      this.drawLayer?.batchDraw();
    }
  }

  private redo(): void {
    const next = this.redoStack.pop();
    if (next && this.drawLayer) {
      this.drawLayer.add(next as any);
      this.shapesStack.push(next);
      this.updateHistoryButtons();
      this.drawLayer.batchDraw();
    }
  }

  private clear(): void {
    while (this.shapesStack.length > 0) {
      const node = this.shapesStack.pop();
      if (node) {
        node.remove();
        this.redoStack.push(node);
      }
    }
    this.updateHistoryButtons();
    this.drawLayer?.batchDraw();
  }

  private save(): void {
    this.hideCalloutPopover();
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
    this.hideCalloutPopover(false);
    this.modal.style.display = "none";
    for (const n of this.redoStack) n.destroy();
    this.redoStack = [];
    this.shapesStack = [];
    this.stage?.destroy();
    this.stage = null;
    this.bgLayer = null;
    this.drawLayer = null;
    const prev = this.previouslyFocused;
    this.previouslyFocused = null;
    prev?.focus?.();
    const fn = this.resolver;
    this.resolver = null;
    fn?.(result);
  }
}
