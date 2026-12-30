import eventify from "ngraph.events";
import removeOverlaps from "../vs/layout/removeOverlaps";
import Rect from "../vs/layout/Rect";

const FRAMES = 28;

/**
 * Places one ring of neighbours around the centre, in the shape of the pane, closest articles first from the top.
 * Has the same methods as wiki-graph's aggregateLayout, which is made for graphs with more to untangle.
 */
export default function createRingLayout(shape) {
  const rects = new Map(), ends = new Map();
  let frame = 0;
  const api = eventify({ addNode, pinNode() {}, setGraphReady, step, getNodePosition });
  return api;

  function addNode(id, rect) { rects.set(id, rect); }

  function setGraphReady() {
    const [centre, ...ring] = [...rects.keys()];
    const widest = Math.max(0, ...ring.map((id) => rects.get(id).width));
    const tall = Math.max(0, ...ring.map((id) => rects.get(id).height));
    // enough height for half the labels down each side, then as wide as the pane allows
    const ry = Math.max(tall * 2.2, (ring.length / 4) * tall * 1.5);
    const rx = Math.max(widest * 0.9, ry / shape - widest / 2);
    ends.set(centre, { x: 0, y: 0 });
    ring.forEach((id, i) => {
      const angle = ((i + 0.5) / ring.length) * 2 * Math.PI - Math.PI / 2;
      const far = ring.length > 9 && i % 2 ? 0.66 : 1;
      ends.set(id, { x: Math.cos(angle) * rx * far, y: Math.sin(angle) * ry * far });
    });
    const boxes = new Map();
    rects.forEach((r, id) => {
      const at = ends.get(id);
      boxes.set(id, new Rect({ id, left: at.x + r.x, top: at.y + r.y, dx: r.x, dy: r.y, width: r.width, height: r.height }));
    });
    for (let i = 0; i < 12; i++) removeOverlaps(boxes);
    const c = boxes.get(centre), cx = c.left - c.dx, cy = c.top - c.dy;
    boxes.forEach((b, id) => ends.set(id, { x: b.left - b.dx - cx, y: b.top - b.dy - cy }));
  }

  function step() {
    if (frame >= FRAMES) return false;
    if (++frame === FRAMES) api.fire("ready", api);
    return frame < FRAMES;
  }

  function getNodePosition(id) {
    const t = 1 - (1 - frame / FRAMES) ** 3, { x, y } = ends.get(id);
    return { x: x * t, y: y * t };
  }
}
