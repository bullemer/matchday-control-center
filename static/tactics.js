(() => {
  const byId = name => document.getElementById('tactics-' + name);
  const panel = document.getElementById('tactics');
  const board = panel.querySelector('[data-live-tactics]');
  const fields = ['source', 'home', 'away'];
  const start = byId('start'), graphic = byId('graphic');
  let config, revision = 0, pending = false, polling = false;

  // The operator's camera names, also in texts from the server ("Waiting for cam1").
  const named = text => String(text || '').replace(/\bcam\d+\b/g, id => camLabel(id));

  function plot(root, sample, totals, preview=null) {
    if (!root.querySelector('canvas')) root.append(byId('board').content.cloneNode(true));
    const find = name => root.querySelector('[data-' + name + ']');
    const field = sample.mode === 'pitch';
    const layer = find('layer');
    layer.disabled = !field;
    layer.onchange = () => plot(root, sample, totals, preview);
    const canvas = root.querySelector('canvas');
    const ctx = canvas.getContext('2d');
    canvas.style.background = preview ? 'center / 100% 100% url("data:image/jpeg;base64,'+preview+'")' : '';
    canvas.style.aspectRatio = field ? '8/5' : '16/9';
    ctx.clearRect(0,0,800,500);
    ctx.fillStyle = field ? '#10483e' : '#172638';
    if (!preview) ctx.fillRect(0, 0, 800, 500);
    ctx.strokeStyle = '#c9e6db';
    ctx.lineWidth = 2;
    const circle = (x,y,r) => {ctx.beginPath(); ctx.arc(x,y,r,0,Math.PI*2); ctx.stroke();};
    if (field) {
      const heat = totals.heat[layer.value];
      const peak = heat ? Math.max(...heat, 1) : 1;
      for (let i=0; i<160; i++) {
        const team = heat ? layer.value : layer.value === 'control' && sample.control[i];
        if (!team) continue;
        ctx.globalAlpha = heat ? Math.sqrt(heat[i] / peak) * .85 : .46;
        ctx.fillStyle = sample.kits[team];
        ctx.fillRect(i%16*50, Math.floor(i/16)*50, 50, 50);
      }
      ctx.globalAlpha = 1;
      ctx.strokeRect(2, 2, 796, 496);
      ctx.strokeRect(2, 102, 125, 296);
      ctx.strokeRect(673, 102, 125, 296);
      ctx.strokeRect(2, 182, 42, 136);
      ctx.strokeRect(756, 182, 42, 136);
      ctx.beginPath(); ctx.moveTo(400,0); ctx.lineTo(400,500); ctx.stroke();
      circle(400,250,69);
    } else if (!preview) {
      ctx.strokeStyle = '#33485d';
      for (let i=0; i<8; i++) ctx.strokeRect(i*100,0,100,500);
      for (let j=0; j<5; j++) ctx.strokeRect(0,j*100,800,100);
    }
    ctx.textAlign = 'center';
    ctx.font = 'bold 16px system-ui';
    for (const p of [...sample.players, sample.ball].filter(Boolean)) {
      const [u,v] = field ? [.5+p.xy[0]/sample.pitch.length,.5+p.xy[1]/sample.pitch.width] : p.uv;
      const x = Math.max(12, Math.min(788, u*800)), y = Math.max(12, Math.min(488, v*500));
      ctx.strokeStyle = p.id ? '#e5f6ff' : '#09131f';
      circle(x,y,p.id ? 11 : 7);
      ctx.fillStyle = p.id ? sample.kits[p.team] || '#8996a9' : '#fff';
      ctx.fill();
      if (p.id) {
        ctx.fillStyle = '#fff';
        ctx.strokeStyle = '#061526';
        const labelY = y < 32 ? y+29 : y-15;
        ctx.strokeText(p.id, x, labelY);
        ctx.fillText(p.id, x, labelY);
      }
    }
    find('caption').textContent = [sample.sources.map(named).join(' + '), field ? 'Pitch' : 'Image positions',
      sample.players.length+' tracks', sample.conflict ? 'Ball disagreement' : ''].filter(Boolean).join(' · ');
    const {home,away,unknown} = totals.seconds;
    const share = home+away ? Math.round(100*home/(home+away)) : null;
    const possession = share === null ? 'No attributed possession' : 'Home '+share+'% · Away '+(100-share)+'%';
    find('stats').textContent = field ? possession+' · '+Math.round(home+away)+' s attributed · '+
      Math.round(unknown)+' s unknown · Now '+(sample.owner || 'unknown') : 'Position in frame · Pitch statistics unavailable';
    const avg = totals.mean_visible;
    const coverage = totals.frames && avg ? 'Ball observed in '+Math.round(100*totals.ball_frames/totals.frames)+
      '% of samples · Average visible tracks '+avg.home+' home / '+avg.away+' away / '+avg.unknown+' unknown' : '';
    const cells = sample.control.filter(Boolean);
    const space = cells.length && layer.value === 'control' ?
      ' · Home controls '+Math.round(100*cells.filter(t=>t==='home').length/cells.length)+'% of '+cells.length+' assigned cells' : '';
    find('coverage').textContent = coverage+space;
    find('lines').textContent = Object.entries(sample.shape).map(([team,s]) =>
      team+' visible lines '+s.lines.join('–')+' · '+s.width+' m wide × '+s.length+' m long').join('   /   ');
  }

  function show(data, force=false) {
    if (!data?.ok) {
      byId('note').textContent = named(data?.error || 'Analysis connection lost');
      board.hidden = true;
      byId('air').textContent = '';
      return;
    }
    const cfg = data.config;
    const select = byId('source');
    if (!config) {
      data.cameras.forEach(cam => select.add(new Option(cam, cam)));
      select.add(new Option('Aligned cameras', 'aligned'));
    }
    for (const option of select.options) {
      const label = option.value === 'aligned' ? option.text : named(option.value);
      if (option.text !== label) option.text = label;  // renamed or loaded since
    }
    if (!config || cfg.enabled || config.enabled || force) fields.forEach(k => byId(k).value = cfg[k]);
    config = cfg;
    fields.forEach(k => byId(k).disabled = cfg.enabled);
    start.textContent = cfg.enabled ? 'Stop analysis' : 'Start analysis';
    start.disabled = false;
    graphic.checked = cfg.graphic;
    graphic.disabled = !cfg.graphic && (!cfg.enabled || data.sample?.mode !== 'pitch');
    byId('air').textContent = data.showing ? 'PROGRAM GRAPHIC ACTIVE' : cfg.graphic ? 'Graphic armed · waiting for live pitch' : '';
    byId('note').textContent = named([data.note, data.warning].filter(Boolean).join(' · '));
    board.hidden = !data.sample;
    if (data.sample) plot(board, data.sample, data.totals, data.preview);
  }

  async function change(body) {
    if (pending) return;
    pending = true;
    revision++;
    start.disabled = graphic.disabled = true;
    const result = await apiRequest('/api/tactics', body);
    pending = false;
    if (result.ok) show(result.data, true);
    else {
      start.disabled = false;
      graphic.checked = config.graphic;
      byId('note').textContent = named(result.data.error);
      revision++;
      holdError = Date.now()+4000;
    }
  }
  let holdError = 0;
  start.onclick = () => change(config.enabled ? {enabled:false} :
    {enabled:true, ...Object.fromEntries(fields.map(k => [k,byId(k).value]))});
  graphic.onchange = () => change({graphic:graphic.checked});
  async function refresh() {
    if (polling || pending || Date.now()<holdError || document.hidden || !panel.getClientRects().length) return;
    polling = true;
    const ticket = revision;
    const expiry = setTimeout(() => {
      if (ticket === revision && config?.enabled) show(null);
    }, 1200);
    try {
      const data = await apiGet('/api/tactics');
      if (ticket === revision) show(data);
    } finally { clearTimeout(expiry); polling = false; }
  }
  setInterval(refresh, 300);

  const dialog = byId('review');
  dialog.addEventListener('close', () => {
    const video = dialog.querySelector('video');
    if (video) {
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
  });
  let request = 0;
  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-review-tactics]');
    if (!button) return;
    const url = '/api/recordings/'+encodeURIComponent(button.dataset.reviewTactics)+'/tactics';
    const target = dialog.querySelector('[data-review]');
    target.textContent = 'Loading analysis…';
    dialog.showModal();
    const id = ++request;
    const data = await apiGet(url);
    if (id !== request || !dialog.open) return;
    if (!data?.ok) {target.textContent = data?.error || 'Review unavailable'; return;}
    target.innerHTML = '<div data-chart></div><input aria-label="Match timeline" type="range" min="0" value="0" class="w-full my-2"><p class="text-sm"></p>';
    const slider = target.querySelector('input');
    slider.max = data.samples.length-1;
    const chart = target.querySelector('[data-chart]');
    const display = () => {
      const row = data.samples[Number(slider.value)];
      chart.hidden = false;
      plot(chart, row, data.totals);
      target.querySelector('p').textContent = Math.floor(row.offset/60)+':'+String(Math.floor(row.offset%60)).padStart(2,'0')+
        ' · Recording time (approx.) · Totals over '+data.totals.frames+' samples';
    };
    display();
    slider.oninput = display;
    if (button.dataset.film) {
      const film = document.createElement('video');
      film.controls = true;
      film.playsInline = true;
      film.preload = 'metadata';
      film.className = 'w-full rounded my-2';
      film.style.maxHeight = '26vh';
      film.src = button.dataset.film;
      target.append(film);
      slider.oninput = () => {
        display();
        film.currentTime = data.samples[Number(slider.value)].offset;
      };
      film.ontimeupdate = () => {
        if (film.seeking) return;
        let lo=0, hi=data.samples.length;
        while (lo<hi) {
          const mid=(lo+hi)>>1;
          if (data.samples[mid].offset <= film.currentTime) lo=mid+1;
          else hi=mid;
        }
        const index=Math.max(0,lo-1);
        const row = data.samples[index];
        if (film.currentTime < row.offset || film.currentTime >= row.coverage?.until) {
          chart.hidden = true;
          target.querySelector('p').textContent = 'No analysis at this recording time';
          return;
        }
        if (chart.hidden || index !== Number(slider.value)) {
          slider.value=index;
          display();
        }
      };
    }
    for (const format of ['csv', 'jsonl']) {
      const link = document.createElement('a');
      link.textContent = 'Download '+format.toUpperCase();
      link.className = 'underline text-sm mr-3';
      link.href = url+'?format='+format;
      target.append(link);
    }
  });
})();
