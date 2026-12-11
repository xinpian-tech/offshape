/**
 * 2D exact engineering drawing panel (OCCT HLRBRep_Algo views.svg)
 * with smooth cursor-centered zoom, drag pan, reset, and PNG rasterization for Sketch 2D.
 */
export class Views2DPanel {
  private stage: HTMLDivElement;
  private content: HTMLDivElement;
  private svgText = "";
  private scale = 1;
  private tx = 0;
  private ty = 0;
  private dragging = false;
  private dragStart = { x: 0, y: 0, tx: 0, ty: 0 };

  constructor(private readonly hostEl: HTMLElement) {
    this.hostEl.classList.add("os-2d-root");

    const bar = document.createElement("div");
    bar.className = "os-2d-controls";
    bar.innerHTML = `
      <span class="os-2d-badge">OCCT HLRBRep_Algo 1:1 Vector Views</span>
      <button type="button" class="os-btn-sm" data-act="zoom-in">+</button>
      <button type="button" class="os-btn-sm" data-act="zoom-out">&minus;</button>
      <button type="button" class="os-btn-sm" data-act="reset">Fit</button>
    `;
    this.hostEl.appendChild(bar);

    this.stage = document.createElement("div");
    this.stage.className = "os-2d-stage";
    this.content = document.createElement("div");
    this.content.className = "os-2d-content";
    this.stage.appendChild(this.content);
    this.hostEl.appendChild(this.stage);

    bar.addEventListener("click", (e) => {
      const btn = (e.target as HTMLElement).closest("button");
      const act = btn?.getAttribute("data-act");
      if (act === "zoom-in") this.zoomBy(1.2);
      if (act === "zoom-out") this.zoomBy(1 / 1.2);
      if (act === "reset") this.resetTransform();
    });

    this.stage.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
        const rect = this.stage.getBoundingClientRect();
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;
        const nextScale = Math.min(12, Math.max(0.25, this.scale * factor));
        const ratio = nextScale / this.scale;
        this.tx = cx - (cx - this.tx) * ratio;
        this.ty = cy - (cy - this.ty) * ratio;
        this.scale = nextScale;
        this.applyTransform();
      },
      { passive: false }
    );

    this.stage.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      this.dragging = true;
      this.dragStart = { x: e.clientX, y: e.clientY, tx: this.tx, ty: this.ty };
      this.stage.setPointerCapture(e.pointerId);
    });

    this.stage.addEventListener("pointermove", (e) => {
      if (!this.dragging) return;
      this.tx = this.dragStart.tx + (e.clientX - this.dragStart.x);
      this.ty = this.dragStart.ty + (e.clientY - this.dragStart.y);
      this.applyTransform();
    });

    this.stage.addEventListener("pointerup", () => {
      this.dragging = false;
    });
  }

  setSvg(svg: string): void {
    this.svgText = svg || "";
    if (!this.svgText.trim()) {
      this.content.innerHTML = `<div class="os-2d-empty">No 2D engineering views generated yet.</div>`;
      return;
    }
    this.content.innerHTML = this.svgText;
    this.resetTransform();
  }

  private zoomBy(factor: number): void {
    const rect = this.stage.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const nextScale = Math.min(12, Math.max(0.25, this.scale * factor));
    const ratio = nextScale / this.scale;
    this.tx = cx - (cx - this.tx) * ratio;
    this.ty = cy - (cy - this.ty) * ratio;
    this.scale = nextScale;
    this.applyTransform();
  }

  resetTransform(): void {
    const rect = this.stage.getBoundingClientRect();
    const svgEl = this.content.querySelector("svg");
    if (!svgEl || rect.width <= 0 || rect.height <= 0) {
      this.scale = 1;
      this.tx = 0;
      this.ty = 0;
      this.applyTransform();
      return;
    }
    const vb = svgEl.getAttribute("viewBox")?.split(/\s+/).map(Number);
    const sw = vb && vb.length === 4 ? vb[2] : 1200;
    const sh = vb && vb.length === 4 ? vb[3] : 840;
    const fit = Math.min((rect.width - 24) / sw, (rect.height - 24) / sh);
    this.scale = Math.max(0.2, fit);
    this.tx = (rect.width - sw * this.scale) / 2;
    this.ty = (rect.height - sh * this.scale) / 2;
    this.applyTransform();
  }

  private applyTransform(): void {
    this.content.style.transform = `translate(${this.tx.toFixed(1)}px, ${this.ty.toFixed(1)}px) scale(${this.scale.toFixed(4)})`;
  }

  /** Rasterize current SVG drawing into a high-contrast PNG data URL for Konva Sketch 2D. */
  async capturePng(): Promise<string | null> {
    if (!this.svgText.trim()) return null;
    return new Promise((resolve) => {
      const blob = new Blob([this.svgText], { type: "image/svg+xml;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        const canvas = document.createElement("canvas");
        canvas.width = img.width || 1200;
        canvas.height = img.height || 840;
        const ctx = canvas.getContext("2d");
        if (ctx) {
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(0, 0, canvas.width, canvas.height);
          ctx.drawImage(img, 0, 0);
        }
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL("image/png"));
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        resolve(null);
      };
      img.src = url;
    });
  }
}
