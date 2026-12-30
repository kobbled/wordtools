/**
 * Draws a graph as labelled boxes, with pan and zoom. The layout, the drawing of links and the measuring of text are
 * wiki-graph's (../vs). This file replaces its createRenderer.js: boxes take their colours from CSS, the view follows
 * the graph until it's touched, and what a click or tap means is left to the page.
 */
import createPanZoom from "panzoom";
import svg from "./svg";
import createRingLayout from "./ringLayout";
import createAggregateLayout from "../vs/aggregateLayout";
import createTextMeasure from "../vs/measureText";
import createLinkAnimator from "../vs/renderer/linkAnimator";

const LONG_PRESS = 450; // ms
const GAP = 6; // around each box

export default function createRenderer(root, { label, onOpen, onCentre, onHover }) {
  const scene = root.querySelector("#scene");
  const nodeLayer = scene.querySelector("#nodes");
  const edgeLayer = scene.querySelector("#edges");
  const measure = createTextMeasure(scene);
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;

  let graph, layout, links, frame, boxes = new Map(), follow = true, marked = null, rise = GAP;

  const panzoom = createPanZoom(scene, {
    onTouch: () => false,
    zoomDoubleClickSpeed: 1, // a double click is two clicks on a box
    minZoom: 0.02,
    maxZoom: 6,
    beforeMouseDown: () => { follow = false; },
    beforeWheel: () => { follow = false; },
    filterKey: () => true, // arrow keys are the page's
  });
  root.addEventListener("touchstart", () => { follow = false; }, { passive: true });

  new ResizeObserver(() => fit()).observe(root);

  return { render, fit, mark, clear };

  function clear() {
    cancelAnimationFrame(frame);
    if (links) links.dispose();
    if (layout) layout.off("ready", drawLinks);
    nodeLayer.replaceChildren();
    edgeLayer.replaceChildren();
    boxes = new Map();
    graph = layout = links = null;
  }

  function render(newGraph) {
    clear();
    graph = newGraph;
    follow = true;
    const shape = root.clientHeight / (root.clientWidth || 1);
    rise = GAP * (graph.maxDepth > 1 ? Math.max(1, Math.min(6, shape * 4)) : 1.5); // labels are wide, so a tall pane needs more room above and below
    layout = graph.maxDepth > 1 ? createAggregateLayout(graph, { setLayoutCompletion() {} }) : createRingLayout(shape);
    layout.on("ready", drawLinks);
    graph.forEachNode((node) => { addNode(node); });
    layout.setGraphReady();
    mark(marked);
    if (calm) {
      while (layout.step()); // straight to where everything ends up
      place();
    } else {
      frame = requestAnimationFrame(step);
    }
  }

  function step() {
    const more = layout.step();
    place();
    if (more) frame = requestAnimationFrame(step);
  }

  function place() {
    boxes.forEach((box, id) => {
      const at = layout.getNodePosition(id);
      box.ui.setAttribute("transform", `translate(${at.x}, ${at.y})`);
    });
    if (follow) fit();
  }

  /** Show the whole graph. */
  function fit(again = false) {
    if (again) follow = true;
    if (!graph || !follow || !root.clientWidth || !root.clientHeight) return;
    const all = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };
    boxes.forEach((box, id) => {
      const at = layout.getNodePosition(id);
      all.left = Math.min(all.left, at.x - box.width / 2);
      all.right = Math.max(all.right, at.x + box.width / 2);
      all.top = Math.min(all.top, at.y - box.height / 2);
      all.bottom = Math.max(all.bottom, at.y + box.height / 2);
    });
    const pad = 0.04 * Math.max(all.right - all.left, all.bottom - all.top) + 20;
    panzoom.showRectangle({ left: all.left - pad, right: all.right + pad, top: all.top - pad, bottom: all.bottom + pad });
    const { x, y } = panzoom.getTransform();
    panzoom.moveTo(x, y); // showRectangle alone waits for the next movement
  }

  /** Point out the article being read. */
  function mark(id) {
    boxes.get(marked)?.ui.classList.remove("reading");
    marked = id;
    boxes.get(id)?.ui.classList.add("reading");
  }

  function drawLinks() {
    links = createLinkAnimator(graph, layout, edgeLayer);
  }

  function light(node, on) {
    nodeLayer.classList.toggle("dim", on);
    edgeLayer.classList.toggle("dim", on);
    boxes.get(node.id)?.ui.classList.toggle("near", on);
    node.links?.forEach((link) => {
      links?.getLinkInfo(link.id)?.ui.classList.toggle("near", on);
      boxes.get(link.fromId === node.id ? link.toId : link.fromId)?.ui.classList.toggle("near", on);
    });
  }

  function addNode(node) {
    const { depth } = node.data;
    const text = label(node.id);
    const fontSize = [58, 36, 24][depth];
    const size = measure(text, fontSize);
    const width = size.totalWidth + size.spaceWidth * (depth ? 5 : 7);
    const height = fontSize * 1.7;
    layout.addNode(node.id, { x: -width / 2 - GAP, y: -height / 2 - rise, width: width + 2 * GAP, height: height + 2 * rise });
    if (depth === 0) layout.pinNode(node);

    const ui = svg("g", { class: `node d${depth}`, tabindex: depth < 2 ? 0 : -1, role: "link", "aria-label": text });
    const box = svg("rect", { x: -width / 2, y: -height / 2, width, height, rx: height * 0.28 });
    const words = svg("text", { "font-size": fontSize, x: 0, y: fontSize * 0.34, "text-anchor": "middle" });
    words.textContent = text;
    ui.appendChild(box);
    ui.appendChild(words);
    if (depth > 1) nodeLayer.prepend(ui); // under the main ones
    else nodeLayer.appendChild(ui);
    boxes.set(node.id, { ui, width, height });

    let down = null, timer = null;
    const cancel = () => { clearTimeout(timer); down = null; };
    ui.addEventListener("pointerdown", (e) => {
      if (e.button) return;
      down = { x: e.clientX, y: e.clientY, touch: e.pointerType !== "mouse" };
      if (down.touch) timer = setTimeout(() => { cancel(); onCentre(node.id); }, LONG_PRESS);
    });
    ui.addEventListener("pointermove", (e) => {
      if (down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 8) cancel();
    });
    ui.addEventListener("pointercancel", cancel);
    ui.addEventListener("pointerup", () => {
      const touch = down?.touch;
      if (!down) return;
      cancel();
      if (touch) onHover(node.id, ui, true); // a card with buttons
      else onOpen(node.id);
    });
    ui.addEventListener("keydown", (e) => {
      if (e.key === "Enter") onOpen(node.id);
      if (e.key === "c") onCentre(node.id);
    });
    ui.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      if (!down) onCentre(node.id);
    });
    ui.addEventListener("pointerenter", (e) => {
      light(node, true);
      if (e.pointerType === "mouse" && !e.buttons) onHover(node.id, ui, false);
    });
    ui.addEventListener("pointerleave", (e) => {
      light(node, false);
      if (e.pointerType === "mouse") onHover(null);
    });
  }
}
