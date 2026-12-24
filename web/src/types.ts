export type Vec3 = [number, number, number];
export type Quat4 = [number, number, number, number];

export interface CameraSnapshot {
  position: Vec3;
  quaternion: Quat4;
  target: Vec3;
  zoom: number;
}

export interface TopologyEntry {
  id: string;
  part: string;
  kind: "face" | "edge";
  index: number;
  mesh_index?: number;
  surface_type?: string;
  curve_type?: string;
  center_mm?: Vec3;
  midpoint_mm?: Vec3;
  normal?: Vec3;
  axis?: Vec3;
  axis_origin_mm?: Vec3;
  diameter_mm?: number;
  radius_mm?: number;
  area_mm2?: number;
  length_mm?: number;
  start_mm?: Vec3;
  end_mm?: Vec3;
  direction?: Vec3;
  is_hole?: boolean;
  is_closed?: boolean;
}

export interface PartReport {
  name: string;
  is_keepout: boolean;
  valid: boolean;
  volume_mm3: number;
  area_mm2: number;
  bbox_mm: { min: Vec3; max: Vec3; size: Vec3 };
  face_count: number;
  edge_count: number;
  errors: string[];
}

export interface CollisionReport {
  part_a: string;
  part_b: string;
  volume_mm3: number;
  bbox_mm: { min: Vec3; max: Vec3; size: Vec3 };
}

export interface BuildReport {
  valid: boolean;
  geometry_valid?: boolean;
  rev?: number;
  model_name?: string;
  model_path?: string;
  parts: PartReport[];
  collisions: CollisionReport[];
  total_collision_mm3: number;
  assembly_bbox_mm?: { min: Vec3; max: Vec3; size: Vec3 };
  updated_at?: string;
}

export interface ScenePayload {
  version: number;
  shapes: any;
  instances: any[];
  meta?: {
    parts?: Array<{
      name: string;
      is_keepout: boolean;
      color: string;
      alpha: number;
    }>;
  };
}

export interface SceneBundle {
  rev: number;
  revs: number[];
  scene: ScenePayload | null;
  topology: Record<string, TopologyEntry>;
  views_svg: string;
  report: BuildReport | null;
}

export interface ServerStatus {
  state: "idle" | "working" | "error";
  message: string;
  updated_at?: string;
  traceback?: string;
  phase?: string;
  step?: number;
  total_steps?: number;
  progress?: number;
  started_at_ms?: number;
  model_name?: string;
}

export interface PinAnnotation {
  id: number;
  type: "pin";
  entity_id: string;
  pick_xyz_mm: Vec3;
  drag_delta_mm?: Vec3;
  brep_info?: TopologyEntry | null;
  comment: string;
  camera?: CameraSnapshot | null;
}

export interface DimensionAnnotation {
  id: number;
  type: "dimension";
  entity_a: string;
  entity_b: string;
  point_a_mm: Vec3;
  point_b_mm: Vec3;
  current_mm: number;
  method: string;
  brep_a?: TopologyEntry | null;
  brep_b?: TopologyEntry | null;
  comment: string;
  camera?: CameraSnapshot | null;
}

export interface SketchAnnotation {
  id: number;
  type: "sketch";
  source_view: "3d" | "2d";
  comment: string;
  sketch_png_base64: string;
  camera?: CameraSnapshot | null;
}

export type AnnotationItem = PinAnnotation | DimensionAnnotation | SketchAnnotation;

export interface AnnotationStatePayload {
  version: number;
  next_id: number;
  global_prompt: string;
  annotations: AnnotationItem[];
  updated_at?: string | null;
}

export interface OfflineBootstrapData {
  mode: "offline";
  model_name: string;
  rev: number;
  scene: ScenePayload | null;
  topology: Record<string, TopologyEntry>;
  views_svg: string;
  report: BuildReport | null;
}

declare global {
  interface Window {
    __OFFSHAPE_OFFLINE_DATA__?: OfflineBootstrapData;
  }
}
