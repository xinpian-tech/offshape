export type ViewScope = "all" | "front" | "top" | "right" | "iso";

/**
 * 2D exact engineering drawing panel (OCCT HLRBRep_Algo views.svg)
 * with Yosemite Scope Bar (NSRecessedBezelStyle view scopes + NSRoundRectBezelStyle zoom pills),
 * cursor-centered wheel zoom, drag/keyboard pan, responsive refit, and PNG rasterization for Sketch 2D.
 */
export class Views2DPanel {
  private scopeBar: HTMLDivElement;
  private zoomReadout: HTMLSpanElement;
  private stage: HTMLDivElement;
  private content: HTMLDivElement;
  private resizeObs: ResizeObserver | null = null;
  private svgText = "";
  private activeScope: ViewScope = "all";
  private userTransformed = false;
  private scale = 1;
  private tx = 0;
  private ty = 0;
  private dragging = false;
  private dragStart = { x: 0, y: 0, tx: 0, ty: 0 };

  constructor(private readonly hostEl: HTMLElement) {
    this.hostEl.classList.add("os-2d-root");

    this.scopeBar = document.createElement("div");
    this.scopeBar.className = "os-2d-scope";
    this.scopeBar.setAttribute("role", "region");
    this.scopeBar.setAttribute("aria-label", "Orthographic view scope and magnification");
    this.scopeBar.innerHTML = `
      <div class="os-scope-group" id="os-2d-scope-group" role="radiogroup" aria-label="Projection view scope">
        <span class="os-scope-label">View:</span>
        <button type="button" class="os-scope-recessed" role="radio" aria-checked="true" aria-pressed="true" tabindex="0" data-scope="all" title="Show all four engineering projections">All</button>
        <button type="button" class="os-scope-recessed" role="radio" aria-checked="false" aria-pressed="false" tabindex="-1" data-scope="front" title="Focus the front XZ projection">Front</button>
        <button type="button" class="os-scope-recessed" role="radio" aria-checked="false" aria-pressed="false" tabindex="-1" data-scope="top" title="Focus the top XY projection">Top</button>
        <button type="button" class="os-scope-recessed" role="radio" aria-checked="false" aria-pressed="false" tabindex="-1" data-scope="right" title="Focus the right YZ projection">Right</button>
        <button type="button" class="os-scope-recessed" role="radio" aria-checked="false" aria-pressed="false" tabindex="-1" data-scope="iso" title="Focus the isometric projection">Isometric</button>
      </div>
      <div class="os-scope-right">
        <span class="os-2d-badge" id="os-2d-zoom-readout" aria-live="polite">100%</span>
        <div class="os-scope-pills" role="group" aria-label="Drawing magnification">
          <button type="button" class="os-scope-pill" data-act="zoom-out" aria-label="Zoom out" title="Decrease drawing magnification">&minus;</button>
          <button type="button" class="os-scope-pill" data-act="reset" title="Scale drawing to fit the viewport">Fit</button>
          <button type="button" class="os-scope-pill" data-act="zoom-in" aria-label="Zoom in" title="Increase drawing magnification">+</button>
        </div>
      </div>
    `;
    this.hostEl.appendChild(this.scopeBar);
    this.zoomReadout = this.scopeBar.querySelector("#os-2d-zoom-readout") as HTMLSpanElement;

    this.stage = document.createElement("div");
    this.stage.className = "os-2d-stage";
    this.stage.tabIndex = 0;
    this.stage.setAttribute("role", "region");
    this.stage.setAttribute("aria-label", "2D orthographic engineering drawing canvas");
    this.content = document.createElement("div");
    this.content.className = "os-2d-content";
    this.stage.appendChild(this.content);
    this.hostEl.appendChild(this.stage);

    this.scopeBar.addEventListener("click", (e) => {
      const scopeBtn = (e.target as HTMLElement).closest<HTMLButtonElement>("[data-scope]");
      if (scopeBtn && scopeBtn.dataset.scope) {
        this.focusScope(scopeBtn.dataset.scope as ViewScope);
        return;
      }

      const btn = (e.target as HTMLElement).closest("button");
      const act = btn?.getAttribute("data-act");
      if (act === "zoom-in") this.zoomBy(1.2);
      if (act === "zoom-out") this.zoomBy(1 / 1.2);
      if (act === "reset") this.refitCurrentScope();
    });

    const scopeGroup = this.scopeBar.querySelector<HTMLElement>("#os-2d-scope-group")!;
    scopeGroup.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
      const buttons = Array.from(scopeGroup.querySelectorAll<HTMLButtonElement>("[data-scope]"));
      const curIdx = Math.max(
        0,
        buttons.findIndex((b) => b.dataset.scope === this.activeScope)
      );
      e.preventDefault();
      let nextIdx = curIdx;
      if (e.key === "ArrowRight") nextIdx = (curIdx + 1) % buttons.length;
      else if (e.key === "ArrowLeft") nextIdx = (curIdx - 1 + buttons.length) % buttons.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = buttons.length - 1;
      const nextBtn = buttons[nextIdx];
      this.focusScope(nextBtn.dataset.scope as ViewScope);
      nextBtn.focus();
    });

    this.stage.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
        const rect = this.stage.getBoundingClientRect();
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;
        this.zoomBy(factor, cx, cy);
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
      this.userTransformed = true;
      this.tx = this.dragStart.tx + (e.clientX - this.dragStart.x);
      this.ty = this.dragStart.ty + (e.clientY - this.dragStart.y);
      this.applyTransform();
    });

    this.stage.addEventListener("pointerup", () => {
      this.dragging = false;
    });

    this.stage.addEventListener("keydown", (e) => {
      const step = 36;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        this.userTransformed = true;
        this.tx += step;
        this.applyTransform();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        this.userTransformed = true;
        this.tx -= step;
        this.applyTransform();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        this.userTransformed = true;
        this.ty += step;
        this.applyTransform();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        this.userTransformed = true;
        this.ty -= step;
        this.applyTransform();
      } else if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        this.zoomBy(1.2);
      } else if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        this.zoomBy(1 / 1.2);
      } else if (e.key === "0") {
        e.preventDefault();
        this.refitCurrentScope();
      }
    });

    this.resizeObs = new ResizeObserver(() => {
      if (!this.userTransformed && this.svgText.trim()) {
        this.focusScope(this.activeScope);
      }
    });
    this.resizeObs.observe(this.stage);
  }

  setSvg(svg: string): void {
    this.svgText = svg || "";
    this.userTransformed = false;
    if (!this.svgText.trim()) {
      this.content.innerHTML = `<div class="os-2d-empty">No 2D engineering views generated yet.</div>`;
      this.zoomReadout.textContent = "1:1 mm";
      return;
    }
    this.content.innerHTML = this.svgText;
    this.focusScope(this.activeScope);
  }

  private updateScopeButtons(): void {
    this.scopeBar.querySelectorAll<HTMLButtonElement>("[data-scope]").forEach((btn) => {
      const active = btn.dataset.scope === this.activeScope;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.setAttribute("aria-checked", active ? "true" : "false");
      btn.tabIndex = active ? 0 : -1;
    });
  }

  refitCurrentScope(): void {
    this.focusScope(this.activeScope);
  }

  private getScopeCellBounds(
    scope: Exclude<ViewScope, "all">
  ): { x: number; y: number; width: number; height: number } | null {
    const viewGroup = this.content.querySelector<SVGGElement>(`#view-${scope}`);
    const cellRect = viewGroup?.querySelector("rect");
    if (!cellRect) return null;
    return {
      x: Number(cellRect.getAttribute("x") || 0),
      y: Number(cellRect.getAttribute("y") || 0),
      width: Number(cellRect.getAttribute("width") || 560),
      height: Number(cellRect.getAttribute("height") || 380),
    };
  }

  focusScope(scope: ViewScope): void {
    this.activeScope = scope;
    this.userTransformed = false;
    this.updateScopeButtons();

    if (scope === "all") {
      this.fitEntireSheet();
      return;
    }

    const rect = this.stage.getBoundingClientRect();
    const cell = this.getScopeCellBounds(scope);
    if (!cell || rect.width <= 0 || rect.height <= 0) {
      this.fitEntireSheet();
      return;
    }

    const fit = Math.min((rect.width - 32) / cell.width, (rect.height - 32) / cell.height);
    this.scale = Math.min(8, Math.max(0.25, fit));
    this.tx = (rect.width - cell.width * this.scale) / 2 - cell.x * this.scale;
    this.ty = (rect.height - cell.height * this.scale) / 2 - cell.y * this.scale;
    this.applyTransform();
  }

  private zoomBy(factor: number, cx?: number, cy?: number): void {
    const rect = this.stage.getBoundingClientRect();
    cx ??= rect.width / 2;
    cy ??= rect.height / 2;
    const nextScale = Math.min(12, Math.max(0.25, this.scale * factor));
    const ratio = nextScale / this.scale;
    this.userTransformed = true;
    this.tx = cx - (cx - this.tx) * ratio;
    this.ty = cy - (cy - this.ty) * ratio;
    this.scale = nextScale;
    this.applyTransform();
  }

  resetTransform(): void {
    this.focusScope("all");
  }

  private fitEntireSheet(): void {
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
    if (this.svgText.trim()) {
      this.zoomReadout.textContent = `${Math.round(this.scale * 100)}%`;
    }
  }

  /** Rasterize current SVG drawing (or active scoped projection cell) into a high-contrast PNG data URL. */
  async capturePng(): Promise<string | null> {
    if (!this.svgText.trim()) return null;
    const cell = this.activeScope !== "all" ? this.getScopeCellBounds(this.activeScope) : null;

    return new Promise((resolve) => {
      const blob = new Blob([this.svgText], { type: "image/svg+xml;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        const canvas = document.createElement("canvas");
        if (cell) {
          const scale = 2;
          canvas.width = Math.round(cell.width * scale);
          canvas.height = Math.round(cell.height * scale);
          const ctx = canvas.getContext("2d");
          if (ctx) {
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.drawImage(
              img,
              cell.x,
              cell.y,
              cell.width,
              cell.height,
              0,
              0,
              canvas.width,
              canvas.height
            );
          }
        } else {
          canvas.width = img.width || 1200;
          canvas.height = img.height || 840;
          const ctx = canvas.getContext("2d");
          if (ctx) {
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.drawImage(img, 0, 0);
          }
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
