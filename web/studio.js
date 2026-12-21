/* The transport shares the editor's audio element, decoded source and download format. */
document.addEventListener("DOMContentLoaded", () => {
  const el = id => document.getElementById(id);
  const deck = document.querySelector(".px-deck");
  const audio = el("player");
  const seek = el("pxSeek");
  const ctx = el("pxSignal").getContext("2d");
  const stamp = seconds => [Math.floor(seconds / 60), Math.floor(seconds % 60)]
    .map(n => String(n).padStart(2, "0")).join(":");
  let duration = 0, peaks = [];
  const cover = el("pxCover");
  const idleCover = cover.src;
  function paint() {
    const t = duration ? Math.min(audio.currentTime, duration) : 0;
    const pos = duration ? Math.round(t / duration * 600) : 0;
    seek.value = t;
    el("pxNow").textContent = stamp(t);
    ctx.clearRect(0, 0, 600, 48);
    for (let i = 0; i < 100; i++) {
      ctx.fillStyle = !duration ? "#425f98" : i*6 < pos ? "#6affd4" : "#7e9cdb";
      const h = peaks[i] || 1;
      ctx.fillRect(i*6,24-h,4,h*2);
    }
    if (duration) {
      ctx.fillStyle = "#ffd749";
      ctx.fillRect(pos,0,4,48);
    }
  }
  function icon(id, name, label) {
    const b = el(id);
    b.setAttribute("aria-label", label);
    b.querySelector("use").setAttribute("href","#px-"+name);
  }
  function refresh() {
    const busy = el("genBtn").disabled;
    const ready = duration > 0 && !busy;
    for (const b of deck.querySelectorAll("button,input")) b.disabled = !ready;
    el("pxDownload").disabled = !ready || el("dlSrcBtn").disabled;
    el("pxDownload").title = ready ? el("dlSrcBtn").title : "生成完成后可下载";
    el("pxNew").disabled = busy;
    let status = audio.paused ? "源音频" : "正在播放";
    if (!ready) status = busy ? "正在生成…" : "等待生成";
    if (el("pxState").textContent !== status) el("pxState").textContent = status;
    el("pxFile").textContent = ready ? el("dlSrcName").textContent || "源音频" : "播客预览";
    el("pxFile").title = el("pxFile").textContent;
    icon("pxPlay", audio.paused ? "play" : "pause", audio.paused ? "播放" : "暂停");
    icon("pxMute", audio.muted ? "volume-x" : "volume-3", audio.muted ? "取消静音" : "静音");
  }
  function source(buffer) {
    duration = buffer?.duration || 0;
    peaks = [];
    if (buffer) {
      const pcm = buffer.getChannelData(0);
      const step = Math.max(1,Math.floor(pcm.length / 50000));
      for (let i = 0; i < 100; i++) {
        let peak = 0;
        for (let j = Math.floor(i*pcm.length/100); j < (i+1)*pcm.length/100; j+=step)
          peak = Math.max(peak,Math.abs(pcm[j]));
        peaks.push(Math.max(2, Math.round(Math.min(1,Math.sqrt(peak))*24)));
      }
    }
    cover.src = buffer ? cover.dataset.cover : idleCover;
    seek.max = duration || 1;
    el("pxEnd").textContent = stamp(duration);
    paint();
    refresh();
  }
  audio.addEventListener("sourcechanging", () => source(null));
  audio.addEventListener("sourceready", e => source(e.detail.buffer));
  audio.addEventListener("timeupdate", paint);
  for (const event of ["play","pause","ended","volumechange"]) audio.addEventListener(event, refresh);
  const state = new MutationObserver(refresh);
  for (const id of ["genBtn","dlSrcBtn"]) state.observe(el(id), {attributes:true,attributeFilter:["disabled","title"]});
  el("pxPlay").onclick = () => el("bigPlay").click();
  el("pxMute").onclick = () => { audio.muted = !audio.muted; };
  el("pxDownload").onclick = () => el("dlSrcBtn").click();
  el("pxPrev").onclick = () => { audio.currentTime = Math.max(0, audio.currentTime-10); };
  el("pxNext").onclick = () => { audio.currentTime = Math.min(duration, audio.currentTime+10); };
  seek.oninput = () => { audio.currentTime = Number(seek.value); paint(); };
  source(null);

  const text = el("text");
  const title = el("pxTitle");
  title.addEventListener("input", scheduleDraftSave);
  el("pxNew").onclick = async () => {
    await switchPage("gen");
    if (document.body.dataset.view !== "gen") return;
    if ((title.value || text.value) && !await uiConfirm({
      title: "新建播客", body: "新文稿会替换当前本地草稿。保留音色、参数和已有音频。", okText: "新建"
    })) return;
    title.value = text.value = "";
    clearTextImportNote();
    clearActionError();
    el("errBox").classList.remove("on");
    el("errBox").textContent = "";
    text.dispatchEvent(new Event("input", {bubbles:true}));
    window.scrollTo(0,0);
    title.focus();
  };
  el("pxReset").onclick = () => el("resetParams").click();
  // Keyboard generation should leave the writing view so feedback is visible.
  el("genBtn").addEventListener("click", () => {
    if (document.body.classList.contains("px-writing")) el("pxExpand").click();
  }, {capture:true});
  el("spkDrop").addEventListener("keydown", e => {
    if (e.target === el("spkDrop") && ["Enter"," "].includes(e.key)) {
      e.preventDefault();
      el("spkFile").click();
    }
  });
  el("pxExpand").onclick = () => {
    const maximized = document.body.classList.toggle("px-writing");
    for (const node of document.querySelectorAll(".px-nav,.px-sound,.px-deck,#resultCard,.px-more,.station-status")) {
      node.inert = maximized;
    }
    el("pxExpand").setAttribute("aria-pressed",String(maximized));
    icon("pxExpand",maximized ? "collapse" : "expand",maximized ? "收起文稿" : "展开文稿");
    text.focus({preventScroll:true});
  };
  document.addEventListener("keydown", e => {
    if (document.querySelector(".modal-mask:not([hidden])")) return;
    if (e.key === "Escape" && document.body.classList.contains("px-writing")) el("pxExpand").click();
  });
  new MutationObserver(() => {
    if (document.body.dataset.view !== "gen" && document.body.classList.contains("px-writing")) el("pxExpand").click();
  }).observe(document.body, {attributes:true, attributeFilter:["data-view"]});
  for (const b of document.querySelectorAll(".ops [data-target]")) {
    b.onclick = () => {
      if (document.body.classList.contains("px-writing")) el("pxExpand").click();
      const target = el(b.dataset.target);
      if (target.id === "libBox") { libSetFolded(false); switchLib("presets"); }
      else target.open = true;
      target.scrollIntoView({block:"center"});
      target.querySelector("summary,input[type=text]")?.focus({preventScroll:true});
    };
  }
});
