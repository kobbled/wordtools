/** Makes an SVG element: the part of the simplesvg package that the link drawing uses. */
export default function svg(name, attributes = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", name);
  el.attr = (key, value) => { el.setAttribute(key, value); return el; };
  for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
  return el;
}
