import type {
  AnnotationItem,
  AnnotationStatePayload,
  SceneBundle,
  ServerStatus,
} from "./types.js";

export interface ConnectionParams {
  wsUrl: string;
  httpBase: string;
  token: string;
}

export type ConnectionState = "offline" | "connecting" | "connected" | "disconnected";

export interface SavedSnapshots {
  snapshot_dir: string;
  overview_path: string | null;
  sketch_paths: Record<string, string>;
}

export interface BridgeCallbacks {
  onConnectionChange: (state: ConnectionState) => void;
  onHello: (info: {
    revs: number[];
    latest_rev: number;
    status: ServerStatus;
    model_path?: string;
    annotations_state?: AnnotationStatePayload;
  }) => void;
  onScene: (bundle: SceneBundle) => void;
  onStatus: (status: ServerStatus) => void;
  onAnnotationsSync?: (payload: {
    state: AnnotationStatePayload;
    origin?: string;
    resolved_summary?: string | null;
  }) => void;
  onCaptureOverview?: (reqId: string) => void;
  onError: (msg: string) => void;
}

/**
 * Parse `#token=...` for the local `offshape serve` preview server.
 */
export function parseHashConnection(): ConnectionParams | null {
  const rawHash = window.location.hash.replace(/^#/, "");
  if (!rawHash) return null;
  const params = new URLSearchParams(rawHash);
  const token = params.get("token");
  if (!token) return null;

  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${window.location.host}/ws/ui`;
  const httpBase = window.location.origin;

  return { wsUrl, httpBase, token };
}

export class BridgeClient {
  private ws: WebSocket | null = null;
  private reconnectTimer: number | null = null;
  private closedManually = false;

  constructor(
    public readonly params: ConnectionParams,
    private readonly cb: BridgeCallbacks
  ) {}

  connect(): void {
    this.closedManually = false;
    this.cb.onConnectionChange("connecting");

    const sep = this.params.wsUrl.includes("?") ? "&" : "?";
    const fullUrl = `${this.params.wsUrl}${sep}token=${encodeURIComponent(this.params.token)}`;

    const ws = new WebSocket(fullUrl);
    this.ws = ws;

    ws.onopen = () => {
      this.cb.onConnectionChange("connected");
    };

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(String(ev.data));
        switch (msg.type) {
          case "hello":
            this.cb.onHello({
              revs: msg.revs || [],
              latest_rev: msg.latest_rev || 0,
              status: msg.status,
              model_path: msg.session?.model_path,
              annotations_state: msg.annotations_state,
            });
            break;
          case "scene":
            this.cb.onScene({
              rev: msg.rev || 0,
              revs: msg.revs || [],
              scene: msg.scene ?? null,
              topology: msg.topology || {},
              views_svg: msg.views_svg || "",
              report: msg.report ?? null,
            });
            break;
          case "status":
            if (msg.status) this.cb.onStatus(msg.status);
            break;
          case "annotations_sync":
            if (msg.state && this.cb.onAnnotationsSync) {
              this.cb.onAnnotationsSync({
                state: msg.state as AnnotationStatePayload,
                origin: typeof msg.origin === "string" ? msg.origin : undefined,
                resolved_summary:
                  typeof msg.resolved_summary === "string" ? msg.resolved_summary : null,
              });
            }
            break;
          case "capture_overview":
            if (typeof msg.req_id === "string" && this.cb.onCaptureOverview) {
              this.cb.onCaptureOverview(msg.req_id);
            }
            break;
          case "error":
            this.cb.onError(msg.message || "Unknown server error");
            break;
          default:
            break;
        }
      } catch (err) {
        this.cb.onError(`Failed to parse server frame: ${err}`);
      }
    };

    ws.onerror = () => {
      // onclose will trigger reconnect
    };

    ws.onclose = () => {
      this.ws = null;
      this.cb.onConnectionChange("disconnected");
      if (!this.closedManually) {
        this.scheduleReconnect();
      }
    };
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null) return;
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.closedManually) {
        this.connect();
      }
    }, 2000);
  }

  send(payload: Record<string, unknown>): boolean {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    this.ws.send(JSON.stringify(payload));
    return true;
  }

  requestRev(rev: number): void {
    this.send({ type: "load_rev", rev });
  }

  syncAnnotations(payload: {
    annotations: AnnotationItem[];
    global_prompt: string;
    next_id: number;
  }): boolean {
    return this.send({
      type: "annotations_update",
      annotations: payload.annotations,
      global_prompt: payload.global_prompt,
      next_id: payload.next_id,
    });
  }

  sendOverviewCapture(reqId: string, overviewPngBase64: string | null): boolean {
    return this.send({
      type: "capture_overview_result",
      req_id: reqId,
      overview_png_base64: overviewPngBase64,
    });
  }

  async saveSnapshots(payload: {
    overview_png_base64?: string | null;
    sketches?: Array<{ id: number; png_base64: string }>;
  }): Promise<SavedSnapshots | null> {
    const url = `${this.params.httpBase}/api/snapshots?token=${encodeURIComponent(this.params.token)}`;
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) {
      return null;
    }
    return (await resp.json()) as SavedSnapshots;
  }

  exportHtmlUrl(rev?: number): string {
    const revPart = rev && rev > 0 ? `&rev=${rev}` : "";
    return `${this.params.httpBase}/api/export/html?token=${encodeURIComponent(this.params.token)}${revPart}`;
  }

  dispose(): void {
    this.closedManually = true;
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }
}
