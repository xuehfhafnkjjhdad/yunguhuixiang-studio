/* 云谷回响 · 产品浮层：模型徽标 + 工作目录 + 设置面板
 * 自包含、零依赖，注入任意页面即可（<script src="/assets/product-bar.js">）。
 * 数据源：GET/POST /api/config、POST /api/config/test（7860 同源）。
 */
(function () {
  if (window.__KGHX_BAR__) return;
  window.__KGHX_BAR__ = true;

  const css = `
  #kghx-bar{position:fixed;top:10px;right:14px;z-index:99998;display:flex;gap:8px;align-items:center;
    font-family:"Microsoft YaHei",sans-serif;}
  #kghx-badge{display:flex;align-items:center;gap:6px;background:rgba(15,44,77,.92);color:#fff;
    border:1px solid rgba(255,217,138,.5);border-radius:20px;padding:6px 13px;font-size:12.5px;
    cursor:pointer;box-shadow:0 4px 16px rgba(0,0,0,.25);backdrop-filter:blur(6px);}
  #kghx-badge:hover{border-color:#ffd98a;}
  #kghx-badge .ch{color:#ffd98a;font-weight:600;}
  #kghx-badge .wd{color:#a9c9e8;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  #kghx-mask{position:fixed;inset:0;background:rgba(8,20,36,.55);z-index:99999;display:none;
    align-items:center;justify-content:center;}
  #kghx-mask.on{display:flex;}
  #kghx-panel{width:520px;max-width:92vw;max-height:86vh;overflow-y:auto;background:#fff;border-radius:14px;
    box-shadow:0 24px 70px rgba(0,0,0,.45);font-family:"Microsoft YaHei",sans-serif;color:#1f2733;}
  #kghx-panel h3{margin:0;padding:16px 20px;background:linear-gradient(135deg,#0f2c4d,#1a4a7a);
    color:#fff;font-size:15px;letter-spacing:2px;border-radius:14px 14px 0 0;}
  #kghx-panel .body{padding:16px 20px 20px;}
  .k-row{margin-bottom:14px;}
  .k-row label{display:block;font-size:12.5px;color:#55637a;margin-bottom:5px;font-weight:600;}
  .k-row input[type=text],.k-row input[type=password]{width:100%;box-sizing:border-box;padding:8px 11px;
    border:1px solid #c8d6e6;border-radius:8px;font-size:13px;outline:none;font-family:inherit;}
  .k-row input:focus{border-color:#2468a8;}
  .k-ch{touch-action:manipulation;display:flex;gap:10px;}
  .k-ch label{flex:1;margin:0;border:1.5px solid #d5deea;border-radius:9px;padding:10px;cursor:pointer;
    font-size:13px;display:flex;align-items:center;gap:7px;background:#f7fafd;}
  .k-ch input{margin:0;accent-color:#1a4a7a;}
  .k-ch label.on{border-color:#b8860b;background:#fffaf0;color:#7a5200;font-weight:600;}
  .k-hint{font-size:11px;color:#9aa8b8;margin-top:4px;line-height:1.5;}
  .k-btns{display:flex;gap:9px;justify-content:flex-end;margin-top:18px;}
  .k-btn{border:none;border-radius:8px;padding:9px 18px;font-size:13px;cursor:pointer;font-family:inherit;}
  .k-btn.ghost{background:#eef3f9;color:#1a4a7a;}
  .k-btn.pri{background:#1a4a7a;color:#ffd98a;}
  .k-btn.test{background:#fff;border:1px solid #a9c0da;color:#1a4a7a;}
  .k-status{font-size:12px;margin-top:8px;min-height:16px;}
  .k-status.ok{color:#1e9e5a;} .k-status.err{color:#c0392b;}
  .k-sec{font-size:11px;color:#b8860b;letter-spacing:1px;margin:16px 0 8px;font-weight:700;
    border-bottom:1px dashed #e3e0da;padding-bottom:4px;}
  .k-eye{background:none;border:none;cursor:pointer;font-size:13px;padding:0 4px;}
  `;

  const html = `
  <div id="kghx-mask"><div id="kghx-panel" role="dialog" aria-modal="true" aria-label="模型与工作目录设置">
    <h3>设置 · 云谷回响</h3>
    <div class="body">
      <div class="k-sec">工作目录（成片 / 台本 / 质检报告输出到这里）</div>
      <div class="k-row">
        <label>工作目录路径</label>
        <input type="text" id="k-wd" placeholder="例如 D:\\PodcastWorkspace">
        <div class="k-hint" id="k-wd-hint">保存后自动创建；每期节目一个子文件夹。</div>
      </div>

      <div class="k-sec">模型通道</div>
      <div class="k-row k-ch">
        <label id="k-ch-local"><input type="radio" name="k-ch" value="local">本地模型（零 API 费）</label>
        <label id="k-ch-cloud"><input type="radio" name="k-ch" value="cloud">云端 API</label>
      </div>

      <div id="k-local-box" style="display:none">
        <div class="k-row">
          <label>本地模型目录</label>
          <input type="text" id="k-lmdir" placeholder="Qwen2.5 模型目录">
          <div class="k-hint">需为 transformers 格式（含 config.json）。</div>
        </div>
      </div>

      <div id="k-cloud-box" style="display:none">
        <div class="k-row">
          <label>API 地址（OpenAI 兼容）</label>
          <input type="text" id="k-base" placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1">
        </div>
        <div class="k-row">
          <label>模型名</label>
          <input type="text" id="k-model" placeholder="qwen-plus / deepseek-chat / gpt-4o-mini">
        </div>
        <div class="k-row">
          <label>API Key</label>
          <div style="display:flex;align-items:center;gap:6px;">
            <input type="password" id="k-key" placeholder="填写你的密钥（本地保存，界面打码）">
            <button class="k-eye" id="k-eye" type="button" title="显示/隐藏">👁</button>
          </div>
          <div class="k-hint" id="k-key-hint"></div>
        </div>
      </div>

      <div class="k-sec">🔍 主题资料检索（做某个主题时联网搜资料）</div>
      <div class="k-row">
        <label>搜索源</label>
        <select id="k-search-prov" style="width:100%;padding:8px 11px;border:1px solid #c8d6e6;border-radius:8px;font-size:13px;font-family:inherit;">
          <option value="none">不检索（仅用模型自身知识）</option>
          <option value="bocha">博查 Web Search（国内推荐）</option>
          <option value="bing">Bing Web Search</option>
        </select>
      </div>
      <div class="k-row" id="k-search-box" style="display:none">
        <label>搜索 API Key</label>
        <div style="display:flex;align-items:center;gap:6px;">
          <input type="password" id="k-search-key" placeholder="填写搜索服务密钥（本地保存，界面打码）">
          <button class="k-eye" id="k-search-eye" type="button" title="显示/隐藏">👁</button>
        </div>
        <div class="k-hint" id="k-search-key-hint">配置后，输入主题时会先联网检索该主题资料再选题写稿。</div>
      </div>

      <div class="k-status" id="k-status"></div>
      <div class="k-btns">
        <button class="k-btn test" id="k-test" type="button">测试连接</button>
        <button class="k-btn ghost" id="k-cancel" type="button">取消</button>
        <button class="k-btn pri" id="k-save" type="button">保存</button>
      </div>
    </div>
  </div></div>`;

  function inject() {
    const st = document.createElement('style');
    st.textContent = css;
    document.head.appendChild(st);
    const bar = document.createElement('div');
    bar.id = 'kghx-bar';
    bar.innerHTML = `<button type="button" aria-label="模型与工作目录设置" id="kghx-badge"><span class="ch">读取中</span>
      <span class="wd" id="kghx-wd"></span></button>`;
    (document.getElementById('pxSettings') || document.body).appendChild(bar);
    const wrap = document.createElement('div');
    wrap.innerHTML = html;
    document.body.appendChild(wrap.firstElementChild);
    bind();
    refresh();
  }

  let cache = {};
  async function refresh() {
    try {
      cache = await (await fetch('/api/config')).json();
      const b = document.querySelector('#kghx-badge .ch');
      if (b) b.textContent = cache.channel_label || '未配置模型';
      const wd = document.getElementById('kghx-wd');
      if (wd) wd.textContent = (cache.workspace_dir || '');
      document.getElementById('kghx-badge').title = cache.workspace_dir || '设置工作目录';
    } catch (e) {
      document.querySelector('#kghx-badge .ch').textContent = '连接失败';
    }
  }

  function fill() {
    document.getElementById('k-wd').value = cache.workspace_dir || '';
    document.getElementById('k-lmdir').value = cache.local_model_dir || '';
    document.getElementById('k-base').value = cache.cloud_base_url || '';
    document.getElementById('k-model').value = cache.cloud_model || '';
    const keyEl = document.getElementById('k-key');
    keyEl.value = cache.cloud_api_key_set ? (cache.cloud_api_key || '') : '';
    keyEl.dataset.masked = cache.cloud_api_key_set ? '1' : '';
    document.getElementById('k-key-hint').textContent = cache.cloud_api_key_set
      ? '已保存密钥（显示为打码）。不改动则保持原密钥。' : '尚未填写密钥。';
    const ch = cache.llm_channel === 'cloud' ? 'cloud' : 'local';
    document.querySelector(`input[name=k-ch][value=${ch}]`).checked = true;
    toggleCh();
    const prov = cache.search_provider || 'none';
    document.getElementById('k-search-prov').value = prov;
    const skEl = document.getElementById('k-search-key');
    skEl.value = cache.search_api_key_set ? (cache.search_api_key || '') : '';
    skEl.dataset.masked = cache.search_api_key_set ? '1' : '';
    document.getElementById('k-search-key-hint').textContent =
      cache.search_api_key_set ? '已保存搜索密钥（显示为打码）。不改动则保持原密钥。'
        : '配置后，输入主题时会先联网检索该主题资料再选题写稿。';
    toggleSearch();
  }
  function toggleSearch() {
    const v = document.getElementById('k-search-prov').value;
    document.getElementById('k-search-box').style.display =
      v === 'none' ? 'none' : '';
  }
  function toggleCh() {
    const v = document.querySelector('input[name=k-ch]:checked').value;
    document.getElementById('k-ch-local').classList.toggle('on', v === 'local');
    document.getElementById('k-ch-cloud').classList.toggle('on', v === 'cloud');
    document.getElementById('k-local-box').style.display = v === 'local' ? '' : 'none';
    document.getElementById('k-cloud-box').style.display = v === 'cloud' ? '' : 'none';
  }
  function payload() {
    const v = document.querySelector('input[name=k-ch]:checked').value;
    const p = {
      workspace_dir: document.getElementById('k-wd').value.trim(),
      llm_channel: v,
      local_model_dir: document.getElementById('k-lmdir').value.trim(),
      cloud_base_url: document.getElementById('k-base').value.trim(),
      cloud_model: document.getElementById('k-model').value.trim(),
    };
    const k = document.getElementById('k-key');
    if (!(k.dataset.masked && k.value.includes('*'))) p.cloud_api_key = k.value;
    p.search_provider = document.getElementById('k-search-prov').value;
    const sk = document.getElementById('k-search-key');
    if (!(sk.dataset.masked && sk.value.includes('*'))) p.search_api_key = sk.value;
    return p;
  }
  function status(msg, cls) {
    const s = document.getElementById('k-status');
    s.textContent = msg; s.className = 'k-status ' + (cls || '');
  }

  function bind() {
    const mask = document.getElementById('kghx-mask');
    const badge = document.getElementById('kghx-badge');
    function closePanel() {
      mask.classList.remove('on');
      badge.focus({preventScroll:true});
    }
    mask.onkeydown = e => {
      if (e.key === 'Escape') { e.preventDefault(); closePanel(); }
      if (e.key !== 'Tab') return;
      const fields = [...mask.querySelectorAll('input,button')].filter(el => !el.disabled && el.offsetWidth);
      const first = fields[0], last = fields.at(-1);
      if (e.shiftKey && e.target === first) { e.preventDefault(); last.focus(); }
      if (!e.shiftKey && e.target === last) { e.preventDefault(); first.focus(); }
    };
    badge.onclick = async () => {
      await refresh(); fill();
      mask.classList.add('on');
      document.getElementById('k-wd').focus();
    };
    document.getElementById('k-cancel').onclick = closePanel;
    document.getElementById('kghx-mask').onclick = (e) => {
      if (e.target.id === 'kghx-mask')
        closePanel();
    };
    document.querySelectorAll('input[name=k-ch]').forEach(r =>
      r.onchange = toggleCh);
    document.getElementById('k-eye').onclick = () => {
      const k = document.getElementById('k-key');
      k.type = k.type === 'password' ? 'text' : 'password';
    };
    document.getElementById('k-search-prov').onchange = toggleSearch;
    document.getElementById('k-search-eye').onclick = () => {
      const k = document.getElementById('k-search-key');
      k.type = k.type === 'password' ? 'text' : 'password';
    };
    document.getElementById('k-test').onclick = async () => {
      status('测试中…', '');
      const p = payload();
      const r = await (await fetch('/api/config/test', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          channel: p.llm_channel, cloud_base_url: p.cloud_base_url,
          cloud_model: p.cloud_model, api_key: p.cloud_api_key
        })
      })).json();
      status(r.detail || '', r.ok ? 'ok' : 'err');
    };
    document.getElementById('k-save').onclick = async () => {
      status('保存中…', '');
      const r = await (await fetch('/api/config', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload())
      })).json();
      if (r.ok) {
        cache = r; status('已保存 ✓', 'ok');
        document.querySelector('#kghx-badge .ch').textContent = r.channel_label || '';
        document.getElementById('kghx-wd').textContent = (r.workspace_dir || '');
        badge.title = r.workspace_dir || '设置工作目录';
        setTimeout(closePanel, 700);
      } else status('保存失败', 'err');
    };
  }

  if (document.readyState === 'loading')
    document.addEventListener('DOMContentLoaded', inject);
  else inject();
})();