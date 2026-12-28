const SVG = "http://www.w3.org/2000/svg";

const GLYPHS = {
  buff: "M6 1.5 11.5 10.5H.5z",
  nerf: "M6 10.5.5 1.5h11z",
  mixed: "M3 2 6 7.5H0z M9 10 6 4.5h6z",
  rework: "M0 2.6h7V.6l4 3-4 3v-2H0z M12 7.4H5v-2l-4 3 4 3v-2h7z",
  new: "M4.8 1h2.4v3.8H11v2.4H7.2V11H4.8V7.2H1V4.8h3.8z",
  removed: "M2.5 1 6 4.5 9.5 1 11 2.5 7.5 6 11 9.5 9.5 11 6 7.5 2.5 11 1 9.5 4.5 6 1 2.5z",
  change: "M6 4a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
  chevron: "M1.2 4 2.6 2.6 6 6l3.4-3.4L10.8 4 6 8.8z",
};
GLYPHS.neutral = GLYPHS.change;
GLYPHS.close = GLYPHS.removed;

export const VERDICTS = {
  buff: "Buffed", nerf: "Nerfed", mixed: "Mixed", rework: "Reworked",
  new: "New", removed: "Removed", change: "Changed",
};

/** Build an element. Strings become text nodes, so remote text is never parsed as HTML. */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "data") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export function glyph(name, label = null) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 12 12");
  svg.setAttribute("class", `glyph is-${name}`);
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", GLYPHS[name] ?? GLYPHS.change);
  svg.append(path);
  return svg;
}

/** An image with a text stand-in. Give a label only when no text next to it says the same. */
export function picture(url, name, cls, { label = null, lazy = false } = {}) {
  const box = el("span", {
    class: `pic ${cls}`,
    ...(label ? { role: "img", "aria-label": label, title: label } : { "aria-hidden": "true" }),
  });
  const useText = () => {
    box.classList.add("no-art");
    box.replaceChildren(el("span", {}, name || "?"));
  };
  if (url) {
    box.append(el("img", { src: url, alt: "", loading: lazy ? "lazy" : null, draggable: "false", onerror: useText }));
  } else {
    useText();
  }
  return box;
}

export const number = (n) => Number(n).toLocaleString("en-US");
export const percent = (n) => `${Number(n) >= 10 ? Math.round(n) : Number(n).toFixed(1)}%`;
export const plural = (n, one, many = `${one}s`) => `${number(n)} ${n === 1 ? one : many}`;

export function signed(n) {
  const text = Math.abs(n).toFixed(1);
  return text === "0.0" ? "0.0" : `${n < 0 ? "\u2212" : "+"}${text}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function day(date) {
  const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date ?? "");
  return parts ? `${Number(parts[3])} ${MONTHS[parts[2] - 1]} ${parts[1]}` : "unknown date";
}

/** Run a redraw and put the focus back on the control with the same data-focus key.
 *  When "team1/clear" is gone afterwards, "team1" gets the focus. */
export function keepFocus(root, redraw) {
  const key = root.contains(document.activeElement) ? document.activeElement.dataset.focus : null;
  redraw();
  if (!key) return;
  const find = (name) => root.querySelector(`[data-focus="${CSS.escape(name)}"]`);
  (find(key) ?? find(key.split("/")[0]))?.focus({ preventScroll: true });
}

/** Say something to screen readers. */
export const announce = (text) => { document.getElementById("announce").textContent = text; };

export function message(text, { detail = null, action = null, kind = "" } = {}) {
  return el("div", { class: `message ${kind}` },
    el("p", {}, text),
    detail && el("p", { class: "quiet" }, detail),
    action && el("button", { type: "button", class: "btn", onclick: action.run }, action.label));
}
