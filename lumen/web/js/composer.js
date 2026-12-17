// Mode rail + composer panel + generate.
import { state, presets, api, comp, saveComposer, recordHistory, h, $, svg, toast, emit, on, uploadFile, fileUrl, pickFiles, MODE_ORDER } from "./core.js";
import { openListPicker, openLocalAssetsDialog } from "./dialogs.js";

const PROMPTED = new Set(["create", "character"]);   // use lens chips + styles
const SINGLE_BATCH = new Set(["pose", "angle", "scene", "refine", "upscale"]);
const GROK_MODES = new Set(["create", "edit", "character", "angle", "scene"]);
const MAX_REFS = { edit: 6, character: 4, angle: 16, scene: 16, refine: 16, upscale: 16, pose: 16 };
const PLACEHOLDERS = {
  create: "描述你想看到的画面…\n例如：雨夜的街角便利店，一只橘猫蹲在门口望着暖黄的灯光",
  edit: "用一句话说清楚要怎么改…\n例如：把背景换成黄昏的海边，保持人物不变",
  character: "这个角色在做什么、在哪里…\n例如：图1中的角色坐在窗边看书，午后阳光",
  pose: "（可选）补充要求，例如：保持表情微笑",
  angle: "（可选）补充要求，例如：保持服装细节一致",
  scene: "描述下一个镜头（中英文皆可）…\n例如：镜头缓缓拉远，露出整个房间和窗外的雨夜",
  refine: "要修什么…\n例如：精修面部细节，眼神更清晰，保持身份和其他一切不变",
  upscale: "",
};

// ------------------------------------------------------------------ rail
export function renderRail() {
  const rail = $("#modeRail");
  let idx = 0;
  rail.replaceChildren(...MODE_ORDER.map((m) => {
    if (m === "|") return h("div", { class: "sep" });
    idx += 1;
    const shortcut = idx <= 9 ? `  (${idx})` : "";
    return h("button", { class: m === state.mode ? "active" : "", title: `${state.modes[m]?.desc || ""}${shortcut}`,
      onclick: () => setMode(m) }, svg(m), h("span", {}, state.modes[m]?.label || m));
  }));
}

export function setMode(m) {
  if (!state.modes[m] || m === state.mode) return;
  state.mode = m;
  localStorage.setItem("lumen.mode", m);
  renderRail();
  renderComposer();
  emit("mode", m);
}

// ------------------------------------------------------------------ composer
let scrollEl;
export function renderComposer() {
  const mode = state.mode, c = comp(), info = state.modes[mode] || {};
  const keep = scrollEl?.scrollTop || 0;
  const blocks = [h("div", { class: "mode-head" }, h("h2", {}, info.label), h("p", {}, info.desc))];

  if (mode === "character") blocks.push(characterBlock(c));
  if (mode === "pose") blocks.push(poseSlots(c));
  else if (mode !== "create") blocks.push(refBlock(c, mode));
  if (mode === "angle") blocks.push(orbitBlock(c));
  if (mode === "refine") blocks.push(refineKindBlock(c));
  if (mode !== "upscale") blocks.push(promptBlock(c, mode));
  else blocks.push(h("div", { class: "block" }, h("div", { class: "mode-note" },
    h("div", {}, h("b", {}, "4× UltraSharp"), " 超分模型先放大 4 倍，再用 Lanczos 缩放到长边 2560 像素。"),
    h("div", {}, "不经过扩散采样，内容完全不变，约 20 秒完成。适合把满意的作品输出为高清成片。"),
    h("div", {}, "提示：在任意作品上点「放大」也能直接加入放大任务。"))));
  if (PROMPTED.has(mode)) blocks.push(lensBlock(c), styleBlock(c));
  if (mode === "create" || mode === "character" || (mode === "edit" && c.canvasMode === "custom")) blocks.push(canvasBlock(c, mode));
  if (GROK_MODES.has(mode)) blocks.push(engineBlock(c));
  if (!["refine", "upscale", "pose"].includes(mode)) blocks.push(qualityBlock(c));
  if (mode !== "upscale") blocks.push(advancedBlock(c, mode));
  if (mode !== "upscale") blocks.push(previewBlock(c, mode));

  scrollEl = h("div", { class: "composer-scroll" }, blocks);
  $("#composer").replaceChildren(scrollEl, footer(c, mode));
  scrollEl.scrollTop = keep;
  autoGrow();
}

function rerender() { saveComposer(); renderComposer(); }
function block(label, aux, ...body) {
  return h("div", { class: "block" }, h("div", { class: "block-label" }, h("span", {}, label), aux ? h("div", { class: "aux" }, aux) : null), ...body);
}

// ---- reference images
function slot(path, badge, onRemove, onReplace) {
  if (!path) return null;
  return h("div", { class: "slot filled", title: path.split("/").pop() },
    h("img", { src: fileUrl(path, 384), alt: "", draggable: false, onclick: onReplace }),
    badge ? h("span", { class: "badge" }, badge) : null,
    onRemove ? h("button", { class: "x", title: "移除", onclick: onRemove }, "×") : null);
}
function addSlot(label, onFiles, sub, opts = {}) {
  const cls = `slot add ${opts.wide ? "wide" : ""}`;
  const el = h("div", { class: cls, tabindex: 0, role: "button", onclick: async () => onFiles(await pickFiles(opts.multiple !== false)),
    onkeydown: async (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onFiles(await pickFiles(opts.multiple !== false)); } } },
    svg("plus"),
    opts.wide
      ? h("div", { class: "wide-copy" }, h("span", {}, label), sub ? h("small", {}, sub) : null)
      : [h("span", {}, label), sub ? h("small", {}, sub) : null]);
  el.addEventListener("dragover", (e) => { e.preventDefault(); e.stopPropagation(); el.classList.add("drag"); });
  el.addEventListener("dragleave", () => el.classList.remove("drag"));
  el.addEventListener("drop", (e) => {
    e.preventDefault(); e.stopPropagation(); el.classList.remove("drag");
    const internal = e.dataTransfer?.getData("text/lumen-path");
    if (internal) {
      if (opts.onPaths) opts.onPaths([internal]);
      else addRefs([internal]);
      return;
    }
    onFiles(filesFromDrop(e));
  });
  return el;
}
export function filesFromDrop(e) { return [...(e.dataTransfer?.files || [])].filter(f => f.type.startsWith("image/")); }

async function uploadAll(files) {
  const out = [];
  for (const f of files) {
    try { out.push((await uploadFile(f)).path); } catch (err) { toast(err.message, "err"); }
  }
  return out;
}

function refBlock(c, mode) {
  const max = MAX_REFS[mode] || 1;
  const isBatch = SINGLE_BATCH.has(mode);
  const labels = mode === "edit" ? ["图1", "图2", "图3", "图4", "图5", "图6"]
    : mode === "character" ? ["附加1", "附加2", "附加3", "附加4"]
    : c.refs.map((_, i) => isBatch && c.refs.length > 1 ? `底${i + 1}` : "底图");
  const add = async (files) => { const paths = await uploadAll(files); if (paths.length) addRefs(paths); };
  const empty = c.refs.length === 0;
  const items = c.refs.map((p, i) => slot(p, labels[i], () => { c.refs.splice(i, 1); rerender(); }));
  if (c.refs.length < max) {
    const emptySub = mode === "character" ? "场景 / 服装 / 道具（可选）· 拖入或点击" : "拖入 / 粘贴 / 点击上传";
    items.push(addSlot(
      mode === "character" ? (empty ? "添加附加参考" : "附加参考") : empty ? "添加图片" : (isBatch ? "批量加图" : "再加一张"),
      add,
      empty ? emptySub : null,
      { wide: empty, multiple: max > 1 },
    ));
  }
  const aux = [];
  if (c.refs.length) aux.push(h("button", { class: "link-btn", onclick: () => { c.refs = []; rerender(); } }, "清空"));
  aux.push(h("button", { class: "link-btn", onclick: () => openLocalAssetsDialog((it) => { addRefs([it.path]); toast(`已加入 ${it.name}`, "ok"); }) }, "本机图库"));
  if (state.strip[0]) aux.push(h("button", { class: "link-btn", title: "用最近生成的作品", onclick: () => addRefs([state.selected?.path || state.strip[0].path]) }, "用当前作品"));
  const hint = mode === "edit" && c.refs.length > 1
    ? h("div", { class: "seg-hint" }, "提示词里用「图1」「图2」指代对应图片，例如：让图1的人穿上图2的衣服")
    : isBatch && c.refs.length > 1
    ? h("div", { class: "seg-hint" }, `批量模式：已放入 ${c.refs.length} 张底图，将按顺序逐张入队生成`)
    : null;
  const label = mode === "character" ? "附加参考"
    : mode === "edit" ? `图片 · 最多 ${max} 张`
    : isBatch && c.refs.length > 1 ? `底图 · 批量 ${c.refs.length} 张` : "图片";
  return block(label, aux, h("div", { class: `slots ${empty ? "single-empty" : ""}` }, items), hint);
}

export function addRefs(paths) {
  const mode = state.mode, c = comp();
  if (mode === "create") { toast("创作模式不需要参考图，已切换到「编辑」", "info"); setMode("edit"); return addRefs(paths); }
  if (mode === "pose" && !c.refs.length && !c.poseRef && paths.length === 2) {
    c.refs = [paths[0]]; c.poseRef = paths[1];
  } else {
    const max = MAX_REFS[mode] || 1;
    c.refs = max === 1 ? [paths[paths.length - 1]] : [...c.refs.filter(p => !paths.includes(p)), ...paths].slice(0, max);
  }
  rerender();
}

function poseSlots(c) {
  const pose = c.poseRef;
  const appendSubj = (paths) => { if (paths.length) { c.refs = [...c.refs.filter(p => !paths.includes(p)), ...paths].slice(0, 16); rerender(); } };
  const setPose = (paths) => { if (paths[0]) { c.poseRef = paths[0]; rerender(); } };
  const pickSubject = async (files) => appendSubj(await uploadAll(files));
  const pickPose = async (files) => setPose(await uploadAll(files.slice(0, 1)));
  const subjSlots = c.refs.map((p, i) => slot(p, c.refs.length > 1 ? `主体${i + 1}` : "主体", () => { c.refs.splice(i, 1); rerender(); }));
  if (c.refs.length < 16) subjSlots.push(addSlot(c.refs.length ? "加主体" : "主体图", pickSubject, c.refs.length ? "批量" : "要换姿势的人物", { onPaths: appendSubj }));
  const aux = [
    h("button", { class: "link-btn", onclick: () => openLocalAssetsDialog((it) => appendSubj([it.path])) }, "本机图库"),
    state.strip[0] ? h("button", { class: "link-btn", onclick: () => { c.refs = [state.selected?.path || state.strip[0].path]; rerender(); } }, "用当前作品") : null,
  ];
  return block("主体与姿势", aux,
    h("div", { class: "slots duo" },
      h("div", { class: "pose-subj-col" }, h("div", { class: "slots", style: { gridTemplateColumns: c.refs.length > 1 ? "repeat(2, 1fr)" : "1fr" } }, subjSlots)),
      pose ? slot(pose, "姿势", () => { c.poseRef = null; rerender(); }) : addSlot("姿势参考", pickPose, "线稿 / 深度图 / 姿势图", { multiple: false, onPaths: setPose })),
    h("div", { class: "seg-hint" }, "保留主体的脸、发型、服装和背景，只学动作与取景。支持多主体批量换姿。"));
}

// ---- character
function characterBlock(c) {
  const chars = state.library.characters;
  if (!chars.length) {
    return block("角色", null, h("div", { class: "empty-note" }, "还没有角色。", h("button", { onclick: () => emit("new-character") }, "去角色库新建一个 →")));
  }
  return block("选择角色", [h("button", { class: "link-btn btn-ico", onclick: () => emit("new-character") }, svg("plus"), h("span", {}, "新角色"))],
    h("div", { class: "char-pick" }, chars.map(ch => h("button", {
      class: `char-chip ${c.characterId === ch.id ? "on" : ""}`, title: ch.desc,
      onclick: () => { c.characterId = c.characterId === ch.id ? null : ch.id; rerender(); },
    }, ch.refs[0] ? h("img", { src: fileUrl(ch.refs[0], 256), alt: "" }) : h("div", { class: "initial", style: { color: ch.color } }, ch.name.slice(0, 1)),
      h("span", {}, ch.name)))));
}
export function currentCharacter(c = comp("character")) { return state.library.characters.find(x => x.id === c.characterId) || null; }

// ---- orbit camera
function orbitBlock(c) {
  const a = c.angle, R = 64, cx = 90, cy = 90;
  const NS = "http://www.w3.org/2000/svg";
  const s = document.createElementNS(NS, "svg");
  s.setAttribute("viewBox", "0 0 180 180"); s.classList.add("orbit");
  const add = (tag, attrs, text) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (text) e.textContent = text; s.append(e); return e; };
  add("circle", { cx, cy, r: R, class: "ring", fill: "none" });
  // azimuth 0 = front (bottom of the circle, toward the viewer); increasing
  // steps walk toward the subject's right side (viewer's left on screen).
  const at = (i) => { const t = Math.PI / 2 + i * Math.PI / 6; return [cx + R * Math.cos(t), cy + R * Math.sin(t)]; };
  const [px, py] = at(a.azimuth);
  add("line", { x1: cx, y1: cy, x2: px, y2: py, class: "ray" });
  add("ellipse", { cx, cy, rx: 14, ry: 14, class: "subject" });
  add("path", { d: `M${cx - 5} ${cy + 3} L${cx} ${cy + 9} L${cx + 5} ${cy + 3}`, fill: "none", stroke: "#888" }); // nose = front
  for (let i = 0; i < 12; i++) {
    const [x, y] = at(i);
    const dot = add("circle", { cx: x, cy: y, r: i === a.azimuth ? 8 : 6, class: `pos ${i === a.azimuth ? "on" : ""}` });
    dot.addEventListener("click", () => { a.azimuth = i; rerender(); });
    dot.append(Object.assign(document.createElementNS(NS, "title"), { textContent: AZ_ZH[i] }));
  }
  add("text", { x: cx, y: cy + R + 18 }, "正面");
  add("text", { x: cx, y: cy - R - 11 }, "背面");
  add("text", { x: cx - R - 17, y: cy + 3 }, "右");
  add("text", { x: cx + R + 17, y: cy + 3 }, "左");
  const elev = h("div", { class: "elev" }, ["平视", "略高", "俯拍", "顶视"].map((t, i) =>
    h("button", { class: a.elevation === i ? "on" : "", onclick: () => { a.elevation = i; rerender(); } }, t)).reverse());
  const presetsRow = h("div", { class: "chip-row", style: { marginTop: "10px" } }, presets.angle_presets.map(p =>
    h("button", { class: `chip small ${p.azimuth === a.azimuth && p.elevation === a.elevation ? "on" : ""}`, onclick: () => { a.azimuth = p.azimuth; a.elevation = p.elevation; rerender(); } }, p.label)));
  return block("虚拟机位", [h("label", { class: "switch" }, "特写", h("input", { type: "checkbox", checked: a.closeup, onchange: (e) => { a.closeup = e.target.checked; rerender(); } }))],
    h("div", { class: "orbit-wrap" }, s, elev), presetsRow,
    h("div", { class: "seg-hint" }, "俯视示意：主体面朝下方（正面），「右」指主体自己的右侧。"),
    h("div", { class: "angle-readout" }, `${AZ_ZH[a.azimuth]} · ${["平视", "略高", "俯拍", "顶视"][a.elevation]}${a.closeup ? " · 特写" : ""}`));
}
const AZ_ZH = ["正面", "右前", "右前 3/4", "右侧", "右后 3/4", "右后", "背面", "左后", "左后 3/4", "左侧", "左前 3/4", "左前"];

function refineKindBlock(c) {
  return block("快修类型", null, h("div", { class: "seg" },
    h("button", { class: c.refineKind === "face" ? "on" : "", onclick: () => { c.refineKind = "face"; rerender(); } }, "保脸精修"),
    h("button", { class: c.refineKind === "action" ? "on" : "", onclick: () => { c.refineKind = "action"; rerender(); } }, "快速改动作")),
    h("div", { class: "seg-hint" }, c.refineKind === "face" ? "Omni 适配器 · 8 步，适合修五官、肤质、手部，尽量不动其他部分" : "Turbo 模型 · 8 步，适合小幅改变动作和姿态"));
}

// ---- prompt
let ta, counterEl;
function syncPromptUI(nextVal) {
  const c = comp();
  if (nextVal !== undefined) {
    c.prompt = nextVal;
    if (ta) ta.value = nextVal;
  } else if (ta) {
    c.prompt = ta.value;
  }
  if (counterEl) counterEl.textContent = (c.prompt || "").length;
  saveComposer();
  autoGrow();
  updatePreview();
}

function promptBlock(c, mode) {
  ta = h("textarea", { placeholder: PLACEHOLDERS[mode], spellcheck: false, rows: 4 });
  ta.value = c.prompt;
  ta.addEventListener("input", () => syncPromptUI(ta.value));
  ta.addEventListener("keydown", onPromptKey);
  counterEl = h("span", { class: "counter" }, c.prompt.length);
  const tools = [];
  if (mode === "create") tools.push(tool("dice", "灵感", rollInspiration, "随机套用一组完整灵感"));
  const tpl = templatesFor(mode);
  if (tpl) tools.push(tool("book", tpl.shortTitle || tpl.title, () => openListPicker(tpl.title, tpl.items, (it) => it.raw ? applyInspiration(it.raw) : insertTemplate(it.text)), tpl.title));
  tools.push(tool("clock", "", () => {
    const items = state.library.history.filter(x => !x.mode || x.mode === mode).slice(0, 40).map(x => ({ label: new Date(x.at * 1000).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }), text: x.prompt }));
    if (!items.length) return toast("还没有历史提示词", "info");
    openListPicker("最近用过的提示词", items, (it) => syncPromptUI(it.text));
  }, "历史提示词"));
  tools.push(h("span", { class: "grow" }), counterEl, tool("eraser", "", () => { syncPromptUI(""); ta.focus(); }, "清空提示词"));
  const label = mode === "scene" ? "下一镜描述" : mode === "angle" || mode === "pose" ? "补充要求" : "提示词";
  const extra = mode === "scene" ? h("div", { class: "chip-row", style: { marginTop: "8px" } }, presets.scene_moves.map(m => h("button", { class: "chip small", title: m.text, onclick: () => syncPromptUI(m.text) }, m.label)))
    : mode === "refine" ? h("div", { class: "chip-row", style: { marginTop: "8px" } }, presets.refine_presets[c.refineKind].map(m => h("button", { class: "chip small", title: m.text, onclick: () => syncPromptUI(m.text) }, m.label)))
    : null;
  return block(label, null, h("div", { class: "prompt-box" }, ta, h("div", { class: "prompt-tools" }, tools)), extra,
    h("div", { class: "placeholder-hint", id: "phHint", hidden: true }, "按 Tab 跳到下一个 {待填写} 处"));
}
function tool(icon, label, fn, title) { return h("button", { class: `tool ${label ? "" : "ico-only"}`, title: title || label, onclick: fn }, svg(icon), label ? h("span", {}, label) : null); }

function templatesFor(mode) {
  if (mode === "edit") return { title: "改图模板", shortTitle: "模板", items: presets.edit_intents.map(x => ({ label: `${x.icon}  ${x.label}`, text: x.text })) };
  if (mode === "character") return { title: "角色模板", shortTitle: "模板", items: presets.character_actions.map(x => ({ label: x.label, text: x.text })) };
  if (mode === "scene") return { title: "运镜模板", shortTitle: "模板", items: presets.scene_moves.map(x => ({ label: x.label, text: x.text })) };
  if (mode === "create") return { title: "灵感库", shortTitle: "灵感库", items: presets.inspirations.map(x => ({ label: x.title, text: x.prompt, raw: x })) };
  return null;
}

function autoGrow() { if (!ta) return; ta.style.height = "auto"; ta.style.height = Math.min(340, Math.max(108, ta.scrollHeight)) + "px"; }

export function insertTemplate(text) {
  if (!ta) { const c = comp(); c.prompt = c.prompt.trim() ? `${c.prompt.trim()}\n${text}` : text; rerender(); return; }
  const cur = ta.value.trim();
  syncPromptUI(cur ? `${cur}\n${text}` : text);
  ta.focus();
  selectNextPlaceholder(cur ? cur.length : 0);
}
function selectNextPlaceholder(from = ta.selectionEnd) {
  const re = /\{[^{}]*\}/g; re.lastIndex = from;
  let m = re.exec(ta.value);
  if (!m && from > 0) { re.lastIndex = 0; m = re.exec(ta.value); }
  const hint = $("#phHint");
  if (m) { ta.setSelectionRange(m.index, m.index + m[0].length); if (hint) hint.hidden = false; return true; }
  if (hint) hint.hidden = true;
  return false;
}
function onPromptKey(e) {
  if (e.key === "Tab" && !e.shiftKey && /\{[^{}]*\}/.test(ta.value)) {
    e.preventDefault();
    selectNextPlaceholder(ta.selectionEnd);
  }
}

function rollInspiration() {
  const list = presets.inspirations;
  const it = list[Math.floor(Math.random() * list.length)];
  applyInspiration(it);
}
export function applyInspiration(it) {
  if (state.mode !== "create") setMode("create");
  const c = comp("create");
  c.prompt = it.prompt; c.style = it.style || "none"; c.canvas = it.canvas || c.canvas; c.chips = structuredClone(it.chips || {});
  rerender();
  toast(`灵感 · ${it.title}`, "ok");
}

// ---- lens chips
const openGroups = new Set(JSON.parse(localStorage.getItem("lumen.groups") || '["shot","light"]'));
function lensBlock(c) {
  const picked = (g) => { const v = c.chips[g.key]; return g.single ? (v ? [v] : []) : (v || []); };
  const total = presets.composer.reduce((n, g) => n + picked(g).length, 0);
  return block("镜头语言", total ? [h("button", { class: "link-btn", onclick: () => { c.chips = {}; rerender(); } }, `清除 ${total} 项`)] : null,
    h("div", { class: "groups" }, presets.composer.map(g => {
      const sel = picked(g);
      const grp = h("div", { class: `group ${openGroups.has(g.key) ? "open" : ""}` },
        h("button", { class: "group-head", onclick: () => { openGroups.has(g.key) ? openGroups.delete(g.key) : openGroups.add(g.key); localStorage.setItem("lumen.groups", JSON.stringify([...openGroups])); grp.classList.toggle("open"); } },
          h("b", {}, g.label), h("span", { class: "picked" }, sel.join(" · ")), svg("chev")),
        h("div", { class: "group-body" }, h("div", { class: "chip-row" }, g.chips.map(ch => h("button", {
          class: `chip small ${sel.includes(ch.zh) ? "on" : ""}`, title: ch.en,
          onclick: () => {
            if (g.single) c.chips[g.key] = c.chips[g.key] === ch.zh ? null : ch.zh;
            else { const arr = c.chips[g.key] || []; c.chips[g.key] = arr.includes(ch.zh) ? arr.filter(x => x !== ch.zh) : [...arr, ch.zh]; }
            rerender();
          },
        }, ch.zh)))));
      return grp;
    })));
}

// ---- style
function allStyles() {
  return [...presets.styles, ...state.library.styles.map(s => ({ ...s, id: "u:" + s.id, tag: "我的", swatch: ["#3b3b44", "#6b5a44"] }))];
}
function styleBlock(c) {
  const styles = allStyles();
  const cur = styles.find(s => s.id === c.style);
  const removeUserStyle = async (s, e) => {
    e?.stopPropagation();
    if (!confirm(`删除我的风格「${s.name}」？`)) return;
    const rawId = s.id.slice(2);
    try {
      await api("/api/library/remove", { kind: "styles", id: rawId });
      state.library.styles = state.library.styles.filter(x => x.id !== rawId);
      if (c.style === s.id) c.style = "none";
      rerender();
      toast(`已删除风格「${s.name}」`, "ok");
    } catch (err) { toast(err.message, "err"); }
  };
  return block("风格", [
    cur && cur.id !== "none" ? h("span", { class: "tag accent" }, cur.name) : null,
    cur && cur.id.startsWith("u:") ? h("button", { class: "link-btn danger-link", onclick: (e) => removeUserStyle(cur, e) }, "删除") : null,
    h("button", { class: "link-btn", title: "把当前的风格+镜头语言存为我的风格", onclick: saveMyStyle }, "存为我的风格"),
  ], h("div", { class: "styles" }, styles.map(s => h("button", {
    class: `style-card ${c.style === s.id ? "on" : ""} ${s.id.startsWith("u:") ? "user-style" : ""}`, title: s.prompt || "不附加风格",
    onclick: () => { c.style = s.id; rerender(); },
  },
    h("div", { class: "sw", style: { background: `linear-gradient(135deg, ${s.swatch[0]}, ${s.swatch[1]})` } }),
    h("em", {}, s.tag),
    s.id.startsWith("u:") ? h("span", { class: "del-style", role: "button", title: "删除此风格", onclick: (e) => removeUserStyle(s, e) }, "×") : null,
    h("span", { class: "st-name" }, s.name)))));
}
async function saveMyStyle() {
  const c = comp();
  const { style, negative } = composeParts(state.mode, c);
  if (!style && !negative) { toast("请先选择镜头语言或风格再保存", "warn"); return; }
  const name = (prompt("给这个风格起个名字", "我的风格") || "").trim();
  if (!name) return;
  try {
    const item = await api("/api/library/upsert", { kind: "styles", item: { name, prompt: style, negative } });
    state.library.styles.unshift(item);
    c.style = "u:" + item.id; c.chips = {};
    rerender();
    toast(`已保存风格「${name}」`, "ok");
  } catch (e) { toast(e.message, "err"); }
}

// ---- canvas
function canvasBlock(c, mode) {
  const cur = presets.canvas.find(x => x.id === c.canvas) || presets.canvas[1];
  return block("画幅", [h("span", { class: "counter" }, `${cur.w} × ${cur.h}`)], h("div", { class: "ratios" }, presets.canvas.map(r => {
    const s = 26 / Math.max(r.w, r.h);
    return h("button", { class: `ratio ${c.canvas === r.id ? "on" : ""}`, title: `${r.w}×${r.h}`, onclick: () => { c.canvas = r.id; rerender(); } },
      h("i", { style: { width: `${r.w * s}px`, height: `${r.h * s}px` } }), h("b", {}, r.id));
  })));
}

function qualityBlock(c) {
  const q = presets.quality.find(x => x.id === c.quality) || presets.quality[1];
  return block("质量", null, h("div", { class: "seg" }, presets.quality.map(x => h("button", { class: c.quality === x.id ? "on" : "", onclick: () => { c.quality = x.id; rerender(); } }, x.label))),
    h("div", { class: "seg-hint" }, q.hint));
}

function engineBlock(c) {
  const grok = state.engine.grok || {};
  const badge = c.engine === "grok"
    ? (grok.configured ? h("span", { class: "tag accent" }, grok.model || "grok-imagine-image-2.0")
      : h("span", { class: "tag warn" }, "需设置 XAI_API_KEY"))
    : (state.engine.online ? h("span", { class: "tag" }, "ComfyUI 在线") : h("span", { class: "tag" }, "ComfyUI 离线"));
  return block("推理引擎", [badge],
    h("div", { class: "seg" },
      h("button", { class: c.engine !== "grok" ? "on" : "", onclick: () => { c.engine = "qwen"; rerender(); } }, "Qwen-Image 本地"),
      h("button", { class: c.engine === "grok" ? "on" : "", onclick: () => { c.engine = "grok"; rerender(); } }, "xAI Grok Imagine")),
    h("div", { class: "seg-hint" }, c.engine === "grok"
      ? (grok.configured ? `云端直连 xAI API (${grok.model || "grok-imagine-image-2.0"})，无需本地 GPU` : "启动前设置环境变量 XAI_API_KEY 即可使用 Grok Imagine API")
      : "连接本机 ComfyUI，支持完整 LoRA 管线与实时潜空间预览"));
}

// ---- advanced
function advancedBlock(c, mode) {
  const set = (k, v) => { c[k] = v; saveComposer(); updatePreview(); };
  const fields = [];
  if (mode === "edit") {
    fields.push(h("div", { class: "field" }, h("span", {}, "输出画幅"), h("div", { class: "seg" },
      h("button", { class: c.canvasMode !== "custom" ? "on" : "", onclick: () => { c.canvasMode = "match"; rerender(); } }, "跟随图1"),
      h("button", { class: c.canvasMode === "custom" ? "on" : "", onclick: () => { c.canvasMode = "custom"; rerender(); } }, "自定义"))));
  }
  if (mode === "pose") {
    fields.push(h("div", { class: "field" }, h("span", {}, "姿势模型"), h("div", { class: "seg" },
      h("button", { class: c.poseModel !== "v1" ? "on" : "", onclick: () => { c.poseModel = "v3"; rerender(); } }, "PoseStudio V3"),
      h("button", { class: c.poseModel === "v1" ? "on" : "", onclick: () => { c.poseModel = "v1"; rerender(); } }, "V1.1"))));
  }
  if (c.engine !== "grok" && !["pose", "refine"].includes(mode)) {
    const negBox = h("textarea", { rows: 2, placeholder: "不希望出现的内容（质量为草图时不生效）", oninput: (e) => set("negative", e.target.value) });
    negBox.value = c.negative;
    fields.push(h("div", { class: "field" }, h("span", {}, "反向提示词"), negBox,
      h("div", { class: "chip-row" },
        presets.negatives.map(n => h("button", { class: "chip small", title: n.text, onclick: () => {
          const parts = new Set(c.negative.split(/,\s*/).filter(Boolean)); n.text.split(/,\s*/).forEach(p => parts.add(p));
          c.negative = [...parts].join(", "); negBox.value = c.negative; saveComposer(); updatePreview();
        } }, "+ " + n.label)))));
  }
  if (c.engine !== "grok") {
    const seedInput = h("input", { type: "text", inputmode: "numeric", placeholder: "留空 = 每次随机", oninput: (e) => set("seed", e.target.value.replace(/\D/g, "")) });
    seedInput.value = c.seed;
    fields.push(h("div", { class: "field" }, h("span", {}, "种子"), h("div", { class: "seed-row" }, seedInput,
      h("button", { class: "icon-btn", title: "随机一个", onclick: () => { c.seed = String(1 + Math.floor(Math.random() * 2147483646)); seedInput.value = c.seed; saveComposer(); } }, svg("dice")),
      h("button", { class: `icon-btn ${c.seedLock ? "on" : ""}`, title: c.seedLock ? "种子已锁定：生成后保留" : "锁定种子", onclick: () => { c.seedLock = !c.seedLock; rerender(); } }, svg("lock")))));
  }
  if (c.engine !== "grok" && !["refine"].includes(mode)) {
    const stepsIn = h("input", { type: "number", min: 1, max: 80, placeholder: "自动", oninput: (e) => set("steps", e.target.value) }); stepsIn.value = c.steps;
    const row = [h("label", { class: "field" }, h("span", {}, "步数"), stepsIn)];
    if (!["pose"].includes(mode)) {
      const cfgIn = h("input", { type: "number", min: 1, max: 10, step: 0.1, placeholder: "自动", oninput: (e) => set("cfg", e.target.value) }); cfgIn.value = c.cfg;
      row.push(h("label", { class: "field" }, h("span", {}, "CFG"), cfgIn));
    }
    fields.push(h("div", { class: "row2" }, row));
  }
  if (c.engine !== "grok" && (mode === "angle" || mode === "scene")) {
    const def = mode === "angle" ? 0.9 : 0.8;
    const v = c.loraStrength || def;
    fields.push(h("label", { class: "field" }, h("span", {}, "镜头 LoRA 强度", h("b", {}, Number(v).toFixed(2))),
      h("input", { type: "range", min: 0.4, max: 1.2, step: 0.05, value: v, oninput: (e) => { set("loraStrength", e.target.value); e.target.previousSibling.lastChild.textContent = Number(e.target.value).toFixed(2); } })));
  }
  if (c.engine !== "grok" && c.quality !== "fine") {
    fields.push(h("label", { class: "switch" }, "完成后放大到长边 2560", h("input", { type: "checkbox", checked: !!c.upscale, onchange: (e) => set("upscale", e.target.checked) })));
  }
  if (PROMPTED.has(mode)) {
    fields.push(h("label", { class: "switch" }, "附加画质增强词", h("input", { type: "checkbox", checked: c.useEnhance, onchange: (e) => set("useEnhance", e.target.checked) })));
  }
  const open = localStorage.getItem("lumen.adv") === "1";
  const d = h("details", { class: "adv", open }, h("summary", {}, h("span", {}, "高级设置"), h("span", { style: { flex: 1 } }), svg("chev")), h("div", { class: "adv-body" }, fields));
  d.addEventListener("toggle", () => localStorage.setItem("lumen.adv", d.open ? "1" : "0"));
  return h("div", { class: "block" }, d);
}

// ---- preview & audit of the final prompt
let previewEl, auditEl, auditBadge, auditTimer;
function previewBlock(c, mode) {
  previewEl = h("div", { class: "final-preview" });
  auditEl = h("div", { class: "audit-box" });
  auditBadge = h("span", { class: "tag", hidden: true });
  const open = localStorage.getItem("lumen.preview") === "1";
  const d = h("details", { class: "adv", open },
    h("summary", {}, h("span", {}, "提示词诊断"), h("span", { style: { flex: 1 } }), auditBadge, svg("chev")),
    h("div", { class: "adv-body" }, auditEl, previewEl));
  d.addEventListener("toggle", () => localStorage.setItem("lumen.preview", d.open ? "1" : "0"));
  updatePreview();
  return h("div", { class: "block" }, d);
}
function updatePreview() {
  if (!previewEl) return;
  const spec = buildSpec(state.mode, comp(), true);
  previewEl.textContent = (spec.prompt_view || "（空）") + (spec.negative ? `\n\n— 反向 —\n${spec.negative}` : "");
  clearTimeout(auditTimer);
  auditTimer = setTimeout(async () => {
    try {
      const r = await api("/api/prompt-audit", spec);
      if (!auditEl) return;
      const issues = r.issues || [];
      if (auditBadge) {
        auditBadge.hidden = !issues.length;
        if (issues.length) { auditBadge.textContent = `${issues.length} 条提醒`; auditBadge.className = "tag warn"; }
      }
      const blocks = [];
      if (issues.length) {
        blocks.push(h("div", { class: "audit-warn" }, issues.map(it => h("p", {}, svg("warn"), h("span", {}, it.message)))));
      }
      for (const st of r.stages || []) {
        const p = st.parameters || {};
        const pLine = [
          p.engine || null,
          p.aspect_ratio ? `比例 ${p.aspect_ratio}` : null,
          p.resolution ? `分辨率 ${p.resolution}` : null,
          p.steps != null ? `步数 ${p.steps}` : null,
          p.cfg != null ? `CFG ${p.cfg}` : null,
          p.sampler || null,
          p.loras?.length ? `LoRA: ${p.loras.join(" + ")}` : null,
          p.upscale ? "放大 2560" : null,
        ].filter(Boolean).join(" · ");
        const rolesLine = (st.input_roles || []).filter(x => x.path).map(x => `图${x.image} ${x.role}: ${x.path.split("/").pop()}`).join(" · ");
        blocks.push(h("div", { class: "audit-stage" },
          h("b", {}, st.label),
          pLine ? h("div", { class: "seg-hint" }, pLine) : null,
          rolesLine ? h("div", { class: "seg-hint" }, rolesLine) : null));
      }
      auditEl.replaceChildren(...blocks);
    } catch { /* offline / partial input */ }
  }, 220);
}

// ------------------------------------------------------------------ spec
export function composeParts(mode, c) {
  const chips = [];
  for (const g of presets.composer) {
    const v = c.chips?.[g.key];
    const sel = g.single ? (v ? [v] : []) : (v || []);
    for (const zh of sel) { const ch = g.chips.find(x => x.zh === zh); if (ch) chips.push(ch.en); }
  }
  const st = allStyles().find(s => s.id === c.style);
  const style = [chips.join(", "), st?.prompt || ""].filter(Boolean).join(", ");
  const negative = [c.negative, PROMPTED.has(mode) ? st?.negative : ""].filter(Boolean).join(", ");
  return { chips, style, negative, styleName: st && st.id !== "none" ? st.name : "" };
}

export function buildSpec(mode, c, forPreview = false) {
  const spec = { mode, quality: c.quality, seed: c.seed || null, negative: "", advanced: {} };
  let prompt = c.prompt.trim();
  const parts = composeParts(mode, c);
  if (PROMPTED.has(mode)) {
    const segs = [prompt];
    if (mode === "character") {
      const ch = currentCharacter(c);
      if (ch) { if (ch.desc) segs.push(`角色设定（${ch.name}）：${ch.desc}`); spec.character = ch.id; }
    }
    if (parts.style) segs.push(parts.style);
    if (c.useEnhance && prompt) segs.push(presets.enhance.text);
    prompt = segs.filter(Boolean).join("\n");
    spec.style = c.style;
  }
  spec.prompt = prompt;
  spec.negative = parts.negative;
  spec.parts = { raw: c.prompt, chips: structuredClone(c.chips || {}), style: c.style, useEnhance: c.useEnhance };
  if (c.steps) spec.advanced.steps = Number(c.steps);
  if (c.cfg) spec.advanced.cfg = Number(c.cfg);
  if (c.quality !== "fine") spec.upscale = !!c.upscale;
  if (GROK_MODES.has(mode)) spec.engine = c.engine === "grok" ? "grok" : "qwen";
  const cv = presets.canvas.find(x => x.id === c.canvas) || presets.canvas[1];
  if (["create", "character"].includes(mode) || (mode === "edit" && c.canvasMode === "custom")) { spec.canvas = { w: cv.w, h: cv.h }; }
  if (mode === "edit") spec.canvas_mode = c.canvasMode;
  spec.refs = [...c.refs];
  if (mode === "character") {
    const ch = currentCharacter(c);
    spec.refs = [...(ch?.refs || []), ...c.refs].slice(0, 6);
  }
  if (mode === "pose") { spec.pose_ref = c.poseRef; spec.pose_model = c.poseModel; }
  if (mode === "angle") { spec.angle = { ...c.angle }; spec.lora_strength = c.loraStrength ? Number(c.loraStrength) : null; }
  if (mode === "scene") spec.lora_strength = c.loraStrength ? Number(c.loraStrength) : null;
  if (mode === "refine") spec.refine_kind = c.refineKind;
  if (forPreview) {
    if (mode === "angle") {
      const AZ = ["front view", "front-right view", "front-right quarter view", "right side view", "back-right quarter view", "back-right view", "back view", "back-left view", "back-left quarter view", "left side view", "front-left quarter view", "front-left view"];
      const EL = ["eye-level shot", "elevated shot", "high-angle shot", "top-down shot"];
      spec.prompt_view = `<mva> ${AZ[c.angle.azimuth]}, ${EL[c.angle.elevation]}${c.angle.closeup ? " close-up" : ""}${prompt ? ". " + prompt : ""}`;
    } else if (mode === "scene") spec.prompt_view = /^next scene:/i.test(prompt) ? prompt : `Next Scene: ${prompt}`;
    else if (mode === "pose") spec.prompt_view = `[姿势迁移固定指令]${prompt ? "\n+ " + prompt : ""}`;
    else if (mode === "character") spec.prompt_view = `生成一张全新的画面：${prompt}\n（只取参考图中角色的身份特征，不沿用其背景与构图）`;
    else spec.prompt_view = prompt;
  }
  return spec;
}

function validate(mode, spec) {
  if (["create", "edit", "character", "scene", "refine"].includes(mode) && !comp().prompt.trim()) return "先写下提示词";
  if (mode === "character" && !spec.character) return "先选择一个角色";
  if (mode === "character" && !spec.refs.length) return "这个角色还没有设定图，请先在角色库里添加";
  if (mode === "pose" && (!spec.refs[0] || !spec.pose_ref)) return "需要主体图和姿势参考两张图";
  if (["edit", "angle", "scene", "refine", "upscale"].includes(mode) && !spec.refs.length) return "先放入一张图片";
  return null;
}

function engineReady(c) {
  return c.engine === "grok" ? !!state.engine.grok?.configured : !!state.engine.online;
}

// ------------------------------------------------------------------ footer / generate
function footer(c, mode) {
  const unitCount = SINGLE_BATCH.has(mode) ? Math.max(1, c.refs.length) : 1;
  const totalJobs = unitCount * c.count;
  const ready = engineReady(c);
  const btn = h("button", { class: `generate ${ready ? "" : "offline"}`, id: "generateBtn", onclick: generate },
    svg("play"), h("span", {}, mode === "upscale" ? "开始放大" : totalJobs > 1 ? `批量生成 (${totalJobs} 个任务)` : "生成"), h("kbd", {}, "⌘↵"));
  const stepper = h("div", { class: "stepper", title: "每张底图重复生成次数" },
    h("button", { onclick: () => { c.count = Math.max(1, c.count - 1); rerender(); } }, "−"),
    h("span", {}, `× ${c.count}`),
    h("button", { onclick: () => { c.count = Math.min(8, c.count + 1); rerender(); } }, "+"));
  const sm = h("select", { title: "多张时的种子策略", onchange: (e) => { c.seedMode = e.target.value; saveComposer(); } },
    h("option", { value: "random" }, "每张随机种子"), h("option", { value: "step" }, "种子递增"), h("option", { value: "fixed" }, "同一种子"));
  sm.value = c.seedMode;
  const note = !ready
    ? (c.engine === "grok" ? "请先设置 XAI_API_KEY 环境变量" : "本地 ComfyUI 未运行，可切换为 xAI Grok")
    : estimate(mode, c);
  return h("div", { class: "composer-foot" }, h("div", { class: "foot-row" }, stepper, totalJobs > 1 ? sm : null, h("span", { class: "foot-note" }, note)), btn);
}

function estimate(mode, c) {
  if (mode === "upscale") return "约 20 秒";
  if (mode === "refine") return "8 步 · 约 1 分钟";
  if (c.engine === "grok") return "xAI Grok 云端 · 约 5–12 秒";
  const q = { draft: "约 30 秒", standard: "约 2–4 分钟", fine: "约 4–6 分钟" }[c.quality];
  return `${q}${c.count > 1 || (SINGLE_BATCH.has(mode) && c.refs.length > 1) ? " / 张" : ""}`;
}

let busy = false;
export async function generate() {
  if (busy) return;
  const mode = state.mode, c = comp();
  const spec = buildSpec(mode, c);
  const err = validate(mode, spec);
  if (err) { toast(err, "warn"); return; }
  busy = true;
  const btn = $("#generateBtn");
  btn?.animate([{ transform: "scale(.97)" }, { transform: "scale(1)" }], { duration: 220 });
  try {
    const res = await api("/api/jobs", { spec, count: c.count, seed_mode: c.seedMode });
    res.ids.forEach(id => state.watching.add(id));
    if (res.history_entry) recordHistory(res.history_entry);
    toast(res.ids.length > 1 ? `已加入 ${res.ids.length} 个任务` : "已加入队列", "ok");
    if (!c.seedLock && c.seed && c.seedMode !== "fixed") { /* keep user seed only when locked */ c.seed = ""; rerender(); }
    emit("enqueued", res.ids);
  } catch (e) {
    toast(e.message, "err");
  } finally { busy = false; }
}

// ------------------------------------------------------------------ remix / handoff
export function remix(img) {
  const spec = img.spec || {};
  const mode = spec.mode || "create";
  state.mode = mode; localStorage.setItem("lumen.mode", mode);
  const c = comp(mode);
  const p = spec.parts || {};
  c.prompt = p.raw ?? spec.prompt ?? "";
  if (p.chips) c.chips = structuredClone(p.chips);
  if (p.style) c.style = p.style;
  if (p.useEnhance != null) c.useEnhance = p.useEnhance;
  c.seed = String(spec.seed || ""); c.seedLock = true;
  if (spec.quality) c.quality = spec.quality;
  if (spec.engine) c.engine = spec.engine;
  if (spec.canvas_mode) c.canvasMode = spec.canvas_mode;
  if (spec.upscale != null) c.upscale = !!spec.upscale;
  c.steps = spec.advanced?.steps ? String(spec.advanced.steps) : "";
  c.cfg = spec.advanced?.cfg ? String(spec.advanced.cfg) : "";
  if (spec.lora_strength != null) c.loraStrength = String(spec.lora_strength);
  if (spec.canvas) { const m = presets.canvas.find(x => x.w === spec.canvas.w && x.h === spec.canvas.h); if (m) c.canvas = m.id; }
  if (mode === "character") {
    c.characterId = spec.character || c.characterId;
    const ch = state.library.characters.find(x => x.id === c.characterId);
    const chRefs = new Set(ch?.refs || []);
    c.refs = (spec.refs || []).filter(p => !chRefs.has(p));
  } else {
    c.refs = (spec.refs || []).slice();
  }
  if (spec.pose_ref) c.poseRef = spec.pose_ref;
  if (spec.pose_model) c.poseModel = spec.pose_model;
  if (spec.angle) c.angle = { ...spec.angle };
  if (spec.refine_kind) c.refineKind = spec.refine_kind;
  c.negative = (spec.negative || "").replace(allStyles().find(s => s.id === c.style)?.negative || "\u0000", "").replace(/,\s*$/, "");
  emit("view", "studio");
  renderRail(); rerender();
  toast("已载入这张作品的全部参数（种子已锁定）", "ok");
}

export function handoff(path, mode, extra = {}) {
  emit("view", "studio");
  if (state.mode !== mode) { state.mode = mode; localStorage.setItem("lumen.mode", mode); renderRail(); }
  const c = comp(mode);
  if (mode === "pose") c.refs = [path];
  else if (mode === "edit" && extra.append) c.refs = [...c.refs.filter(p => p !== path), path].slice(0, 6);
  else c.refs = [path];
  if (extra.prompt != null) c.prompt = extra.prompt;
  rerender();
  ta?.focus();
}

on("library", () => { if (state.mode === "character") renderComposer(); });
on("engine", () => { const b = $("#generateBtn"); if (b) b.classList.toggle("offline", !engineReady(comp())); });
