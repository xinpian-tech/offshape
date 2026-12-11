import type { TopologyEntry, Vec3 } from "./types.js";

function sub(a: Vec3, b: Vec3): Vec3 {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}

function add(a: Vec3, b: Vec3): Vec3 {
  return [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
}

function scale(a: Vec3, s: number): Vec3 {
  return [a[0] * s, a[1] * s, a[2] * s];
}

function dot(a: Vec3, b: Vec3): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function cross(a: Vec3, b: Vec3): Vec3 {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

function norm(a: Vec3): number {
  return Math.hypot(a[0], a[1], a[2]);
}

function normalize(a: Vec3): Vec3 {
  const len = norm(a) || 1;
  return [a[0] / len, a[1] / len, a[2] / len];
}

function round3(v: number): number {
  return Math.round(v * 1000) / 1000;
}

function roundVec(v: Vec3): Vec3 {
  return [round3(v[0]), round3(v[1]), round3(v[2])];
}

export function entryAnchor(entry: TopologyEntry | null | undefined, fallback: Vec3): Vec3 {
  if (!entry) return fallback;
  if (entry.center_mm) return entry.center_mm;
  if (entry.midpoint_mm) return entry.midpoint_mm;
  if (entry.axis_origin_mm) return entry.axis_origin_mm;
  return fallback;
}

export interface AnalyticMeasurement {
  distance_mm: number;
  point_a_mm: Vec3;
  point_b_mm: Vec3;
  method: string;
}

/**
 * Compute exact B-Rep analytic distance between two picked topological elements:
 * - Two parallel cylinders/circles -> exact axis-to-axis / center-to-center distance
 * - Two parallel planes            -> exact normal perpendicular distance
 * - Fallback                       -> exact 3D Euclidean distance between anchors/picks
 */
export function computeAnalyticDistance(
  entryA: TopologyEntry | null | undefined,
  pickA: Vec3,
  entryB: TopologyEntry | null | undefined,
  pickB: Vec3
): AnalyticMeasurement {
  // 1. Cylinder-to-Cylinder (parallel hole axes -> axis-to-axis distance)
  if (
    entryA?.surface_type === "CYLINDER" &&
    entryB?.surface_type === "CYLINDER" &&
    entryA.axis &&
    entryB.axis &&
    entryA.axis_origin_mm &&
    entryB.axis_origin_mm
  ) {
    const dA = normalize(entryA.axis);
    const dB = normalize(entryB.axis);
    const cosAngle = Math.abs(dot(dA, dB));
    if (cosAngle > 0.999) {
      // Project center B onto plane perpendicular to axis passing through center A
      const pA = entryA.center_mm ?? entryA.axis_origin_mm;
      const pB = entryB.center_mm ?? entryB.axis_origin_mm;
      const diff = sub(pB, pA);
      const along = scale(dA, dot(diff, dA));
      const perp = sub(diff, along);
      const dist = norm(perp);
      return {
        distance_mm: round3(dist),
        point_a_mm: roundVec(pA),
        point_b_mm: roundVec(add(pA, perp)),
        method: "cylinder_axis_distance",
      };
    } else {
      // Skew axes shortest distance
      const c = cross(dA, dB);
      const cn = norm(c);
      if (cn > 1e-6) {
        const diff = sub(entryB.axis_origin_mm, entryA.axis_origin_mm);
        const dist = Math.abs(dot(diff, c)) / cn;
        return {
          distance_mm: round3(dist),
          point_a_mm: roundVec(entryAnchor(entryA, pickA)),
          point_b_mm: roundVec(entryAnchor(entryB, pickB)),
          method: "skew_axis_distance",
        };
      }
    }
  }

  // 2. Circle-to-Circle (center-to-center distance)
  if (
    entryA?.curve_type === "CIRCLE" &&
    entryB?.curve_type === "CIRCLE" &&
    entryA.center_mm &&
    entryB.center_mm
  ) {
    const dist = norm(sub(entryB.center_mm, entryA.center_mm));
    return {
      distance_mm: round3(dist),
      point_a_mm: roundVec(entryA.center_mm),
      point_b_mm: roundVec(entryB.center_mm),
      method: "circle_center_distance",
    };
  }

  // 3. Parallel Plane-to-Plane (normal perpendicular distance)
  if (
    entryA?.surface_type === "PLANE" &&
    entryB?.surface_type === "PLANE" &&
    entryA.normal &&
    entryB.normal &&
    entryA.center_mm &&
    entryB.center_mm
  ) {
    const nA = normalize(entryA.normal);
    const nB = normalize(entryB.normal);
    if (Math.abs(dot(nA, nB)) > 0.999) {
      const diff = sub(entryB.center_mm, entryA.center_mm);
      const signed = dot(diff, nA);
      const dist = Math.abs(signed);
      const pA = pickA;
      const pB = add(pA, scale(nA, signed));
      return {
        distance_mm: round3(dist),
        point_a_mm: roundVec(pA),
        point_b_mm: roundVec(pB),
        method: "parallel_plane_distance",
      };
    }
  }

  // 4. Cylinder axis to parallel Plane
  if (
    entryA?.surface_type === "CYLINDER" &&
    entryB?.surface_type === "PLANE" &&
    entryA.center_mm &&
    entryB.center_mm &&
    entryB.normal
  ) {
    const n = normalize(entryB.normal);
    const signed = dot(sub(entryA.center_mm, entryB.center_mm), n);
    const pA = entryA.center_mm;
    const pB = sub(pA, scale(n, signed));
    return {
      distance_mm: round3(Math.abs(signed)),
      point_a_mm: roundVec(pA),
      point_b_mm: roundVec(pB),
      method: "axis_to_plane_distance",
    };
  }
  if (
    entryB?.surface_type === "CYLINDER" &&
    entryA?.surface_type === "PLANE" &&
    entryB.center_mm &&
    entryA.center_mm &&
    entryA.normal
  ) {
    const n = normalize(entryA.normal);
    const signed = dot(sub(entryB.center_mm, entryA.center_mm), n);
    const pB = entryB.center_mm;
    const pA = sub(pB, scale(n, signed));
    return {
      distance_mm: round3(Math.abs(signed)),
      point_a_mm: roundVec(pA),
      point_b_mm: roundVec(pB),
      method: "axis_to_plane_distance",
    };
  }

  // 5. Fallback Euclidean distance between picks
  const dist = norm(sub(pickB, pickA));
  return {
    distance_mm: round3(dist),
    point_a_mm: roundVec(pickA),
    point_b_mm: roundVec(pickB),
    method: "point_to_point_distance",
  };
}

export function formatTopologySummary(entry: TopologyEntry | null | undefined): string {
  if (!entry) return "No B-Rep metadata";
  if (entry.kind === "face") {
    const parts: string[] = [entry.surface_type || "FACE"];
    if (entry.diameter_mm !== undefined) {
      parts.push(`Ø${entry.diameter_mm.toFixed(2)} mm${entry.is_hole ? " (hole)" : ""}`);
    }
    if (entry.normal) {
      parts.push(`N(${entry.normal.map((v) => v.toFixed(2)).join(", ")})`);
    }
    if (entry.center_mm) {
      parts.push(`Center (${entry.center_mm.map((v) => v.toFixed(1)).join(", ")})`);
    }
    if (entry.area_mm2 !== undefined) {
      parts.push(`Area ${entry.area_mm2.toFixed(1)} mm²`);
    }
    return parts.join(" | ");
  }
  const parts: string[] = [entry.curve_type || "EDGE"];
  if (entry.diameter_mm !== undefined) {
    parts.push(`Ø${entry.diameter_mm.toFixed(2)} mm`);
  }
  if (entry.length_mm !== undefined) {
    parts.push(`L=${entry.length_mm.toFixed(2)} mm`);
  }
  if (entry.center_mm) {
    parts.push(`Center (${entry.center_mm.map((v) => v.toFixed(1)).join(", ")})`);
  } else if (entry.midpoint_mm) {
    parts.push(`Mid (${entry.midpoint_mm.map((v) => v.toFixed(1)).join(", ")})`);
  }
  return parts.join(" | ");
}
