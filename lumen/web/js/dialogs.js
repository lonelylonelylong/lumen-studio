// Modal sheets: list picker, local assets browser, command palette, character editor.
import { state, api, h, $, svg, toast, fileUrl, uploadFile, pickFiles, openDialog, closeOnBackdrop, emit } from "./core.js";

function sheet(dlg, title, body, foot) {
  const kids = [
    h("div", { class: "sheet-head" }, h("h2", {}, title), h("button", { class: "x", onclick: () => dlg.close(), "aria-label": "关闭" }, "×")),
    h("div", { class: "sheet-body" }, body),
  ];
  if (foot) kids.push(h("div", { class: "sheet-foot" }, foot));
  dlg.replaceChildren(...kids);
  if (!dlg.dataset.bound) { closeOnBackdrop(dlg); dlg.dataset.bound = "1"; }
  openDialog(dlg);
}

// ------------------------------------------------------------------ list picker
export function openListPicker(title, items, onPick) {
  const dlg = $("#pickDialog");
  const filter = h("input", { class: "input", placeholder: "筛选…", style: { marginBottom: "10px" } });
  const list = h("div", { class: "list-pick" });
  const draw = () => {
    const q = filter.value.trim();
    list.replaceChildren(...items.filter(it => !q || (it.label + it.text).includes(q)).map(it =>
      h("button", { onclick: () => { dlg.close(); onPick(it); } }, h("b", {}, it.label), h("span", {}, it.text))));
  };
  filter.oninput = draw; draw();
  sheet(dlg, title, [filter, list]);
  setTimeout(() => filter.focus(), 30);
}

// ------------------------------------------------------------------ local assets browser
export function openLocalAssetsDialog(onPick) {
  const dlg = $("#localAssetsDialog");
  const st = { scope: "output", q: "", offset: 0, limit: 24 };
  const search = h("input", { class: "input", type: "search", placeholder: "按文件名筛选…", style: { maxWidth: "240px" } });
  const tabs = h("div", { class: "seg" });
  const grid = h("div", { class: "pose-grid" });
  const pager = h("div", { class: "pager" });
  let timer;
  search.oninput = () => { clearTimeout(timer); timer = setTimeout(() => { st.q = search.value; st.offset = 0; load(); }, 220); };
  const drawTabs = () => tabs.replaceChildren(
    h("button", { class: st.scope === "output" ? "on" : "", onclick: () => { st.scope = "output"; st.offset = 0; drawTabs(); load(); } }, "输出作品"),
    h("button", { class: st.scope === "input" ? "on" : "", onclick: () => { st.scope = "input"; st.offset = 0; drawTabs(); load(); } }, "输入素材"),
  );
  async function load() {
    try {
      const r = await api(`/api/local-assets?scope=${st.scope}&offset=${st.offset}&limit=${st.limit}&q=${encodeURIComponent(st.q)}`);
      if (!r.items.length) {
        grid.replaceChildren(h("div", { class: "empty-note" }, "暂无匹配的本机图片"));
      } else {
        grid.replaceChildren(...r.items.map(it => {
          const el = h("button", { class: "pose-item loaded", title: it.name, onclick: () => { dlg.close(); onPick(it); } },
            h("img", { src: fileUrl(it.path, 384), alt: it.name, loading: "lazy" }),
            h("span", {}, it.name));
          return el;
        }));
      }
      const page = Math.floor(st.offset / st.limit) + 1;
      const pages = Math.max(1, Math.ceil(r.total / st.limit));
      pager.replaceChildren(
        h("button", { class: "ghost", disabled: st.offset <= 0, onclick: () => { st.offset = Math.max(0, st.offset - st.limit); load(); } }, "上一页"),
        h("span", {}, `${page} / ${pages} · 共 ${r.total}`),
        h("button", { class: "ghost", disabled: !r.has_more, onclick: () => { st.offset += st.limit; load(); } }, "下一页"),
      );
    } catch (e) {
      grid.replaceChildren(h("div", { class: "empty-note" }, `读取失败：${e.message}`));
    }
  }
  drawTabs();
  sheet(dlg, "本机图库", [
    h("div", { style: { display: "flex", gap: "10px", marginBottom: "12px", alignItems: "center" } }, tabs, h("span", { style: { flex: 1 } }), search),
    grid,
    pager,
  ]);
  load();
}

// ------------------------------------------------------------------ character editor
const COLORS = ["#e2b16a", "#ef7a6b", "#7ccf9a", "#8fb6ff", "#c39bff", "#ff9bd2", "#6fd3d3", "#d9d4cc"];
export function openCharacterEditor(existing, preset = {}) {
  const dlg = $("#charDialog");
  const ch = structuredClone(existing || { name: "", desc: "", tags: [], color: COLORS[Math.floor(Math.random() * COLORS.length)], refs: [], ...preset });
  const name = h("input", { class: "input", placeholder: "例如：林夏 / 旅人", value: ch.name });
  const desc = h("textarea", { class: "input", rows: 4, placeholder: "年龄、发型、五官、服装、标志性配饰…" });
  desc.value = ch.desc;
  const tags = h("input", { class: "input", placeholder: "标签，用空格分隔（可选）", value: (ch.tags || []).join(" ") });
  const refsBox = h("div", { class: "slots six" });
  const colorRow = h("div", { class: "chip-row" });
  const drawColors = () => colorRow.replaceChildren(...COLORS.map(c => h("button", { title: c, class: `swatch ${ch.color === c ? "on" : ""}`, onclick: () => { ch.color = c; drawColors(); },
    style: { background: c } })));
  const drawRefs = () => {
    const items = ch.refs.map((p, i) => h("div", { class: "slot filled" }, h("img", { src: fileUrl(p, 384), alt: "" }), h("span", { class: "badge" }, i === 0 ? "主图" : `图${i + 1}`),
      h("button", { class: "x", onclick: () => { ch.refs.splice(i, 1); drawRefs(); } }, "×")));
    if (ch.refs.length < 6) {
      const add = h("div", { class: "slot add", onclick: async () => addFiles(await pickFiles(true)) }, svg("plus"), h("span", {}, "设定图"), h("small", {}, "正脸 / 全身 / 三视图"));
      add.addEventListener("dragover", (e) => { e.preventDefault(); e.stopPropagation(); add.classList.add("drag"); });
      add.addEventListener("dragleave", () => add.classList.remove("drag"));
      add.addEventListener("drop", (e) => {
        e.preventDefault(); e.stopPropagation(); add.classList.remove("drag");
        const internal = e.dataTransfer?.getData("text/lumen-path");
        if (internal) { ch.refs = [...ch.refs.filter(p => p !== internal), internal].slice(0, 6); drawRefs(); return; }
        addFiles([...(e.dataTransfer?.files || [])]);
      });
      items.push(add);
    }
    refsBox.replaceChildren(...items);
  };
  async function addFiles(files) {
    for (const f of files.filter(f => f.type.startsWith("image/"))) {
      try { ch.refs.push((await uploadFile(f)).path); } catch (e) { toast(e.message, "err"); }
    }
    ch.refs = ch.refs.slice(0, 6); drawRefs();
  }
  drawColors(); drawRefs();
  const save = h("button", { class: "primary", onclick: async () => {
    ch.name = name.value.trim(); ch.desc = desc.value.trim(); ch.tags = tags.value.split(/\s+/).filter(Boolean);
    if (!ch.name) { toast("给角色起个名字", "warn"); name.focus(); return; }
    try {
      const saved = await api("/api/library/upsert", { kind: "characters", item: ch });
      state.library.characters = [saved, ...state.library.characters.filter(x => x.id !== saved.id)];
      emit("library"); dlg.close(); toast(`已保存角色「${saved.name}」`, "ok");
    } catch (e) { toast(e.message, "err"); }
  } }, "保存角色");
  const del = existing ? h("button", { class: "ghost", style: { marginRight: "auto", color: "var(--err)" }, onclick: async () => {
    if (!confirm(`删除角色「${existing.name}」？设定图文件不会被删除。`)) return;
    try {
      await api("/api/library/remove", { kind: "characters", id: existing.id });
      state.library.characters = state.library.characters.filter(x => x.id !== existing.id);
      emit("library"); dlg.close();
    } catch (e) { toast(e.message, "err"); }
  } }, "删除") : null;
  sheet(dlg, existing ? `编辑角色 · ${existing.name}` : "新建角色", h("div", { style: { display: "grid", gap: "14px" } },
    h("label", { class: "field" }, h("span", {}, "名字"), name),
    h("div", { class: "field" }, h("span", {}, "设定图（最多 6 张，第一张最重要）"), refsBox),
    h("label", { class: "field" }, h("span", {}, "外观描述", h("small", { style: { color: "var(--text-3)" } }, "会附加到提示词中")), desc,
      h("small", { style: { color: "var(--text-3)" } }, "例：二十多岁的街头摄影师，齐肩黑色短发，圆框眼镜，卡其风衣斜挎胶片相机，神情沉静")),
    h("label", { class: "field" }, h("span", {}, "标签"), tags),
    h("div", { class: "field" }, h("span", {}, "标识色"), colorRow)),
    [del, h("button", { class: "ghost", onclick: () => dlg.close() }, "取消"), save]);
  setTimeout(() => name.focus(), 30);
}

// ------------------------------------------------------------------ command palette
export function openPalette(commands) {
  const dlg = $("#paletteDialog");
  const input = h("input", { placeholder: "输入命令或模式名…" });
  const list = h("ul");
  let idx = 0, shown = [];
  const draw = () => {
    const q = input.value.trim().toLowerCase();
    shown = commands.filter(c => !q || (c.label + (c.desc || "") + (c.keys || "")).toLowerCase().includes(q));
    idx = Math.min(idx, Math.max(0, shown.length - 1));
    list.replaceChildren(...shown.map((c, i) => h("li", { class: i === idx ? "on" : "", onmouseenter: () => { idx = i; draw(); }, onclick: () => run(c) },
      c.icon ? svg(c.icon) : null, h("span", { class: "t" }, c.label), c.desc ? h("span", { class: "d" }, c.desc) : null, h("span", { class: "g" }, c.keys && c.keys.length <= 3 ? h("kbd", {}, c.keys) : (c.group || "")))));
    list.children[idx]?.scrollIntoView({ block: "nearest" });
  };
  const run = (c) => { dlg.close(); setTimeout(() => c.run(), 10); };
  input.oninput = () => { idx = 0; draw(); };
  input.onkeydown = (e) => {
    if (e.key === "ArrowDown") { idx = (idx + 1) % Math.max(1, shown.length); draw(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { idx = (idx - 1 + shown.length) % Math.max(1, shown.length); draw(); e.preventDefault(); }
    else if (e.key === "Enter" && shown[idx]) run(shown[idx]);
  };
  dlg.replaceChildren(input, list, h("div", { class: "pfoot" }, h("span", {}, h("kbd", {}, "↑↓"), " 选择"), h("span", {}, h("kbd", {}, "↵"), " 执行"), h("span", {}, h("kbd", {}, "esc"), " 关闭")));
  if (!dlg.dataset.bound) { closeOnBackdrop(dlg); dlg.dataset.bound = "1"; }
  openDialog(dlg); draw(); input.focus();
}
