// Stage (live preview, result, compare), filmstrip and queue panel.
import { state, presets, api, h, $, svg, toast, fileUrl, on, emit, relTime, fmtDur } from "./core.js";
import { remix, handoff, applyInspiration } from "./composer.js";

let pinned = false;          // user explicitly chose an image while something runs
let compareOn = false;
let liveEls = null;

// ------------------------------------------------------------------ stage
export function renderStage() {
  const stage = $("#stage");
  const canvas = h("div", { class: "canvas" });
  liveEls = null;
  const live = state.live && (!pinned || !state.selected) ? state.live : null;
  if (live) canvas.append(liveView(live));
  else if (state.selected) canvas.append(...resultView(state.selected));
  else canvas.append(hero());
  stage.replaceChildren(canvas, strip());
}

function liveView(live) {
  const job = state.jobs.get(live.id);
  const spec = job?.spec || {};
  const ar = spec.canvas ? `${spec.canvas.w}/${spec.canvas.h}` : "1";
  const img = h("img", { class: "main live", alt: "", hidden: !live.src });
  if (live.src) img.src = live.src;
  const under = spec.refs?.[0] || null;
  const ghost = under
    ? h("img", { class: "main under", src: fileUrl(under), alt: "", hidden: !!live.src })
    : h("div", { class: "ghost-frame", style: { "--ar": ar }, hidden: !!live.src });
  const bar = h("div", { class: `bar ${live.max > 1 ? "" : "indet"}` }, h("i", { style: { width: live.max > 1 ? `${Math.round((live.value / live.max) * 100)}%` : "" } }));
  const stageTxt = h("b", {}, job?.stage || "准备中");
  const eta = h("span", {}, "");
  const card = h("div", { class: "progress-card" },
    h("div", { class: "pc-top" }, stageTxt, eta), bar,
    h("div", { class: "pc-top" }, h("span", { class: "pc-prompt" }, (spec.prompt || state.modes[spec.mode]?.label || "").split("\n")[0]),
      h("button", { class: "link-btn", onclick: () => api("/api/jobs/cancel", { id: live.id }).catch(e => toast(e.message, "err")) }, "取消")));
  liveEls = { img, ghost, bar, stageTxt, eta };
  updateLive();
  return h("div", { class: "canvas-inner" }, img, ghost, card);
}

function updateLive() {
  if (!liveEls || !state.live) return;
  const L = state.live, job = state.jobs.get(L.id);
  if (L.src) { liveEls.img.src = L.src; liveEls.img.hidden = false; liveEls.ghost.hidden = true; }
  liveEls.bar.classList.toggle("indet", !(L.max > 1));
  liveEls.bar.firstChild.style.width = L.max > 1 ? `${Math.round((L.value / L.max) * 100)}%` : "";
  liveEls.stageTxt.textContent = job?.stage || "准备中";
  const elapsed = (Date.now() - L.started) / 1000;
  let txt = `已用 ${fmtDur(elapsed)}`;
  if (L.rate && L.max > L.value) txt += ` · 约剩 ${fmtDur(L.rate * (L.max - L.value))}`;
  liveEls.eta.textContent = txt;
}
setInterval(updateLive, 1000);

function resultView(img) {
  const spec = img.spec || {};
  const src = spec.refs?.[0];
  const poseStage = img.pose_stage;
  const compareSrc = compareOn === "stage" && poseStage ? poseStage : src;
  const canCompare = !!src && spec.mode !== "character";
  let body;
  if (compareOn && compareSrc) body = compareView(compareSrc, img.path, compareOn === "stage" ? "换姿图" : "原图");
  else body = h("img", { class: "main reveal", src: fileUrl(img.path), alt: img.prompt || "", draggable: true,
    ondblclick: () => emit("lightbox", img), ondragstart: (e) => e.dataTransfer.setData("text/lumen-path", img.path) });
  const meta = h("div", { class: "stage-meta" },
    h("span", { class: "tag accent" }, state.modes[img.mode]?.label || img.mode),
    h("span", { class: "tag" }, `${img.width}×${img.height}`),
    h("span", { class: "tag" }, `seed ${img.seed}`),
    img.created ? h("span", {}, relTime(img.created)) : null);
  const T = (icon, label, fn, cls, title) => h("button", { class: cls || "", title: title || label, onclick: fn }, svg(icon), label ? h("span", {}, label) : null);
  let menuOpen = false;
  let tools;
  const closeMenu = () => {
    if (!menuOpen) return;
    menuOpen = false;
    tools?.classList.remove("menu-open");
    menuEl.hidden = true;
    document.removeEventListener("click", onDocClick);
  };
  const onDocClick = (e) => { if (!moreWrap.contains(e.target)) closeMenu(); };
  const menuItem = (icon, label, fn) => h("button", {
    class: "stage-menu-item",
    onclick: (e) => { e.stopPropagation(); closeMenu(); fn(); },
  }, svg(icon), h("span", {}, label));
  const menuEl = h("div", { class: "stage-menu", hidden: true },
    menuItem("scene", "下一镜", () => handoff(img.path, "scene")),
    menuItem("angle", "换机位", () => handoff(img.path, "angle")),
    menuItem("pose", "换姿势", () => handoff(img.path, "pose")),
    menuItem("upscale", "放大 2560", () => quickUpscale(img)));
  const moreBtn = h("button", {
    class: "more-btn", title: "更多流转操作",
    onclick: (e) => {
      e.stopPropagation();
      menuOpen = !menuOpen;
      menuEl.hidden = !menuOpen;
      tools.classList.toggle("menu-open", menuOpen);
      if (menuOpen) setTimeout(() => document.addEventListener("click", onDocClick), 0);
      else document.removeEventListener("click", onDocClick);
    },
  }, svg("more"), h("span", {}, "更多"));
  const moreWrap = h("div", { class: "stage-more-wrap" }, moreBtn, menuEl);

  tools = h("div", { class: "stage-tools" },
    canCompare ? T("compare", "对比", () => { compareOn = compareOn === "orig" ? false : "orig"; renderStage(); }, compareOn === "orig" ? "on" : "", "对比原图") : null,
    T("star", img.favorite ? "已收藏" : "收藏", () => toggleFav(img), img.favorite ? "on" : ""),
    T("remix", "复用", () => remix(img), "", "复用参数"),
    h("span", { class: "div" }),
    T("edit", "编辑", () => handoff(img.path, "edit")),
    T("scene", "下一镜", () => handoff(img.path, "scene")),
    moreWrap,
    h("span", { class: "div" }),
    T("folder", "", () => api("/api/reveal", { path: img.path }).catch(e => toast(e.message, "err")), "ico-only", "在 Finder 中显示"),
    h("a", { href: fileUrl(img.path), download: img.path.split("/").pop(), style: { display: "contents" } }, T("download", "", () => {}, "ico-only", "下载原图")));
  return [meta, h("div", { class: "canvas-inner" }, body), tools];
}

function compareView(before, after, beforeLabel = "原图") {
  const wrap = h("div", { class: "compare" },
    h("img", { src: fileUrl(after), alt: "" }),
    h("div", { class: "before" }, h("img", { src: fileUrl(before), alt: "" })),
    h("div", { class: "handle" }), h("span", { class: "lbl l" }, beforeLabel), h("span", { class: "lbl r" }, "结果"));
  const move = (e) => { const r = wrap.getBoundingClientRect(); const x = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); wrap.style.setProperty("--x", `${x * 100}%`); };
  wrap.addEventListener("pointermove", move);
  wrap.addEventListener("pointerdown", move);
  return wrap;
}

function hero() {
  const picks = [...presets.inspirations].sort(() => Math.random() - .5).slice(0, 6);
  return h("div", { class: "hero" },
    h("h1", {}, "今天想画点什么？"),
    h("p", {}, "从左侧写下画面，或者点一张灵感卡片开始。拖入图片即可进入编辑。"),
    h("div", { class: "inspo" }, picks.map(it => h("button", { onclick: () => applyInspiration(it) }, h("b", {}, it.title), h("span", {}, it.prompt)))),
    h("div", { class: "shortcuts" }, h("span", {}, h("kbd", {}, "⌘↵"), " 生成"), h("span", {}, h("kbd", {}, "⌘K"), " 命令"), h("span", {}, h("kbd", {}, "⌘V"), " 粘贴图片"), h("span", {}, h("kbd", {}, "1-9"), " 切换模式")));
}

function strip() {
  const el = h("div", { class: "strip" });
  if (!state.strip.length) el.append(h("span", { class: "strip-empty" }, "生成的作品会出现在这里"));
  for (const img of state.strip) {
    el.append(h("button", { class: `${state.selected?.path === img.path ? "on" : ""} ${img.favorite ? "fav" : ""}`, title: img.prompt,
      onclick: () => select(img, true), ondblclick: () => emit("lightbox", img) }, h("img", { src: fileUrl(img.path, 160), alt: "", loading: "lazy" })));
  }
  return el;
}

export function select(img, byUser = false) {
  state.selected = img;
  if (byUser && state.live) pinned = true;
  compareOn = false;
  renderStage();
}

async function toggleFav(img) {
  try { await api("/api/gallery/favorite", { path: img.path, value: !img.favorite }); }
  catch (e) { toast(e.message, "err"); }
}

async function quickUpscale(img) {
  try {
    const res = await api("/api/jobs", { spec: { mode: "upscale", refs: [img.path], prompt: "", seed: img.seed } });
    res.ids.forEach(id => state.watching.add(id)); pinned = false;
    toast("已加入放大任务", "ok");
  } catch (e) { toast(e.message, "err"); }
}

// ------------------------------------------------------------------ queue panel
export function renderQueue() {
  const panel = $("#queuePanel");
  const jobs = [...state.jobs.values()];
  const running = jobs.filter(j => j.status === "running");
  const queued = jobs.filter(j => j.status === "queued").sort((a, b) => a.ord - b.ord);
  const done = jobs.filter(j => !["running", "queued"].includes(j.status)).sort((a, b) => (b.finished || b.created) - (a.finished || a.created)).slice(0, 40);
  const active = running.length + queued.length;
  $("#queueCount").textContent = active;
  $("#queueToggle").classList.toggle("busy", running.length > 0);
  const list = h("div", { class: "qp-list" });
  if (running.length || queued.length) list.append(h("div", { class: "qp-section" }, `进行中 · ${active}`), ...running.map(jobRow), ...queued.map(jobRow));
  if (done.length) list.append(h("div", { class: "qp-section" }, "最近完成"), ...done.map(jobRow));
  if (!jobs.length) list.append(h("div", { class: "qp-empty" }, "队列是空的。", h("br"), "生成任务会按顺序在本机执行。"));
  panel.replaceChildren(h("div", { class: "qp-head" }, h("h3", {}, "任务队列"),
    h("div", { style: { display: "flex", gap: "4px" } },
      done.length ? h("button", { class: "link-btn", onclick: () => api("/api/jobs/clear", {}).catch(e => toast(e.message, "err")) }, "清除已完成") : null,
      h("button", { class: "link-btn", onclick: () => toggleQueue(false) }, "收起"))), list);
}

function jobRow(j) {
  const spec = j.spec || {};
  const thumbSrc = j.result?.path || spec.refs?.[0];
  const AZ = ["正面", "右前", "右前 3/4", "右侧", "右后 3/4", "右后", "背面", "左后", "左后 3/4", "左侧", "左前 3/4", "左前"];
  const title = spec.prompt?.split("\n")[0] || (spec.mode === "angle" && spec.angle ? `机位 · ${AZ[spec.angle.azimuth]}` : spec.mode === "upscale" ? "放大到 2560" : spec.mode === "pose" ? "姿势迁移" : state.modes[spec.mode]?.label || "任务");
  const statusTxt = { queued: "排队中", running: j.stage || "执行中", done: "完成", failed: "失败", cancelled: "已取消", interrupted: "已中断" }[j.status];
  const A = (icon, title, fn) => h("button", { title, onclick: (e) => { e.stopPropagation(); fn(); } }, svg(icon));
  const acts = [];
  if (j.status === "queued") acts.push(
    A("up", "提到最前", () => api("/api/jobs/move", { id: j.id, dir: "top" }).catch(e => toast(e.message, "err"))),
    A("x", "取消", () => api("/api/jobs/cancel", { id: j.id }).catch(e => toast(e.message, "err"))));
  if (j.status === "running") acts.push(A("stop", "停止", () => api("/api/jobs/cancel", { id: j.id }).catch(e => toast(e.message, "err"))));
  if (["failed", "cancelled", "interrupted", "done"].includes(j.status)) acts.push(A("retry", j.status === "done" ? "同参数再来一次" : "重试", async () => {
    try { const r = await api("/api/jobs/retry", { id: j.id }); r.ids.forEach(id => state.watching.add(id)); }
    catch (e) { toast(e.message, "err"); }
  }));
  return h("div", { class: `job ${j.status}`, title: j.error || spec.prompt || "", onclick: j.status === "done" && j.result ? () => { emit("view", "studio"); select(j.result, true); } : null },
    h("div", { class: "th" }, thumbSrc ? h("img", { src: fileUrl(thumbSrc, 128), alt: "", loading: "lazy" }) : svg(spec.mode || "create")),
    h("div", { class: "info" },
      h("div", { class: "t" }, title),
      h("div", { class: "s" }, h("i", { class: `st ${j.status}` }), state.modes[spec.mode]?.label || "", "·", j.status === "failed" ? (j.error || "失败") : statusTxt),
      j.status === "running" ? h("div", { class: `bar ${(j.progress || 0) > 0.05 ? "" : "indet"}` }, h("i", { style: { width: (j.progress || 0) > 0.05 ? `${Math.round((j.progress || 0) * 100)}%` : "" } })) : null),
    h("div", { class: "acts" }, acts));
}

export function toggleQueue(force) {
  const p = $("#queuePanel");
  const open = force ?? !p.classList.contains("open");
  p.classList.toggle("open", open);
  $("#queueToggle")?.classList.toggle("active", open);
  localStorage.setItem("lumen.queue", open ? "1" : "0");
}

// ------------------------------------------------------------------ live events
export function onJob(job) {
  const prev = state.jobs.get(job.id);
  state.jobs.set(job.id, job);
  if (job.status === "running" && (!state.live || state.live.id !== job.id)) {
    state.live = { id: job.id, src: null, value: 0, max: 1, started: Date.now() };
    renderStage();
  }
  if (state.live?.id === job.id && job.status !== "running") {
    state.live = null;
    if (job.status === "done" && job.result) {
      if (!pinned || state.watching.has(job.id)) { pinned = false; state.selected = job.result; }
      if (state.watching.has(job.id)) notifyDone(job);
    } else if (job.status === "failed" && prev?.status === "running") {
      toast(`生成失败：${job.error || "未知原因"}`, "err", { label: "重试", run: () => api("/api/jobs/retry", { id: job.id }).catch(e => toast(e.message, "err")) });
    }
    renderStage();
  } else if (state.live?.id === job.id) updateLive();
  scheduleQueue();
}

function notifyDone(job) {
  if (document.hidden && "Notification" in window && Notification.permission === "granted") {
    new Notification("Lumen 画坊 · 完成", { body: (job.spec?.prompt || "").slice(0, 80), icon: fileUrl(job.result.path, 128) });
  }
}

let qTimer;
function scheduleQueue() { clearTimeout(qTimer); qTimer = setTimeout(renderQueue, 60); }

on("progress", (p) => {
  const L = state.live;
  if (!L || L.id !== p.id) return;
  const now = Date.now();
  if (p.value <= 1 || p.max !== L.max) { L.t0 = now; L.v0 = p.value; }
  else if (L.t0 && p.value > L.v0) L.rate = (now - L.t0) / 1000 / (p.value - L.v0);
  L.value = p.value; L.max = p.max;
  updateLive();
});
on("preview", (p) => { if (state.live?.id === p.id) { state.live.src = p.src; updateLive(); } });
on("stage", (s) => {
  const j = state.jobs.get(s.id);
  if (j) { Object.assign(j, s); if (state.live?.id === s.id) updateLive(); scheduleQueue(); }
});
on("image", (img) => {
  state.strip = [img, ...state.strip.filter(x => x.path !== img.path)].slice(0, 60);
  renderStage();
});
on("image_update", ({ path, favorite }) => {
  for (const img of [...state.strip, state.selected].filter(Boolean)) if (img.path === path) img.favorite = favorite;
  renderStage();
});
on("image_removed", ({ path }) => {
  state.strip = state.strip.filter(x => x.path !== path);
  if (state.selected?.path === path) state.selected = state.strip[0] || null;
  renderStage();
});
on("enqueued", () => { pinned = false; });
