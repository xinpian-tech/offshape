import assert from "node:assert/strict";
import test from "node:test";
import { computeAnalyticDistance, entryAnchor, formatTopologySummary } from "../src/geometryMath.ts";

const origin = [0, 0, 0];
const hole = (center, axis) => ({
  kind: "face", surface_type: "CYLINDER", axis_origin_mm: center, axis,
});
const plane = (center, normal) => ({ kind: "face", surface_type: "PLANE", center_mm: center, normal });

test("hole spacing ignores depth and axis direction", () => {
  const a = hole(origin, [0, 0, 1]);
  const b = hole([12, 5, 20], [0, 0, -1]);
  assert.deepEqual(computeAnalyticDistance(a, origin, b, b.axis_origin_mm), {
    distance_mm: 13, method: "cylinder_axis_distance",
    point_a_mm: origin, point_b_mm: [12, 5, 0],
  });
  const skew = computeAnalyticDistance(a, origin, hole([8, 0, 5], [0, 1, 0]), origin);
  assert.equal(skew.method, "skew_axis_distance");
  assert.equal(skew.distance_mm, 8);
});

test("measure plate thickness and shaft clearance in either pick order", () => {
  const face = plane(origin, [0, 0, -1]);
  const back = plane([3, 2, 6], [0, 0, 1]);
  const thickness = computeAnalyticDistance(face, [10, 8, 0], back, [5, 6, 6]);
  assert.equal(thickness.method, "parallel_plane_distance");
  assert.deepEqual(thickness.point_b_mm, [10, 8, 6]);
  const shaft = { ...hole([0, 0, 9], [1, 0, 0]), center_mm: [4, 0, 9] };
  const forward = computeAnalyticDistance(shaft, origin, face, origin);
  const reverse = computeAnalyticDistance(face, origin, shaft, origin);
  assert.equal(forward.distance_mm, 9);
  assert.equal(reverse.method, "axis_to_plane_distance");
  assert.deepEqual(reverse.point_a_mm, forward.point_b_mm);
  assert.deepEqual(reverse.point_b_mm, forward.point_a_mm);
});

test("circle centers, free picks, and topology summaries use millimetres", () => {
  const edge = { kind: "edge", curve_type: "CIRCLE", diameter_mm: 6, center_mm: origin, length_mm: 18.85 };
  const circle = computeAnalyticDistance(edge, origin, { ...edge, center_mm: [3, 4, 0] }, origin);
  assert.equal(circle.method, "circle_center_distance");
  assert.equal(circle.distance_mm, 5);
  assert.match(formatTopologySummary(edge), /Ø6\.00 mm.*L=18\.85 mm.*Center/);
  const bore = { ...hole(origin, [0, 0, 1]), diameter_mm: 8, is_hole: true };
  assert.match(formatTopologySummary(bore), /Ø8\.00 mm \(hole\)/);
  const face = { ...plane(origin, [0, 0, 1]), area_mm2: 50 };
  assert.match(formatTopologySummary(face), /N\(.*Center.*Area 50\.0 mm²/);
  const free = computeAnalyticDistance(null, [0, 0, 3], null, [3, 4, 3]);
  assert.equal(free.method, "point_to_point_distance");
  assert.equal(free.distance_mm, 5);
  const line = { kind: "edge", curve_type: "LINE", midpoint_mm: [2, 3, 4] };
  assert.deepEqual(entryAnchor(line, origin), line.midpoint_mm);
  assert.match(formatTopologySummary(line), /Mid \(2\.0, 3\.0, 4\.0\)/);
  assert.deepEqual(entryAnchor(null, origin), origin);
  assert.deepEqual(entryAnchor({kind: "edge"}, origin), origin);
  assert.equal(formatTopologySummary(null), "No B-Rep metadata");
});
