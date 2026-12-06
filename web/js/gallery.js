// Gallery (masonry + infinite scroll), lightbox and character library view.
import { state, api, h, $, svg, toast, fileUrl, on, emit, relTime, openDialog, closeOnBackdrop } from "./core.js";
import { remix, handoff, setMode } from "./composer.js";
import { openCharacterEditor } from "./dialogs.js";
import { comp, saveComposer } from "./core.js";

const G = { items: [], total: 0, mode: "", fav: false, q: "", loading: false, done: false, reqId: 0 };

// ------------------------------------------------------------------ gallery
export function initGallery() {
  const filters = $("#galleryFilters");
  const draw = () => filters.replaceChildren(
    h("button", { class: `chip small ${G.mode === "" ? "on" : ""}`, onclick: () => { G.mode = ""; draw(); reload(); } }, "全部"),
    ...Object.entries(state.modes).map(([k, m]) => h("button", { class: `chip small ${G.mode === k ? "on" : ""}`, onclick: () => { G.mode = k; draw(); reload(); } }, m.label)));
  draw();
  let t;
  $("#gallerySearch").addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(() => { G.q = e.target.value.trim(); reload(); }, 300); });
  $("#galleryFav").addEventListener("click", (e) => { G.fav = !G.fav; e.currentTarget.classList.toggle("on", G.fav); reload(); });
  $("#openOutput").addEventListener("click", () => api("/api/open-output", {}).catch(e => toast(e.message, "err")));
  new IntersectionObserver((ents) => { if (ents[0].isIntersecting && state.view === "gallery") loadMore(); }, { root: $("#view-gallery"), rootMargin: "600px" }).observe($("#gallerySentinel"));
}

export function reload() {
  G.reqId += 1;
  G.items = []; G.done = false; G.total = 0; G.loading = false;
  $("#galleryGrid").replaceChildren();
  loadMore();
}

async function loadMore() {
  if (G.loading || G.done) return;
  const reqId = G.reqId;
  G.loading = true;
  try {
    const qs = new URLSearchParams({ offset: G.items.length, limit: 60, mode: G.mode, q: G.q, fav: G.fav ? "1" : "" });
    const r = await api(`/api/gallery?${qs}`);
    if (reqId !== G.reqId) return;
    G.total = r.total;
    G.items.push(...r.items);
    G.done = G.items.length >= r.total || !r.items.length;
    const grid = $("#galleryGrid");
    grid.append(...r.items.map(tile));
    if (!G.items.length) grid.replaceChildren(h("div", { class: "gallery-empty" }, h("h3", {}, G.q || G.mode || G.fav ? "没有匹配的作品" : "画廊还是空的"), h("p", {}, "在工作室里生成的每一张作品都会自动收进这里。")));
  } catch (e) { if (reqId === G.reqId) toast(e.message, "err"); }
  if (reqId === G.reqId) G.loading = false;
}

function tile(img) {
  const fav = h("button", {
    class: `fav-btn ${img.favorite ? "on" : ""}`, title: "收藏",
    onclick: (e) => { e.stopPropagation(); api("/api/gallery/favorite", { path: img.path, value: !img.favorite }).catch(err => toast(err.message, "err")); },
  }, svg("star"));
  const el = h("div", { class: `tile ${img.favorite ? "is-fav" : ""}`, "data-path": img.path, onclick: () => openLightbox(img, G.items) },
    h("img", { src: fileUrl(img.path, 512), alt: img.prompt || "", loading: "lazy", width: img.width, height: img.height, style: { aspectRatio: `${img.width}/${img.height}` } }),
    h("div", { class: "ov" }, h("div", { class: "ov-top" }, h("span", { class: "tag" }, state.modes[img.mode]?.label || img.mode), fav),
      h("p", {}, (img.spec?.parts?.raw || img.prompt || "").slice(0, 120))));
  return el;
}

on("image", (img) => {
  if (G.mode && G.mode !== img.mode) return;
  if (G.fav && !img.favorite) return;
  if (G.q) {
    const q = G.q.toLowerCase();
    const hay = `${img.spec?.parts?.raw || ""} ${img.prompt || ""}`.toLowerCase();
    if (!hay.includes(q)) return;
  }
  if (G.items.some(x => x.path === img.path)) return;
  G.items.unshift(img);
  G.total += 1;
  const grid = $("#galleryGrid");
  grid.querySelector(".gallery-empty")?.remove();
  grid.prepend(tile(img));
});
on("image_update", ({ path, favorite }) => {
  for (const it of G.items) if (it.path === path) it.favorite = favorite;
  const el = document.querySelector(`.tile[data-path="${CSS.escape(path)}"]`);
  if (el) { el.classList.toggle("is-fav", favorite); el.querySelector(".fav-btn")?.classList.toggle("on", favorite); }
  if (LB.img?.path === path) { LB.img.favorite = favorite; drawLightbox(); }
});
on("image_removed", ({ path }) => {
  G.items = G.items.filter(x => x.path !== path);
  document.querySelector(`.tile[data-path="${CSS.escape(path)}"]`)?.remove();
});

// ------------------------------------------------------------------ lightbox
const LB = { img: null, list: [], meta: null };
export function openLightbox(img, list) {
  LB.img = img; LB.list = list && list.length ? list : [img]; LB.meta = null;
  const dlg = $("#lightbox");
  if (!dlg.dataset.bound) {
    dlg.dataset.bound = "1";
    dlg.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") step(1); else if (e.key === "ArrowLeft") step(-1);
      else if (e.key.toLowerCase() === "f" && !e.metaKey) api("/api/gallery/favorite", { path: LB.img.path, value: !LB.img.favorite }).catch(err => toast(err.message, "err"));
    });
    dlg.addEventListener("click", (e) => { if (e.target.classList.contains("lb-stage")) dlg.close(); });
  }
  drawLightbox();
  openDialog(dlg);
  loadMeta();
}
async function loadMeta() {
  const path = LB.img.path;
  try { const m = await api(`/api/meta?path=${encodeURIComponent(path)}`); if (LB.img.path === path) { LB.meta = m; drawLightbox(); } } catch { /* sidecar optional */ }
}
function step(d) {
  const i = LB.list.findIndex(x => x.path === LB.img.path);
  const n = LB.list[i + d];
  if (n) { LB.img = n; LB.meta = null; drawLightbox(); loadMeta(); }
}
function drawLightbox() {
  const dlg = $("#lightbox"), img = LB.img, spec = img.spec || {};
  const i = LB.list.findIndex(x => x.path === img.path);
  const close = () => dlg.close();
  const B = (icon, label, fn, cls) => h("button", { class: cls || "", onclick: fn }, svg(icon), label);
  const userPrompt = (spec.parts?.raw || spec.prompt || img.prompt || "").trim();
  const fullSent = (LB.meta?.sent_prompt || "").trim();
  const showFull = fullSent && fullSent !== userPrompt;
  const relFile = img.path.split("/").slice(-2).join("/");
  dlg.replaceChildren(
    h("div", { class: "lb-stage" },
      h("img", { src: fileUrl(img.path), alt: "" }),
      h("button", { class: "lb-close", onclick: close, title: "关闭 (Esc)" }, "×"),
      i > 0 ? h("button", { class: "lb-nav prev", onclick: () => step(-1), title: "上一张 (←)" }, "‹") : null,
      i < LB.list.length - 1 ? h("button", { class: "lb-nav next", onclick: () => step(1), title: "下一张 (→)" }, "›") : null),
    h("aside", { class: "lb-side" },
      h("div", {}, h("h3", {}, state.modes[img.mode]?.label || "作品"), h("div", { style: { color: "var(--text-3)", fontSize: "12px", marginTop: "4px" } }, img.created ? relTime(img.created) : "", i >= 0 ? `  ·  ${i + 1} / ${LB.list.length}` : "")),
      h("div", { class: "lb-prompt-wrap" },
        h("div", { class: "lb-prompt" }, userPrompt || fullSent || "（无提示词）"),
        showFull ? h("details", { class: "lb-full-prompt" },
          h("summary", {}, h("span", {}, "查看完整发送提示词"), svg("chev")),
          h("pre", {}, fullSent)) : null),
      h("dl", { class: "kv" },
        h("dt", {}, "尺寸"), h("dd", {}, `${img.width} × ${img.height}`),
        h("dt", {}, "种子"), h("dd", {}, String(img.seed)),
        spec.quality ? [h("dt", {}, "质量"), h("dd", {}, { draft: "草图", standard: "标准", fine: "精绘" }[spec.quality] || spec.quality)] : null,
        spec.engine ? [h("dt", {}, "引擎"), h("dd", {}, spec.engine === "grok" ? "xAI Grok Imagine" : "Qwen-Image 2.1")] : null,
        spec.negative ? [h("dt", {}, "反向"), h("dd", {}, spec.negative)] : null,
        h("dt", {}, "文件"), h("dd", {
          class: "lb-file", title: `${img.path}\n点击复制路径`,
          onclick: () => navigator.clipboard?.writeText(img.path).then(() => toast("已复制文件路径", "ok")).catch(() => {}),
        }, relFile)),
      h("div", { class: "lb-actions" },
        B("remix", "复用参数", () => { close(); remix(img); }, "primary-lite"),
        B("star", img.favorite ? "取消收藏" : "收藏 (F)", () => api("/api/gallery/favorite", { path: img.path, value: !img.favorite }).catch(e => toast(e.message, "err")), img.favorite ? "fav-on" : ""),
        B("edit", "编辑这张", () => { close(); handoff(img.path, "edit"); }),
        B("scene", "下一镜", () => { close(); handoff(img.path, "scene"); }),
        B("angle", "换机位", () => { close(); handoff(img.path, "angle"); }),
        B("pose", "换姿势", () => { close(); handoff(img.path, "pose"); }),
        B("upscale", "放大 2560", async () => {
          try { const r = await api("/api/jobs", { spec: { mode: "upscale", refs: [img.path], prompt: "" } }); r.ids.forEach(id => state.watching.add(id)); toast("已加入放大任务", "ok"); }
          catch (e) { toast(e.message, "err"); }
        }),
        B("character", "设为角色图", () => { close(); emit("view", "characters"); openCharacterEditor(null, { refs: [img.path] }); })),
      h("div", { class: "lb-actions lb-actions-sys" },
        B("folder", "在 Finder 中显示", () => api("/api/reveal", { path: img.path }).catch(e => toast(e.message, "err"))),
        B("trash", "移到废纸篓", async () => {
          if (!confirm("把这张作品移到废纸篓？")) return;
          const next = LB.list[i + 1] || LB.list[i - 1];
          try {
            await api("/api/gallery/trash", { path: img.path });
            LB.list = LB.list.filter(x => x.path !== img.path);
            if (next) { LB.img = next; LB.meta = null; drawLightbox(); loadMeta(); } else close();
          } catch (e) { toast(e.message, "err"); }
        }, "danger"))));
}
on("lightbox", (img) => openLightbox(img, state.view === "gallery" ? G.items : state.strip));

// ------------------------------------------------------------------ characters view
export function renderCharacters() {
  const grid = $("#characterGrid");
  const chars = state.library.characters;
  const headNew = $("#newCharacter");
  if (headNew) headNew.hidden = !chars.length;
  if (!chars.length) {
    grid.replaceChildren(h("div", { class: "gallery-empty empty-card", style: { gridColumn: "1/-1" } },
      h("div", { class: "empty-ico" }, svg("character")),
      h("h3", {}, "还没有角色"),
      h("p", {}, "新建一个角色，放入 1–6 张设定图（正脸、全身、三视图效果最好），再写一段外观描述。"),
      h("button", { class: "primary btn-ico", style: { marginTop: "14px" }, onclick: () => openCharacterEditor() }, svg("plus"), h("span", {}, "新建第一个角色"))));
    return;
  }
  grid.replaceChildren(...chars.map(ch => {
    const r = ch.refs;
    const cover = r.length === 0 ? [h("div", { class: "initial", style: { color: ch.color } }, ch.name.slice(0, 1))]
      : r.length === 1 ? [h("img", { class: "solo", src: fileUrl(r[0], 512), alt: "" })]
      : [h("img", { src: fileUrl(r[0], 512), alt: "" }), h("div", { class: "stack" }, h("img", { src: fileUrl(r[1], 256), alt: "" }), r[2] ? h("img", { src: fileUrl(r[2], 256), alt: "" }) : h("div", { style: { background: "var(--panel-2)" } }))];
    return h("div", { class: "char-card" },
      h("div", { class: "char-cover" }, cover),
      h("div", { class: "char-body" },
        h("h3", {}, h("i", { style: { background: ch.color } }), ch.name),
        h("p", {}, ch.desc || "（暂无外观描述）"),
        h("div", { class: "acts" },
          h("button", { onclick: () => { const c = comp("character"); c.characterId = ch.id; saveComposer(); emit("view", "studio"); setMode("character"); } }, "用它创作"),
          h("button", { onclick: () => openCharacterEditor(ch) }, "编辑"))));
  }));
}
on("library", () => renderCharacters());
on("new-character", () => openCharacterEditor());
