/* Shared station bar. Icon paths from pixelarticons, see pixelarticons.LICENSE.txt. */
(() => {
  const app = location.pathname === "/";
  const current = location.pathname;
  const bar = document.createElement("nav");
  bar.className = "px-nav";
  bar.setAttribute("aria-label", "工作台导航");
  const links = [
    ["/", "创作台", "dashboard"], ["/longform", "长篇台本", "folder"],
    ["/#presets", "音色库", "music"], ["/portal", "工作台门户", "dashboard"],
    ["/console", "流水线主控台", "sliders"], ["/chat", "对话控制台", "headphone"],
    ["/sfxbench", "音频处理台", "music"], ["/#model", "模型管理", "sliders"],
    ["/guide", "长篇指南", "script-text"], ["/#guide", "使用指南", "info-box"]
  ];
  function link([url, title, icon]) {
    return '<a href="' + url + '"><i data-icon="' + icon + '"></i>' + title + '</a>';
  }
  const settings = ["/console","/chat","/portal"].includes(current);
  let extra = settings ? '<div id="pxSettings"></div>' : "";
  if (app) extra = '<button id="pxNew" class="px-key"><i data-icon="plus"></i>新建播客</button>';
  bar.innerHTML = `<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs><symbol id="px-chevron-down" viewBox="0 0 24 24"><path d="M7 8H5v2h2v2h2v2h2v2h2v-2h2v-2h2v-2h2V8h-2v2h-2v2h-2v2h-2v-2H9v-2H7V8z" fill="currentColor"/></symbol>
<symbol id="px-close" viewBox="0 0 24 24"><path d="M5 5h2v2H5V5zm4 4H7V7h2v2zm2 2H9V9h2v2zm2 0h-2v2H9v2H7v2H5v2h2v-2h2v-2h2v-2h2v2h2v2h2v2h2v-2h-2v-2h-2v-2h-2v-2zm2-2v2h-2V9h2zm2-2v2h-2V7h2zm0 0V5h2v2h-2z" fill="currentColor"/></symbol>
<symbol id="px-collapse" viewBox="0 0 24 24"><path d="M17 3h-2v2h-2v2h-2V5H9V3H7v2h2v2h2v2h2V7h2V5h2V3zM4 13h16v-2H4v2zm9 4h-2v-2h2v2zm2 2h-2v-2h2v2zm0 0h2v2h-2v-2zm-6 0h2v-2H9v2zm0 0H7v2h2v-2z" fill="currentColor"/></symbol>
<symbol id="px-dashboard" viewBox="0 0 24 24"><path d="M3 3h8v10H3V3zm2 2v6h4V5H5zm8-2h8v6h-8V3zm2 2v2h4V5h-4zm-2 6h8v10h-8V11zm2 2v6h4v-6h-4zM3 15h8v6H3v-6zm2 2v2h4v-2H5z" fill="currentColor"/></symbol>
<symbol id="px-download" viewBox="0 0 24 24"><path d="M13 17V3h-2v10H9v-2H7v2h2v2h2v2h2zm8 2v-4h-2v4H5v-4H3v6h18v-2zm-8-6v2h2v-2h2v-2h-2v2h-2z" fill="currentColor"/></symbol>
<symbol id="px-expand" viewBox="0 0 24 24"><path d="M11 5h2v2h2v2h2V7h-2V5h-2V3h-2v2zM9 7V5h2v2H9zm0 0v2H7V7h2zm-5 6h16v-2H4v2zm9 6h-2v-2H9v-2H7v2h2v2h2v2h2v-2zm2-2h-2v2h2v-2zm0 0h2v-2h-2v2z" fill="currentColor"/></symbol>
<symbol id="px-folder" viewBox="0 0 24 24"><path d="M4 4h8v2h10v14H2V4h2zm16 4H10V6H4v12h16V8z" fill="currentColor"/></symbol>
<symbol id="px-headphone" viewBox="0 0 24 24"><path d="M19 4H5v2H3v14h7v-8H5V6h14v6h-5v8h7V6h-2V4zm-3 10h3v4h-3v-4zm-8 0v4H5v-4h3z" fill="currentColor"/></symbol>
<symbol id="px-info-box" viewBox="0 0 24 24"><path d="M3 3h2v18H3V3zm16 0H5v2h14v14H5v2h16V3h-2zm-8 6h2V7h-2v2zm2 8h-2v-6h2v6z" fill="currentColor"/></symbol>
<symbol id="px-music" viewBox="0 0 24 24"><path d="M8 4h12v16h-8v-8h6V8h-8v12H2v-8h6V4zm0 10H4v4h4v-4zm10 0h-4v4h4v-4z" fill="currentColor"/></symbol>
<symbol id="px-next" viewBox="0 0 24 24"><path d="M6 4h2v2h2v2h2v2h2v4h-2v2h-2v2H8v2H6V4zm12 0h-2v16h2V4z" fill="currentColor"/></symbol>
<symbol id="px-pause" viewBox="0 0 24 24"><path d="M10 4H5v16h5V4zm9 0h-5v16h5V4z" fill="currentColor"/></symbol>
<symbol id="px-play" viewBox="0 0 24 24"><path d="M10 20H8V4h2v2h2v3h2v2h2v2h-2v2h-2v3h-2v2z" fill="currentColor"/></symbol>
<symbol id="px-plus" viewBox="0 0 24 24"><path d="M11 4h2v7h7v2h-7v7h-2v-7H4v-2h7V4z" fill="currentColor"/></symbol>
<symbol id="px-prev" viewBox="0 0 24 24"><path d="M6 4h2v16H6V4zm12 0h-2v2h-2v3h-2v2h-2v2h2v3h2v2h2v2h2V4z" fill="currentColor"/></symbol>
<symbol id="px-reload" viewBox="0 0 24 24"><path d="M16 2h-2v2h2v2H4v2H2v5h2V8h12v2h-2v2h2v-2h2V8h2V6h-2V4h-2V2zM6 20h2v2h2v-2H8v-2h12v-2h2v-5h-2v5H8v-2h2v-2H8v2H6v2H4v2h2v2z" fill="currentColor"/></symbol>
<symbol id="px-script-text" viewBox="0 0 24 24"><path d="M6 3h14v2h2v6h-2v8h-2V5H6V3zm8 14v-2H6V5H4v10H2v4h2v2h14v-2h-2v-2h-2zm0 0v2H4v-2h10zM8 7h8v2H8V7zm8 4H8v2h8v-2z" fill="currentColor"/></symbol>
<symbol id="px-sliders" viewBox="0 0 24 24"><path d="M17 4h2v10h-2V4zm0 12h-2v2h2v2h2v-2h2v-2h-4zm-4-6h-2v10h2V10zm-8 2H3v2h2v6h2v-6h2v-2H5zm8-8h-2v2H9v2h6V6h-2V4zM5 4h2v6H5V4z" fill="currentColor"/></symbol>
<symbol id="px-upload" viewBox="0 0 24 24"><path d="M11 5V3h2v2h2v2h2v2h-2V7h-2v10h-2V7H9v2H7V7h2V5h2zM3 15v6h18v-6h-2v4H5v-4H3z" fill="currentColor"/></symbol>
<symbol id="px-volume-3" viewBox="0 0 24 24"><path d="M11 2H9v2H7v2H5v2H1v8h4v2h2v2h2v2h2V2zM7 18v-2H5v-2H3v-4h2V8h2V6h2v12H7zm6-8h2v4h-2v-4zm8-6h-2V2h-6v2h6v2h2v12h-2v2h-6v2h6v-2h2v-2h2V6h-2V4zm-2 4h-2V6h-4v2h4v8h-4v2h4v-2h2V8z" fill="currentColor"/></symbol>
<symbol id="px-volume-x" viewBox="0 0 24 24"><path d="M13 2h-2v2H9v2H7v2H3v8h4v2h2v2h2v2h2V2zM9 18v-2H7v-2H5v-4h2V8h2V6h2v12H9zm10-6.777h-2v-2h-2v2h2v2h-2v2h2v-2h2v2h2v-2h-2v-2zm0 0h2v-2h-2v2z" fill="currentColor"/></symbol><symbol id="px-clock" viewBox="0 0 24 24"><path d="M19 3H5v2H3v14h2v2h14v-2h2V5h-2V3zm0 2v14H5V5h14zm-8 2h2v6h4v2h-6V7z" fill="currentColor"/></symbol><symbol id="px-speed-medium" viewBox="0 0 24 24"><path d="M13 5h-2v8h-1v4h4v-4h-1V5zM9 7H5v2H3v2H1v6h2v2h2v-2H3v-6h2V9h4V7zm12 4h2v6h-2v-6zm-2-2h2v2h-2V9zm0 0h-4V7h4v2zm2 8v2h-2v-2h2z" fill="currentColor"/></symbol></defs></svg>
    <div class="px-inner">
      <a class="px-logo" href="/portal" title="打开工作台门户"><i class="px-meter" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></i>云谷回响</a>
      <div class="px-links">${links.slice(0,3).map(link).join("")}</div>
      <details id="pxMenu">
        <summary>更多工具<i data-icon="chevron-down"></i></summary>
        <div>${links.map(link).join("")}</div>
      </details>
      <div class="px-help">${link(links.at(-1))}</div>
      ${extra}
    </div>`;
  document.body.prepend(bar);
  const menu = bar.querySelector("details");
  const mark = () => {
    const here = app ? ({gen:"/",presets:"/#presets",model:"/#model",guide:"/#guide"}[document.body.dataset.view] || "/") : current;
    const label = links.find(([url]) => url === here)?.[1];
    const primary = ["/","/longform","/#presets","/#guide"].includes(here);
    menu.querySelector("summary").firstChild.textContent = primary ? "更多工具" : label || "多轨时间轴";
    menu.classList.toggle("px-current", !primary);
    for (const a of bar.querySelectorAll("a:not(.px-logo)")) {
      if (a.getAttribute("href") === here) a.setAttribute("aria-current","page");
      else a.removeAttribute("aria-current");
    }
  };
  mark();
  if (app) new MutationObserver(mark).observe(document.body, {attributes:true, attributeFilter:["data-view"]});
  bar.addEventListener("click", e => {
    const a = e.target.closest("a");
    if (!a) return;
    menu.open = false;
    if (app && typeof switchPage === "function" && a.pathname === "/" && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      const page = a.hash.slice(1) || "gen";
      switchPage(page).then(() => { if (document.body.dataset.view === page) window.scrollTo(0,0); });
    }
  });
  document.addEventListener("click", e => { if (!menu.contains(e.target)) menu.open = false; });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
  });
  document.addEventListener("DOMContentLoaded", () => {
    for (const el of document.querySelectorAll("i[data-icon]")) {
      el.setAttribute("aria-hidden", "true");
      el.innerHTML = '<svg viewBox="0 0 24 24"><use href="#px-' + el.dataset.icon + '"/></svg>';
    }
  });
})();
