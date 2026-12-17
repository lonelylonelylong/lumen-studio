// Lumen Studio — app shell: boot, server events, navigation, shortcuts, drag & paste.
import { state, api, $, $$, on, emit, toast, uploadFile, MODE_ORDER, comp, recordHistory, presets, saveComposer } from "./js/core.js";
import { renderRail, renderComposer, setMode, generate, addRefs, filesFromDrop, applyInspiration } from "./js/composer.js";
import { renderStage, renderQueue, toggleQueue, onJob, select } from "./js/stage.js";
import { initGallery, reload as reloadGallery, renderCharacters } from "./js/gallery.js";
import { openPalette, openCharacterEditor, openLocalAssetsDialog } from "./js/dialogs.js";

async function boot() {
  const s = await api("/api/state");
  state.modes = s.modes;
  state.library = s.library;
  state.outputDir = s.output_dir;
  setEngine(s.engine);
  for (const j of s.jobs) state.jobs.set(j.id, j);
  const running = s.jobs.find(j => j.status === "running");
  if (running) state.live = { id: running.id, src: null, value: 0, max: 1, started: running.started * 1000 };
  if (!state.modes[state.mode]) state.mode = "create";
  if (!state.engine.online && state.engine.grok?.configured && !localStorage.getItem("lumen.composer")) {
    comp("create").engine = "grok";
  }
  const g = await api("/api/gallery?limit=40");
  state.strip = g.items;
  state.selected = g.items[0] || null;

  renderRail(); renderComposer(); renderStage(); renderQueue(); renderCharacters(); initGallery();
  if (localStorage.getItem("lumen.queue") === "1" || running) toggleQueue(true);
  connectEvents();
  bindShell();
  if ("Notification" in window && Notification.permission === "default") {
    document.addEventListener("click", () => Notification.requestPermission(), { once: true });
  }
}

// ------------------------------------------------------------------ engine status
function setEngine(e) {
  Object.assign(state.engine, e);
  if (e.online) state.engine.starting = false;
  const pill = $("#engineBtn");
  pill.classList.remove("online", "offline", "starting");
  const grokReady = !!state.engine.grok?.configured;
  if (state.engine.online) {
    pill.classList.add("online");
    $("#engineText").textContent = grokReady ? "ComfyUI + Grok" : "引擎就绪";
    pill.title = "本地 ComfyUI 运行中（点击可中断当前采样）";
  } else if (state.engine.starting) {
    pill.classList.add("starting");
    $("#engineText").textContent = "引擎启动中…";
  } else if (grokReady) {
    pill.classList.add("online");
    $("#engineText").textContent = "Grok 云端就绪";
    pill.title = `xAI Grok Imagine (${state.engine.grok.model}) 已就绪；本地 ComfyUI 未运行`;
  } else {
    pill.classList.add("offline");
    $("#engineText").textContent = "引擎未连接";
    pill.title = "本地 ComfyUI 未运行且未配置 XAI_API_KEY";
  }
  emit("engine", state.engine);
}

async function startEngine() {
  if (state.engine.online) return;
  try {
    await api("/api/engine/start", {});
    state.engine.starting = true; setEngine({});
    toast("正在启动本地引擎，首次加载模型约需 30–90 秒", "info");
    const t0 = Date.now();
    const poll = setInterval(async () => {
      const s = await api("/api/state").catch(() => null);
      if (s?.engine.online) { clearInterval(poll); setEngine(s.engine); toast("引擎已就绪", "ok"); }
      else if (Date.now() - t0 > 180000) { clearInterval(poll); state.engine.starting = false; setEngine({ online: false }); toast("引擎启动超时，请检查 ComfyUI 日志（LUMEN_LOGS/comfyui.log）", "err"); }
    }, 3000);
  } catch (e) { toast(e.message, "err"); }
}

// ------------------------------------------------------------------ SSE
function connectEvents() {
  const es = new EventSource("/api/events");
  let sseErrTimer;
  es.addEventListener("job", (e) => onJob(JSON.parse(e.data)));
  es.addEventListener("history", (e) => recordHistory(JSON.parse(e.data)));
  for (const k of ["progress", "preview", "stage", "image", "image_update", "image_removed"]) es.addEventListener(k, (e) => emit(k, JSON.parse(e.data)));
  es.addEventListener("engine", (e) => { const d = JSON.parse(e.data); if (d.online !== state.engine.online) setEngine({ online: d.online }); });
  es.addEventListener("jobs_reset", async () => {
    try { const s = await api("/api/state"); state.jobs.clear(); s.jobs.forEach(j => state.jobs.set(j.id, j)); renderQueue(); } catch { /* ignore */ }
  });
  es.onopen = () => { clearTimeout(sseErrTimer); api("/api/state").then(s => setEngine(s.engine)).catch(() => {}); };
  es.onerror = () => {
    clearTimeout(sseErrTimer);
    sseErrTimer = setTimeout(() => {
      api("/api/state").then(s => setEngine(s.engine)).catch(() => setEngine({ online: false }));
    }, 2500);
  };
  setInterval(() => api("/api/state").then(s => { if (s.engine.online !== state.engine.online || s.engine.grok?.configured !== state.engine.grok?.configured) setEngine(s.engine); }).catch(() => {}), 15000);
}

// ------------------------------------------------------------------ navigation
function setView(v) {
  state.view = v;
  $$(".views button").forEach(b => b.classList.toggle("active", b.dataset.view === v));
  $$(".view").forEach(el => el.classList.toggle("active", el.id === `view-${v}`));
  if (v === "gallery") reloadGallery();
  if (v === "characters") renderCharacters();
  if (v === "studio") renderComposer();
}
on("view", setView);

function bindShell() {
  $$(".views button").forEach(b => b.addEventListener("click", () => setView(b.dataset.view)));
  $("#queueToggle").addEventListener("click", () => toggleQueue());
  $("#engineBtn").addEventListener("click", () => state.engine.online ? confirmInterrupt() : startEngine());
  $("#paletteBtn").addEventListener("click", palette);
  $("#newCharacter").addEventListener("click", () => openCharacterEditor());

  document.addEventListener("keydown", (e) => {
    const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName) || document.activeElement?.isContentEditable;
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { e.preventDefault(); if (state.view !== "studio") setView("studio"); generate(); return; }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); palette(); return; }
    if (typing || e.metaKey || e.ctrlKey || e.altKey || document.querySelector("dialog[open]")) return;
    const modes = MODE_ORDER.filter(m => m !== "|");
    if (/^[1-9]$/.test(e.key) && state.view === "studio") { setMode(modes[Number(e.key) - 1]); return; }
    if (e.key === "g") setView("gallery");
    else if (e.key === "s") setView("studio");
    else if (e.key === "c") setView("characters");
    else if (e.key === "q") toggleQueue();
    else if (state.view === "studio" && (e.key === "ArrowLeft" || e.key === "ArrowRight") && state.strip.length) {
      const i = state.strip.findIndex(x => x.path === state.selected?.path);
      const n = state.strip[i + (e.key === "ArrowRight" ? 1 : -1)];
      if (n) select(n, true);
    }
  });

  // global drag & drop
  let depth = 0;
  const overlay = $("#dropOverlay");
  window.addEventListener("dragenter", (e) => { if ([...e.dataTransfer.types].includes("Files")) { depth++; overlay.hidden = false; } });
  window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) overlay.hidden = true; });
  window.addEventListener("dragover", (e) => e.preventDefault());
  const hideDrop = () => { depth = 0; overlay.hidden = true; };
  window.addEventListener("dragend", hideDrop);
  window.addEventListener("blur", hideDrop);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideDrop(); });
  window.addEventListener("drop", async (e) => {
    e.preventDefault(); depth = 0; overlay.hidden = true;
    const internal = e.dataTransfer.getData("text/lumen-path");
    if (internal) { setView("studio"); addRefs([internal]); return; }
    const files = filesFromDrop(e);
    if (!files.length) return;
    await ingest(files);
  });
  // paste images
  document.addEventListener("paste", async (e) => {
    const files = [...(e.clipboardData?.files || [])].filter(f => f.type.startsWith("image/"));
    if (!files.length) return;
    e.preventDefault();
    await ingest(files);
  });
}

async function ingest(files) {
  if (state.view !== "studio") setView("studio");
  const paths = [];
  for (const f of files) { try { paths.push((await uploadFile(f)).path); } catch (err) { toast(err.message, "err"); } }
  if (paths.length) { addRefs(paths); toast(`已加入 ${paths.length} 张图片`, "ok"); }
}

async function confirmInterrupt() {
  const running = [...state.jobs.values()].find(j => j.status === "running");
  if (!running) { toast("引擎运行正常，当前空闲", "ok"); return; }
  if (confirm("中断当前正在执行的任务？")) api("/api/jobs/cancel", { id: running.id }).catch(e => toast(e.message, "err"));
}

function palette() {
  const cmds = [
    ...MODE_ORDER.filter(m => m !== "|").map((m, i) => ({
      label: `${state.modes[m]?.label}模式`, desc: state.modes[m]?.desc, icon: m,
      ...(i < 9 ? { keys: String(i + 1) } : { group: "模式" }),
      run: () => { setView("studio"); setMode(m); },
    })),
    { label: "生成", icon: "play", keys: "⌘↵", run: generate },
    { label: "随机灵感", icon: "dice", group: "创作", run: () => { setView("studio"); applyInspiration(presets.inspirations[Math.floor(Math.random() * presets.inspirations.length)]); } },
    { label: "从本机图库选图", icon: "image", group: "素材", run: () => { setView("studio"); openLocalAssetsDialog((it) => { addRefs([it.path]); toast(`已加入 ${it.name}`, "ok"); }); } },
    { label: "工作室", icon: "create", keys: "S", run: () => setView("studio") },
    { label: "画廊", icon: "gallery", keys: "G", run: () => setView("gallery") },
    { label: "角色库", icon: "character", keys: "C", run: () => setView("characters") },
    { label: "新建角色", icon: "plus", group: "角色", run: () => { setView("characters"); openCharacterEditor(); } },
    { label: "显示 / 隐藏任务队列", icon: "clock", keys: "Q", run: () => toggleQueue() },
    { label: "清除已完成任务", icon: "trash", group: "队列", run: () => api("/api/jobs/clear", {}).catch(e => toast(e.message, "err")) },
    { label: "启动本地引擎", icon: "power", group: "引擎", run: startEngine },
    { label: "打开输出文件夹", icon: "folder", group: "文件", run: () => api("/api/open-output", {}).catch(e => toast(e.message, "err")) },
  ];
  openPalette(cmds);
}

boot().catch((e) => {
  document.body.innerHTML = `<div style="display:grid;place-items:center;height:100vh;color:#ccc;font:14px -apple-system"><div style="text-align:center"><h2 style="font-family:Songti SC">画坊没能启动</h2><p>${e.message}</p><button onclick="location.reload()" style="padding:8px 16px;border-radius:8px;background:#e2b16a;color:#1a1206">重试</button></div></div>`;
});
