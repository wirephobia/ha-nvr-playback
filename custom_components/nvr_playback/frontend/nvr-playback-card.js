/*
 * NVR Playback card.
 *
 * Plays NVR recordings as short MP4 chunks served by the nvr_playback
 * integration. Two <video> elements take turns, so the next chunk is loaded
 * while the current one plays and the swap at the chunk edge is seamless.
 *
 * Times are "naive local" seconds: the NVR's wall clock (Home Assistant's
 * time zone) counted as if it were UTC, so no browser time zone gets in the way.
 */

const VERSION = "0.7.0";
const API = "nvr_playback";
const SPEEDS = [0.5, 1, 2, 4, 8];
const ZOOMS = [86400, 21600, 3600, 900, 300]; // visible span of the timeline, seconds
const TICKS = [30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600];
const DAY = 86400;

const pad = (n) => String(n).padStart(2, "0");
const naive = (y, mo, d, h = 0, mi = 0, s = 0) => Date.UTC(y, mo - 1, d, h, mi, s) / 1000;
const parseIso = (t) =>
  naive(+t.slice(0, 4), +t.slice(5, 7), +t.slice(8, 10), +t.slice(11, 13), +t.slice(14, 16), +t.slice(17, 19));
const parts = (s) => {
  const d = new Date(s * 1000);
  return {
    y: d.getUTCFullYear(), mo: d.getUTCMonth() + 1, d: d.getUTCDate(),
    h: d.getUTCHours(), mi: d.getUTCMinutes(), s: d.getUTCSeconds(), wd: d.getUTCDay(),
  };
};
const dayOf = (s) => Math.floor(s / DAY) * DAY;
const dateStr = (s) => { const p = parts(s); return `${p.y}-${pad(p.mo)}-${pad(p.d)}`; };
const timeStr = (s, secs = true) => { const p = parts(s); return `${pad(p.h)}:${pad(p.mi)}` + (secs ? `:${pad(p.s)}` : ""); };
const stamp = (s) => { const p = parts(s); return `${p.y}${pad(p.mo)}${pad(p.d)}T${pad(p.h)}${pad(p.mi)}${pad(p.s)}`; };
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const longDate = (s) => { const p = parts(s); return `${WEEKDAYS[p.wd]} ${p.d} ${MONTHS[p.mo - 1]}`; };

const STYLE = `
:host { display: block; }
ha-card { overflow: hidden; }
/* Camera names on two rows, filling the width */
.cams { display: grid; grid-template-columns: repeat(var(--nvr-cols, 3), 1fr); gap: 8px; padding: 10px 10px 8px; }
.chip { min-width: 0; border: 1px solid var(--divider-color); background: none; color: var(--primary-text-color);
  border-radius: 999px; padding: 11px 8px; font: inherit; font-size: 17px; font-weight: 500; cursor: pointer;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.chip[aria-pressed="true"] { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
.stage { position: relative; background: #000; aspect-ratio: 16 / 9; overflow: hidden; }
/* Pinch-to-zoom layer: the videos and live view move together; messages stay put */
.pz { position: absolute; inset: 0; transform-origin: 0 0; will-change: transform; }
.pzreset { position: absolute; top: 8px; right: 8px; z-index: 2; border: none; border-radius: 999px; padding: 4px 10px;
  background: rgba(0,0,0,.55); color: #fff; font: inherit; font-size: 13px; cursor: pointer; }
.pzreset[hidden] { display: none; }
.stage video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: var(--nvr-fit, fill); background: #000; }
/* As the Security pop-ups: a 16:9 picture, and 32:9 on a phone turned sideways */
@media (max-height: 500px) and (orientation: landscape) {
  .stage { aspect-ratio: 32 / 9; }
}
.stage video.hidden { visibility: hidden; }
.live { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; background: #000; }
.live[hidden] { display: none; }
.live ha-camera-stream { width: 100%; height: 100%; display: block; }
.btn.liveon { background: #e53935; border-color: #e53935; color: #fff; }
.badge { color: #e53935; font-weight: 600; letter-spacing: .5px; }
.msg { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; text-align: center;
  color: #fff; font-size: 15px; padding: 16px; pointer-events: none; background: rgba(0,0,0,.35); }
.msg[hidden] { display: none; }
.spinner { width: 34px; height: 34px; border-radius: 50%; border: 3px solid rgba(255,255,255,.25); border-top-color: #fff;
  animation: spin .8s linear infinite; margin-right: 10px; flex: none; }
@keyframes spin { to { transform: rotate(360deg); } }
.clock { display: flex; align-items: baseline; justify-content: center; gap: 10px; padding: 10px 12px 2px; }
.clock .t { font-size: 30px; font-weight: 500; font-variant-numeric: tabular-nums; letter-spacing: .5px; }
.clock .d { font-size: 15px; color: var(--secondary-text-color); }
.tl { position: relative; margin: 6px 10px 0; touch-action: none; user-select: none; -webkit-user-select: none; }
.tl canvas { display: block; width: 100%; height: 64px; border-radius: 8px; cursor: pointer; }
.row { display: flex; align-items: center; justify-content: center; gap: 6px; padding: 8px 10px; flex-wrap: wrap; }
.btn { min-width: 44px; height: 44px; border-radius: 10px; border: 1px solid var(--divider-color); background: none;
  color: var(--primary-text-color); font: inherit; font-size: 15px; cursor: pointer; display: inline-flex;
  align-items: center; justify-content: center; padding: 0 10px; }
.btn:active { background: var(--secondary-background-color); }
.btn.on { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
.btn.big { min-width: 64px; font-size: 20px; }
.btn ha-icon { --mdc-icon-size: 24px; }
.seg { display: inline-flex; border: 1px solid var(--divider-color); border-radius: 10px; overflow: hidden; }
.seg .btn { border: 0; border-radius: 0; min-width: 42px; }
.seg.off, .btn.off { opacity: .38; pointer-events: none; }
.pick { display: flex; gap: 8px; padding: 2px 10px 12px; justify-content: center; flex-wrap: wrap; align-items: center; }
.pick input { height: 42px; border-radius: 10px; border: 1px solid var(--divider-color); background: var(--card-background-color);
  color: var(--primary-text-color); font: inherit; font-size: 16px; padding: 0 10px; color-scheme: light dark; }
.err { color: var(--error-color); text-align: center; padding: 0 12px 10px; font-size: 14px; }
.err:empty { display: none; }
/* Live / Playback switch; the playback controls show only in playback */
.modes { display: flex; justify-content: center; gap: 8px; padding: 10px 10px 0; }
.modes .btn { flex: 1 1 0; max-width: 170px; gap: 6px; font-weight: 500; }
.modes .btn.off { opacity: .38; pointer-events: none; }
#pbctl[hidden] { display: none; }
.camsel { display: none; }
/* Phone turned sideways: a compact view, as the Ring pop-up. The picture fills the height; under it (playback
   only) a thin timeline, then ONE row: camera dropdown, Live, Playback, (playback: back 10, play, forward 10),
   time and date. The wrappers are flattened (display: contents) so their buttons join the card's own flex row,
   and placed with order. Camera buttons, speed, quality, zoom and the date picker are hidden. */
@media (max-height: 500px) and (orientation: landscape) {
  ha-card { display: flex; flex-wrap: wrap; align-items: stretch; gap: 6px; padding-bottom: 6px; }
  .cams, #pbctl > :nth-child(3), #pbctl > .pick, #zoomIn, #zoomOut, #loader { display: none !important; }
  .bar, .modes, #pbctl:not([hidden]), #pbctl > :nth-child(2) { display: contents; }
  .stage { flex: 0 0 100%; order: 0; aspect-ratio: auto; height: calc(100dvh - 160px); }
  ha-card:has(#pbctl:not([hidden])) .stage { height: calc(100dvh - 206px); }
  .tl { flex: 0 0 calc(100% - 20px); order: 1; margin: 0 10px; }
  .tl canvas { height: 40px; }
  .camsel { display: block; order: 2; margin-left: 10px; flex: 1.4 1 0; min-width: 0; height: 44px; border-radius: 10px;
    border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color);
    font: inherit; font-size: 16px; font-weight: 500; padding: 0 8px; }
  #liveBtn { order: 3; flex: 1 1 0; }
  #pbBtn { order: 4; flex: 1.2 1 0; }
  #back { order: 5; } #play { order: 6; } #fwd { order: 7; }
  .modes .btn { max-width: none; }
  .btn.big { min-width: 56px; font-size: 18px; }
  .clock { order: 8; padding: 0 10px 0 4px; align-items: center; flex: 0 0 auto; }
  .clock .t { font-size: 24px; }
  .err { order: 9; flex: 0 0 100%; }
}
`;

class NvrPlaybackCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    // Build our own tree once and keep references: other code (card-mod)
    // may add nodes to this shadow root, so never rely on its first child.
    const style = document.createElement("style");
    style.textContent = STYLE;
    const card = document.createElement("ha-card");
    card.innerHTML = `
      <div class="cams" id="cams"></div>
      <div class="stage" id="stage">
        <div class="pz" id="pz">
          <video id="v0" playsinline muted preload="auto"></video>
          <video id="v1" class="hidden" playsinline muted preload="auto"></video>
          <div class="live" id="live" hidden></div>
        </div>
        <button class="pzreset" id="pzReset" hidden title="Back to the whole picture">1×</button>
        <div class="msg" id="msg" hidden></div>
      </div>
      <div id="loader" hidden></div>
      <div class="bar">
        <select class="camsel" id="camSel" aria-label="Camera"></select>
        <div class="modes">
          <button class="btn" id="liveBtn" title="Live view">● Live</button>
          <button class="btn" id="pbBtn" title="Playback"><ha-icon icon="mdi:history"></ha-icon>Playback</button>
        </div>
        <div class="clock"><span class="t" id="clockT">--:--:--</span><span class="d" id="clockD"></span></div>
      </div>
      <div id="pbctl">
      <div class="tl" id="tl"><canvas id="cv"></canvas></div>
      <div class="row">
        <button class="btn" id="zoomOut" title="Zoom out"><ha-icon icon="mdi:magnify-minus-outline"></ha-icon></button>
        <button class="btn" id="back" title="Back 10 seconds"><ha-icon icon="mdi:rewind-10"></ha-icon></button>
        <button class="btn big" id="play" title="Play"><ha-icon icon="mdi:play"></ha-icon></button>
        <button class="btn" id="fwd" title="Forward 10 seconds"><ha-icon icon="mdi:fast-forward-10"></ha-icon></button>
        <button class="btn" id="zoomIn" title="Zoom in"><ha-icon icon="mdi:magnify-plus-outline"></ha-icon></button>
      </div>
      <div class="row">
        <div class="seg" id="speeds"></div>
        <div class="seg" id="quality">
          <button class="btn" data-q="auto">Auto</button><button class="btn" data-q="hd">HD</button><button class="btn" data-q="sd">SD</button>
        </div>
      </div>
      <div class="pick">
        <button class="btn" id="prevDay" title="Previous day"><ha-icon icon="mdi:chevron-left"></ha-icon></button>
        <input type="date" id="date">
        <button class="btn" id="nextDay" title="Next day"><ha-icon icon="mdi:chevron-right"></ha-icon></button>
        <input type="time" id="time" step="1">
        <button class="btn" id="go">Go</button>
      </div>
      </div>
      <div class="err" id="err"></div>`;
    this.shadowRoot.append(style, card);
    this.$ = (id) => card.querySelector("#" + id);
    this._videos = [this.$("v0"), this.$("v1")];
    this._act = 0;
    this._cur = null; // active chunk: {cs, len, lead, dur}
    this._next = null; // preloaded chunk in the hidden video
    this._token = 0;
    this._rate = 1;
    this._zoom = 2;
    this._playing = false;
    this._segments = [];
    this._quality = localStorage.getItem("nvr_playback_quality") || "auto";
    this._signed = new Map();
    // Cameras whose sub-stream is not recorded: always use the main stream.
    this._noSd = new Set();
  }

  setConfig(config) {
    this._config = { ...config };
    // fill (stretch to the box, as the Security pop-ups do), contain or cover
    // Sideways phone: the 32:9 picture area would stretch 16:9 cameras, so fit them without stretching.
    if (!this._landMq) {
      this._landMq = window.matchMedia("(max-height: 500px) and (orientation: landscape)");
      this._landMq.addEventListener("change", () => this._applyFit());
    }
    this._applyFit();
  }

  getCardSize() { return 12; }
  getGridOptions() { return { columns: "full", rows: "auto" }; }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._init();
    else if (this._streamEl) {
      this._streamEl.hass = hass;
      const st = hass.states[this._liveEntityId];
      if (st && st !== this._streamEl.stateObj) this._streamEl.stateObj = st;
    }
  }

  connectedCallback() {
    this._ro = new ResizeObserver(() => this._draw());
    this._ro.observe(this.$("tl"));
    if (this._live && this._info && !this._streamEl) this._enterLive();
  }

  disconnectedCallback() {
    this._ro?.disconnect();
    this._videos.forEach((v) => v.pause());
    this._playing = false;
    // Stop streaming while the card is off screen; it resumes on return.
    if (this._live) this._stopLiveStream();
  }

  // ---------- setup ----------

  async _init() {
    this._wire();
    this._renderSpeeds();
    this._renderQuality();
    try {
      this._info = await this._hass.callApi("GET", `${API}/info`);
    } catch (err) {
      this._fail(`Could not reach NVR Playback: ${this._errText(err)}`);
      return;
    }
    const cams = this._info.cameras || [];
    if (!cams.length) { this._fail("The NVR reported no cameras."); return; }
    const wanted = Number(this._config.channel) || cams[0].channel;
    this._channel = cams.some((c) => c.channel === wanted) ? wanted : cams[0].channel;
    this._renderCams();
    const start = this._now() - 60;
    this._day = dayOf(start);
    this._setPickers(start);
    this._wall = start;
    await this._loadTimeline();
    this._renderQuality();
    if (this._config.start !== "playback" && this._liveEntity()) this._enterLive();
    else { this._renderLive(); this._loadAt(start, false); }
  }

  _wire() {
    this._videos.forEach((v, i) => {
      v.muted = true;
      v.playsInline = true;
      v.addEventListener("timeupdate", () => i === this._act && this._onTime());
      v.addEventListener("ended", () => i === this._act && this._advance());
      v.addEventListener("seeked", () => i === this._act && this._onSeeked());
      v.addEventListener("waiting", () => i === this._act && this._playing && this._busy(true));
      v.addEventListener("playing", () => i === this._act && this._busy(false));
    });
    this.$("play").addEventListener("click", () => this._togglePlay());
    this.$("liveBtn").addEventListener("click", () => (this._live ? null : this._enterLive()));
    // Playback starts paused 30 s back, so there is something to scrub from
    this.$("pbBtn").addEventListener("click", () => (this._live ? this._loadAt(this._now() - 30, false) : null));
    this.$("back").addEventListener("click", () => this._jump(-10));
    this.$("fwd").addEventListener("click", () => this._jump(10));
    this.$("zoomIn").addEventListener("click", () => this._setZoom(this._zoom + 1));
    this.$("zoomOut").addEventListener("click", () => this._setZoom(this._zoom - 1));
    this.$("prevDay").addEventListener("click", () => this._shiftDay(-1));
    this.$("nextDay").addEventListener("click", () => this._shiftDay(1));
    this.$("go").addEventListener("click", () => this._goPicked());
    this.$("date").addEventListener("change", () => this._goPicked());
    this.$("quality").addEventListener("click", (e) => {
      const q = e.target.closest("[data-q]")?.dataset.q;
      if (!q) return;
      this._quality = q;
      localStorage.setItem("nvr_playback_quality", q);
      this._renderQuality();
      this._reloadStream();
    });
    const cv = this.$("cv");
    cv.addEventListener("pointerdown", (e) => this._dragStart(e));
    cv.addEventListener("pointermove", (e) => this._dragMove(e));
    cv.addEventListener("pointerup", (e) => this._dragEnd(e));
    cv.addEventListener("pointercancel", (e) => this._dragEnd(e));
    this._pzInit();
  }

  // ---------- pinch to zoom on the picture ----------
  // Two fingers zoom (up to 6x) around the pinch point; one finger pans once zoomed;
  // double-tap (or double-click) or the 1x button goes back to the whole picture.
  // On a PC: ctrl + wheel / trackpad pinch zooms, drag pans. At 1x a one-finger swipe still scrolls the page.

  _pzInit() {
    this._pz = { s: 1, x: 0, y: 0 };
    const st = this.$("stage");
    const pt = (t) => { const r = st.getBoundingClientRect(); return { x: t.clientX - r.left, y: t.clientY - r.top }; };
    let g = null, lastTap = 0;
    st.addEventListener("touchstart", (e) => {
      if (e.touches.length === 2) {
        const a = pt(e.touches[0]), b = pt(e.touches[1]);
        g = { pinch: true, d: Math.hypot(a.x - b.x, a.y - b.y) || 1, m: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, ...this._pz };
        e.preventDefault();
      } else if (e.touches.length === 1) {
        const a = pt(e.touches[0]);
        g = { pinch: false, p: a, ...this._pz };
        const now = Date.now();
        if (now - lastTap < 300) { this._pzSet(this._pz.s > 1 ? 1 : 2.5, a); lastTap = 0; e.preventDefault(); g = null; return; }
        lastTap = now;
      }
    }, { passive: false });
    st.addEventListener("touchmove", (e) => {
      if (!g) return;
      if (g.pinch && e.touches.length >= 2) {
        const a = pt(e.touches[0]), b = pt(e.touches[1]);
        const m = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
        const s = Math.max(1, Math.min(6, g.s * Math.hypot(a.x - b.x, a.y - b.y) / g.d));
        this._pzApply(s, m.x - ((g.m.x - g.x) / g.s) * s, m.y - ((g.m.y - g.y) / g.s) * s);
        e.preventDefault();
      } else if (!g.pinch && e.touches.length === 1 && this._pz.s > 1) {
        const a = pt(e.touches[0]);
        this._pzApply(this._pz.s, g.x + a.x - g.p.x, g.y + a.y - g.p.y);
        e.preventDefault();
      }
    }, { passive: false });
    const end = (e) => {
      if (e.touches.length === 1 && g && g.pinch) { const a = pt(e.touches[0]); g = { pinch: false, p: a, ...this._pz }; }
      else if (!e.touches.length) g = null;
    };
    st.addEventListener("touchend", end);
    st.addEventListener("touchcancel", end);
    st.addEventListener("wheel", (e) => {
      if (!e.ctrlKey && this._pz.s === 1) return;
      e.preventDefault();
      this._pzSet(this._pz.s * Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), pt(e));
    }, { passive: false });
    let md = null;
    st.addEventListener("mousedown", (e) => { if (this._pz.s > 1 && e.button === 0) { md = { p: pt(e), ...this._pz }; e.preventDefault(); } });
    window.addEventListener("mousemove", (e) => { if (md) { const a = pt(e); this._pzApply(md.s, md.x + a.x - md.p.x, md.y + a.y - md.p.y); } });
    window.addEventListener("mouseup", () => { md = null; });
    st.addEventListener("dblclick", (e) => this._pzSet(this._pz.s > 1 ? 1 : 2.5, pt(e)));
    this.$("pzReset").addEventListener("click", (e) => { e.stopPropagation(); this._pzReset(); });
    // Turning the phone changes the picture's shape: start again from the whole picture
    let lastW = 0;
    new ResizeObserver(() => { const w = st.clientWidth; if (lastW && w !== lastW) this._pzReset(); lastW = w; }).observe(st);
  }

  // Zoom to scale s keeping the picture point under p (stage px) where it is.
  _pzSet(s, p) {
    const z = this._pz;
    s = Math.max(1, Math.min(6, s));
    this._pzApply(s, p.x - ((p.x - z.x) / z.s) * s, p.y - ((p.y - z.y) / z.s) * s);
  }

  // Keep the picture covering the stage, then draw.
  _pzApply(s, x, y) {
    const st = this.$("stage");
    const w = st.clientWidth, h = st.clientHeight;
    s = Math.max(1, Math.min(6, s));
    x = Math.min(0, Math.max(w * (1 - s), x));
    y = Math.min(0, Math.max(h * (1 - s), y));
    if (s < 1.02) { s = 1; x = 0; y = 0; }
    this._pz = { s, x, y };
    this.$("pz").style.transform = s === 1 ? "" : `translate(${x}px, ${y}px) scale(${s})`;
    const b = this.$("pzReset");
    b.hidden = s === 1;
    b.textContent = s === 1 ? "1×" : `${s.toFixed(1)}× · reset`;
  }

  _fitMode() {
    return this._landMq && this._landMq.matches ? "contain" : this._config.fit || "fill";
  }

  _applyFit() {
    const f = this._fitMode();
    this.style.setProperty("--nvr-fit", f);
    if (this._streamEl) this._streamEl.fitMode = f;
  }

  _pzReset() { if (this._pz) this._pzApply(1, 0, 0); }

  // ---------- helpers ----------

  _now() {
    const tz = this._info?.time_zone || this._hass.config.time_zone;
    const f = new Intl.DateTimeFormat("en-GB", {
      timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    });
    const p = Object.fromEntries(f.formatToParts(new Date()).map((x) => [x.type, x.value]));
    return naive(+p.year, +p.month, +p.day, +p.hour, +p.minute, +p.second);
  }

  get _wantedStream() {
    if (this._quality === "hd") return 1;
    if (this._quality === "sd") return 2;
    try {
      const internal = this._info?.internal_url && new URL(this._info.internal_url).origin;
      return internal && internal === location.origin ? 1 : 2;
    } catch (e) { return 2; }
  }

  get _stream() {
    return this._noSd.has(this._channel) ? 1 : this._wantedStream;
  }

  get _chunkLen() { return (this._info?.chunk_seconds || {})[this._stream] || 60; }

  _errText(err) {
    return err?.body?.message || err?.message || err?.error || (typeof err === "string" ? err : JSON.stringify(err));
  }

  _fail(text) { this.$("err").textContent = text; this._message(null); }

  _message(text, spinner = false) {
    const m = this.$("msg");
    if (!text) { m.hidden = true; return; }
    m.hidden = false;
    m.innerHTML = (spinner ? '<div class="spinner"></div>' : "") + `<span>${text}</span>`;
  }

  _busy(on) { this._message(on ? "Loading…" : null, true); }

  get _video() { return this._videos[this._act]; }
  get _spare() { return this._videos[this._act ^ 1]; }

  _wallOf(chunk, t) { return chunk.cs - chunk.lead + t; }

  // ---------- rendering ----------

  _renderCams() {
    const box = this.$("cams");
    box.innerHTML = "";
    box.style.setProperty("--nvr-cols", String(Math.max(1, Math.ceil(this._info.cameras.length / 2))));
    for (const c of this._info.cameras) {
      const b = document.createElement("button");
      b.className = "chip";
      b.textContent = c.name;
      b.setAttribute("aria-pressed", String(c.channel === this._channel));
      b.addEventListener("click", () => this._setChannel(c.channel));
      box.appendChild(b);
    }
    // The same cameras as a dropdown, for the compact sideways view
    const sel = this.$("camSel");
    sel.innerHTML = "";
    for (const c of this._info.cameras) {
      const o = document.createElement("option");
      o.value = String(c.channel);
      o.textContent = c.name;
      o.selected = c.channel === this._channel;
      sel.appendChild(o);
    }
    if (!sel._wired) { sel._wired = true; sel.addEventListener("change", () => this._setChannel(Number(sel.value))); }
  }

  _renderSpeeds() {
    const box = this.$("speeds");
    box.innerHTML = "";
    for (const s of SPEEDS) {
      const b = document.createElement("button");
      b.className = "btn" + (s === this._rate ? " on" : "");
      b.textContent = (s === 0.5 ? "½" : s) + "×";
      b.addEventListener("click", () => this._setRate(s));
      box.appendChild(b);
    }
  }

  _renderQuality() {
    const stream = this._info ? this._stream : null;
    this.$("quality").querySelectorAll("[data-q]").forEach((b) => {
      const q = b.dataset.q;
      b.classList.toggle("on", q === this._quality);
      if (q === "auto") b.textContent = stream ? `Auto (${stream === 1 ? "HD" : "SD"})` : "Auto";
      if (q === "sd") b.textContent = this._info && this._noSd.has(this._channel) ? "SD –" : "SD";
    });
  }

  _renderPlay() {
    const icon = this._live || this._playing ? "pause" : "play";
    this.$("play").innerHTML = `<ha-icon icon="mdi:${icon}"></ha-icon>`;
  }

  _setPickers(s) {
    this.$("date").value = dateStr(s);
    this.$("time").value = timeStr(s);
  }

  _renderClock(s) {
    this.$("clockT").textContent = timeStr(s);
    const d = this.$("clockD");
    d.textContent = longDate(s);
    if (this._live) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = " · LIVE";
      d.appendChild(badge);
    }
  }

  _draw() {
    const cv = this.$("cv");
    const w = cv.clientWidth, h = cv.clientHeight;
    if (!w) return;
    const dpr = window.devicePixelRatio || 1;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const cs = getComputedStyle(this);
    const primary = cs.getPropertyValue("--primary-color").trim() || "#03a9f4";
    const text = cs.getPropertyValue("--primary-text-color").trim() || "#fff";
    const sub = cs.getPropertyValue("--secondary-text-color").trim() || "#999";
    const bg = cs.getPropertyValue("--secondary-background-color").trim() || "#222";

    const span = ZOOMS[this._zoom];
    const focus = this._drag ? this._drag.t : (this._wall ?? this._day);
    let v0 = this._drag ? this._drag.v0 : focus - span / 2;
    v0 = Math.max(this._day, Math.min(v0, this._day + DAY - span));
    this._view = v0;
    const x = (t) => ((t - v0) / span) * w;

    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    // recordings
    const barTop = 22, barH = h - 30;
    ctx.globalAlpha = 0.85;
    ctx.fillStyle = primary;
    for (const [a, b] of this._segments) {
      if (b < v0 || a > v0 + span) continue;
      const xa = Math.max(0, x(a)), xb = Math.min(w, x(b));
      ctx.fillRect(xa, barTop, Math.max(1, xb - xa), barH);
    }
    ctx.globalAlpha = 1;

    // ticks + labels
    const step = TICKS.find((t) => (t / span) * w >= 64) || 21600;
    ctx.font = "13px system-ui, -apple-system, sans-serif";
    ctx.textBaseline = "top";
    ctx.textAlign = "center";
    for (let t = Math.ceil(v0 / step) * step; t <= v0 + span; t += step) {
      const xx = x(t);
      ctx.fillStyle = sub;
      ctx.fillRect(xx, barTop - 4, 1, 4 + barH);
      if (xx > 18 && xx < w - 18) {
        ctx.fillStyle = text;
        ctx.fillText(timeStr(t, step < 60), xx, 3);
      }
    }

    // playhead
    if (this._wall != null || this._drag) {
      const px = x(this._drag ? this._drag.t : this._wall);
      ctx.fillStyle = "#ff5252";
      ctx.fillRect(px - 1, barTop - 6, 3, barH + 10);
      ctx.beginPath();
      ctx.moveTo(px - 6, barTop - 8); ctx.lineTo(px + 7, barTop - 8); ctx.lineTo(px + 0.5, barTop - 1);
      ctx.fill();
    }
  }

  // ---------- data ----------

  async _loadTimeline() {
    const ch = this._channel, st = this._stream, day = this._day;
    try {
      const r = await this._hass.callApi("GET", `${API}/timeline/${ch}/${st}/${dateStr(day)}`);
      if (ch !== this._channel || st !== this._stream || day !== this._day) return;
      this._segments = r.segments.map((s) => [parseIso(s.start), parseIso(s.end)]);
      if (st === 2 && !this._segments.length && !this._noSd.has(ch)) {
        // This camera keeps no sub-stream recording that day: use HD for it.
        this._noSd.add(ch);
        this._renderQuality();
        await this._loadTimeline();
        return;
      }
      if (st === 1 || this._segments.length) this.$("err").textContent = "";
    } catch (err) {
      this._segments = [];
      this.$("err").textContent = `Timeline: ${this._errText(err)}`;
    }
    this._draw();
  }

  async _prepare(cs, stream = this._stream, channel = this._channel) {
    const len = (this._info.chunk_seconds || {})[stream] || 60;
    const meta = await this._hass.callApi("GET", `${API}/prepare/${channel}/${stream}/${stamp(cs)}/${len}`);
    return { cs, len, lead: meta.lead, dur: meta.duration, path: meta.path, stream, channel };
  }

  async _sign(path) {
    const hit = this._signed.get(path);
    if (hit && hit.until > Date.now()) return hit.url;
    const { path: url } = await this._hass.callWS({ type: "auth/sign_path", path, expires: 3600 });
    this._signed.set(path, { url, until: Date.now() + 50 * 60 * 1000 });
    return url;
  }

  _nextRecordingAfter(t) {
    const seg = this._segments.find(([a, b]) => b > t + 1);
    if (!seg) return null;
    return Math.max(seg[0], t);
  }

  // ---------- playback ----------

  async _loadAt(t, autoplay = this._playing) {
    if (this._live) this._leaveLive();
    const token = ++this._token;
    this._next = null;
    this._spare.removeAttribute("src");
    this._spare.load();
    this._wall = t;
    this._renderClock(t);
    this._draw();
    this._message("Loading…", true);
    const len = this._chunkLen;
    const cs = Math.floor(t / len) * len;
    let chunk;
    try {
      chunk = await this._prepare(cs);
    } catch (err) {
      if (token !== this._token) return;
      if (err?.status_code === 404 || /no_recording/.test(this._errText(err))) {
        const nxt = this._nextRecordingAfter(cs + len - 1);
        if (nxt != null && nxt > t) { this._loadAt(nxt, autoplay); return; }
        this._message("No recording at this time");
        this._playing = false;
        this._renderPlay();
        return;
      }
      this._message(`Could not load: ${this._errText(err)}`);
      return;
    }
    if (token !== this._token) return;
    const url = await this._sign(chunk.path);
    if (token !== this._token) return;
    const v = this._video;
    await this._loadVideo(v, url, Math.max(0, t - (chunk.cs - chunk.lead)));
    if (token !== this._token) return;
    this._cur = chunk;
    v.classList.remove("hidden");
    this._spare.classList.add("hidden");
    v.playbackRate = this._rate;
    this._playing = autoplay;
    this._renderPlay();
    this._message(null);
    if (autoplay) v.play().catch(() => this._pausedByBrowser());
    this._prefetch();
  }

  _loadVideo(v, url, offset) {
    return new Promise((resolve) => {
      const done = () => {
        v.removeEventListener("loadedmetadata", onMeta);
        v.removeEventListener("error", onErr);
        resolve();
      };
      const onMeta = () => {
        try { v.currentTime = Math.min(offset, Math.max(0, v.duration - 0.2)); } catch (e) { /* ignore */ }
        done();
      };
      const onErr = () => done();
      v.addEventListener("loadedmetadata", onMeta);
      v.addEventListener("error", onErr);
      v.src = url;
      v.load();
    });
  }

  async _prefetch() {
    const cur = this._cur;
    if (!cur) return;
    const token = this._token;
    const ncs = cur.cs + cur.len;
    if (ncs > this._now()) return;
    // At high speed, also warm the one after (server-side only).
    if (this._rate >= 4 && ncs + cur.len < this._now()) this._prepare(ncs + cur.len, cur.stream, cur.channel).catch(() => {});
    let chunk;
    try {
      chunk = await this._prepare(ncs, cur.stream, cur.channel);
    } catch (err) {
      return; // gap or error: _advance will search for the next recording
    }
    if (token !== this._token || this._cur !== cur) return;
    const url = await this._sign(chunk.path);
    if (token !== this._token || this._cur !== cur) return;
    const spare = this._spare;
    spare.classList.add("hidden");
    await this._loadVideo(spare, url, Math.max(0, chunk.lead));
    if (token !== this._token || this._cur !== cur) return;
    spare.playbackRate = this._rate;
    this._next = chunk;
  }

  _onTime() {
    if (!this._cur || this._drag) return;
    const wall = this._wallOf(this._cur, this._video.currentTime);
    this._wall = wall;
    this._renderClock(wall);
    if (dayOf(wall) !== this._day) {
      this._day = dayOf(wall);
      this._setPickers(wall);
      this._loadTimeline();
    }
    this._draw();
    if (this._playing && wall >= this._cur.cs + this._cur.len - 0.05) this._advance();
  }

  _advance() {
    if (this._advancing || !this._cur) return;
    this._advancing = true;
    try {
      const cur = this._cur;
      const next = this._next;
      const spare = this._spare;
      if (next && next.cs === cur.cs + cur.len && spare.readyState >= 1) {
        spare.playbackRate = this._rate;
        spare.classList.remove("hidden");
        this._video.classList.add("hidden");
        this._video.pause();
        this._act ^= 1;
        this._cur = next;
        this._next = null;
        if (this._playing) spare.play().catch(() => this._pausedByBrowser());
        this._prefetch();
      } else {
        this._loadAt(cur.cs + cur.len, this._playing);
      }
    } finally {
      this._advancing = false;
    }
  }

  _pausedByBrowser() {
    this._playing = false;
    this._renderPlay();
  }

  _togglePlay() {
    if (this._live) { this._loadAt(this._now() - 15, false); return; }
    if (!this._cur) { if (this._wall != null) this._loadAt(this._wall, true); return; }
    this._playing = !this._playing;
    this._renderPlay();
    if (this._playing) this._video.play().catch(() => this._pausedByBrowser());
    else this._video.pause();
  }

  _setRate(r) {
    this._rate = r;
    this._videos.forEach((v) => (v.playbackRate = r));
    this._renderSpeeds();
    if (r >= 4) this._prefetch();
  }

  _seekWall(t) {
    const c = this._cur;
    if (c && t >= c.cs - c.lead && t <= c.cs - c.lead + c.dur - 0.2 && c.stream === this._stream && c.channel === this._channel) {
      this._seekLocal(t - (c.cs - c.lead));
      this._wall = t;
      this._renderClock(t);
      this._draw();
      return true;
    }
    return false;
  }

  _seekLocal(local) {
    const v = this._video;
    if (v.seeking) { this._pendingSeek = local; return; }
    v.currentTime = local;
  }

  _onSeeked() {
    if (this._pendingSeek != null) {
      const p = this._pendingSeek;
      this._pendingSeek = null;
      this._video.currentTime = p;
    }
  }

  _jump(delta) {
    if (this._live && delta > 0) return;
    const t = (this._wall ?? this._now()) + delta;
    // Back 10 s always plays from there, even if it was paused or live
    const play = delta < 0 || this._playing;
    if (this._seekWall(t)) {
      if (play && !this._playing) {
        this._playing = true;
        this._renderPlay();
        this._video.play().catch(() => this._pausedByBrowser());
      }
    } else this._loadAt(t, play);
  }

  _setZoom(z) {
    this._zoom = Math.max(0, Math.min(ZOOMS.length - 1, z));
    this._draw();
  }

  async _setChannel(ch) {
    if (ch === this._channel) return;
    this._channel = ch;
    this._pzReset();
    this._renderCams();
    this._renderQuality();
    // Timeline first: it finds out whether this camera records SD at all.
    if (this._live) {
      this._loadTimeline();
      if (this._liveEntity()) this._enterLive();
      else this._loadAt(this._now() - 60, false);
      return;
    }
    await this._loadTimeline();
    this._renderQuality();
    this._loadAt(this._wall ?? this._now() - 60);
  }

  async _reloadStream() {
    this._renderQuality();
    await this._loadTimeline();
    this._renderQuality();
    if (!this._live) this._loadAt(this._wall ?? this._now() - 60);
  }

  _shiftDay(n) {
    const keep = (this._wall ?? this._day) - this._day;
    this._day += n * DAY;
    const t = Math.min(this._day + keep, this._now() - 30);
    this._setPickers(t);
    this._loadTimeline();
    this._loadAt(t, true);
  }

  _goPicked() {
    const d = this.$("date").value, tm = this.$("time").value || "00:00:00";
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) return;
    const [h, mi, s] = tm.split(":").map((n) => +n || 0);
    const t = naive(+d.slice(0, 4), +d.slice(5, 7), +d.slice(8, 10), h, mi, s);
    const day = dayOf(t);
    if (day !== this._day) { this._day = day; this._loadTimeline(); }
    // A picked time plays as soon as it has loaded
    this._loadAt(t, true);
  }

  // ---------- live ----------

  // The Home Assistant camera entity for an NVR channel: from the card's
  // live_entities map, else the camera named "<channel name>" or
  // "<channel name> camera".
  _liveEntity(ch = this._channel) {
    const map = this._config.live_entities || {};
    const mapped = map[ch] ?? map[String(ch)];
    if (mapped && this._hass.states[mapped]) return mapped;
    const cam = (this._info?.cameras || []).find((c) => c.channel === ch);
    const name = (cam?.name || "").toLowerCase();
    if (!name) return null;
    const ids = Object.keys(this._hass.states).filter((id) => id.startsWith("camera."));
    const fn = (id) => (this._hass.states[id].attributes.friendly_name || "").toLowerCase();
    return ids.find((id) => fn(id) === name) || ids.find((id) => fn(id) === `${name} camera`) || null;
  }

  async _streamElementReady() {
    if (customElements.get("ha-camera-stream")) return true;
    // The stream element loads lazily with HA's camera cards: render one
    // off screen to pull it in.
    try {
      const helpers = await window.loadCardHelpers?.();
      if (helpers) {
        const card = await helpers.createCardElement({
          type: "picture-entity", entity: this._liveEntityId, camera_view: "live",
          show_name: false, show_state: false,
        });
        card.hass = this._hass;
        const box = this.$("loader");
        box.replaceChildren(card);
        box.hidden = false;
        box.style.cssText = "position:absolute;width:1px;height:1px;overflow:hidden;opacity:0;pointer-events:none";
      }
    } catch (e) { /* fall through */ }
    await Promise.race([
      customElements.whenDefined("ha-camera-stream"),
      new Promise((r) => setTimeout(r, 8000)),
    ]);
    this.$("loader").replaceChildren();
    return !!customElements.get("ha-camera-stream");
  }

  async _enterLive() {
    const entity = this._liveEntity();
    if (!entity) { this._fail("No live camera found for this channel."); return; }
    const token = ++this._token;
    this._live = true;
    this._liveEntityId = entity;
    this._next = null;
    this._playing = false;
    this._videos.forEach((v) => { v.pause(); v.classList.add("hidden"); });
    this._renderLive();
    this._renderPlay();
    this._message("Connecting…", true);
    if (!(await this._streamElementReady())) {
      if (token !== this._token) return;
      this._message("Live view is not available here.");
      return;
    }
    if (token !== this._token || !this._live) return;
    this._stopLiveStream();
    const el = document.createElement("ha-camera-stream");
    el.hass = this._hass;
    el.stateObj = this._hass.states[entity];
    el.muted = true;
    el.controls = false;
    el.allowExoPlayer = true;
    el.fitMode = this._fitMode();
    el.addEventListener("streams", () => this._message(null));
    el.addEventListener("load", () => this._message(null));
    this._streamEl = el;
    const box = this.$("live");
    box.replaceChildren(el);
    box.hidden = false;
    setTimeout(() => token === this._token && this._live && this._message(null), 1500);
    this._liveTick();
    this._tick = setInterval(() => this._liveTick(), 1000);
  }

  _liveTick() {
    const now = this._now();
    this._wall = now;
    this._renderClock(now);
    if (dayOf(now) !== this._day) {
      this._day = dayOf(now);
      this._setPickers(now);
      this._loadTimeline();
    } else if (!this._tlAt || Date.now() - this._tlAt > 60000) {
      this._tlAt = Date.now();
      this._loadTimeline();
    }
    this._draw();
  }

  _stopLiveStream() {
    clearInterval(this._tick);
    this._tick = null;
    this._streamEl?.remove();
    this._streamEl = null;
  }

  _leaveLive() {
    this._live = false;
    this._stopLiveStream();
    this.$("live").hidden = true;
    this._message(null);
    if (this._cur) this._video.classList.remove("hidden");
    this._renderLive();
  }

  _renderLive() {
    const b = this.$("liveBtn");
    b.classList.toggle("on", false);
    b.classList.toggle("liveon", !!this._live);
    b.classList.toggle("off", !this._liveEntity());
    this.$("pbBtn").classList.toggle("on", !this._live);
    // Timeline, transport, speed/quality and date picker only in playback
    this.$("pbctl").hidden = !!this._live;
    // Speed means nothing for a live picture.
    this.$("speeds").classList.toggle("off", !!this._live);
    this.$("fwd").classList.toggle("off", !!this._live);
    this.$("clockD").innerHTML = "";
    if (this._wall != null) this._renderClock(this._wall);
  }

  // ---------- timeline dragging ----------

  _tAt(e) {
    const r = this.$("cv").getBoundingClientRect();
    const span = ZOOMS[this._zoom];
    const fx = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
    return Math.max(this._day, Math.min(this._day + DAY - 1, this._view + fx * span));
  }

  _dragStart(e) {
    e.preventDefault();
    if (this._live) this._leaveLive();
    this.$("cv").setPointerCapture(e.pointerId);
    const wasPlaying = this._playing;
    if (wasPlaying) this._video.pause();
    this._drag = { v0: this._view, t: this._tAt(e), wasPlaying };
    this._scrubTo(this._drag.t);
  }

  _dragMove(e) {
    if (!this._drag) return;
    this._drag.t = this._tAt(e);
    this._scrubTo(this._drag.t);
  }

  _scrubTo(t) {
    this._renderClock(t);
    this._seekWall(t);
    this._draw();
  }

  _dragEnd(e) {
    if (!this._drag) return;
    const { t } = this._drag;
    this._drag = null;
    this._setPickers(t);
    // Letting go of the timeline always plays from that point, even if it was paused
    if (this._seekWall(t)) {
      this._playing = true;
      this._renderPlay();
      this._video.play().catch(() => this._pausedByBrowser());
      this._prefetch();
    } else {
      this._loadAt(t, true);
    }
    this._draw();
  }
}

if (!customElements.get("nvr-playback-card")) {
  customElements.define("nvr-playback-card", NvrPlaybackCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "nvr-playback-card")) {
  window.customCards.push({
    type: "nvr-playback-card",
    name: "NVR Playback",
    description: "Scrub, pick a date and time, and speed up NVR recordings.",
  });
}
console.info(`%c NVR-PLAYBACK-CARD %c ${VERSION} `, "background:#03a9f4;color:#fff", "");
