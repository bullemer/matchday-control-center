let timing = {running: false};
let timingPending = false;
const syncEl = id => document.getElementById('sync-' + id);
const syncInputs = () => Array.from(document.querySelectorAll('[data-sync-cam]'));

async function toggleTiming() {
  if (timingPending) return;
  timingPending = true;
  syncEl('toggle').disabled = true;
  const body = timing.running ? {action: 'stop'} : {
    action: 'start', reference: syncEl('reference').value,
    cameras: syncInputs().filter(el => el.checked).map(el => el.dataset.syncCam)
  };
  const {ok, data} = await apiRequest('/api/camera-sync', body);
  timingPending = false;
  syncEl('toggle').disabled = false;
  if (ok) renderTiming(data.sync);
  else showToast(data.error || 'Measurement unavailable', 'error');
}

function renderTiming(snapshot) {
  if (timingPending || !snapshot) return;
  timing = snapshot;
  const active = timing.running;
  const rows = Object.entries(timing.cameras || {});
  syncEl('summary').textContent = active ? 'Measuring · ' + rows.length + ' inputs' : (timing.note || 'Off');
  syncEl('toggle').textContent = active ? 'Stop measuring' : 'Start measuring';
  syncEl('live').hidden = !active;
  syncEl('reference').disabled = active;
  if (active) syncEl('reference').value = timing.reference;
  for (const el of syncInputs()) {
    el.disabled = active;
    if (active) el.checked = !!timing.cameras[el.dataset.syncCam];
  }
  if (!active) {
    if (syncEl('board').open) syncEl('board').close();
    return;
  }
  syncEl('show').disabled = !timing.cameras[timing.reference]?.sequence ||
    rows.filter(([, r]) => r.sequence).length < 2;
  const unit = (value, suffix) => value == null ? '—' : value + ' ' + suffix;
  const tbody = syncEl('rows');
  const more = syncEl('pairs');
  tbody.replaceChildren();
  more.replaceChildren();
  function note(text) {
    const p = document.createElement('p');
    p.textContent = text;
    more.append(p);
  }
  for (const [cam, r] of rows) {
    const tr = tbody.insertRow();
    const label = cam.toUpperCase() + ' · ' + camInfo(cam).label;
    const values = [label, r.error || r.state, unit(r.lag_ms, 'ms'), unit(r.correction_ms, 'ms'),
      unit(r.drift_ppm, 'ppm'), unit(r.p95_ms, 'ms'), r.events ?? '—', unit(r.age_s, 's')];
    for (const [i, text] of values.entries()) {
      const cell = tr.insertCell();
      cell.className = 'p-2';
      cell.textContent = text;
      if (i === 1) cell.style.color = ['reference','measured'].includes(r.state) ? '#67e8f9' : '#fbbf24';
    }
    if (r.sequence) note(label + ' · stream ' + r.generation + ' · frame ' + r.sequence +
      ' · PTS ' + r.pts + ' × ' + r.time_base + ' s · demux to decode ' + r.decode_ms +
      ' ms · resets ' + r.resets + ' · boards detected ' + r.runs);
  }
  for (const pair of timing.pairs || []) {
    note(pair.a + ' ↔ ' + pair.b + ' · ' + pair.state + (pair.checked ?
      ' · ' + pair.checked + ' checks · p95 ' + pair.p95_ms + ' ms · worst ' + pair.worst_ms + ' ms' : ''));
  }
}

function showTimingBoard() {
  const board = syncEl('board');
  if (board.open || !timing.running) return;
  const delays = [1500, ...timing.pattern_ms, 1200];
  let step = 0, timer;
  board.style.background = '#111';
  syncEl('count').textContent = 'Hold still · Tap to cancel';
  board.onclose = () => clearTimeout(timer);
  board.showModal();
  function change() {
    if (!board.open) return;
    if (++step === delays.length) return board.close();
    board.style.background = step % 2 ? '#eee' : '#111';
    syncEl('count').textContent = step + ' / 8 · Tap to cancel';
    timer = setTimeout(change, delays[step]);
  }
  timer = setTimeout(change, delays[0]);
}

function renderPolicies(list) {
  for (const cam of list) {
    document.querySelectorAll('[data-policy][data-cam="' + cam.id + '"]').forEach(el => {
      if (!cam.shot_policy) return;
      if (el.dataset.policy === 'selection') {
        el.disabled = ['close_up','mobile'].includes(cam.shot_role);
        el.querySelector('option[value="auto"]').disabled = cam.shot_role === 'unassigned';
      }
      if (el !== document.activeElement || el.disabled) el.value = cam.shot_policy[el.dataset.policy];
    });
  }
}

function savePolicy(el) {
  if (!el.reportValidity()) return;
  saveCameraInfo(el.dataset.cam, 'shot_policy', {[el.dataset.policy]: el.type === 'number' ? el.valueAsNumber : el.value});
}

async function productionAction(action) {
  const {ok, data} = await apiRequest('/api/production', {action,
    profile: syncEl('size').value, delay_ms: syncEl('delay').valueAsNumber});
  if (ok) renderProduction(data.production);
  else showToast(data.error || 'Production action unavailable', 'error');
}

function fastToggle() {
  productionAction(document.getElementById('fast-toggle').dataset.on ? 'fast_off' : 'fast_on');
}

function renderFast(p) {
  const toggle = document.getElementById('fast-toggle');
  if (!toggle) return;
  const on = !!p.fast, live = on && p.attached && p.mode === 'fast';
  toggle.dataset.on = on ? '1' : '';
  toggle.textContent = on ? 'Switch off' : 'Switch on';
  document.getElementById('fast-arm').hidden = !live || p.armed;
  document.getElementById('production-panel').hidden = on;
  const ready = Object.entries(p.ready || {}).map(([cam, ok]) => camInfo(cam).label + (ok ? ' ✓' : ' –')).join(' · ');
  document.getElementById('fast-state').textContent = !on ? 'Off' :
    (live ? (p.armed ? 'Auto armed · ' : 'On program · ') : (p.note || p.problem || 'Starting') + ' · ') + ready +
    (live && p.last_cut_ms != null ? ' · last cut ' + Math.round(p.last_cut_ms) + ' ms' : '') +
    (live && p.note ? ' · ' + p.note : '') +
    (!p.armed && p.stopped_reason && live ? ' · Auto off · ' + p.stopped_reason : '');
}

function renderProduction(p) {
  if (!p) return;
  renderFast(p);
  const auto = document.getElementById('auto-stop');
  auto.hidden = !p.armed;
  auto.textContent = 'Stop Auto' + (p.hold_s ? ' · hold ' + p.hold_s + ' s' : '');
  syncEl('mode').textContent = p.problem ? 'Stopped' : p.armed ? 'Auto armed' :
    p.attached ? 'On program' : p.running ? 'Preview' : 'Off';
  syncEl('prepare').hidden = p.running || p.attached;
  syncEl('take').hidden = !p.running || p.attached || p.frames < 60;
  syncEl('detach').hidden = !p.attached;
  syncEl('stop').hidden = !p.running && !p.problem && !p.attached;
  syncEl('arm').hidden = !p.attached || p.armed || !p.running;
  syncEl('health').textContent = p.problem || (p.running ?
    p.current.toUpperCase() + ' · ' + p.delay_ms + ' ms buffer · ' + p.frames + ' frames · ' +
    p.underruns + ' video holds · ' + p.audio_gaps + ' audio fills · ' + p.cuts + ' cuts' +
    (p.last_cut_ms != null ? ' · last mux ' + p.last_cut_ms + ' ms' : '') : '');
  if (p.armed) syncEl('health').textContent += ' · Auto on ' + p.approved.join(', ');
  else if (p.stopped_reason) syncEl('health').textContent += ' · Auto off · ' + p.stopped_reason;
  const play = p.play;
  document.getElementById('sync-play').textContent = play?.kind ? 'Play · ' + play.kind +
    (play.xy ? ' · ' + play.xy.map(n => n.toFixed(1)).join(', ') + ' m ± ' + play.uncertainty_m + ' m' : '') +
    (play.forecast ? ' · +0.5 s → ' + play.forecast.map(n => n.toFixed(1)).join(', ') + ' m' : '') +
    (play.contributors ? ' · ' + play.contributors.join(' + ') : '') : '';
  const previews = syncEl('previews');
  previews.replaceChildren();
  if (!p.running || !document.getElementById('production-panel').open) return;
  for (const [cam, ready] of Object.entries(p.ready)) {
    const cell = document.createElement('div');
    cell.textContent = camInfo(cam).label + ' · ' + (ready ? p.error_ms[cam] + ' ms' : 'Unavailable');
    if (ready) {
      const img = document.createElement('img');
      img.alt = cam + ' aligned';
      img.src = '/api/production/preview/' + encodeURIComponent(cam) + '?frame=' + p.frames;
      cell.append(img);
    }
    previews.append(cell);
  }
}
