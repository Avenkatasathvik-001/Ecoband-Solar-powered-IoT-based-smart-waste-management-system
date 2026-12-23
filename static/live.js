const $ = id => document.getElementById(id);
const headers = { 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content };
const startBtn = $('startBtn'), stopBtn = $('stopBtn');

let elapsed = null;       // seconds, advanced locally between polls
let newestSeen = 0;       // timestamp of the newest detection already shown
let busyRequest = false;  // a start/stop click is in progress

const fmtTime = s => [s / 3600, s / 60 % 60, s % 60]
    .map(n => String(Math.floor(n)).padStart(2, '0')).join(':');

// Update a number and flash its card when it changes.
function set(id, value) {
    const el = $(id);
    if (el.textContent === String(value)) return;
    el.textContent = value;
    const card = el.closest('.stat-card');
    if (card) {
        card.classList.remove('bump');
        void card.offsetWidth;   // restart the animation
        card.classList.add('bump');
    }
}

function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
}

function setStatus(state, label, line) {
    $('statusPill').className = 'pill pill-' + state;
    $('statusText').textContent = label;
    if ($('statusLine').textContent !== line) $('statusLine').textContent = line;
}

function renderFeed(dets) {
    const newest = dets.length ? dets[0].timestamp : 0;
    $('feedEmpty').hidden = dets.length > 0;
    if (newest === newestSeen && $('feed').children.length === dets.length) return;
    $('feed').replaceChildren(...dets.map(d => {
        const pct = Math.round(d.confidence * 100);
        const li = el('li', d.timestamp > newestSeen ? 'fresh' : '');
        const meter = el('span', 'bar-track');
        const fill = el('span', 'bar-fill');
        fill.style.width = pct + '%';
        meter.append(fill);
        li.append(el('b', '', d.class_name),
                  el('span', 'muted', new Date(d.timestamp * 1000).toLocaleTimeString()),
                  meter, el('span', 'bar-value', pct + '%'));
        return li;
    }));
    newestSeen = newest;
}

// Rows are reused so the bar widths animate.
const barRows = new Map();
function renderBars(rows) {
    $('barsEmpty').hidden = rows.length > 0;
    const max = rows.length ? rows[0].count : 1;
    const names = new Set(rows.map(r => r.class_name));
    barRows.forEach((li, name) => { if (!names.has(name)) { li.remove(); barRows.delete(name); } });
    rows.forEach((r, i) => {
        let li = barRows.get(r.class_name);
        if (!li) {
            li = el('li');
            const track = el('span', 'bar-track');
            track.append(el('span', 'bar-fill'));
            li.append(el('span', 'bar-label', r.class_name), track, el('span', 'bar-value'));
            barRows.set(r.class_name, li);
        }
        if ($('bars').children[i] !== li) $('bars').insertBefore(li, $('bars').children[i] || null);
        li.querySelector('.bar-fill').style.width = (100 * r.count / max) + '%';
        li.querySelector('.bar-value').textContent = r.count;
    });
}

function render(data) {
    const s = data.session;
    if (data.running && !data.camera) {
        setStatus('warn', 'Camera off', 'Camera or detector is not running. Check the server console.');
    } else if (data.running) {
        setStatus('live', 'Live', 'Detecting. Data is saved to this session.');
    } else if (data.busy) {
        setStatus('warn', 'In use', 'Another user is running a session.');
    } else {
        setStatus('idle', 'Idle', 'Press Start to begin a new session.');
    }
    if (!busyRequest) {
        startBtn.disabled = data.running || data.busy;
        stopBtn.disabled = !data.running;
    }

    // Keep the last session's numbers on screen after stopping.
    if (s) {
        $('sessionName').textContent = '#' + s.id;
        elapsed = s.duration;
        set('mElapsed', fmtTime(elapsed));
        set('mDetections', s.detections);
        set('mWeight', s.weight_kg.toFixed(3));
        set('mThermal', s.thermal_mj.toFixed(3));
        set('mTotal', s.total_kwh.toFixed(3));
        set('mElec', s.electricity_kwh.toFixed(3));
        set('mHeat', s.useful_heat_kwh.toFixed(3));
        renderFeed(data.recent_detections);
        renderBars(data.breakdown);
        const e = data.energy;
        $('sensorWeight').textContent = e ? e.weight_grams : '–';
        $('sensorSource').textContent = e
            ? `Source: ${e.source} · updated ${new Date(e.timestamp * 1000).toLocaleTimeString()}`
            : 'Waiting for a reading…';
    } else {
        elapsed = null;
        if ($('sessionName').textContent) $('sessionName').textContent += ' (ended)';
    }
    $('sessionName').textContent = $('sessionName').textContent.replace(/( \(ended\))+/, ' (ended)');
    $('liveGrid').classList.toggle('is-live', data.running);

    const o = data.overall;
    $('oSessions').textContent = o.sessions;
    $('oDetections').textContent = o.detections;
    $('oWeight').textContent = o.weight_kg.toFixed(2);
    $('oThermal').textContent = o.thermal_mj.toFixed(2);
    $('oTotal').textContent = o.total_kwh.toFixed(3);
}

async function poll() {
    try {
        const res = await fetch('/api/status', { cache: 'no-store' });
        if (res.status === 401) { location.href = '/login'; return; }
        if (!res.ok) throw new Error(res.status);
        render(await res.json());
    } catch (e) {
        setStatus('warn', 'Offline', 'Cannot reach the server. Retrying…');
        elapsed = null;
    } finally {
        setTimeout(poll, 1500);
    }
}

async function control(url) {
    busyRequest = true;
    startBtn.disabled = stopBtn.disabled = true;
    try {
        const res = await fetch(url, { method: 'POST', headers });
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            alert(data.error || 'Request failed. Reload the page and try again.');
        }
    } catch (e) {
        alert('Cannot reach the server.');
    } finally {
        busyRequest = false;
    }
}

startBtn.onclick = () => {
    // Clear the previous session's view.
    newestSeen = 0;
    $('feed').replaceChildren();
    renderBars([]);
    $('sensorWeight').textContent = '–';
    control('/api/start');
};
stopBtn.onclick = () => control('/api/stop');

$('manualBtn').onclick = async () => {
    const weight = parseFloat($('manualWeight').value);
    const status = $('manualStatus');
    if (!(weight > 0)) { status.textContent = '⚠️ Enter a positive weight.'; return; }
    try {
        const res = await fetch('/api/manual_weight', {
            method: 'POST',
            headers: { ...headers, 'Content-Type': 'application/json' },
            body: JSON.stringify({ weight })
        });
        const data = await res.json();
        status.textContent = !res.ok ? `❌ ${data.error}`
            : `✅ ${data.weight} g queued, ${data.running ? 'applies within 15 s' : 'applies when you start'}`;
    } catch (e) {
        status.textContent = '❌ Could not send. Reload the page and try again.';
    }
};

// Smooth one-second clock between polls.
setInterval(() => {
    if (elapsed !== null && $('liveGrid').classList.contains('is-live')) {
        $('mElapsed').textContent = fmtTime(++elapsed);
    }
}, 1000);

poll();
