import type { SceneBundle, ServerStatus } from "./types.js";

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
  }) => void;
  onScene: (bundle: SceneBundle) => void;
  onStatus: (status: ServerStatus) => void;
  onError: (msg: string) => void;
}

/**
 * Parse `#token=...` (local serve) or `#ws=ws://127.0.0.1:8765/ws/ui&token=...` (GitHub Pages).
 */
export function parseHashConnection(): ConnectionParams | null {
  const rawHash = window.location.hash.replace(/^#/, "");
  if (!rawHash) return null;
  const params = new URLSearchParams(rawHash);
  const token = params.get("token");
  if (!token) return null;

  let wsUrl = params.get("ws");
  if (!wsUrl) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    wsUrl = `${proto}//${window.location.host}/ws/ui`;
  }

  let httpBase = window.location.origin;
  try {
    const u = new URL(wsUrl);
    const httpProto = u.protocol === "wss:" ? "https:" : "http:";
    httpBase = `${httpProto}//${u.host}`;
  } catch {
    // keep default origin
  }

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
