// Drawer panels: Signals, Memories, Scanner, SW schedule, Recordings, Settings.
import { $, api, esc, fmtBytes, fmtFreq, fmtHz, h, parseFreq, suggestMode, toast } from './util.js';

export function renderSignals(app, body) {
  body.innerHTML = '';
  body.append(
    h('p', {}, 'Signals detected right now in the captured span, strongest first. Tap one to tune it. ' +
      'Names come from your memories, the Finder results and reference channels.'),
    h('div', { class: 'list', id: 'sigList' }),
    h('h4', {}, 'Activity log'),
    h('div', { class: 'list', id: 'actList' }));
  app.refreshSignals = () => {
    const l = $('#sigList'); if (!l) return;
    const sig = app.signals || [];
    l.innerHTML = sig.length ? '' : '<div class="empty">No signals above the noise right now.</div>';
    for (const s of sig.slice(0, 60)) {
      const name = app.labelFor(s.freq, Math.max(3000, s.bw));
      l.append(h('div', { class: 'item', onclick: () => app.tune(app.snapToSignal(s.freq)) },
        h('span', { class: 'fq' }, fmtFreq(s.freq, 4)),
        h('span', { class: 'nm' }, name || ''),
        h('span', { class: 'badge' }, `${s.snr.toFixed(0)} dB`),
        h('div', { class: 'meta' }, h('span', {}, `peak ${s.peak.toFixed(1)} dBFS`), h('span', {}, `~${fmtHz(s.bw)} wide`),
          h('span', { style: { flex: 1, maxWidth: '160px', height: '4px', alignSelf: 'center', borderRadius: '2px', background: `linear-gradient(90deg,#2a8fb0,#e6b54f ${Math.min(100, s.snr * 2)}%,transparent ${Math.min(100, s.snr * 2)}%)` } }))));
    }
    const a = $('#actList'); if (!a) return;
    const act = (app.activity || []).slice().reverse();
    a.innerHTML = act.length ? '' : '<div class="empty">Nothing logged yet.</div>';
    for (const e of act.slice(0, 50)) {
      a.append(h('div', { class: 'item', onclick: () => app.tune(app.snapToSignal(e.freq)) },
        h('span', { class: 'fq' }, fmtFreq(e.freq, 4)),
        h('span', { class: 'nm' }, app.labelFor(e.freq, 3000) || ''),
        h('span', { class: 'hint' }, new Date(e.t * 1000).toLocaleTimeString()),
        h('div', { class: 'meta' }, `first heard · ${e.snr.toFixed(0)} dB above noise`)));
    }
  };
  app.refreshSignals();
}

export function renderBookmarks(app, body) {
  body.innerHTML = '';
  const add = h('div', { class: 'grid2' },
    h('label', { class: 'field' }, 'Frequency', h('input', { type: 'text', id: 'bmFreq', placeholder: 'current' })),
    h('label', { class: 'field' }, 'Name', h('input', { type: 'text', id: 'bmName', placeholder: 'e.g. Club repeater' })));
  body.append(
    h('p', {}, 'Your saved channels. They live on the receiver, so every device on your network sees the same list.'),
    add,
    h('div', { class: 'row tight' },
      h('button', { class: 'btn small gold', onclick: async () => {
        const f = $('#bmFreq').value ? parseFreq($('#bmFreq').value) : app.active()?.freq;
        if (!f) return toast('Enter a frequency', true);
        await app.saveBookmark({ freq: f, name: $('#bmName').value || fmtFreq(f), mode: app.active()?.mode || 'NFM' });
        renderBookmarks(app, body);
      } }, 'Save'),
      h('button', { class: 'btn small', onclick: () => { app.setScanList(app.bookmarks.map(b => ({ freq: b.freq, mode: b.mode, name: b.name }))); app.openPanel('scanner'); } }, 'Scan all memories'),
      h('button', { class: 'btn small', onclick: () => exportCsv(app.bookmarks) }, 'Export CSV')),
    h('div', { class: 'list', id: 'bmList' }));
  const l = $('#bmList');
  const bms = app.bookmarks || [];
  if (!bms.length) l.append(h('div', { class: 'empty' }, 'No memories yet. Use ★ in the Finder or save the current frequency above.'));
  for (const b of bms.slice().sort((a, b) => a.freq - b.freq)) {
    l.append(h('div', { class: 'item', onclick: () => app.tune(b.freq, { mode: b.mode }) },
      h('span', { class: 'fq' }, fmtFreq(b.freq)),
      h('span', { class: 'nm' }, b.name || ''),
      h('span', { class: 'acts' }, h('button', { title: 'Delete', onclick: async e => {
        e.stopPropagation(); app.bookmarks = await api('/api/bookmarks?id=' + b.id, { method: 'DELETE' }); app.refreshMarkers(); renderBookmarks(app, body);
      } }, '✕')),
      h('div', { class: 'meta' }, h('span', { class: 'badge' }, b.mode || 'NFM'), b.tone ? h('span', {}, 'PL ' + b.tone) : null,
        b.category ? h('span', {}, b.category) : null, b.source ? h('span', { class: 'hint' }, b.source) : null)));
  }
}

function exportCsv(bms) {
  const rows = [['Frequency (MHz)', 'Name', 'Mode', 'Tone', 'Category']].concat(
    bms.map(b => [fmtFreq(b.freq, 5), b.name || '', b.mode || '', b.tone || '', b.category || '']));
  const csv = rows.map(r => r.map(c => `"${String(c).replace(/"/g, '""')}"`).join(',')).join('\n');
  const a = h('a', { href: URL.createObjectURL(new Blob([csv], { type: 'text/csv' })), download: 'signal-search-memories.csv' });
  document.body.append(a); a.click(); a.remove();
}

export function renderScanner(app, body) {
  body.innerHTML = '';
  const v = app.active();
  const scanning = app.scanState[v?.id];
  body.append(
    h('p', {}, 'Steps through the list on the selected receiver, stops on any signal that opens the squelch, ' +
      'and resumes after it has been quiet for the hold time. Auto squelch is switched on if squelch is fully open.'),
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, 'Dwell per channel (s)', h('input', { type: 'number', id: 'scDwell', min: 0.05, step: 0.05, value: app.scanOpts.dwell })),
      h('label', { class: 'field' }, 'Hold after signal ends (s)', h('input', { type: 'number', id: 'scHold', min: 0, step: 0.5, value: app.scanOpts.hold }))),
    h('div', { class: 'row tight' },
      scanning
        ? h('button', { class: 'btn small gold', onclick: () => { app.send({ t: 'scan.stop', id: v.id }); } }, '■ Stop scanning')
        : h('button', { class: 'btn small gold', onclick: () => {
          app.scanOpts = { dwell: +$('#scDwell').value, hold: +$('#scHold').value };
          if (!app.scanList.length) return toast('The scan list is empty', true);
          app.send({ t: 'scan.start', id: v.id, list: app.scanList, ...app.scanOpts });
          app.scanState[v.id] = { state: 'scan' }; renderScanner(app, body);
        } }, `▶ Scan on receiver ${v?.id ?? ''}`),
      h('button', { class: 'btn small', onclick: () => { app.setScanList([]); renderScanner(app, body); } }, 'Clear list'),
      h('button', { class: 'btn small', onclick: () => {
        const f = app.active()?.freq; if (!f) return;
        app.addToScan({ freq: f, mode: app.active().mode, name: fmtFreq(f) }); renderScanner(app, body);
      } }, '+ Current frequency'),
      h('span', { class: 'hint', id: 'scStatus' }, scanning ? `Status: ${scanning.state}${scanning.item ? ' · ' + fmtFreq(scanning.item.freq) : ''}` : '')),
    h('h4', {}, `Scan list (${app.scanList.length})`),
    h('div', { class: 'list' }, app.scanList.length ? app.scanList.map((s, i) => h('div', { class: 'item', onclick: () => app.tune(s.freq, { mode: s.mode }) },
      h('span', { class: 'fq' }, fmtFreq(s.freq)), h('span', { class: 'nm' }, s.name || ''),
      h('span', { class: 'acts' }, h('button', { onclick: e => { e.stopPropagation(); app.scanList.splice(i, 1); app.setScanList(app.scanList); renderScanner(app, body); } }, '✕')),
      h('div', { class: 'meta' }, h('span', { class: 'badge' }, s.mode || 'NFM')))) : h('div', { class: 'empty' }, 'Add channels with + in the Finder, or "Scan these" / "Scan all memories".')));
}

export async function renderShortwave(app, body, refresh = false) {
  body.innerHTML = '<div class="empty">Loading the EiBi schedule…</div>';
  try {
    const span = app.scope;
    const r = await api(`/api/eibi?lo=${Math.max(0, span.center - span.rate / 2)}&hi=${span.center + span.rate / 2}`, refresh ? { method: 'POST' } : {});
    let all = null;
    body.innerHTML = '';
    body.append(h('p', {}, `Shortwave broadcasts on the air right now (UTC) inside the receiver's current span, from the EiBi schedule${r.season ? ' (season ' + r.season.toUpperCase() + ')' : ''}. Tap to tune in AM.`),
      h('div', { class: 'row tight' }, h('button', { class: 'btn small', onclick: () => renderShortwave(app, body, true) }, 'Download latest schedule'),
        h('button', { class: 'btn small', onclick: async () => { all = await api('/api/eibi'); draw(all.on_air); } }, 'Show all HF on air now')),
      h('div', { class: 'list', id: 'swList' }));
    const draw = rows => {
      const l = $('#swList'); l.innerHTML = '';
      if (!rows.length) l.append(h('div', { class: 'empty' }, r.count ? 'Nothing scheduled inside this span right now. Tune to a shortwave band (HF needs an SDR that covers it, like the RSP1A).' : 'No schedule downloaded yet. Tap "Download latest schedule" while online.'));
      for (const s of rows.slice(0, 300)) l.append(h('div', { class: 'item', onclick: () => app.tune(s.khz * 1000, { mode: 'AM' }) },
        h('span', { class: 'fq' }, s.khz.toFixed(0) + ' kHz'), h('span', { class: 'nm' }, s.station),
        h('span', { class: 'hint' }, `${String(s.start).padStart(4, '0')}–${String(s.end).padStart(4, '0')}`),
        h('div', { class: 'meta' }, h('span', {}, `lang ${s.lang}`), h('span', {}, `to ${s.target}`), s.remarks ? h('span', {}, s.remarks) : null)));
    };
    draw(r.on_air);
  } catch (e) { body.innerHTML = `<div class="note err">${esc(e.message)}</div>`; }
}

export async function renderRecordings(app, body) {
  body.innerHTML = '';
  const files = await api('/api/recordings');
  body.append(
    h('p', {}, 'Audio recordings from receivers, per-call digital recordings, and wideband IQ recordings. IQ files can be played back as a source.'),
    h('div', { class: 'row tight' },
      h('button', { class: 'chip rec' + (app.iqrec ? ' on' : ''), onclick: () => { app.send({ t: 'iqrec', on: !app.iqrec }); setTimeout(() => renderRecordings(app, body), 500); } },
        app.iqrec ? '■ Stop IQ recording' : '● Record wideband IQ'),
      h('span', { class: 'hint' }, `IQ uses about ${fmtBytes(app.scope.rate * 4)} per second`)),
    h('div', { class: 'list' }, files.length ? files.map(f => {
      const url = '/recordings/' + f.name.split('/').map(encodeURIComponent).join('/');
      return h('div', { class: 'item', style: { cursor: 'default' } },
        h('span', { class: 'badge' + (f.iq ? ' dig' : '') }, f.iq ? 'IQ' : 'AUDIO'),
        h('span', { class: 'nm' }, f.name),
        h('span', { class: 'acts' },
          f.iq ? h('button', { title: 'Play back as the receiver source', onclick: async () => { await app.setSource({ kind: 'file', path: f.name }); } }, '▶ Source') : null,
          h('a', { href: url, download: '' }, h('button', {}, '⤓')),
          h('button', { onclick: async () => { await api('/api/recordings?name=' + encodeURIComponent(f.name), { method: 'DELETE' }); renderRecordings(app, body); } }, '✕')),
        h('div', { class: 'meta' }, `${fmtBytes(f.size)} · ${new Date(f.mtime * 1000).toLocaleString()}`,
          !f.iq ? h('audio', { controls: true, preload: 'none', src: url }) : null));
    }) : h('div', { class: 'empty' }, 'No recordings yet.')));
}

export async function renderSettings(app, body) {
  body.innerHTML = '<div class="empty">Loading…</div>';
  const [devs, cfg] = await Promise.all([api('/api/devices'), api('/api/config')]);
  const k = cfg.keys, src = app.source || {};
  body.innerHTML = '';
  const devOpts = [h('option', { value: 'demo|' }, 'Demo band (no hardware)')]
    .concat(devs.devices.map(d => h('option', { value: 'soapy|' + d.args }, `${d.label} (${d.driver})`)))
    .concat([h('option', { value: 'rtltcp|' }, 'rtl_tcp server…'), h('option', { value: 'kiwi|' }, 'KiwiSDR (experimental)…'),
      h('option', { value: 'soapy|driver=remote,remote=' }, 'SoapyRemote server…')]);
  const sel = h('select', { id: 'srcSel' }, ...devOpts);
  const curKey = `${cfg.source.kind}|${cfg.source.args || ''}`;
  if ([...sel.options].some(o => o.value === curKey)) sel.value = curKey;
  const PH = {
    demo: ['', 'No hardware needed'],
    soapy: ['', ''],
    rtltcp: ['192.168.1.20:1234', 'Address of a computer running rtl_tcp (default port 1234)'],
    kiwi: ['kiwi.example.org:8073', 'Address of a KiwiSDR (default port 8073)'],
    remote: ['driver=remote,remote=192.168.1.20', 'Address of a computer running SoapySDRServer'],
  };
  const kindOf = v => v.startsWith('soapy|driver=remote') ? 'remote' : v.split('|')[0];
  const syncArgs = () => {
    const v = $('#srcSel').value, k = kindOf(v), inp = $('#srcArgs');
    inp.placeholder = PH[k][0];
    $('#srcHint').textContent = PH[k][1];
    if (k === 'rtltcp' || k === 'kiwi') inp.value = cfg.source.kind === k ? (cfg.source.args || '') : '';
    else if (k === 'remote') inp.value = 'driver=remote,remote=';
    else inp.value = v.split('|')[1] || '';
    inp.disabled = k === 'demo' || k === 'soapy';
  };
  sel.onchange = syncArgs;
  const mods = devs.modules || [];
  const noRadio = devs.soapy && !devs.devices.length;
  body.append(
    h('h4', {}, 'Receiver hardware'),
    !devs.soapy ? h('div', { class: 'note' }, 'SoapySDR is not installed, so only the demo band, rtl_tcp and KiwiSDR are available. Run install.sh on the Pi.') : '',
    noRadio ? h('div', { class: 'note err', html:
      '<b>No radio found on this computer.</b> Check these, then press <b>Rescan</b>:' +
      '<ol style="margin:6px 0 0 18px;padding:0">' +
      '<li>The SDR is plugged in. On the receiver, <code>lsusb</code> should list it.</li>' +
      '<li>You <b>rebooted once after installing</b> (frees RTL-SDRs from the TV driver and applies USB permissions).</li>' +
      `<li>The driver for your radio is installed. Installed now: <b>${esc(mods.filter(m => m !== 'audio').join(', ') || 'none')}</b>. ` +
      'An RSP1A needs <code>./install.sh --sdrplay …</code>.</li>' +
      '<li>Running <code>SoapySDRUtil --find</code> on the receiver shows the radio.</li></ol>' }) : '',
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, 'Device', sel),
      h('label', { class: 'field' }, 'Address', h('input', { type: 'text', id: 'srcArgs' }), h('span', { class: 'hint', id: 'srcHint' })),
      h('label', { class: 'field' }, 'Sample rate', h('select', { id: 'srcRate' }, ...((src.rates && src.rates.length ? src.rates : [250e3, 1.024e6, 2.048e6, 2.4e6, 3e6, 6e6, 8e6, 10e6])
        .map(r => h('option', { value: r, selected: Math.abs(r - (src.rate || 0)) < 1 }, `${(r / 1e6).toFixed(3)} MSPS`))))),
      h('label', { class: 'field' }, 'KiwiSDR password (optional)', h('input', { type: 'password', id: 'srcPw' }))),
    h('div', { class: 'row tight' },
      h('button', { class: 'btn small gold', onclick: async () => {
        const [kind, args0] = $('#srcSel').value.split('|');
        const args = $('#srcArgs').disabled ? args0 : $('#srcArgs').value.trim();
        await app.setSource({ kind, args, rate: +$('#srcRate').value, password: $('#srcPw').value });
        renderSettings(app, body);
      } }, 'Use this receiver'),
      h('button', { class: 'btn small', onclick: () => renderSettings(app, body) }, 'Rescan'),
      h('span', { class: 'hint' }, src.error ? '⚠ ' + src.error : `Now: ${src.label || '—'}`)),
    h('p', { class: 'hint' }, 'The RSP1A covers 1 kHz–2 GHz including HF. RTL-SDRs with an R820T tuner (NESDR SMArt v5, RTL-SDR v3) switch to direct sampling for HF by themselves below 24 MHz. ' +
      'For the Pi 5, 2–3 MSPS leaves plenty of headroom for several receivers.'),

    h('h4', {}, 'Data sources'),
    h('p', {}, 'Keys stay on this receiver and are never sent back to browsers. Leave a password field blank to keep the saved value.'),
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, `RepeaterBook API token ${k.repeaterbook_token ? '✓ saved' : ''}`, h('input', { type: 'password', id: 'kRb', placeholder: 'app_… or rbuapp_…', autocomplete: 'off' })),
      h('label', { class: 'field' }, 'Contact email (required by RepeaterBook)', h('input', { type: 'text', id: 'kRbMail', value: k.rb_contact_email || '' })),
      h('label', { class: 'field' }, 'RadioReference username', h('input', { type: 'text', id: 'kRrUser', value: k.rr_username || '', autocomplete: 'off' })),
      h('label', { class: 'field' }, `RadioReference password ${k.rr_password ? '✓ saved' : ''}`, h('input', { type: 'password', id: 'kRrPw', autocomplete: 'off' })),
      h('label', { class: 'field' }, `RadioReference app key ${k.rr_appkey ? '✓ saved' : ''}`, h('input', { type: 'password', id: 'kRrKey', autocomplete: 'off' })),
      h('div', { class: 'field' }, ' ', h('a', { href: 'https://www.radioreference.com/account/api', target: '_blank', rel: 'noopener' }, 'Request a RadioReference app key'))),
    h('div', { class: 'row tight' }, h('button', { class: 'btn small gold', onclick: async () => {
      await api('/api/config', { json: { keys: { repeaterbook_token: $('#kRb').value, rb_contact_email: $('#kRbMail').value,
        rr_username: $('#kRrUser').value, rr_password: $('#kRrPw').value, rr_appkey: $('#kRrKey').value } } });
      toast('Saved'); renderSettings(app, body);
    } }, 'Save keys')),

    h('h4', {}, 'Location & GPS'),
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, 'gpsd host:port (USB GPS)', h('input', { type: 'text', id: 'gpsHost', value: `${cfg.gpsd.host}:${cfg.gpsd.port}` })),
      h('div', { class: 'field' }, 'Use GPS', h('button', { class: 'chip' + (cfg.gpsd.enabled ? ' on' : ''), onclick: async () => {
        const [host, port] = $('#gpsHost').value.split(':');
        await api('/api/config', { json: { gpsd: { enabled: !cfg.gpsd.enabled, host, port: +port || 2947 } } }); renderSettings(app, body);
      } }, cfg.gpsd.enabled ? 'GPS on' : 'GPS off'))),
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, 'Your callsign', h('input', { type: 'text', id: 'stCall', value: cfg.station.callsign || '' })),
      h('div', { class: 'field' }, ' ', h('button', { class: 'btn small', onclick: async () => { await api('/api/config', { json: { station: { callsign: $('#stCall').value.toUpperCase() } } }); toast('Saved'); } }, 'Save callsign'))),

    h('h4', {}, 'Digital voice decoders'),
    h('div', { class: 'kv' },
      h('b', {}, 'DSD-FME'), h('span', {}, devs.decoders.dsd ? `✓ ${devs.decoders.dsd} (DMR, P25 Ph1, YSF, NXDN, D-STAR)` : '✗ not installed · run scripts/install-decoders.sh'),
      h('b', {}, 'FreeDV (codec2)'), h('span', {}, devs.decoders.freedv ? `✓ ${devs.decoders.freedv}` : '✗ not installed · run scripts/install-decoders.sh')),
    h('div', { class: 'row tight' }, h('button', { class: 'chip' + (cfg.decoders.per_call_recordings ? ' on' : ''), onclick: async () => {
      await api('/api/config', { json: { decoders: { per_call_recordings: !cfg.decoders.per_call_recordings } } }); renderSettings(app, body);
    } }, 'Save each digital call as a WAV')),
    h('p', { class: 'hint' }, 'Only unencrypted voice is played. Encrypted calls are shown as ENC and stay silent.'),

    h('h4', {}, 'Network & integration'),
    h('div', { class: 'kv' },
      h('b', {}, 'Open on any device'), h('span', {}, location.origin),
      h('b', {}, 'Rig control (rigctl)'), h('span', {}, cfg.rigctl.enabled ? `TCP port ${cfg.rigctl.port} · use Hamlib model 2 (NET rigctl)` : 'off'),
      h('b', {}, 'Version'), h('span', {}, app.version),
      h('b', {}, 'User manual'), h('a', { href: '/manual/', target: '_blank', rel: 'noopener' }, 'Open the Signal Search manual'),
      h('b', {}, 'Source code'), h('a', { href: 'https://github.com/KB3LZV/signal-search', target: '_blank', rel: 'noopener' }, 'github.com/KB3LZV/signal-search'),
      h('b', {}, 'Project page'), h('a', { href: 'https://kb3lzv.us', target: '_blank', rel: 'noopener' }, 'kb3lzv.us')),
    h('p', { class: 'hint' }, 'Signal Search is meant for your home network. Do not forward its port to the internet: it has no login.'));
  syncArgs();
}

// ------------------------------------------------------------------ Band search: sweep + search scan
const SWEEP_PRESETS = [
  ['All HF', 0.5e6, 30e6], ['160m', 1.8e6, 2.0e6], ['80m', 3.5e6, 4.0e6], ['60m', 5.33e6, 5.41e6], ['40m', 7.0e6, 7.3e6],
  ['30m', 10.1e6, 10.15e6], ['20m', 14.0e6, 14.35e6], ['17m', 18.068e6, 18.168e6], ['15m', 21.0e6, 21.45e6], ['12m', 24.89e6, 24.99e6],
  ['10m', 28.0e6, 29.7e6], ['CB', 26.96e6, 27.41e6], ['SW broadcast 49–13m', 5.9e6, 21.85e6], ['AM broadcast', 0.53e6, 1.71e6],
  ['6m', 50e6, 54e6], ['Air', 118e6, 137e6], ['2m', 144e6, 148e6], ['VHF high', 150e6, 174e6], ['Marine', 156e6, 162.1e6],
  ['70cm', 420e6, 450e6], ['UHF', 450e6, 470e6],
];

export function renderSearch(app, body) {
  body.innerHTML = '';
  const v = app.active();
  const sv = app.searchRange || { lo: 7.0e6, hi: 7.3e6, step: 1000, mode: 'LSB' };
  const scanning = v && app.scanState[v.id];
  body.append(
    h('h4', {}, 'Band sweep'),
    h('p', {}, 'Steps the radio across a whole band, wider than it can see at once, and builds one panorama of where the activity is. ' +
      'Receivers pause while it runs, then the radio returns to where it was. Tap the panorama or a signal to tune it.'),
    h('div', { class: 'filters' }, ...SWEEP_PRESETS.map(([n, lo, hi]) => h('button', { class: 'chip small', onclick: () => {
      $('#swLo').value = (lo / 1e6).toFixed(3); $('#swHi').value = (hi / 1e6).toFixed(3); $('#swName').value = n;
    } }, n))),
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, 'From (MHz)', h('input', { type: 'text', id: 'swLo', value: app.sweep ? (app.sweep.lo / 1e6).toFixed(3) : '7.000' })),
      h('label', { class: 'field' }, 'To (MHz)', h('input', { type: 'text', id: 'swHi', value: app.sweep ? (app.sweep.hi / 1e6).toFixed(3) : '7.300' }))),
    h('input', { type: 'hidden', id: 'swName', value: app.sweep?.name || '' }),
    h('div', { class: 'row tight' },
      h('button', { class: 'btn small gold', onclick: () => {
        const lo = parseFloat($('#swLo').value) * 1e6, hi = parseFloat($('#swHi').value) * 1e6;
        if (!(hi > lo)) return toast('Enter a valid range', true);
        app.send({ t: 'sweep.start', lo, hi, name: $('#swName').value }); app.sweepProgress = { step: 0, steps: 1 }; draw('progress');
      } }, '▶ Sweep'),
      h('button', { class: 'btn small', onclick: () => app.send({ t: 'sweep.stop' }) }, '■ Stop'),
      h('span', { class: 'hint', id: 'swStatus' })),
    h('canvas', { id: 'swCanvas', style: { width: '100%', height: '170px', borderRadius: '10px', border: '1px solid rgba(230,181,79,.2)', background: '#02080c', cursor: 'crosshair', marginTop: '8px' } }),
    h('div', { class: 'list', id: 'swList', style: { marginTop: '8px' } }),

    h('h4', {}, 'Search scan'),
    h('p', {}, 'Classic scanner search: steps the selected receiver through a range and stops on anything that opens the squelch. ' +
      'Works on HF (SSB/AM/CW) and VHF/UHF alike.'),
    h('div', { class: 'grid2' },
      h('label', { class: 'field' }, 'From (MHz)', h('input', { type: 'text', id: 'ssLo', value: (sv.lo / 1e6).toFixed(4) })),
      h('label', { class: 'field' }, 'To (MHz)', h('input', { type: 'text', id: 'ssHi', value: (sv.hi / 1e6).toFixed(4) })),
      h('label', { class: 'field' }, 'Step', h('select', { id: 'ssStep' }, ...[100, 500, 1000, 2500, 3000, 5000, 6250, 9000, 10000, 12500, 25000]
        .map(s => h('option', { value: s, selected: s === sv.step }, fmtHz(s))))),
      h('label', { class: 'field' }, 'Mode', h('select', { id: 'ssMode' }, ...['LSB', 'USB', 'AM', 'CW', 'NFM', 'WFM', 'SAM']
        .map(m => h('option', { selected: m === sv.mode }, m)))),
      h('label', { class: 'field' }, 'Dwell per step (s)', h('input', { type: 'number', id: 'ssDwell', min: 0.05, step: 0.05, value: 0.1 })),
      h('label', { class: 'field' }, 'Hold after signal (s)', h('input', { type: 'number', id: 'ssHold', min: 0, step: 0.5, value: 4 }))),
    h('div', { class: 'row tight' },
      h('button', { class: 'btn small', onclick: () => {
        const b = app.bandplan.find(b => !b.seg && v && v.freq >= b.lo && v.freq <= b.hi);
        if (!b) return toast('The current frequency is not inside a known band', true);
        $('#ssLo').value = (b.lo / 1e6).toFixed(4); $('#ssHi').value = (b.hi / 1e6).toFixed(4);
        $('#ssMode').value = suggestMode((b.lo + b.hi) / 2, app.bandplan) === 'NFM' ? 'NFM' : suggestMode((b.lo + b.hi) / 2, app.bandplan);
      } }, 'Use current band'),
      scanning ? h('button', { class: 'btn small gold', onclick: () => app.send({ t: 'scan.stop', id: v.id }) }, '■ Stop search')
        : h('button', { class: 'btn small gold', onclick: () => {
          const r = { lo: parseFloat($('#ssLo').value) * 1e6, hi: parseFloat($('#ssHi').value) * 1e6, step: +$('#ssStep').value, mode: $('#ssMode').value };
          if (!(r.hi > r.lo)) return toast('Enter a valid range', true);
          app.searchRange = r;
          app.send({ t: 'search.start', id: v.id, ...r, dwell: +$('#ssDwell').value, hold: +$('#ssHold').value });
          app.scanState[v.id] = { state: 'scan' }; renderSearch(app, body);
        } }, `▶ Search on receiver ${v?.id ?? ''}`),
      h('span', { class: 'hint', id: 'ssStatus' }, scanning ? `${scanning.state}${scanning.item ? ' · ' + fmtFreq(scanning.item.freq, 4) : ''}` : '')),
    h('p', { class: 'hint' }, 'Tip: for HF, an SDRplay RSP1A covers it directly. An NESDR SMArt v5 or RTL-SDR v3 switches to direct sampling by itself below 24 MHz; other RTL-SDRs need an upconverter.'));

  const cv = $('#swCanvas');
  cv.onclick = e => {
    const s = app.sweep; if (!s) return;
    const r = cv.getBoundingClientRect(), f = s.lo + (e.clientX - r.left) / r.width * (s.hi - s.lo);
    const near = s.signals.reduce((b, x) => Math.abs(x.freq - f) < Math.abs((b?.freq ?? 1e18) - f) ? x : b, null);
    const pick = near && Math.abs(near.freq - f) < (s.hi - s.lo) / r.width * 6 ? near.freq : f;
    app.tune(Math.round(pick / 100) * 100, { mode: suggestMode(pick, app.bandplan) });
  };
  function draw(state) {
    const st = $('#swStatus'); if (!st) return;
    const p = app.sweepProgress;
    st.textContent = p ? `Sweeping… step ${p.step} of ${p.steps}` : app.sweep ? `${app.sweep.name || ''} ${fmtFreq(app.sweep.lo, 3)}–${fmtFreq(app.sweep.hi, 3)} MHz · ${new Date(app.sweep.t * 1000).toLocaleTimeString()}` : 'No sweep yet';
    const ss = $('#ssStatus'), vs = app.active() && app.scanState[app.active().id];
    if (ss && state === 'scan') ss.textContent = vs ? `${vs.state}${vs.item ? ' · ' + fmtFreq(vs.item.freq, 4) : ''}` : 'stopped';
    const s = app.sweep;
    const dpr = Math.min(2, devicePixelRatio || 1), W = cv.clientWidth * dpr, H = cv.clientHeight * dpr;
    cv.width = W; cv.height = H;
    const g = cv.getContext('2d');
    g.fillStyle = '#02080c'; g.fillRect(0, 0, W, H);
    if (!s) return;
    const db = s.db, n = db.length;
    const sorted = db.slice().sort((a, b) => a - b), fl = sorted[Math.floor(n * 0.2)] - 6, top = sorted[n - 1] + 4;
    const y = d => H - 18 * dpr - (d - fl) / (top - fl) * (H - 30 * dpr);
    const grd = g.createLinearGradient(0, 0, 0, H);
    grd.addColorStop(0, 'rgba(254,245,217,.9)'); grd.addColorStop(0.3, 'rgba(248,173,43,.7)'); grd.addColorStop(0.7, 'rgba(42,143,176,.45)'); grd.addColorStop(1, 'rgba(2,66,92,.2)');
    g.beginPath(); g.moveTo(0, H - 18 * dpr);
    for (let i = 0; i < n; i++) g.lineTo(i / n * W, y(db[i]));
    g.lineTo(W, H - 18 * dpr); g.closePath(); g.fillStyle = grd; g.fill();
    g.strokeStyle = '#fef5d9'; g.lineWidth = dpr; g.beginPath();
    for (let i = 0; i < n; i++) i ? g.lineTo(i / n * W, y(db[i])) : g.moveTo(0, y(db[0]));
    g.stroke();
    // band plan strip + labels
    g.font = `${10 * dpr}px JBMono, monospace`; g.fillStyle = 'rgba(254,245,217,.7)'; g.textAlign = 'center';
    const span = s.hi - s.lo, raw = span / 8, p10 = Math.pow(10, Math.floor(Math.log10(raw))), stp = [1, 2, 2.5, 5, 10].map(m => m * p10).find(x => x >= raw);
    for (let f = Math.ceil(s.lo / stp) * stp; f < s.hi; f += stp) g.fillText((f / 1e6).toFixed(stp >= 1e6 ? 0 : stp >= 1e5 ? 1 : 3), (f - s.lo) / span * W, H - 5 * dpr);
    for (const b of app.bandplan) {
      if (b.hi < s.lo || b.lo > s.hi || b.seg) continue;
      const x0 = (b.lo - s.lo) / span * W, x1 = (b.hi - s.lo) / span * W;
      g.fillStyle = 'rgba(230,181,79,.25)'; g.fillRect(x0, 0, Math.max(2, x1 - x0), 4 * dpr);
      if (x1 - x0 > 30 * dpr) { g.fillStyle = '#e6b54f'; g.fillText(b.name, (x0 + x1) / 2, 14 * dpr); }
    }
    g.fillStyle = 'rgba(95,211,154,.9)';
    for (const x of s.signals) { const xx = (x.freq - s.lo) / span * W; g.fillRect(xx - dpr, 18 * dpr, 2 * dpr, 6 * dpr); }
    const l = $('#swList'); if (!l) return;
    l.innerHTML = '';
    for (const x of s.signals.slice(0, 80)) {
      const mode = suggestMode(x.freq, app.bandplan);
      l.append(h('div', { class: 'item', onclick: () => app.tune(Math.round(x.freq / 100) * 100, { mode }) },
        h('span', { class: 'fq' }, fmtFreq(x.freq, 4)), h('span', { class: 'nm' }, app.labelFor(x.freq, Math.max(2500, x.bw)) || app.bandFor(x.freq) || ''),
        h('span', { class: 'badge' }, `${x.snr.toFixed(0)} dB`),
        h('div', { class: 'meta' }, h('span', { class: 'badge' }, mode), h('span', {}, `~${fmtHz(x.bw)} wide`))));
    }
  }
  app.refreshSearch = draw;
  requestAnimationFrame(() => draw(app.sweepProgress ? 'progress' : 'done'));
}
