import { VERDICTS, el, glyph, picture, plural } from "./dom.js";

const LINE_LABELS = {
  buff: "Buff", nerf: "Nerf", rework: "Rework", new: "New", removed: "Removed", neutral: "Change",
};
const SHORT_NOTE = 110;

/** Text with every occurrence of the search query marked. */
export function marked(text, query) {
  if (!query) return [text];
  const parts = [];
  const lower = text.toLowerCase();
  let at = 0;
  for (let hit = lower.indexOf(query); hit >= 0; hit = lower.indexOf(query, at)) {
    parts.push(text.slice(at, hit), el("mark", {}, text.slice(hit, hit + query.length)));
    at = hit + query.length;
  }
  return [...parts, text.slice(at)];
}

function line(change, query) {
  const unsure = change.confidence === "low";
  const judged = change.cls !== "neutral";
  const label = !judged && unsure ? "Change, not clear if it helps or hurts" : LINE_LABELS[change.cls];
  const longNote = change.info?.length > SHORT_NOTE;
  return el("li", { class: `line is-${change.cls}` },
    glyph(change.cls, label),
    el("div", { class: "line-body" },
      change.aghanims && el("span", { class: "tag" }, change.aghanims === "shard" ? "Shard" : "Scepter"),
      marked(change.text, query),
      unsure && judged && el("span", {
        class: "guess", title: "The wording does not say clearly whether this helps or hurts. This is the tool's best guess.",
      }, "best guess"),
      change.info && !longNote && el("span", { class: "note" }, marked(change.info, query)),
      longNote && el("details", { class: "note", open: Boolean(query) && change.info.toLowerCase().includes(query) },
        el("summary", {}, "Details"), el("p", {}, marked(change.info, query))),
      change.children.length > 0 && changeList(change.children, query, change.subtitle)));
}

/** Lines in order, with Valve's subtitles ("Roshan", "Hero Stats") between them, except the one already shown. */
export function changeList(changes, query = "", shownSubtitle = null) {
  const out = [];
  let subtitle = shownSubtitle;
  let list = null;
  for (const change of changes) {
    const isNew = change.subtitle !== subtitle;
    subtitle = change.subtitle;
    if (isNew && subtitle) out.push(el("p", { class: "subtitle" }, marked(subtitle, query)));
    if (isNew || !list) {
      list = el("ul", { class: "lines" });
      out.push(list);
    }
    list.append(line(change, query));
  }
  return out;
}

export function groupBlocks(groups, query = "") {
  return groups.map((group) => el("div", { class: `group is-${group.kind}` },
    group.title && el("h4", {},
      group.icon && picture(group.icon, "", "small", { lazy: true }),
      group.kind === "facet" && el("span", { class: "tag" }, "Facet"),
      el("span", {}, marked(group.title, query))),
    changeList(group.changes, query)));
}

export function verdictTag(entity) {
  const { buff, nerf } = entity.counts;
  const detail = entity.verdict === "mixed" ? `${plural(buff, "buff")}, ${plural(nerf, "nerf")}` : null;
  return el("span", { class: `verdict is-${entity.verdict}` }, glyph(entity.verdict),
    entity.status === "returning" ? "Returning" : VERDICTS[entity.verdict],
    detail && el("span", { class: "verdict-detail" }, detail));
}
