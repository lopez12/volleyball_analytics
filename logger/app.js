/* ===================================================================
 * Registro de Partido — Setup / Onboarding flow (Brief 2).
 *
 * Retains the Brief 1 hash navigation and adds the pre-analysis setup
 * wizard: team/roster selection (from docs/datasets.json, with a manual
 * fallback), match metadata (opponent + NN order index + type), and
 * per-set video URLs + scores. Produces a session object handed to the
 * Analysis screen (Brief 3) and autosaves the draft to IndexedDB so
 * setup survives a reload.
 *
 * In-browser validation mirrors validate_logs.py so a completed session
 * can only produce a log that passes QA: roster numbers valid (R2),
 * `@set` format V-R (R3), and `@youtube` URL rule (R6). All logic lives
 * in this one file (no frameworks, no bundler).
 * =================================================================== */
(function () {
  'use strict';

  // ---------------------------------------------------------------
  // Constants (grammar mirrors analytics.py / validate_logs.py)
  // ---------------------------------------------------------------
  var SCREENS = ['home', 'setup', 'analysis', 'review'];
  var DEFAULT_SCREEN = 'home';
  var RE_YT = /^https?:\/\/(www\.)?(youtube\.com|youtu\.be)\//i;   // R6
  var RE_OUTCOME = /^@(won|lost)(?::(re|se))?$/i;    // mirrors analytics._parse_outcome_token
  var RE_PLAY = /^(\d*)([SREADB])([#+!\-])$/i;       // mirrors analytics._RE_ANY
  var RE_TS = /^@t:(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?$/i;   // mirrors analytics._RE_TIMESTAMP
  var RE_START = /^@start:\s*(\d+)-(\d+)$/i;   // source: analytics.py _RE_START
  var RE_ROLE = /^@role:\s*(\d+=[A-Za-z]+(?:\s*,\s*\d+=[A-Za-z]+)*)\s*$/i;   // source: analytics.py _RE_ROLE
  var DATASET_CANDIDATES = ['../datasets.json', 'datasets.json'];
  var DB_NAME = 'registro-partido';
  var DB_VERSION = 1;
  var STORE = 'drafts';
  var MANUAL_KEY = '__manual__';
  var RECENT_RALLY_LIMIT = 10;   // rallies shown before older ones collapse
  // Seconds subtracted from an auto-captured reception start; tune against representative videos.
  var RECEPTION_LEAD_IN_SECS = 4;
  // Phase 1 assisted review constants (#77 v1, mirror video_ai/contacts.py & feedback.py).
  var VA_SCHEMA_VERSION = 1;
  var VA_SUGGESTIONS_KIND = 'va-suggestions';
  var VA_FEEDBACK_KIND = 'va-feedback';
  var VA_TOUCHES_KIND = 'va-touch-times';
  var VA_LANDINGS_KIND = 'va-landings';
  var VA_TOUCH_REVIEW_KIND = 'va-touch-review';
  var VA_TOUCH_REVIEW_V2_SCHEMA_VERSION = 2;
  var VA_TOUCH_PREFILL_KIND = 'va-touch-prefill';
  var VA_TOUCH_PREFILL_SCHEMA_VERSION = 1;
  var TR_PREROLL_S = 4.0;
  var TR_POSTROLL_S = 2.0;
  var TR_ENTRY_RATE = 0.25;
  var TR_PRE_SLACK_S = 10.0;
  var TR_POST_SLACK_S = 15.0;
  var TR_OPEN_END_SLACK_S = 60.0;
  var TR_MAX_BYTES = 200 * 1024;
  var TR_SKIP_REASONS = ['not_visible', 'log_mismatch'];
  var TR_VALID_SOURCES = ['human', 'prefill', 'prefill_adjusted'];
  var TR_PREFILL_CONFIDENCE_THRESHOLD = 0.5;
  var TR_PREFILL_ADJUST_WINDOW_S = 0.30;
  var TR_PREFILL_NEARBY_WINDOW_S = 0.50;
  var TR_FORBIDDEN_KEYS = [
    'jersey', 'team', 'action', 'grade', 'outcome', 'zone', 'source', 'contact_id'
  ];
  var DEFAULT_VIDEO_FPS = 30;
  var VIDEO_RATES = [0.25, 0.5, 1];
  var LANDING_KINDS = ['floor', 'net', 'not_visible', 'none'];
  var LANDING_KIND_LABELS = {
    floor: 'Piso',
    net: 'Red',
    not_visible: 'No visible',
    none: 'Sin caída'
  };
  var LANDING_KIND_ICONS = {
    floor: '📍',
    net: '🕸',
    not_visible: '👁',
    none: '⊘'
  };
  var COURT_WIDTH_M = 9.0;
  var COURT_LENGTH_M = 18.0;
  var CENTER_Y_M = 9.0;
  var ATTACK_LINE_FROM_NET_M = 3.0;
  var VA_TIMING_TOLERANCE_S = 0.15;
  var VA_HEX64 = /^[0-9a-f]{64}$/;
  var VA_FORBIDDEN_KEYS = ['grade', 'action', 'outcome', 'zone', 'coordinates', 'quality'];
  var VA_DELETE_REASONS = [
    ['pickup', 'Recogida'],
    ['opponent', 'Rival'],
    ['duplicate', 'Duplicado'],
    ['other', 'Otro']
  ];
  var VA_REASON_LABELS = {
    low_contact_confidence: 'Contacto dudoso',
    low_id_confidence: 'Confianza baja',
    occluded_number: 'Número oculto',
    simultaneous_contact: 'Contacto simultáneo',
    team_unknown: 'Equipo desconocido',
    lineup_unknown: 'Alineación desconocida',
    inferred: 'Inferido'
  };
  var VA_ROTATION_LABELS = {
    unknown: 'Rotación desconocida',
    unknown_first_server: 'Primer saque desconocido',
    unknown_start_rotation: 'Rotación inicial desconocida'
  };

  // ---------------------------------------------------------------
  // Module state
  // ---------------------------------------------------------------
  var datasetIndex = {};   // 'team_slug/tournament_slug' -> manifest entry
  var draft = null;        // current in-progress setup draft (form state)
  var session = null;      // built session handed to Analysis (Brief 3)
  var analysis = null;     // in-progress tagging state (persisted on the draft)
  var sel = { player: null, action: null };  // transient entry-machine selection
  var numBuf = '';         // keyboard digit accumulator for player numbers
  var saveTimer = null;
  var ralliesExpanded = false;   // transient: reveal collapsed older rallies
  var vaSelectedKey = null;      // transient: selected assisted touch key
  var vaAddOpen = false;         // transient: inline add-touch form open
  var vaAddDraft = null;         // transient: { jersey, t, note, error }
  var vaNotice = null;           // transient: { kind: 'error'|'warn'|'info', lines: [] }
  var vaEditorError = '';        // transient: inline error inside chip editor
  var localVideos = {};          // transient: setIdx -> { url, name, width, height, state, probed, errorMsg }
  var pendingImports = { log: null, suggestions: null, 'touch-review': null, 'touch-prefill': null }; // mirrored on draft
  var pendingImportNotice = '';  // transient: notice when replacing a queued file of the same kind
  var pendingImportMismatch = false;  // transient: mismatch descriptor awaiting user action on #setup
  var pendingLocalVideoSetIdx = null; // transient: target set for #review-tr-guide video picker
  var trAutoEnterSetIdx = null;  // transient: set index to enter touch mode once video metadata loads
  var landingPickMode = false;   // transient: click-capture overlay armed
  var landingPanelOpen = false;  // transient: manual landing panel toggle outside grading
  var landingError = '';         // transient: inline error inside landing panel
  var touchReviewMode = false;   // transient: exclusive touch-marking mode (#94 Step 2)
  var trSelected = null;         // transient: { list: 'own'|'rival'|'own_extra', idx }
  var trSelectedProposal = null; // transient: { list: 'own'|'rival', idx }
  var trCompleteConfirm = false; // transient: inline confirmation when rival proposals remain
  var trUndoStack = [];          // transient: snapshots of { tr, tp } for current rally
  var trError = '';              // transient: inline error inside touch-review panel
  var trNotice = '';             // transient: inline advisory notice inside touch-review panel
  var trAutoPaused = false;      // transient: auto-pause fired for current rally end+2s
  var trTimingPromptOpen = false; // transient: inline per-set offset/fps confirmation form
  var trTimingError = '';        // transient: inline validation error for offset/fps form

  // Video controller state (local <video> file or YouTube IFrame API).
  // Playback/capture/landing logic goes exclusively through `videoController`.
  var ytApiState = { loading: false, callbacks: [] };
  var video = { provider: null, player: null, el: null, mountedId: null, ready: false, rate: 1 };

  // ---------------------------------------------------------------
  // Small helpers
  // ---------------------------------------------------------------
  function byId(id) { return document.getElementById(id); }
  function noop() {}

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function setError(id, msg) {
    var el = byId(id);
    if (!el) return;
    el.textContent = msg || '';
    el.style.display = msg ? 'block' : 'none';
  }

  // ---------------------------------------------------------------
  // String helpers (mirror renderer.format_title round-trip)
  // ---------------------------------------------------------------
  function slugify(name) {
    return (name || '').toString().trim().toLowerCase()
      .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '');
  }

  function titleFromSlug(slug) {
    return slug.split('_').filter(Boolean).map(function (w) {
      return w.charAt(0).toUpperCase() + w.slice(1);
    }).join(' ');
  }

  function pad2(v) {
    var n = parseInt(v, 10);
    if (isNaN(n)) return '';
    return (n < 10 ? '0' : '') + n;
  }

  // Return 'YYYY-MM-DD' for a well-formed, real calendar date, else null.
  function normalizeDate(str) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec((str || '').trim());
    if (!m) return null;
    var y = +m[1], mo = +m[2], da = +m[3];
    var dt = new Date(Date.UTC(y, mo - 1, da));
    if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== da) {
      return null;
    }
    return m[1] + '-' + m[2] + '-' + m[3];
  }

  // ---------------------------------------------------------------
  // Navigation (Brief 1 behaviour, retained)
  // ---------------------------------------------------------------
  function currentScreen() {
    var name = (window.location.hash || '').replace(/^#/, '');
    return SCREENS.indexOf(name) !== -1 ? name : DEFAULT_SCREEN;
  }

  function render() {
    var active = currentScreen();

    var screens = document.querySelectorAll('.lg-screen');
    for (var i = 0; i < screens.length; i++) {
      screens[i].classList.toggle('is-active', screens[i].dataset.screen === active);
    }

    var links = document.querySelectorAll('.lg-navlink');
    for (var j = 0; j < links.length; j++) {
      links[j].classList.toggle('is-active', links[j].dataset.screen === active);
    }

    if (active === 'analysis') { ensureAnalysis(); renderAnalysis(); }
    else {
      if (touchReviewMode) {
        touchReviewMode = false;
        trResetTransient();
      }
      trTimingPromptOpen = false;
      trTimingError = '';
      trAutoEnterSetIdx = null;
      if (active === 'setup') renderSetupPendingBanner();
      if (active === 'review') { ensureAnalysis(); renderReview(); }
    }

    window.scrollTo(0, 0);
  }

  // ---------------------------------------------------------------
  // Draft model
  // ---------------------------------------------------------------
  function emptySet() { return { v: '', r: '', sv: '', sr: '', video: '' }; }

  function newDraft() {
    return {
      id: 'draft-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8),
      updatedAt: Date.now(),
      datasetKey: '',
      opponent: '',
      order: '',
      date: '',
      sets: [emptySet()]
    };
  }

  function normalizeDraft(d) {
    if (!d.id) d.id = newDraft().id;
    if (!Array.isArray(d.sets)) d.sets = [emptySet()];
    if (typeof d.datasetKey !== 'string') d.datasetKey = '';
    if (typeof d.date !== 'string') d.date = '';
    return d;
  }

  // ---------------------------------------------------------------
  // IndexedDB (best-effort; failures never block the UI)
  // ---------------------------------------------------------------
  function openDB() {
    return new Promise(function (resolve, reject) {
      if (!window.indexedDB) { reject(new Error('IndexedDB no disponible')); return; }
      var req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains(STORE)) {
          db.createObjectStore(STORE, { keyPath: 'id' });
        }
      };
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { reject(req.error); };
    });
  }

  function dbPut(record) {
    return openDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).put(record);
        tx.oncomplete = function () { resolve(record); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function dbGetAll() {
    return openDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, 'readonly');
        var req = tx.objectStore(STORE).getAll();
        req.onsuccess = function () { resolve(req.result || []); };
        req.onerror = function () { reject(req.error); };
      });
    });
  }

  function dbDelete(id) {
    return openDB().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).delete(id);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function saveDraftNow() {
    if (!draft) return;
    draft.updatedAt = Date.now();
    dbPut(draft).catch(noop);
  }

  function saveDraftSoon() {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraftNow, 400);
  }

  // ---------------------------------------------------------------
  // datasets.json loading (no GitHub API — published manifest only)
  // ---------------------------------------------------------------
  var MANUAL_LABEL = '➕ Nuevo equipo (próximamente)';

  function manualOption() {
    return '<option value="' + MANUAL_KEY + '">' + esc(MANUAL_LABEL) + '</option>';
  }

  function baseOptions() {
    return '<option value="">— Selecciona un equipo —</option>' + manualOption();
  }

  function fetchFirst(urls) {
    var i = 0;
    function attempt() {
      if (i >= urls.length) return Promise.reject(new Error('no manifest'));
      var url = urls[i++];
      return fetch(url, { cache: 'no-cache' }).then(function (r) {
        if (!r.ok) throw new Error('status ' + r.status);
        return r.json();
      }).catch(function () { return attempt(); });
    }
    return attempt();
  }

  // Prefer the script-injected global (works over file://); fall back to fetch.
  function getManifest() {
    if (Array.isArray(window.LOGGER_DATASETS)) {
      return Promise.resolve(window.LOGGER_DATASETS);
    }
    return fetchFirst(DATASET_CANDIDATES).catch(function () { return []; });
  }

  function loadDatasets() {
    return getManifest().then(function (data) {
      var list = Array.isArray(data) ? data : [];
      datasetIndex = {};
      var opts = ['<option value="">— Selecciona un equipo —</option>'];
      list.forEach(function (ds) {
        if (!ds || !ds.team_slug) return;
        var key = ds.team_slug + '/' + ds.tournament_slug;
        datasetIndex[key] = ds;
        var label = ds.team + (ds.tournament ? ' · ' + ds.tournament : '');
        opts.push('<option value="' + esc(key) + '">' + esc(label) + '</option>');
      });
      opts.push(manualOption());
      var sel = byId('setup-dataset');
      if (sel) sel.innerHTML = opts.join('');
    }).catch(function () {
      var sel = byId('setup-dataset');
      if (sel) sel.innerHTML = baseOptions();
    });
  }

  // ---------------------------------------------------------------
  // Validation (mirrors validate_logs.py R2/R3/R6)
  // ---------------------------------------------------------------
  function resolveTeam(d) {
    var key = d.datasetKey;
    if (key === MANUAL_KEY) {
      // Deferred to a later PR; the dropdown option shows a "coming soon" note.
      return { ok: false, error: '' };
    }
    if (key) {
      var ds = datasetIndex[key];
      if (ds) {
        return {
          ok: true, team: ds.team, tournament: ds.tournament,
          type: ds.type || 'tournament', roster: ds.roster || {},
          team_slug: ds.team_slug, tournament_slug: ds.tournament_slug
        };
      }
      return { ok: false, error: 'El equipo seleccionado no está disponible.' };
    }
    return { ok: false, error: 'Selecciona un equipo de la lista.' };
  }

  function resolveMatch(d, teamName) {
    var opponent = (d.opponent || '').trim();
    var order = (d.order == null ? '' : d.order).toString().trim();
    if (!opponent) return { ok: false, error: 'Escribe el nombre del rival.' };
    if (!/^\d{1,2}$/.test(order) || parseInt(order, 10) < 1) {
      return { ok: false, error: 'Número de partido inválido (1 o 2 dígitos, ej. 03).' };
    }
    var matchDate = null;
    var dateRaw = (d.date || '').trim();
    if (dateRaw) {
      matchDate = normalizeDate(dateRaw);      // optional; must be a real ISO date
      if (!matchDate) return { ok: false, error: 'Fecha inválida (usa formato AAAA-MM-DD).' };
    }
    var slug = slugify(opponent);
    if (!slug) return { ok: false, error: 'El nombre del rival no es válido.' };
    var nn = pad2(order);
    var stem = nn + '_' + slug;
    return {
      ok: true, order_index: nn, opponent: opponent, date: matchDate,
      filename: stem + '.txt', title: teamName + ' vs ' + titleFromSlug(slug)
    };
  }

  function resolveSets(d) {
    var sets = [], rows = [], ok = true, summary = [];
    (d.sets || []).forEach(function (s, i) {
      var no = i + 1, score = null, startScore = null, videoUrl = null;
      var scoreError = '', startError = '', videoError = '';
      var v = String(s.v == null ? '' : s.v).trim();
      var r = String(s.r == null ? '' : s.r).trim();
      if (v || r) {
        if (!v || !r || !/^\d+$/.test(v) || !/^\d+$/.test(r)) {
          scoreError = 'Set ' + no + ': marcador incompleto (usa formato V-R, ej. 25-20).';
        } else {
          score = parseInt(v, 10) + '-' + parseInt(r, 10);   // R3: V-R
        }
      }
      var sv = String(s.sv == null ? '' : s.sv).trim();
      var sr = String(s.sr == null ? '' : s.sr).trim();
      if (sv || sr) {
        if (!sv || !sr || !/^\d+$/.test(sv) || !/^\d+$/.test(sr)) {
          startError = 'Set ' + no + ': marcador inicial incompleto (usa formato V-R, ej. 7-4).';
        } else {
          startScore = parseInt(sv, 10) + '-' + parseInt(sr, 10);
        }
      }
      var video = (s.video || '').trim();
      if (video) {
        if (RE_YT.test(video)) { videoUrl = video; }          // R6
        else { videoError = 'URL de YouTube inválida.'; }
      }
      if (scoreError) { ok = false; summary.push(scoreError); }
      if (startError) { ok = false; summary.push(startError); }
      if (videoError) { ok = false; }
      sets.push({ score: score, start_score: startScore, video_url: videoUrl });
      rows.push({ scoreError: scoreError, startError: startError, videoError: videoError });
    });
    return { ok: ok, sets: sets, rows: rows, errors: summary };
  }

  function computeValidity(d) {
    var team = resolveTeam(d);
    var match = team.ok ? resolveMatch(d, team.team) : { ok: false, error: '' };
    var sets = resolveSets(d);
    return { team: team, match: match, sets: sets, ok: team.ok && match.ok && sets.ok };
  }

  // ---------------------------------------------------------------
  // Session build + handoff to Analysis (Brief 3)
  // ---------------------------------------------------------------
  function buildSession(d, v) {
    return {
      draftId: d.id,
      team: v.team.team,
      tournament: v.team.tournament,
      type: v.team.type || 'tournament',
      team_slug: v.team.team_slug || slugify(v.team.team),
      tournament_slug: v.team.tournament_slug || slugify(v.team.tournament || ''),
      roster: v.team.roster,
      opponent: v.match.opponent,
      order_index: v.match.order_index,
      date: v.match.date,
      filename: v.match.filename,
      title: v.match.title,
      sets: v.sets.sets
    };
  }

  // ---------------------------------------------------------------
  // Analysis / tagging (Brief 3)
  //
  // The working log IS the state: analysis.sets holds per-set metadata
  // (score/video) plus committed rallies, and analysis.entry holds the
  // in-progress rally. Everything renders from this model and exports
  // straight to the canonical .txt grammar, so the log stays valid at
  // all times (validate_logs.py roster/@set/@youtube/outcome rules).
  // ---------------------------------------------------------------
  function emptyEntry() {
    return { tokens: [], outcome: null, start: null, end: null, startAuto: false, va: null, landing: null, touchReview: null };
  }

  function newAnalysis(s) {
    var sets = (s.sets || []).map(function (st) {
      return { score: st.score || null, start_score: st.start_score || null, video_url: st.video_url || null, rallies: [] };
    });
    if (!sets.length) sets.push({ score: null, start_score: null, video_url: null, rallies: [] });
    return { sets: sets, currentSet: 0, entry: emptyEntry(), date: s.date || null, cursor: -1 };
  }

  // Refresh per-set metadata from a (re)built session without losing rallies.
  function syncAnalysisMeta(s) {
    if (!analysis) return;
    analysis.date = s.date || null;
    (s.sets || []).forEach(function (st, i) {
      if (analysis.sets[i]) {
        analysis.sets[i].score = st.score || null;
        analysis.sets[i].start_score = st.start_score || null;
        analysis.sets[i].video_url = st.video_url || null;
      } else {
        analysis.sets.push({ score: st.score || null, start_score: st.start_score || null, video_url: st.video_url || null, rallies: [] });
      }
    });
  }

  function ensureAnalysis() {
    if (!session) return;
    if (!analysis || !Array.isArray(analysis.sets) || !analysis.sets.length) {
      analysis = newAnalysis(session);
    }
    if (!analysis.entry) analysis.entry = emptyEntry();
    if (analysis.entry.startAuto !== true) analysis.entry.startAuto = false;
    if (typeof analysis.currentSet !== 'number') analysis.currentSet = 0;
    if (typeof analysis.cursor !== 'number') analysis.cursor = -1;
    if (draft) draft.analysis = analysis;
  }

  function currentSet() {
    if (!analysis) return null;
    if (analysis.currentSet < 0 || analysis.currentSet >= analysis.sets.length) analysis.currentSet = 0;
    return analysis.sets[analysis.currentSet];
  }

  function resetSelection() { sel.player = null; sel.action = null; numBuf = ''; }

  // -- roster helpers (mirror validate_logs R2: only roster numbers are valid) --
  function rosterNums() { return session ? Object.keys(session.roster || {}) : []; }
  function isRosterNumber(str) { return rosterNums().indexOf(str) !== -1; }
  function isRosterPrefix(str) {
    return rosterNums().some(function (n) { return n.indexOf(str) === 0; });
  }

  // -- outcome helpers --
  function outcomeToCode(o) {
    if (!o) return '';
    return o.result === 'lost' ? 'lost' : ('won' + (o.cause ? ':' + o.cause : ''));
  }
  function codeToOutcome(code) {
    if (code === 'lost') return { result: 'lost', cause: null };
    if (code === 'won:re') return { result: 'won', cause: 're' };
    if (code === 'won:se') return { result: 'won', cause: 'se' };
    return { result: 'won', cause: null };
  }
  function outcomeToken(o) { return '@' + outcomeToCode(o); }
  function outcomeLabel(o) {
    if (!o) return '';
    if (o.result === 'lost') return 'Perdido';
    if (o.cause === 're') return 'Error rival';
    if (o.cause === 'se') return 'Saque rival';
    return 'Ganado';
  }

  // -- rendering --
  function renderSetTabs() {
    var host = byId('analysis-set-tabs');
    if (!host || !analysis) return;
    var many = analysis.sets.length > 1;
    var html = analysis.sets.map(function (st, i) {
      var active = i === analysis.currentSet ? ' is-active' : '';
      var remove = many
        ? '<button type="button" class="lg-set-tab__remove" data-del-set="' + i +
          '" aria-label="Eliminar set ' + (i + 1) + '">✕</button>'
        : '';
      return '<span class="lg-set-tab-wrap' + active + '">' +
        '<button type="button" class="lg-set-tab' + active + '" data-set="' + i + '">Set ' + (i + 1) + '</button>' +
        remove + '</span>';
    }).join('');
    html += '<button type="button" id="analysis-add-set" class="lg-set-tab lg-set-tab--add">➕ Nuevo set</button>';
    host.innerHTML = html;
  }

  function extractYouTubeId(url) {
    var m = String(url || '').match(
      /(?:youtu\.be\/|youtube\.com\/(?:watch\?v=|embed\/|v\/|shorts\/))([\w-]{11})/);
    return m ? m[1] : null;
  }

  function videoOpenLink(url) {
    return '<a class="lg-video__open" href="' + esc(url) +
      '" target="_blank" rel="noopener noreferrer">Abrir en YouTube ↗</a>';
  }

  // ---------------------------------------------------------------
  // Video controller (provider-agnostic seam over local <video> and YouTube).
  // Playback/capture/landing logic calls only these methods, never YT.* or
  // raw media elements directly.
  // ---------------------------------------------------------------
  var videoController = {
    getProvider: function () { return video.provider; },
    isReady: function () {
      if (video.provider === 'local') return !!(video.el && video.ready);
      if (video.provider === 'youtube') return !!(video.player && video.ready);
      return false;
    },
    getCurrentTime: function () {
      if (!this.isReady()) return null;
      try {
        if (video.provider === 'local') {
          var raw = video.el.currentTime;
          if (typeof raw !== 'number' || !isFinite(raw) || raw < 0) return null;
          return Math.max(0, raw - getSetTimeOffset(currentSet()));
        }
        return video.player.getCurrentTime();
      } catch (e) { return null; }
    },
    getDuration: function () {
      if (!this.isReady()) return null;
      try {
        if (video.provider === 'local') {
          var d = video.el.duration;
          if (typeof d !== 'number' || !isFinite(d) || d <= 0) return null;
          var adj = d - getSetTimeOffset(currentSet());
          return adj > 0 ? adj : null;
        }
        if (typeof video.player.getDuration === 'function') {
          var yd = video.player.getDuration();
          return (typeof yd === 'number' && isFinite(yd) && yd > 0) ? yd : null;
        }
        return null;
      } catch (e) { return null; }
    },
    seekTo: function (seconds) {
      if (!this.isReady() || typeof seconds !== 'number' || !isFinite(seconds)) return;
      try {
        if (video.provider === 'local') {
          var localTarget = Math.max(0, seconds + getSetTimeOffset(currentSet()));
          var rawDur = video.el.duration;
          if (typeof rawDur === 'number' && isFinite(rawDur) && rawDur > 0 && localTarget > rawDur) {
            localTarget = rawDur;
          }
          video.el.currentTime = localTarget;
        } else {
          var target = Math.max(0, seconds);
          var dur = this.getDuration();
          if (dur != null && target > dur) target = dur;
          video.player.seekTo(target, true);
        }
      } catch (e) {}
      updateVideoReadout();
    },
    play: function () {
      if (!this.isReady()) return;
      try {
        if (video.provider === 'local') {
          var p = video.el.play();
          if (p && typeof p.catch === 'function') p.catch(noop);
        } else {
          video.player.playVideo();
        }
      } catch (e) {}
    },
    pause: function () {
      if (!this.isReady()) return;
      try {
        if (video.provider === 'local') video.el.pause();
        else video.player.pauseVideo();
      } catch (e) {}
    },
    isPaused: function () {
      if (!this.isReady()) return true;
      try {
        if (video.provider === 'local') return !!video.el.paused;
        if (typeof video.player.getPlayerState === 'function') {
          return video.player.getPlayerState() !== 1;
        }
        return true;
      } catch (e) { return true; }
    },
    togglePlay: function () {
      if (this.isPaused()) this.play();
      else this.pause();
      updateVideoReadout();
    },
    setPlaybackRate: function (rate) {
      if (typeof rate !== 'number' || !isFinite(rate) || rate <= 0) return;
      video.rate = rate;
      try {
        if (video.provider === 'local' && video.el) video.el.playbackRate = rate;
        else if (video.provider === 'youtube' && video.player && video.ready &&
                 typeof video.player.setPlaybackRate === 'function') {
          video.player.setPlaybackRate(rate);
        }
      } catch (e) {}
      renderVideoBar();
    },
    getPlaybackRate: function () { return video.rate || 1; },
    stepFrames: function (deltaFrames, fps) {
      if (!this.isReady()) return;
      this.pause();
      var effFps = (typeof fps === 'number' && isFinite(fps) && fps > 0) ? fps : DEFAULT_VIDEO_FPS;
      if (video.provider === 'local') {
        var rawCur = video.el.currentTime;
        if (typeof rawCur !== 'number' || !isFinite(rawCur)) return;
        var lIdx = Math.floor(rawCur * effFps + 1e-6);
        var lTargetIdx = lIdx + deltaFrames;
        var localNext = lTargetIdx < 0 ? 0 : (lTargetIdx + 0.5) / effFps;
        var rawDur = video.el.duration;
        if (typeof rawDur === 'number' && isFinite(rawDur) && rawDur > 0 && localNext > rawDur) {
          localNext = rawDur;
        }
        try { video.el.currentTime = localNext; } catch (e) {}
        updateVideoReadout();
        return;
      }
      var cur = this.getCurrentTime();
      if (typeof cur !== 'number' || !isFinite(cur)) return;
      var idx = Math.floor(cur * effFps + 1e-6);
      var targetIdx = idx + deltaFrames;
      var next = targetIdx < 0 ? 0 : (targetIdx + 0.5) / effFps;
      var dur = this.getDuration();
      if (dur != null && next > dur) next = dur;
      this.seekTo(next);
      updateVideoReadout();
    },
    getIntrinsicSize: function () {
      if (video.provider === 'local' && video.el && video.el.videoWidth > 0 && video.el.videoHeight > 0) {
        return [video.el.videoWidth, video.el.videoHeight];
      }
      return null;
    }
  };

  function revokeLocalVideo(idx) {
    var entry = localVideos[idx];
    if (entry && entry.url) {
      try { URL.revokeObjectURL(entry.url); } catch (e) {}
    }
    delete localVideos[idx];
  }

  function revokeAllLocalVideos() {
    Object.keys(localVideos).forEach(function (k) { revokeLocalVideo(k); });
  }

  function shiftLocalVideosAfterRemoval(removedIdx) {
    revokeLocalVideo(removedIdx);
    var next = {};
    Object.keys(localVideos).forEach(function (k) {
      var n = parseInt(k, 10);
      if (isNaN(n)) return;
      if (n > removedIdx) next[n - 1] = localVideos[k];
      else next[n] = localVideos[k];
    });
    localVideos = next;
  }

  function localVideoForCurrentSet() {
    if (!analysis) return null;
    return localVideos[analysis.currentSet] || null;
  }

  function ytApiIsReady() { return !!(window.YT && window.YT.Player); }

  // Load the IFrame API script once; fan out to any queued callbacks on ready.
  function ensureYtApi(cb) {
    if (ytApiIsReady()) { cb(); return; }
    ytApiState.callbacks.push(cb);
    if (ytApiState.loading) return;
    ytApiState.loading = true;
    var prev = window.onYouTubeIframeAPIReady;
    window.onYouTubeIframeAPIReady = function () {
      if (typeof prev === 'function') { try { prev(); } catch (e) {} }
      var cbs = ytApiState.callbacks.slice();
      ytApiState.callbacks = [];
      cbs.forEach(function (f) { try { f(); } catch (e) {} });
    };
    var tag = document.createElement('script');
    tag.src = 'https://www.youtube.com/iframe_api';
    document.head.appendChild(tag);
  }

  function destroyPlayer() {
    if (video.player) { try { video.player.destroy(); } catch (e) {} }
    if (video.el) {
      try { video.el.pause(); video.el.removeAttribute('src'); video.el.load(); } catch (e) {}
    }
    video.provider = null;
    video.player = null;
    video.el = null;
    video.mountedId = null;
    video.ready = false;
  }

  function mountLocalVideo(entry, setIdx) {
    destroyPlayer();
    var host = byId('analysis-video');
    if (!host) return;
    host.className = 'lg-video lg-a-video lg-video--embed';
    host.innerHTML =
      '<video id="lg-local-video" class="lg-video__media" playsinline controls preload="metadata"></video>' +
      '<div id="analysis-video-overlay" class="lg-video__overlay" aria-hidden="true"></div>';
    var el = byId('lg-local-video');
    if (!el) return;
    video.provider = 'local';
    video.el = el;
    video.mountedId = entry.url;
    video.ready = false;
    entry.state = 'loading';
    entry.errorMsg = '';
    el.src = entry.url;
    el.addEventListener('loadedmetadata', function () {
      if (video.el !== el) return;
      if (!(el.videoWidth > 0)) {
        video.ready = false;
        entry.state = 'error';
        entry.errorMsg = 'El video aún no carga (¿formato no compatible? usa H.264 MP4).';
        trAutoEnterSetIdx = null;
        if (touchReviewMode) {
          touchReviewMode = false;
          trResetTransient();
        }
        trTimingPromptOpen = false;
        trTimingError = '';
        renderVideoBar();
        renderTouchReviewPanel();
        renderTouchReviewGuide();
        return;
      }
      video.ready = true;
      entry.state = 'ready';
      entry.probed = true;
      entry.errorMsg = '';
      entry.width = el.videoWidth;
      entry.height = el.videoHeight;
      var st = analysis && analysis.sets[setIdx];
      if (st) st.landingImageSize = [el.videoWidth, el.videoHeight];
      try { el.playbackRate = video.rate || 1; } catch (e) {}
      if (trAutoEnterSetIdx === setIdx && analysis && analysis.currentSet === setIdx) {
        trAutoEnterSetIdx = null;
        if (canEnterTouchReview()) {
          renderVideoBar();
          renderVideoOverlay();
          renderLandingPanel();
          renderTouchReviewGuide();
          renderCapture();
          enterTouchReviewMode();
          return;
        }
      }
      if (gradingActive()) {
        var set = currentSet();
        var r = set && set.rallies[analysis.cursor];
        if (r && r.start != null) {
          if (touchReviewMode) {
            videoController.seekTo(Math.max(0, r.start - TR_PREROLL_S));
            videoController.pause();
          } else {
            videoController.seekTo(r.start);
          }
        }
      }
      renderVideoBar();
      renderVideoOverlay();
      renderLandingPanel();
      renderTouchReviewPanel();
      renderTouchReviewGuide();
      renderCapture();
    });
    el.addEventListener('error', function () {
      if (video.el !== el) return;
      video.ready = false;
      entry.state = 'error';
      entry.errorMsg = 'El video aún no carga (¿formato no compatible? usa H.264 MP4).';
      trAutoEnterSetIdx = null;
      if (touchReviewMode) {
        touchReviewMode = false;
        trResetTransient();
      }
      trTimingPromptOpen = false;
      trTimingError = '';
      renderVideoBar();
      renderTouchReviewPanel();
      renderTouchReviewGuide();
    });
    ['timeupdate', 'seeked', 'play', 'pause'].forEach(function (ev) {
      el.addEventListener(ev, function () {
        if (video.el !== el) return;
        if (ev === 'timeupdate') checkTouchReviewAutoPause();
        updateVideoReadout();
      });
    });
    renderVideoOverlay();
  }

  function mountPlayer(id) {
    ensureYtApi(function () {
      if (!ytApiIsReady()) return;
      var target = byId('lg-yt-player');
      if (!target) return;   // video area was re-rendered away before we mounted
      destroyPlayer();
      video.provider = 'youtube';
      video.mountedId = id;
      video.player = new YT.Player('lg-yt-player', {
        videoId: id,
        playerVars: { rel: 0, modestbranding: 1, playsinline: 1, origin: window.location.origin },
        events: {
          onReady: function () {
            video.ready = true;
            try {
              if (video.rate && video.rate !== 1 && typeof video.player.setPlaybackRate === 'function') {
                video.player.setPlaybackRate(video.rate);
              }
            } catch (e) {}
            // Resume at the current graded rally's start once the player is live.
            if (gradingActive()) {
              var set = currentSet();
              var r = set && set.rallies[analysis.cursor];
              if (r && r.start != null) videoController.seekTo(r.start);
            }
            renderVideoBar();
            renderCapture();
            renderLandingPanel();
          }
        }
      });
    });
  }

  // Current set's embeddable YouTube id, or null when there is no usable video.
  function analysisVideoId() {
    var set = currentSet();
    var url = set && set.video_url ? set.video_url : '';
    return url ? extractYouTubeId(url) : null;
  }

  // The controllable player only works over http(s) (YT rejects a null origin).
  function videoEmbedActive() {
    return !!analysisVideoId() && /^https?:$/.test(window.location.protocol);
  }

  function videoActive() {
    return !!localVideoForCurrentSet() || videoEmbedActive();
  }

  function renderVideo() {
    var host = byId('analysis-video');
    if (!host) return;
    var local = localVideoForCurrentSet();
    if (local) {
      if (video.provider === 'local' && video.mountedId === local.url && byId('lg-local-video')) {
        host.className = 'lg-video lg-a-video lg-video--embed';
        renderVideoOverlay();
        return;
      }
      mountLocalVideo(local, analysis.currentSet);
      return;
    }

    var set = currentSet();
    var url = set && set.video_url ? set.video_url : '';
    var id = url ? extractYouTubeId(url) : null;
    var served = /^https?:$/.test(window.location.protocol);

    if (id && served) {
      // Reuse the live player when the set video is unchanged, so routine
      // re-renders don't tear down playback or lose the current time.
      if (video.provider === 'youtube' && video.player && video.mountedId === id && byId('lg-yt-player')) {
        host.className = 'lg-video lg-a-video lg-video--embed';
        renderVideoOverlay();
        return;
      }
      host.className = 'lg-video lg-a-video lg-video--embed';
      host.innerHTML =
        '<div id="lg-yt-player" class="lg-video__frame"></div>' +
        '<div id="analysis-video-overlay" class="lg-video__overlay" aria-hidden="true"></div>';
      mountPlayer(id);
      renderVideoOverlay();
      return;
    }

    destroyPlayer();   // leaving embed mode: release any live player
    host.className = 'lg-video lg-a-video';
    if (id && !served) {
      host.innerHTML = '<span class="lg-video__icon" aria-hidden="true">▶</span>' +
        '<span class="lg-video__hint">Abre el registro desde un servidor web (o GitHub Pages) para ver YouTube, o carga un video local abajo.</span>' +
        videoOpenLink(url);
    } else if (url) {
      host.innerHTML = '<span class="lg-video__icon" aria-hidden="true">▶</span>' +
        '<span class="lg-video__hint">URL de video no reconocida.</span>' +
        videoOpenLink(url);
    } else {
      host.innerHTML = '<span class="lg-video__icon" aria-hidden="true">▶</span>' +
        '<span class="lg-video__hint">Sin video para este set. Puedes cargar un video local abajo.</span>';
    }
  }

  // ---------------------------------------------------------------
  // Timestamp capture (Brief 4): a rally's start is stamped when its entry
  // begins (or via "Marcar inicio"); its end is stamped at "Enviar rally".
  // ---------------------------------------------------------------
  function nowVideoTime() {
    var t = videoController.getCurrentTime();
    return (typeof t === 'number' && isFinite(t) && t >= 0) ? t : null;
  }

  // Serialize seconds for the '@t:' token: whole seconds drop the decimal.
  function fmtSecs(sec) {
    var n = Math.round(sec * 10) / 10;
    return String(n);
  }

  function tsToken(start, end) {
    return '@t:' + fmtSecs(start) + (end != null ? '-' + fmtSecs(end) : '');
  }

  // Human-friendly mm:ss for on-screen capture readouts.
  function fmtClock(sec) {
    if (sec == null) return '—';
    var s = Math.max(0, Math.round(sec));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return m + ':' + (r < 10 ? '0' : '') + r;
  }

  // Stamp the in-progress rally's start once, when it first gains content.
  function markStartIfNeeded() {
    if (!analysis || analysis.entry.start != null) return;
    var t = nowVideoTime();
    if (t != null) {
      analysis.entry.start = t;
      analysis.entry.startAuto = true;
    }
  }

  // One button drives the pre-analysis pass: the first press stamps the rally's
  // start, the next stamps its end (both re-markable). A segmenter can mark
  // start/end + result with no plays, leaving the grading for a later pass.
  function markToggle() {
    if (!analysis || touchReviewMode) return;
    var t = nowVideoTime();
    if (t == null) return;
    if (analysis.entry.start == null) {
      analysis.entry.start = t;
      analysis.entry.startAuto = false;
    } else analysis.entry.end = t;
    renderCapture();
    updateSendState();
    saveDraftSoon();
  }

  // Resolve only auto-captured reception starts, bounded by known ends in this set.
  function resolveStart(entry, set, excludeIdx) {
    if (entry.startAuto !== true || entry.start == null) return entry.start;
    var first = entry.tokens.length ? RE_PLAY.exec(entry.tokens[0]) : null;
    if (!first || first[2].toUpperCase() !== 'R') return entry.start;
    if (entry.end != null && entry.start > entry.end) return entry.start;
    var raw = entry.start;
    var prevEnd = null;
    set.rallies.forEach(function (r, idx) {
      if (idx !== excludeIdx && r.end != null && r.end <= raw) {
        prevEnd = prevEnd == null ? r.end : Math.max(prevEnd, r.end);
      }
    });
    return Math.max(raw - RECEPTION_LEAD_IN_SECS, 0, prevEnd == null ? 0 : prevEnd);
  }

  function renderCapture() {
    var bar = byId('analysis-capture');
    if (!bar) return;
    var active = videoActive();
    bar.hidden = !active;
    if (!active) return;
    var e = analysis ? analysis.entry : null;
    var s = byId('analysis-cap-start');
    var f = byId('analysis-cap-end');
    if (s) s.textContent = fmtClock(e ? e.start : null);
    if (f) f.textContent = fmtClock(e ? e.end : null);
    var btn = byId('analysis-mark');
    if (btn) btn.textContent = (e && e.start != null) ? '⏱ Marcar fin' : '⏱ Marcar inicio';
  }

  function renderRoster() {
    var host = byId('analysis-roster');
    if (!host || !session) return;
    var nums = rosterNums().sort(function (a, b) { return (+a) - (+b); });
    var html = nums.map(function (n) {
      var info = (session.roster || {})[n] || {};
      var hint = info.name ? '<small>' + esc(info.name) + '</small>' : '';
      var scls = sel.player === n ? ' is-selected' : '';
      return '<button type="button" class="lg-token-btn lg-roster-btn' + scls + '" data-player="' + esc(n) + '">' +
        '<b>' + esc(n) + '</b>' + hint + '</button>';
    }).join('');
    host.innerHTML = html;
  }

  function renderActions() {
    var btns = document.querySelectorAll('#screen-analysis [data-action]');
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle('is-selected', btns[i].getAttribute('data-action') === sel.action);
    }
  }

  function renderChain() {
    var el = byId('analysis-chain');
    if (!el || !analysis) return;
    var text = analysis.entry.tokens.join(' ');
    var pending = '';
    if (sel.player) pending += sel.player;
    if (sel.action) pending += sel.action;
    if (pending) text += (text ? ' ' : '') + pending + '…';
    el.textContent = text;
  }

  function renderOutcomes() {
    var code = analysis ? outcomeToCode(analysis.entry.outcome) : '';
    var btns = document.querySelectorAll('#screen-analysis [data-outcome]');
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle('is-selected', btns[i].getAttribute('data-outcome') === code);
    }
  }

  // Render one rally <li>. `i` is the rally's true 0-based index in the set.
  function rallyRow(r, i) {
    var chain = r.tokens.join(' ') || (r.outcome ? outcomeToken(r.outcome) : '—');
    var badge = '';
    if (r.outcome) {
      var cls = r.outcome.result === 'lost' ? 'result-loss' : 'result-win';
      badge = '<span class="result-badge ' + cls + ' lg-rally__outcome">' +
        esc(outcomeLabel(r.outcome)) + '</span>';
    }
    var time = (r.start != null)
      ? '<span class="lg-rally__time" title="Marca de tiempo del video">⏱ ' +
        esc(fmtClock(r.start)) + (r.end != null ? '–' + esc(fmtClock(r.end)) : '') + '</span>'
      : '';
    var landingBadge = '';
    if (r.landing && r.landing.kind && LANDING_KIND_ICONS[r.landing.kind]) {
      var lLabel = LANDING_KIND_LABELS[r.landing.kind] || r.landing.kind;
      landingBadge = '<span class="lg-rally__landing" title="Caída: ' + esc(lLabel) + '">' +
        LANDING_KIND_ICONS[r.landing.kind] + '</span>';
    }
    var trBadge = '';
    if (r.touchReview) {
      if (isTouchReviewStale(r)) {
        trBadge = '<span class="lg-rally__tr" title="Revisión de toques obsoleta">⚠</span>';
      } else if (r.touchReview.status === 'complete') {
        trBadge = '<span class="lg-rally__tr" title="Toques revisados (completa)">👆✓</span>';
      } else {
        trBadge = '<span class="lg-rally__tr" title="Toques en progreso (parcial)">👆…</span>';
      }
    }
    var cur = (gradingActive() && i === analysis.cursor) ? ' is-current' : '';
    return '<li class="lg-rally' + cur + '" data-idx="' + i + '">' +
      '<span class="lg-rally__idx">' + (i + 1) + '</span>' +
      '<code class="lg-rally__chain">' + esc(chain) + '</code>' + badge + time + landingBadge + trBadge +
      '<div class="lg-rally__actions">' +
        '<button type="button" class="lg-rally__edit" data-edit="' + i + '" aria-label="Editar rally ' + (i + 1) + '">✎</button>' +
        '<button type="button" class="lg-rally__del" data-del="' + i + '" aria-label="Eliminar rally ' + (i + 1) + '">🗑</button>' +
      '</div></li>';
  }

  function renderRallies() {
    var host = byId('analysis-rallies');
    if (!host || !analysis) return;
    var set = currentSet();
    var rallies = set ? set.rallies : [];
    if (!rallies.length) {
      host.innerHTML = '<li class="lg-rally lg-rally--empty">' +
        '<span class="lg-rally__idx">·</span>' +
        '<code class="lg-rally__chain">Los rallies enviados aparecerán aquí.</code></li>';
      return;
    }
    // Collapse old rallies so the list stays short on long sets. Replay forces
    // the full list so the highlighted cursor rally is never hidden.
    var collapsible = !gradingActive() && rallies.length > RECENT_RALLY_LIMIT;
    var hidden = (collapsible && !ralliesExpanded) ? rallies.length - RECENT_RALLY_LIMIT : 0;
    var html = '';
    if (collapsible) {
      html += ralliesExpanded
        ? '<li class="lg-rally-more"><button type="button" class="lg-rally-more__btn" data-rally-toggle aria-expanded="true">▾ Ocultar rallies anteriores</button></li>'
        : '<li class="lg-rally-more"><button type="button" class="lg-rally-more__btn" data-rally-toggle aria-expanded="false">▸ Mostrar ' + hidden + ' rallies anteriores</button></li>';
    }
    for (var i = hidden; i < rallies.length; i++) {
      html += rallyRow(rallies[i], i);
    }
    host.innerHTML = html;
  }

  function toggleRallies() {
    ralliesExpanded = !ralliesExpanded;
    renderRallies();
  }

  function updateSendState() {
    var btn = byId('analysis-send');
    if (!btn || !analysis) return;
    if (gradingActive()) {
      btn.disabled = false;
      btn.textContent = 'Siguiente rally ▶';
      return;
    }
    var e = analysis.entry;
    btn.disabled = !(e.tokens.length || e.outcome || e.start != null);
    btn.textContent = '✓ Enviar rally';
  }

  function renderAnalysis() {
    var titleEl = byId('analysis-title');
    if (titleEl) titleEl.textContent = (session && session.title) || 'Análisis del partido';
    if (!analysis) return;
    var screenEl = byId('screen-analysis');
    if (screenEl) screenEl.classList.toggle('is-touch-review', !!touchReviewMode);
    var controlsEl = document.querySelector('#screen-analysis .lg-analysis__controls');
    if (controlsEl) {
      try { controlsEl.inert = !!touchReviewMode; } catch (e) {}
    }
    renderSetTabs();
    renderVaToolbar();
    renderVaBanner();
    renderVideo();
    renderVideoBar();
    renderCapture();
    renderRoster();
    renderActions();
    renderChain();
    renderOutcomes();
    renderRallies();
    renderReplay();
    renderVaStrip();
    renderLandingPanel();
    renderTouchReviewPanel();
    updateSendState();
  }

  // ---------------------------------------------------------------
  // Replay / grading (Brief 6): navigate an imported set of timestamped
  // rallies, seeking the video to each one so the grader fills its plays.
  // analysis.cursor is the index being graded, or -1 (append mode).
  // ---------------------------------------------------------------
  function gradingActive() { return !!(analysis && analysis.cursor >= 0); }

  function setHasTimestamps() {
    var set = currentSet();
    return !!(set && set.rallies.some(function (r) { return r.start != null; }));
  }

  // Write the in-progress entry back into the rally it is graded against.
  function saveCursor() {
    if (!gradingActive()) return;
    var set = currentSet();
    if (!set || analysis.cursor >= set.rallies.length) return;
    var prev = set.rallies[analysis.cursor] || {};
    var e = analysis.entry;
    var saved = {
      tokens: e.tokens.slice(), outcome: e.outcome,
      start: resolveStart(e, set, analysis.cursor), end: e.end
    };
    if (e.va || prev.va) saved.va = e.va || prev.va;
    if (e.landing || prev.landing) saved.landing = e.landing !== undefined ? e.landing : prev.landing;
    if (!saved.landing) delete saved.landing;
    if (e.touchReview || prev.touchReview) {
      saved.touchReview = e.touchReview !== undefined ? e.touchReview : prev.touchReview;
    }
    if (!saved.touchReview) delete saved.touchReview;
    if (e.touchPrefill || prev.touchPrefill) {
      saved.touchPrefill = e.touchPrefill !== undefined ? e.touchPrefill : prev.touchPrefill;
    }
    if (!saved.touchPrefill) delete saved.touchPrefill;
    set.rallies[analysis.cursor] = saved;
  }

  // Load rally `idx` into the entry and seek the video to its start.
  function loadCursor(idx) {
    var set = currentSet();
    if (!set || idx < 0 || idx >= set.rallies.length) return;
    analysis.cursor = idx;
    var r = set.rallies[idx];
    if (touchReviewMode && r.start == null) {
      touchReviewMode = false;
      vaNotice = {
        kind: 'info',
        lines: ['Se salió de Marcar toques porque este rally no tiene marcas @t:.']
      };
    }
    analysis.entry = {
      tokens: r.tokens.slice(), outcome: r.outcome,
      start: (r.start != null ? r.start : null), end: (r.end != null ? r.end : null),
      startAuto: false, va: r.va || null,
      landing: r.landing ? copyLanding(r.landing) : null,
      touchReview: r.touchReview ? copyTouchReview(r.touchReview) : null,
      touchPrefill: r.touchPrefill ? copyTouchPrefill(r.touchPrefill) : null
    };
    vaResetTransient();
    resetLandingTransient();
    trResetTransient();
    resetSelection();
    renderAnalysis();
    if (r.start != null) {
      if (touchReviewMode) {
        videoController.seekTo(Math.max(0, r.start - TR_PREROLL_S));
        videoController.pause();
      } else {
        videoController.seekTo(r.start);
        videoController.play();
      }
    }
    saveDraftNow();
  }

  function gotoRally(idx) {
    var set = currentSet();
    if (!set) return;
    if (gradingActive() && idx > analysis.cursor && !touchReviewMode && !vaCanAdvance()) return;
    saveCursor();
    if (idx >= set.rallies.length) {
      // Past the last segmented rally: leave grading, ready to append new ones.
      touchReviewMode = false;
      trResetTransient();
      analysis.cursor = -1;
      analysis.entry = emptyEntry();
      resetSelection();
      renderAnalysis();
      saveDraftNow();
      return;
    }
    loadCursor(Math.max(0, idx));
  }

  function nextRally() {
    if (!analysis) return;
    if (touchReviewMode) {
      var nIdx = trFindNextTimestampedIdx(currentSet(), gradingActive() ? analysis.cursor : -1);
      if (nIdx >= 0) gotoRally(nIdx);
      return;
    }
    if (!vaCanAdvance()) return;
    gotoRally((gradingActive() ? analysis.cursor : -1) + 1);
  }
  function prevRally() {
    if (!gradingActive()) return;
    if (touchReviewMode) {
      var pIdx = trFindPrevTimestampedIdx(currentSet(), analysis.cursor);
      if (pIdx >= 0) gotoRally(pIdx);
      return;
    }
    if (analysis.cursor > 0) gotoRally(analysis.cursor - 1);
  }
  function startReplay() { loadCursor(0); }

  function renderReplay() {
    var bar = byId('analysis-replay');
    if (!bar) return;
    var set = currentSet();
    var has = setHasTimestamps();
    bar.hidden = !has;
    if (!has) { bar.innerHTML = ''; return; }
    if (!gradingActive()) {
      bar.innerHTML = '<button type="button" id="replay-start" class="lg-btn-ghost">▶ Reproducir rallies</button>' +
        '<span class="lg-replay__hint">' + set.rallies.length + ' rally(s) con marca de tiempo</span>';
      return;
    }
    var i = analysis.cursor, n = set.rallies.length, r = set.rallies[i] || {};
    var prevDisabled = touchReviewMode ? (trFindPrevTimestampedIdx(set, i) < 0) : (i <= 0);
    var nextDisabled = touchReviewMode ? (trFindNextTimestampedIdx(set, i) < 0) : false;
    var time = (r.start != null)
      ? (fmtClock(r.start) + (r.end != null ? '–' + fmtClock(r.end) : '')) : '—';
    bar.innerHTML =
      '<button type="button" id="replay-prev" class="lg-btn-ghost"' + (prevDisabled ? ' disabled' : '') + '>◀ Anterior</button>' +
      '<span class="lg-replay__pos">Rally ' + (i + 1) + ' / ' + n + ' · ⏱ ' + esc(time) + '</span>' +
      '<button type="button" id="replay-next" class="lg-btn-ghost"' + (nextDisabled ? ' disabled' : '') + '>Siguiente ▶</button>';
  }

  // -- entry state machine: player -> action -> grade -> token --
  function selectPlayer(p) {
    if (touchReviewMode) return;
    resetSelection();
    sel.player = p;
    numBuf = p;
    renderRoster(); renderChain();
  }

  function playerDigit(d) {
    if (touchReviewMode) return;
    if (isRosterPrefix(numBuf + d)) { numBuf += d; }
    else if (isRosterPrefix(d)) { numBuf = d; }
    else { return; }
    sel.player = numBuf;
    sel.action = null;
    renderRoster(); renderActions(); renderChain();
  }

  function selectAction(a) {
    if (touchReviewMode) return;
    if (!isRosterNumber(sel.player)) return;   // need a valid player first
    sel.action = a;
    renderActions(); renderChain();
  }

  function selectGrade(g) {
    if (touchReviewMode) return;
    if (!sel.action) return;
    if (!isRosterNumber(sel.player)) return;
    var token = sel.player + sel.action + g;
    markStartIfNeeded();
    analysis.entry.tokens.push(token);
    resetSelection();
    renderRoster(); renderActions(); renderChain(); updateSendState(); renderCapture();
    saveDraftSoon();
  }

  function undoToken() {
    if (!analysis || touchReviewMode) return;
    if (sel.player || sel.action) { resetSelection(); }
    else if (analysis.entry.tokens.length) { analysis.entry.tokens.pop(); }
    renderRoster(); renderActions(); renderChain(); updateSendState();
    saveDraftSoon();
  }

  function selectOutcome(code) {
    if (!analysis || touchReviewMode) return;
    var cur = outcomeToCode(analysis.entry.outcome);
    analysis.entry.outcome = (cur === code) ? null : codeToOutcome(code);   // replace-on-reselect / toggle-off
    renderOutcomes(); updateSendState(); renderCapture();
    saveDraftSoon();
  }

  function sendRally() {
    if (!analysis) return;
    if (touchReviewMode) { trCompleteAndNext(); return; }
    if (!vaCanAdvance()) return;
    if (gradingActive()) { nextRally(); return; }   // save-in-place + seek to next rally
    var e = analysis.entry;
    if (!e.tokens.length && !e.outcome && e.start == null) return;   // need plays, an outcome, or a marked segment
    var end = (e.end != null) ? e.end : nowVideoTime();   // keep an explicitly marked end
    e.end = end;
    var set = currentSet();
    var pushed = {
      tokens: e.tokens.slice(), outcome: e.outcome,
      start: resolveStart(e, set, -1), end: end
    };
    if (e.va) pushed.va = e.va;
    if (e.landing) pushed.landing = copyLanding(e.landing);
    if (e.touchReview) pushed.touchReview = copyTouchReview(e.touchReview);
    set.rallies.push(pushed);
    analysis.entry = emptyEntry();
    vaResetTransient();
    resetLandingTransient();
    trResetTransient();
    resetSelection();
    renderRoster(); renderActions(); renderChain(); renderOutcomes();
    renderRallies(); renderVaStrip(); renderLandingPanel(); renderTouchReviewPanel();
    renderVaToolbar(); updateSendState(); renderCapture(); renderVideoOverlay();
    saveDraftNow();
  }

  function deleteRally(idx) {
    if (touchReviewMode) return;
    var set = currentSet();
    if (!set || idx < 0 || idx >= set.rallies.length) return;
    set.rallies.splice(idx, 1);
    renderRallies();
    saveDraftNow();
  }

  function editRally(idx) {
    if (touchReviewMode) return;
    var set = currentSet();
    if (!set || idx < 0 || idx >= set.rallies.length) return;
    if (gradingActive()) { gotoRally(idx); return; }   // in replay, jump the cursor instead of reordering
    var r = set.rallies.splice(idx, 1)[0];
    // Don't lose an in-progress rally: commit it before loading the edited one.
    if (analysis.entry.tokens.length || analysis.entry.outcome) {
      var prev = {
        tokens: analysis.entry.tokens.slice(), outcome: analysis.entry.outcome,
        start: resolveStart(analysis.entry, set, -1), end: analysis.entry.end
      };
      if (analysis.entry.va) prev.va = analysis.entry.va;
      if (analysis.entry.landing) prev.landing = copyLanding(analysis.entry.landing);
      if (analysis.entry.touchReview) prev.touchReview = copyTouchReview(analysis.entry.touchReview);
      set.rallies.push(prev);
    }
    analysis.entry = {
      tokens: r.tokens.slice(), outcome: r.outcome,
      start: (r.start != null ? r.start : null), end: (r.end != null ? r.end : null),
      startAuto: false, va: r.va || null,
      landing: r.landing ? copyLanding(r.landing) : null,
      touchReview: r.touchReview ? copyTouchReview(r.touchReview) : null
    };
    vaResetTransient();
    resetLandingTransient();
    trResetTransient();
    resetSelection();
    renderAnalysis();
    saveDraftNow();
  }

  function addSet() {
    if (!analysis) return;
    analysis.sets.push({ score: null, start_score: null, video_url: null, rallies: [] });
    analysis.currentSet = analysis.sets.length - 1;
    renderAnalysis();
    saveDraftNow();
  }

  function switchSet(idx) {
    if (!analysis || idx < 0 || idx >= analysis.sets.length) return;
    saveCursor();
    touchReviewMode = false;
    trTimingPromptOpen = false;
    trTimingError = '';
    trAutoEnterSetIdx = null;
    trResetTransient();
    analysis.currentSet = idx;
    ralliesExpanded = false;   // each set view starts compact
    analysis.cursor = -1;
    analysis.entry = emptyEntry();
    vaResetTransient();
    resetLandingTransient();
    resetSelection();
    renderAnalysis();
    saveDraftNow();
  }

  function removeSet(idx) {
    if (!analysis || analysis.sets.length <= 1) return;   // always keep one set
    if (idx < 0 || idx >= analysis.sets.length) return;
    var set = analysis.sets[idx];
    if (set.rallies.length &&
        !window.confirm('El Set ' + (idx + 1) + ' tiene ' + set.rallies.length +
          ' rally(s). ¿Eliminarlo?')) return;
    analysis.sets.splice(idx, 1);
    shiftLocalVideosAfterRemoval(idx);
    if (analysis.currentSet > idx) analysis.currentSet -= 1;
    if (analysis.currentSet >= analysis.sets.length) analysis.currentSet = analysis.sets.length - 1;
    resetLandingTransient();
    renderAnalysis();
    saveDraftNow();
  }

  // ---------------------------------------------------------------
  // Landing marker & local video controls (#73 / #77 v1)
  // Exported as <match_file>.landings.json (kind: "va-landings" v1).
  // Zones and in/out are display-only and NEVER written to JSON.
  // ---------------------------------------------------------------
  function resetLandingTransient() {
    landingPickMode = false;
    landingError = '';
  }

  function isPosFinite(v) { return vaIsFiniteNum(v) && v > 0; }
  function round1(v) { return Math.round(v * 10) / 10; }
  function round2(v) { return Math.round(v * 100) / 100; }

  function isValidPoint2(p) {
    return Array.isArray(p) && p.length === 2 && vaIsFiniteNum(p[0]) && vaIsFiniteNum(p[1]);
  }

  function isValidImageSize(s) {
    return isValidPoint2(s) && s[0] > 0 && s[1] > 0;
  }

  function isValidHomography(H) {
    if (!Array.isArray(H) || H.length !== 3) return false;
    for (var i = 0; i < 3; i++) {
      if (!Array.isArray(H[i]) || H[i].length !== 3) return false;
      for (var j = 0; j < 3; j++) {
        if (!vaIsFiniteNum(H[i][j])) return false;
      }
    }
    return true;
  }

  function copyPoint2(p, rounder) {
    if (!isValidPoint2(p)) return null;
    return [rounder ? rounder(p[0]) : p[0], rounder ? rounder(p[1]) : p[1]];
  }

  function copySuggestion(s) {
    if (!s || typeof s !== 'object' || !vaIsFiniteNum(s.t) || s.t < 0) return null;
    return {
      t: vaRound3(s.t),
      image_px: copyPoint2(s.image_px, round1),
      court_xy_m: copyPoint2(s.court_xy_m, round2)
    };
  }

  function copyLanding(l) {
    if (!l || typeof l !== 'object') return null;
    var kind = LANDING_KINDS.indexOf(l.kind) !== -1 ? l.kind : 'none';
    var isFloor = kind === 'floor';
    return {
      kind: kind,
      t: (l.t != null && vaIsFiniteNum(l.t) && l.t >= 0) ? vaRound3(l.t) : null,
      image_px: isFloor ? copyPoint2(l.image_px, round1) : null,
      court_xy_m: isFloor ? copyPoint2(l.court_xy_m, round2) : null,
      suggestion: copySuggestion(l.suggestion),
      accepted: Boolean(isFloor && l.accepted && l.suggestion),
      note: typeof l.note === 'string' ? l.note : ''
    };
  }

  function setHasImportedTiming(set) {
    return !!(set && set.vaSet && vaIsFiniteNum(set.vaSet.t_offset_s));
  }

  function setHasConfirmedTiming(set) {
    return setHasImportedTiming(set) || !!(set && set.trTiming && set.trTiming.confirmed);
  }

  function getSetExplicitFps(set) {
    if (set && set.vaSet && isPosFinite(set.vaSet.fps)) return set.vaSet.fps;
    if (set && set.trTiming && isPosFinite(set.trTiming.fps)) return set.trTiming.fps;
    return null;
  }

  function getSetFps(set) {
    return getSetExplicitFps(set) || DEFAULT_VIDEO_FPS;
  }

  function getSetTimeOffset(set) {
    if (setHasImportedTiming(set)) return set.vaSet.t_offset_s;
    if (set && set.trTiming && vaIsFiniteNum(set.trTiming.t_offset_s)) {
      return set.trTiming.t_offset_s;
    }
    return 0;
  }

  function getSetAspectMismatch(set, setIdx) {
    var local = localVideos[setIdx];
    var cal = set && set.vaSet && isValidImageSize(set.vaSet.image_size) ? set.vaSet.image_size : null;
    if (!cal || !local || !(local.width > 0 && local.height > 0)) return null;
    var calAspect = cal[0] / cal[1];
    var localAspect = local.width / local.height;
    if (Math.abs(localAspect - calAspect) / calAspect > 0.01) {
      return { local: [local.width, local.height], cal: [cal[0], cal[1]] };
    }
    return null;
  }

  function getSetImageSizeInfo(set, setIdx) {
    if (set && set.vaSet && isValidImageSize(set.vaSet.image_size)) {
      return { size: [set.vaSet.image_size[0], set.vaSet.image_size[1]], source: 'calibration' };
    }
    var local = localVideos[setIdx];
    if (local && local.width > 0 && local.height > 0) {
      return { size: [local.width, local.height], source: 'local' };
    }
    if (set && isValidImageSize(set.landingImageSize)) {
      return { size: [set.landingImageSize[0], set.landingImageSize[1]], source: 'local' };
    }
    return { size: [1920, 1080], source: 'fallback' };
  }

  function getRallyHomography(set, rally) {
    if (rally && rally.va && isValidHomography(rally.va.floor_homography)) {
      return rally.va.floor_homography;
    }
    if (set && set.vaSet && isValidHomography(set.vaSet.floor_homography)) {
      return set.vaSet.floor_homography;
    }
    return null;
  }

  function projectImageToCourt(H, imagePx) {
    if (!isValidHomography(H) || !isValidPoint2(imagePx)) return null;
    var u = imagePx[0], v = imagePx[1];
    var x = H[0][0] * u + H[0][1] * v + H[0][2];
    var y = H[1][0] * u + H[1][1] * v + H[1][2];
    var w = H[2][0] * u + H[2][1] * v + H[2][2];
    if (!isFinite(w) || Math.abs(w) <= 1e-9) return null;
    var cx = x / w, cy = y / w;
    if (!isFinite(cx) || !isFinite(cy)) return null;
    return [round2(cx), round2(cy)];
  }

  // Display-only Spanish court zone / in-out label (never exported to JSON).
  function describeCourtPoint(xy, ownSide) {
    if (!isValidPoint2(xy)) return '';
    var x = xy[0], y = xy[1];
    var isLong = y < 0 || y > COURT_LENGTH_M;
    var isSide = x < 0 || x > COURT_WIDTH_M;
    if (isLong && isSide) return 'Fuera (esquina)';
    if (isLong) return 'Fuera (larga)';
    if (isSide) return 'Fuera (lateral)';
    var side = y <= CENTER_Y_M ? 'near' : 'far';
    var across = side === 'near' ? x : COURT_WIDTH_M - x;
    var depth = side === 'near' ? y : COURT_LENGTH_M - y;
    var col = Math.min(Math.floor(across / 3.0), 2);
    var zone = depth >= (CENTER_Y_M - ATTACK_LINE_FROM_NET_M) ? [4, 3, 2][col] : [5, 6, 1][col];
    var sideLabel = ownSide ? (side === ownSide ? 'propia' : 'rival') : (side === 'near' ? 'cerca' : 'lejos');
    return 'Zona ' + zone + ' (' + sideLabel + ')';
  }

  // Map a click event to [u, v] in image pixel coordinates respecting object-fit: contain.
  // When local video dimensions differ from calibration image_size, letterboxing follows
  // displaySize while output pixels map into imageSize.
  function overlayClientToImagePx(overlayEl, clientX, clientY, imageSize, displaySize) {
    if (!overlayEl || !isValidImageSize(imageSize)) return null;
    var rect = overlayEl.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    var imgW = imageSize[0], imgH = imageSize[1];
    var disp = isValidImageSize(displaySize) ? displaySize : imageSize;
    var dispAspect = disp[0] / disp[1];
    var boxAspect = rect.width / rect.height;
    var contentW, contentH, offsetX, offsetY;
    if (boxAspect > dispAspect) {
      contentH = rect.height;
      contentW = contentH * dispAspect;
      offsetX = (rect.width - contentW) / 2;
      offsetY = 0;
    } else {
      contentW = rect.width;
      contentH = contentW / dispAspect;
      offsetX = 0;
      offsetY = (rect.height - contentH) / 2;
    }
    var localX = clientX - rect.left - offsetX;
    var localY = clientY - rect.top - offsetY;
    if (localX < -2 || localY < -2 || localX > contentW + 2 || localY > contentH + 2) {
      return null;
    }
    var u = Math.max(0, Math.min(imgW, (localX / contentW) * imgW));
    var v = Math.max(0, Math.min(imgH, (localY / contentH) * imgH));
    return [round1(u), round1(v)];
  }

  function activeRallyObject() {
    if (!analysis) return null;
    if (gradingActive()) {
      var set = currentSet();
      return (set && set.rallies[analysis.cursor]) || null;
    }
    return analysis.entry || null;
  }

  function activeLanding() {
    var r = activeRallyObject();
    return (r && r.landing) ? r.landing : null;
  }

  function activeSuggestion() {
    var va = vaActiveVa();
    return (va && va.landing_suggestion) ? va.landing_suggestion : null;
  }

  function setActiveLanding(val) {
    if (!analysis) return;
    var clean = val ? copyLanding(val) : null;
    analysis.entry.landing = clean;
    if (gradingActive()) {
      var set = currentSet();
      if (set && set.rallies[analysis.cursor]) {
        if (clean) set.rallies[analysis.cursor].landing = copyLanding(clean);
        else delete set.rallies[analysis.cursor].landing;
      }
    }
  }

  function fmtClockDec2(sec) {
    if (!vaIsFiniteNum(sec)) return '—';
    var clamped = Math.max(0, sec);
    var m = Math.floor(clamped / 60);
    var rem = Math.round((clamped - m * 60) * 100) / 100;
    if (rem >= 60) { m += 1; rem -= 60; }
    var whole = Math.floor(rem);
    var centi = Math.round((rem - whole) * 100);
    return m + ':' + (whole < 10 ? '0' : '') + whole + '.' + (centi < 10 ? '0' : '') + centi;
  }

  function updateVideoReadout() {
    var readout = byId('video-time-readout');
    if (readout) readout.textContent = fmtClockDec2(nowVideoTime());
    var playBtn = byId('video-play-toggle');
    if (playBtn) {
      var paused = videoController.isPaused();
      playBtn.textContent = paused ? '▶' : '⏸';
      playBtn.setAttribute('aria-label', paused ? 'Reproducir video' : 'Pausar video');
    }
    updateTouchReviewPlayhead();
  }

  function renderVideoBar() {
    var bar = byId('analysis-video-bar');
    if (!bar) return;
    var local = localVideoForCurrentSet();
    var fileHtml = local
      ? '<span class="lg-video-bar__file">' +
          '<span class="lg-video-bar__name" title="' + esc(local.name) + '">🎬 ' + esc(local.name) + '</span>' +
          '<button type="button" class="lg-btn-ghost lg-video-bar__btn" data-video-action="clear-local" aria-label="Quitar video local">✕</button>' +
        '</span>'
      : '<button type="button" id="video-load-local" class="lg-btn-ghost lg-video-bar__btn" data-video-action="pick-local">🎬 Video local</button>';
    var trDisabledReason = touchReviewMode ? '' : getTouchReviewDisabledReason();
    var trToggle = analysis
      ? '<button type="button" id="video-touch-mode-toggle" class="lg-btn-ghost lg-video-bar__btn' +
          (touchReviewMode ? ' is-active' : '') + '" data-tr-action="toggle-mode" aria-pressed="' +
          (touchReviewMode ? 'true' : 'false') + '"' +
          (trDisabledReason ? (' disabled title="' + esc(trDisabledReason) + '" aria-describedby="video-touch-mode-reason"') : '') +
          '>' + (touchReviewMode ? '✕ Salir de toques' : '👆 Marcar toques') + '</button>'
      : '';
    var trReasonHtml = (!touchReviewMode && trDisabledReason)
      ? '<span id="video-touch-mode-reason" class="lg-video-bar__hint">' + esc(trDisabledReason) + '</span>'
      : '';
    var controlsHtml = '';
    if (videoActive()) {
      var paused = videoController.isPaused();
      var rate = videoController.getPlaybackRate();
      var rateBtns = VIDEO_RATES.map(function (r) {
        var active = Math.abs(rate - r) < 0.001 ? ' is-active' : '';
        return '<button type="button" class="lg-btn-ghost lg-video-bar__btn' + active +
          '" data-video-rate="' + r + '" aria-pressed="' + (active ? 'true' : 'false') + '">' + r + '×</button>';
      }).join('');
      var landingToggle = (!gradingActive() && !touchReviewMode)
        ? '<button type="button" class="lg-btn-ghost lg-video-bar__btn' + (landingPanelOpen ? ' is-active' : '') +
          '" data-landing-action="toggle-panel" aria-pressed="' + (landingPanelOpen ? 'true' : 'false') + '">📍 Caída</button>'
        : '';
      controlsHtml =
        '<span class="lg-video-bar__group">' +
          '<button type="button" id="video-play-toggle" class="lg-btn-ghost lg-video-bar__btn" data-video-action="toggle-play" aria-label="' + (paused ? 'Reproducir video' : 'Pausar video') + '">' + (paused ? '▶' : '⏸') + '</button>' +
          '<button type="button" class="lg-btn-ghost lg-video-bar__btn" data-video-step="-1" title="Retroceder 1 cuadro (,)">◀ 1f</button>' +
          '<button type="button" class="lg-btn-ghost lg-video-bar__btn" data-video-step="1" title="Avanzar 1 cuadro (.)">1f ▶</button>' +
        '</span>' +
        '<span class="lg-video-bar__group" role="group" aria-label="Velocidad">' + rateBtns + '</span>' +
        landingToggle + trToggle +
        '<span id="video-time-readout" class="lg-video-bar__time" aria-live="off">' + esc(fmtClockDec2(nowVideoTime())) + '</span>' +
        trReasonHtml;
    } else {
      controlsHtml = trToggle + trReasonHtml;
    }
    bar.innerHTML = fileHtml + controlsHtml;
  }

  function renderVideoOverlay() {
    var overlay = byId('analysis-video-overlay');
    if (!overlay) return;
    overlay.classList.toggle('is-picking', !!landingPickMode);
    overlay.setAttribute('aria-hidden', landingPickMode ? 'false' : 'true');
    if (!analysis) { overlay.innerHTML = ''; return; }
    var set = currentSet();
    var imgInfo = getSetImageSizeInfo(set, analysis.currentSet);
    var w = imgInfo.size[0], h = imgInfo.size[1];
    var r = Math.max(8, Math.round(Math.min(w, h) * 0.014));
    var stroke = Math.max(2, Math.round(r * 0.25));
    var shapes = [];
    var sug = activeSuggestion();
    if (sug && isValidPoint2(sug.image_px)) {
      shapes.push(
        '<circle class="lg-pin lg-pin--suggestion" cx="' + sug.image_px[0] +
        '" cy="' + sug.image_px[1] + '" r="' + (r + stroke) +
        '" stroke-width="' + stroke + '" stroke-dasharray="' + (stroke * 2) + ' ' + stroke + '"/>'
      );
    }
    var land = activeLanding();
    if (land && land.kind === 'floor' && isValidPoint2(land.image_px)) {
      shapes.push(
        '<circle class="lg-pin lg-pin--human" cx="' + land.image_px[0] +
        '" cy="' + land.image_px[1] + '" r="' + r + '" stroke-width="' + stroke + '"/>'
      );
    }
    if (!shapes.length) {
      overlay.innerHTML = '';
      return;
    }
    overlay.innerHTML =
      '<svg class="lg-video__pins" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet">' +
      shapes.join('') + '</svg>';
  }

  function landingSetCounts(set) {
    var rallies = (set && set.rallies) || [];
    var marked = 0;
    rallies.forEach(function (r) { if (r && r.landing && r.landing.kind) marked += 1; });
    return { marked: marked, total: rallies.length };
  }

  function landingTotalCount() {
    if (!analysis) return 0;
    var count = 0;
    analysis.sets.forEach(function (s) {
      (s.rallies || []).forEach(function (r) {
        if (r && r.landing && r.landing.kind) count += 1;
      });
    });
    return count;
  }

  function renderLandingPanel() {
    var host = byId('analysis-landing-panel');
    if (!host || !analysis) return;
    var land = activeLanding();
    var sug = activeSuggestion();
    var show = gradingActive() || !!land || !!sug || landingPanelOpen;
    host.hidden = !show;
    if (!show) { host.innerHTML = ''; return; }
    var set = currentSet();
    var counts = landingSetCounts(set);
    var ownSide = (set && set.vaSet && set.vaSet.own_side) || null;
    var statusText = land
      ? ((LANDING_KIND_ICONS[land.kind] || '') + ' ' + (LANDING_KIND_LABELS[land.kind] || land.kind) +
         (land.accepted ? ' (aceptada)' : ''))
      : 'Sin marcar';

    var sugHtml = '';
    if (sug) {
      var sugZone = sug.court_xy_m ? describeCourtPoint(sug.court_xy_m, ownSide) : '';
      var sugText = 'Sugerencia: ' + fmtClockDec2(sug.t) +
        (sug.court_xy_m ? (' · (' + sug.court_xy_m[0] + ', ' + sug.court_xy_m[1] + ' m)') : '') +
        (sugZone ? (' · ' + sugZone) : '');
      var canAccept = isValidPoint2(sug.image_px);
      sugHtml =
        '<div class="lg-landing-panel__suggestion">' +
          '<span>' + esc(sugText) + '</span>' +
          '<button type="button" class="lg-btn-ghost lg-landing-btn" data-landing-action="seek-suggestion"' +
            (videoController.isReady() ? '' : ' disabled') + '>🎯 Ir a sugerencia</button>' +
          '<button type="button" class="btn-success lg-landing-btn" data-landing-action="accept-suggestion"' +
            (canAccept ? '' : ' disabled') + '>✓ Aceptar sugerencia</button>' +
        '</div>';
    }

    var imgInfo = getSetImageSizeInfo(set, analysis.currentSet);
    var canPick = !touchReviewMode && videoActive() && imgInfo.source !== 'fallback';
    var pickActive = landingPickMode ? ' is-active' : '';
    var isYt = videoController.getProvider() === 'youtube';
    var hintHtml = '';
    if (landingPickMode) {
      hintHtml = '<p class="lg-landing-panel__hint">' +
        (isYt
          ? 'Modo YouTube: pausa en el cuadro de impacto y haz clic en el piso sobre el video.'
          : 'Haz clic en el punto del piso donde toca el balón.') +
        '</p>';
    }
    var sizeWarnHtml = '';
    if (videoActive() && imgInfo.source === 'fallback') {
      sizeWarnHtml = '<p class="lg-landing-panel__warn">Carga un video local o importa sugerencias con image_size para marcar puntos en el video.</p>';
    } else {
      var mismatch = getSetAspectMismatch(set, analysis.currentSet);
      if (mismatch) {
        sizeWarnHtml = '<p class="lg-landing-panel__warn">Aviso: la proporción del video local (' +
          mismatch.local[0] + '×' + mismatch.local[1] + ') difiere de la calibración (' +
          mismatch.cal[0] + '×' + mismatch.cal[1] + ').</p>';
      }
    }
    var pauseYtBtn = (landingPickMode && isYt)
      ? '<button type="button" class="lg-btn-ghost lg-landing-btn" data-landing-action="pause-video">⏸ Pausar aquí</button>'
      : '';

    var kindBtns =
      '<button type="button" class="lg-btn-ghost lg-landing-btn' + pickActive +
        '" data-landing-action="toggle-pick" aria-pressed="' + (landingPickMode ? 'true' : 'false') +
        '"' + (canPick ? '' : ' disabled') + '>📍 Marcar en video</button>' +
      pauseYtBtn +
      '<button type="button" class="lg-btn-ghost lg-landing-btn' + ((land && land.kind === 'net') ? ' is-active' : '') +
        '" data-landing-kind="net">🕸 Red</button>' +
      '<button type="button" class="lg-btn-ghost lg-landing-btn' + ((land && land.kind === 'not_visible') ? ' is-active' : '') +
        '" data-landing-kind="not_visible">👁 No visible</button>' +
      '<button type="button" class="lg-btn-ghost lg-landing-btn' + ((land && land.kind === 'none') ? ' is-active' : '') +
        '" data-landing-kind="none">⊘ Sin caída</button>' +
      (land ? '<button type="button" class="lg-btn-ghost lg-landing-btn" data-landing-action="clear-landing">✕ Limpiar</button>' : '');

    var detailHtml = '';
    if (land) {
      var parts = ['t: ' + (land.t != null ? (land.t + ' s') : '—')];
      if (land.kind === 'floor') {
        if (isValidPoint2(land.image_px)) {
          parts.push('px: (' + land.image_px[0] + ', ' + land.image_px[1] + ')');
        }
        if (isValidPoint2(land.court_xy_m)) {
          parts.push('cancha: (' + land.court_xy_m[0] + ', ' + land.court_xy_m[1] + ' m)');
          var zoneText = describeCourtPoint(land.court_xy_m, ownSide);
          if (zoneText) parts.push(zoneText);
        }
      }
      var noCalWarn = (land.kind === 'floor' && !isValidPoint2(land.court_xy_m))
        ? '<p class="lg-landing-panel__warn">Sin calibración de cancha: se guardará image_px con court_xy_m: null.</p>'
        : '';
      var syncTimeBtn = (land.kind !== 'none')
        ? '<button type="button" class="lg-btn-ghost lg-landing-btn" data-landing-action="sync-time"' +
            (videoController.isReady() ? '' : ' disabled') + '>⏱ Tiempo actual</button>'
        : '';
      detailHtml =
        '<div class="lg-landing-panel__meta">' +
          '<span class="lg-landing-panel__readout">' + esc(parts.join(' · ')) + '</span>' +
          syncTimeBtn +
        '</div>' +
        noCalWarn +
        '<input type="text" id="landing-note" class="lg-va-note-input" placeholder="Nota opcional sobre la caída…" aria-label="Nota de caída" value="' + esc(land.note || '') + '">';
    }

    var errHtml = landingError
      ? '<p class="lg-error" role="alert" style="display:block">' + esc(landingError) + '</p>'
      : '';

    host.innerHTML =
      '<div class="lg-landing-panel__head">' +
        '<div class="lg-va-strip__meta">' +
          '<span class="lg-va-strip__title">Caída del rally</span>' +
          '<span class="lg-va-strip__summary">' + esc(statusText) + '</span>' +
        '</div>' +
        '<span class="lg-va-status">' + counts.marked + ' / ' + counts.total + ' marcadas</span>' +
      '</div>' +
      sugHtml +
      '<div class="lg-landing-panel__controls">' + kindBtns + '</div>' +
      sizeWarnHtml + hintHtml + detailHtml + errHtml;
  }

  function probeDetachedLocalVideo(entry) {
    if (!entry || typeof document === 'undefined' || !document.createElement) return;
    try {
      var v = document.createElement('video');
      v.preload = 'metadata';
      function releaseProbe() {
        try { v.removeAttribute('src'); v.load(); } catch (e) {}
      }
      v.addEventListener('loadedmetadata', function () {
        if (localVideos[entry.setIdx] !== entry || entry.state !== 'pending') {
          releaseProbe();
          return;
        }
        if (!(v.videoWidth > 0)) {
          entry.state = 'error';
          entry.errorMsg = 'El video aún no carga (¿formato no compatible? usa H.264 MP4).';
        } else {
          entry.width = v.videoWidth;
          entry.height = v.videoHeight || 0;
          entry.probed = true;
          entry.errorMsg = '';
          var st = analysis && analysis.sets[entry.setIdx];
          if (st) st.landingImageSize = [entry.width, entry.height];
        }
        releaseProbe();
        renderTouchReviewGuide();
      });
      v.addEventListener('error', function () {
        if (localVideos[entry.setIdx] !== entry || entry.state !== 'pending') {
          releaseProbe();
          return;
        }
        entry.state = 'error';
        entry.errorMsg = 'El video aún no carga (¿formato no compatible? usa H.264 MP4).';
        releaseProbe();
        renderTouchReviewGuide();
      });
      v.src = entry.url;
    } catch (e) {}
  }

  function handleLocalVideoFile(file, targetSetIdx) {
    if (!file || !analysis) return;
    var idx = (typeof targetSetIdx === 'number' && !isNaN(targetSetIdx) &&
        targetSetIdx >= 0 && targetSetIdx < analysis.sets.length)
      ? targetSetIdx : analysis.currentSet;
    revokeLocalVideo(idx);
    var url = URL.createObjectURL(file);
    var entry = {
      setIdx: idx,
      url: url,
      name: file.name || 'video',
      width: 0,
      height: 0,
      state: idx === analysis.currentSet ? 'loading' : 'pending',
      probed: false,
      errorMsg: ''
    };
    localVideos[idx] = entry;
    landingError = '';
    if (idx === analysis.currentSet) {
      renderVideo();
      renderVideoBar();
      renderCapture();
      renderLandingPanel();
      renderTouchReviewPanel();
    } else {
      probeDetachedLocalVideo(entry);
    }
    renderTouchReviewGuide();
  }

  function handleVideoAction(action) {
    if (action === 'pick-local') {
      pendingLocalVideoSetIdx = null;
      var input = byId('lg-local-video-input');
      if (input) input.click();
      return;
    }
    if (action === 'clear-local') {
      if (!analysis) return;
      touchReviewMode = false;
      trTimingPromptOpen = false;
      trTimingError = '';
      trAutoEnterSetIdx = null;
      trResetTransient();
      revokeLocalVideo(analysis.currentSet);
      destroyPlayer();
      renderAnalysis();
      renderTouchReviewGuide();
      return;
    }
    if (action === 'toggle-play') {
      videoController.togglePlay();
      return;
    }
  }

  function handleLandingAction(action) {
    if (!analysis) return;
    landingError = '';
    if (action === 'toggle-panel') {
      landingPanelOpen = !landingPanelOpen;
      renderVideoBar();
      renderLandingPanel();
      return;
    }
    if (action === 'toggle-pick') {
      if (touchReviewMode) return;
      landingPickMode = !landingPickMode;
      if (landingPickMode) videoController.pause();
      renderVideoOverlay();
      renderLandingPanel();
      return;
    }
    if (action === 'pause-video') {
      videoController.pause();
      updateVideoReadout();
      return;
    }
    if (action === 'seek-suggestion') {
      var sug = activeSuggestion();
      if (sug && vaIsFiniteNum(sug.t)) {
        videoController.pause();
        videoController.seekTo(Math.max(0, sug.t));
      }
      return;
    }
    if (action === 'accept-suggestion') {
      var s = activeSuggestion();
      if (!s || !isValidPoint2(s.image_px)) {
        landingError = 'La sugerencia no incluye image_px; marca el punto en el video.';
        renderLandingPanel();
        return;
      }
      var set = currentSet();
      var r = activeRallyObject();
      var H = getRallyHomography(set, r);
      var px = copyPoint2(s.image_px, round1);
      var xy = isValidPoint2(s.court_xy_m) ? copyPoint2(s.court_xy_m, round2) : projectImageToCourt(H, px);
      var cur = activeLanding();
      setActiveLanding({
        kind: 'floor',
        t: vaRound3(s.t),
        image_px: px,
        court_xy_m: xy,
        suggestion: copySuggestion(s),
        accepted: true,
        note: cur && cur.note ? cur.note : ''
      });
      landingPickMode = false;
      saveDraftNow();
      renderVideoOverlay();
      renderLandingPanel();
      renderRallies();
      renderLandingsReview();
      return;
    }
    if (action === 'clear-landing') {
      setActiveLanding(null);
      landingPickMode = false;
      saveDraftNow();
      renderVideoOverlay();
      renderLandingPanel();
      renderRallies();
      renderLandingsReview();
      return;
    }
    if (action === 'sync-time') {
      var existing = activeLanding();
      if (!existing || existing.kind === 'none') return;
      var vt = nowVideoTime();
      if (vt == null) {
        landingError = 'El video no está listo para leer el tiempo actual.';
        renderLandingPanel();
        return;
      }
      var next = copyLanding(existing);
      next.t = vaRound3(vt);
      next.accepted = false;
      setActiveLanding(next);
      saveDraftNow();
      renderLandingPanel();
      renderLandingsReview();
      return;
    }
  }

  function handleLandingKind(kind) {
    if (!analysis || LANDING_KINDS.indexOf(kind) === -1 || kind === 'floor') return;
    landingError = '';
    landingPickMode = false;
    var vt = nowVideoTime();
    var existing = activeLanding();
    var sug = activeSuggestion() || (existing ? existing.suggestion : null);
    setActiveLanding({
      kind: kind,
      t: (kind === 'net' && vt != null) ? vaRound3(vt) : (existing && existing.t != null && kind === 'not_visible' ? existing.t : null),
      image_px: null,
      court_xy_m: null,
      suggestion: copySuggestion(sug),
      accepted: false,
      note: existing && existing.note ? existing.note : ''
    });
    saveDraftNow();
    renderVideoOverlay();
    renderLandingPanel();
    renderRallies();
    renderLandingsReview();
  }

  function handleOverlayClick(e) {
    if (!landingPickMode || !analysis) return;
    var overlay = byId('analysis-video-overlay');
    if (!overlay) return;
    var t = nowVideoTime();
    if (t == null) {
      landingError = 'El video no está listo para capturar el tiempo actual.';
      renderLandingPanel();
      return;
    }
    var set = currentSet();
    var imgInfo = getSetImageSizeInfo(set, analysis.currentSet);
    if (imgInfo.source === 'fallback') {
      landingError = 'Carga un video local o importa sugerencias con image_size antes de marcar en el video.';
      landingPickMode = false;
      renderVideoOverlay();
      renderLandingPanel();
      return;
    }
    var dispSize = videoController.getIntrinsicSize() || imgInfo.size;
    var px = overlayClientToImagePx(overlay, e.clientX, e.clientY, imgInfo.size, dispSize);
    if (!px) {
      landingError = 'Haz clic dentro de la imagen del video (no en las barras laterales).';
      renderLandingPanel();
      return;
    }
    var r = activeRallyObject();
    var H = getRallyHomography(set, r);
    var xy = projectImageToCourt(H, px);
    var existing = activeLanding();
    var sug = activeSuggestion() || (existing ? existing.suggestion : null);
    setActiveLanding({
      kind: 'floor',
      t: vaRound3(t),
      image_px: px,
      court_xy_m: xy,
      suggestion: copySuggestion(sug),
      accepted: false,
      note: existing && existing.note ? existing.note : ''
    });
    landingPickMode = false;
    landingError = '';
    saveDraftNow();
    renderVideoOverlay();
    renderLandingPanel();
    renderRallies();
    renderLandingsReview();
  }

  function buildLandingsExport() {
    if (!analysis || !session) return null;
    var dataset = (analysis.vaMeta && analysis.vaMeta.dataset) || vaSessionDataset();
    var matchFile = (analysis.vaMeta && analysis.vaMeta.match_file) || vaSessionMatchFile();
    if (!matchFile) return null;
    var outSets = [];
    analysis.sets.forEach(function (set, si) {
      var landings = [];
      (set.rallies || []).forEach(function (r, ri) {
        if (!r || !r.landing || LANDING_KINDS.indexOf(r.landing.kind) === -1) return;
        var l = copyLanding(r.landing);
        landings.push({
          rally_index: ri + 1,
          kind: l.kind,
          t: l.t,
          image_px: l.kind === 'floor' ? l.image_px : null,
          court_xy_m: l.kind === 'floor' ? l.court_xy_m : null,
          suggestion: l.suggestion,
          accepted: Boolean(l.kind === 'floor' && l.accepted && l.suggestion),
          note: l.note || ''
        });
      });
      if (!landings.length) return;
      var imgInfo = getSetImageSizeInfo(set, si);
      var exportImgSize = imgInfo.source !== 'fallback' ? imgInfo.size : null;
      var calSha = (set.vaSet && typeof set.vaSet.calibration_sha256 === 'string' &&
                    set.vaSet.calibration_sha256) ? set.vaSet.calibration_sha256 : null;
      outSets.push({
        set_index: si + 1,
        image_size: exportImgSize,
        calibration_sha256: calSha,
        landings: landings
      });
    });
    if (!outSets.length) return null;
    var doc = {
      kind: VA_LANDINGS_KIND,
      schema_version: VA_SCHEMA_VERSION
    };
    if (dataset) doc.dataset = dataset;
    doc.match_file = matchFile;
    doc.sets = outSets;
    return doc;
  }

  function exportLandingsFile() {
    var doc = buildLandingsExport();
    if (!doc) {
      showVaError('No hay caídas marcadas para exportar todavía.');
      return;
    }
    downloadJson(doc.match_file + '.landings.json', doc);
  }

  function renderLandingsReview() {
    var summaryEl = byId('review-landings-summary');
    var btn = byId('review-export-landings');
    var count = landingTotalCount();
    if (btn) btn.hidden = count <= 0;
    if (summaryEl) {
      if (count > 0) {
        summaryEl.hidden = false;
        summaryEl.textContent = 'Caídas marcadas: ' + count + ' rally(s) listo(s) para exportar en landings.json.';
      } else {
        summaryEl.hidden = true;
        summaryEl.textContent = '';
      }
    }
    renderTouchReviewSummary();
  }

  // ---------------------------------------------------------------
  // Touch-marking mode (#94 Step 2 + F2 prefill) — exclusive local-video mode
  // exporting <match_file>.touch-review.json (va-touch-review v1/v2).
  // Never mutates tokens or buildLog() .txt output.
  // ---------------------------------------------------------------
  function trResetTransient() {
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trUndoStack = [];
    trError = '';
    trNotice = '';
    trAutoPaused = false;
  }

  function trIsInt(v) {
    return typeof v === 'number' && isFinite(v) && Math.floor(v) === v;
  }

  function trCopyTimeMark(m) {
    var out = { t: vaRound3(m.t) };
    if ((m.source === 'prefill' || m.source === 'prefill_adjusted') && trIsInt(m.contact_id)) {
      out.source = m.source;
      out.contact_id = m.contact_id;
    }
    return out;
  }

  function trTokensEqual(a, b) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return false;
    }
    return true;
  }

  function copyTouchReview(tr) {
    if (!tr || typeof tr !== 'object') return null;
    var hasPending = false;
    var own = Array.isArray(tr.own) ? tr.own.map(function (m) {
      if (!m || typeof m !== 'object') { hasPending = true; return { t: null }; }
      if (typeof m.skip === 'string' && TR_SKIP_REASONS.indexOf(m.skip) !== -1) {
        return { t: null, skip: m.skip };
      }
      if (vaIsFiniteNum(m.t) && m.t >= 0) return trCopyTimeMark(m);
      hasPending = true;
      return { t: null };
    }) : [];
    var extra = Array.isArray(tr.own_extra) ? tr.own_extra.filter(function (m) {
      return m && vaIsFiniteNum(m.t) && m.t >= 0;
    }).map(trCopyTimeMark).sort(function (a, b) {
      return a.t - b.t;
    }) : [];
    var rival = Array.isArray(tr.rival) ? tr.rival.filter(function (m) {
      return m && vaIsFiniteNum(m.t) && m.t >= 0;
    }).map(trCopyTimeMark).sort(function (a, b) {
      return a.t - b.t;
    }) : [];
    var status = (tr.status === 'complete' && !hasPending) ? 'complete' : 'partial';
    return {
      tokens: Array.isArray(tr.tokens) ? tr.tokens.slice() : [],
      status: status,
      own: own,
      own_extra: extra,
      rival: rival,
      note: typeof tr.note === 'string' ? tr.note : null
    };
  }

  function copyTouchPrefill(tp) {
    if (!tp || typeof tp !== 'object') return null;
    function copyProp(p) {
      if (!p || typeof p !== 'object') return null;
      if (!vaIsFiniteNum(p.t) || p.t < 0 || !trIsInt(p.contact_id)) return null;
      var conf = (vaIsFiniteNum(p.confidence) && p.confidence >= 0 && p.confidence <= 1)
        ? p.confidence : 0;
      return {
        t: vaRound3(p.t),
        contact_id: p.contact_id,
        confidence: conf,
        dismissed: !!p.dismissed
      };
    }
    var own = Array.isArray(tp.own) ? tp.own.map(copyProp) : [];
    var rival = Array.isArray(tp.rival) ? tp.rival.map(copyProp).filter(Boolean) : [];
    var unassigned = Array.isArray(tp.unassigned) ? tp.unassigned.filter(function (u) {
      return u && typeof u === 'object' && vaIsFiniteNum(u.t) && u.t >= 0 && trIsInt(u.contact_id);
    }).map(function (u) {
      return { t: vaRound3(u.t), contact_id: u.contact_id };
    }) : [];
    return {
      tokens: Array.isArray(tp.tokens) ? tp.tokens.slice() : [],
      own: own,
      rival: rival,
      unassigned: unassigned
    };
  }

  function isTouchPrefillStale(r) {
    if (!r || !r.touchPrefill) return false;
    return !trTokensEqual(r.touchPrefill.tokens, r.tokens || []);
  }

  function trSamePrefillArtifact(prevMeta, nextOffset, nextGen) {
    return !!(prevMeta &&
      Math.abs(prevMeta.t_offset_s - nextOffset) <= 1e-3 &&
      prevMeta.generator && nextGen &&
      prevMeta.generator.aligner === nextGen.aligner &&
      prevMeta.generator.aligner_version === nextGen.aligner_version &&
      prevMeta.generator.config_sha === nextGen.config_sha);
  }

  function trInvalidateSetPrefill(set, newOffset) {
    if (!set || !set.trPrefillMeta) return 0;
    if (Math.abs(set.trPrefillMeta.t_offset_s - newOffset) <= 1e-3) return 0;
    var dropped = 0;
    (set.rallies || []).forEach(function (r) {
      if (r && r.touchPrefill) {
        delete r.touchPrefill;
        dropped += 1;
      }
    });
    delete set.trPrefillMeta;
    if (set === currentSet()) {
      if (gradingActive() && analysis.entry) analysis.entry.touchPrefill = null;
      if (dropped > 0) {
        trResetTransient();
      }
    }
    return dropped;
  }

  function isTouchReviewStale(r) {
    if (!r || !r.touchReview) return false;
    return !trTokensEqual(r.touchReview.tokens, r.tokens || []);
  }

  function setHasTimestampsFor(set) {
    return !!(set && Array.isArray(set.rallies) && set.rallies.some(function (r) {
      return r && r.start != null;
    }));
  }

  function getTouchReviewDisabledReason(setIdx, allowPending) {
    var idx = (typeof setIdx === 'number') ? setIdx : (analysis ? analysis.currentSet : 0);
    var set = (analysis && analysis.sets[idx]) || null;
    if (!analysis || !set) return 'Configura el partido y carga un registro primero.';
    if (!setHasTimestampsFor(set)) return 'El set no tiene marcas @t:.';
    var local = localVideos[idx];
    if (!local) return 'Carga el video local de este set para marcar toques.';
    if (local.state === 'error') {
      return local.errorMsg || 'El video aún no carga (¿formato no compatible? usa H.264 MP4).';
    }
    if (allowPending && local.state === 'pending' && idx !== analysis.currentSet) {
      return '';
    }
    if (idx === analysis.currentSet &&
        (videoController.getProvider() !== 'local' || !videoController.isReady() ||
         local.state !== 'ready')) {
      return 'Cargando video local de este set…';
    }
    return '';
  }

  function canEnterTouchReview() {
    return !getTouchReviewDisabledReason();
  }

  function trFindNextTimestampedIdx(set, afterIdx) {
    var rallies = (set && set.rallies) || [];
    for (var i = afterIdx + 1; i < rallies.length; i++) {
      if (rallies[i] && rallies[i].start != null) return i;
    }
    return -1;
  }

  function trFindPrevTimestampedIdx(set, beforeIdx) {
    var rallies = (set && set.rallies) || [];
    for (var i = beforeIdx - 1; i >= 0; i--) {
      if (rallies[i] && rallies[i].start != null) return i;
    }
    return -1;
  }

  function trFindEntryRallyIdx(set) {
    var rallies = (set && set.rallies) || [];
    for (var i = 0; i < rallies.length; i++) {
      var r = rallies[i];
      if (!r || r.start == null) continue;
      if (!r.touchReview || isTouchReviewStale(r) || r.touchReview.status !== 'complete') {
        return i;
      }
    }
    return trFindNextTimestampedIdx(set, -1);
  }

  function trSetMaxTs(set) {
    var maxTs = null;
    ((set && set.rallies) || []).forEach(function (r) {
      if (!r) return;
      if (vaIsFiniteNum(r.start)) maxTs = maxTs == null ? r.start : Math.max(maxTs, r.start);
      if (vaIsFiniteNum(r.end)) maxTs = maxTs == null ? r.end : Math.max(maxTs, r.end);
    });
    return maxTs;
  }

  function enterTouchReviewMode() {
    if (!canEnterTouchReview()) return;
    var curSet = currentSet();
    if (!setHasConfirmedTiming(curSet)) {
      trTimingPromptOpen = true;
      trTimingError = '';
      renderTouchReviewPanel();
      return;
    }
    trTimingPromptOpen = false;
    trTimingError = '';
    if (gradingActive()) {
      saveCursor();
      resetSelection();
    }
    landingPickMode = false;
    touchReviewMode = true;
    trResetTransient();
    videoController.setPlaybackRate(TR_ENTRY_RATE);
    if (gradingActive()) {
      var curR = activeRallyObject();
      if (curR && curR.start != null &&
          (!curR.touchReview || isTouchReviewStale(curR) || curR.touchReview.status !== 'complete')) {
        videoController.seekTo(Math.max(0, curR.start - TR_PREROLL_S));
        videoController.pause();
        renderAnalysis();
        saveDraftNow();
        return;
      }
    }
    var targetIdx = trFindEntryRallyIdx(curSet);
    if (targetIdx >= 0) {
      loadCursor(targetIdx);
      return;
    }
    touchReviewMode = false;
    renderAnalysis();
  }

  function exitTouchReviewMode() {
    if (!touchReviewMode) return;
    touchReviewMode = false;
    trResetTransient();
    renderAnalysis();
  }

  function checkTouchReviewAutoPause() {
    if (!touchReviewMode || !gradingActive() || videoController.isPaused()) return;
    var r = activeRallyObject();
    var cur = nowVideoTime();
    if (!r || cur == null) return;
    var stopAt = r.end != null
      ? (r.end + TR_POSTROLL_S)
      : (r.start != null ? r.start + TR_OPEN_END_SLACK_S : null);
    if (stopAt == null) return;
    if (cur < stopAt - 0.05) {
      trAutoPaused = false;
    } else if (!trAutoPaused && cur >= stopAt) {
      trAutoPaused = true;
      videoController.pause();
      updateVideoReadout();
    }
  }

  function setActiveTouchReview(val) {
    if (!analysis) return;
    var clean = val ? copyTouchReview(val) : null;
    analysis.entry.touchReview = clean;
    if (gradingActive()) {
      var set = currentSet();
      if (set && set.rallies[analysis.cursor]) {
        if (clean) set.rallies[analysis.cursor].touchReview = copyTouchReview(clean);
        else delete set.rallies[analysis.cursor].touchReview;
      }
    }
  }

  function setActiveTouchPrefill(val) {
    if (!analysis) return;
    var clean = val ? copyTouchPrefill(val) : null;
    analysis.entry.touchPrefill = clean;
    if (gradingActive()) {
      var set = currentSet();
      if (set && set.rallies[analysis.cursor]) {
        if (clean) set.rallies[analysis.cursor].touchPrefill = copyTouchPrefill(clean);
        else delete set.rallies[analysis.cursor].touchPrefill;
      }
    }
  }

  function trEnsureWorking(r) {
    if (r.touchReview && !isTouchReviewStale(r)) return copyTouchReview(r.touchReview);
    var tokens = Array.isArray(r.tokens) ? r.tokens.slice() : [];
    return {
      tokens: tokens,
      status: 'partial',
      own: tokens.map(function () { return { t: null }; }),
      own_extra: [],
      rival: [],
      note: null
    };
  }

  function trPushUndo(r) {
    trUndoStack.push({
      tr: r && r.touchReview ? copyTouchReview(r.touchReview) : null,
      tp: r && r.touchPrefill ? copyTouchPrefill(r.touchPrefill) : null
    });
    if (trUndoStack.length > 60) trUndoStack.shift();
  }

  function trNextPendingIndex(tr) {
    if (!tr || !Array.isArray(tr.own)) return -1;
    for (var i = 0; i < tr.own.length; i++) {
      var m = tr.own[i];
      if (!m || (m.t == null && !m.skip)) return i;
    }
    return -1;
  }

  function trCheckTime(t, r) {
    if (!vaIsFiniteNum(t) || t < 0) return 'Tiempo de video no válido.';
    if (r && r.start != null) {
      var lo = Math.max(0, r.start - TR_PRE_SLACK_S);
      var hi = r.end != null ? (r.end + TR_POST_SLACK_S) : (r.start + TR_OPEN_END_SLACK_S);
      if (t < lo - 1e-6 || t > hi + 1e-6) {
        return 'El tiempo ' + fmtClockDec2(t) + ' está fuera de la ventana del rally (' +
          fmtClockDec2(lo) + '–' + fmtClockDec2(hi) + ').';
      }
    }
    return '';
  }

  function trCheckOwnOrder(own, idx, t) {
    for (var i = idx - 1; i >= 0; i--) {
      if (own[i] && own[i].t != null && t < own[i].t) {
        return 'No se puede marcar antes del toque propio anterior (' + fmtClockDec2(own[i].t) + ').';
      }
    }
    for (var j = idx + 1; j < own.length; j++) {
      if (own[j] && own[j].t != null && t > own[j].t) {
        return 'No se puede marcar después del toque propio siguiente (' + fmtClockDec2(own[j].t) + ').';
      }
    }
    return '';
  }

  function trInsertSortedTime(list, item) {
    var obj = (typeof item === 'number') ? { t: item } : trCopyTimeMark(item);
    var next = list.slice();
    var pos = next.length;
    for (var i = 0; i < next.length; i++) {
      if (obj.t < next[i].t) { pos = i; break; }
    }
    next.splice(pos, 0, obj);
    return { list: next, idx: pos };
  }

  function trReviewedContactIds(r) {
    var used = {};
    if (!r || !r.touchReview || isTouchReviewStale(r)) return used;
    var tr = r.touchReview;
    ['own', 'own_extra', 'rival'].forEach(function (field) {
      (tr[field] || []).forEach(function (m) {
        if (m && m.t != null &&
            (m.source === 'prefill' || m.source === 'prefill_adjusted') &&
            trIsInt(m.contact_id)) {
          used[String(m.contact_id)] = true;
        }
      });
    });
    return used;
  }

  function trActiveProposals(r) {
    var res = { hasPrefill: false, own: [], ownByIdx: {}, rival: [], missingOwn: [], ordered: [], unassigned: [] };
    if (!r || !r.touchPrefill || isTouchPrefillStale(r)) return res;
    var tp = r.touchPrefill;
    var tr = (r.touchReview && !isTouchReviewStale(r)) ? r.touchReview : null;
    var usedCids = trReviewedContactIds(r);
    res.hasPrefill = true;
    var tokens = r.tokens || [];
    for (var i = 0; i < tokens.length; i++) {
      var human = tr && tr.own && tr.own[i];
      var hasHuman = !!(human && (human.t != null || human.skip));
      if (hasHuman) continue;
      var p = tp.own && tp.own[i];
      if (p && !p.dismissed && !usedCids[String(p.contact_id)]) {
        var oItem = {
          list: 'own', idx: i, t: p.t, contact_id: p.contact_id, confidence: p.confidence
        };
        res.own.push(oItem);
        res.ownByIdx[i] = oItem;
        res.ordered.push(oItem);
      } else {
        res.missingOwn.push(i);
      }
    }
    (tp.rival || []).forEach(function (rp, j) {
      if (rp && !rp.dismissed && !usedCids[String(rp.contact_id)]) {
        var rItem = { list: 'rival', idx: j, t: rp.t, contact_id: rp.contact_id, confidence: rp.confidence };
        res.rival.push(rItem);
        res.ordered.push(rItem);
      }
    });
    res.ordered.sort(function (a, b) {
      if (a.t !== b.t) return a.t - b.t;
      if (a.list !== b.list) return a.list === 'own' ? -1 : 1;
      return a.idx - b.idx;
    });
    res.unassigned = Array.isArray(tp.unassigned) ? tp.unassigned : [];
    return res;
  }

  function trFindActiveProposal(r, selProp) {
    if (!selProp || !r) return null;
    var act = trActiveProposals(r);
    if (selProp.list === 'own') return act.ownByIdx[selProp.idx] || null;
    if (selProp.list === 'rival') {
      for (var i = 0; i < act.rival.length; i++) {
        if (act.rival[i].idx === selProp.idx) return act.rival[i];
      }
    }
    return null;
  }

  function trSelectProposal(spec) {
    if (!touchReviewMode) return;
    var parts = String(spec || '').split(':');
    if (parts.length !== 2) return;
    var listKey = parts[0];
    var idx = parseInt(parts[1], 10);
    var r = activeRallyObject();
    if (!r || isNaN(idx)) return;
    var found = trFindActiveProposal(r, { list: listKey, idx: idx });
    if (!found) return;
    trSelected = null;
    trSelectedProposal = { list: listKey, idx: idx };
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    videoController.pause();
    videoController.seekTo(Math.max(0, found.t));
    renderTouchReviewPanel();
  }

  function trJumpProposal(dir) {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    var act = trActiveProposals(r);
    if (!act.ordered.length) {
      trError = 'No quedan propuestas sin revisar en este rally.';
      renderTouchReviewPanel();
      return;
    }
    var curIdx = -1;
    if (trSelectedProposal) {
      for (var i = 0; i < act.ordered.length; i++) {
        if (act.ordered[i].list === trSelectedProposal.list && act.ordered[i].idx === trSelectedProposal.idx) {
          curIdx = i;
          break;
        }
      }
    }
    var target;
    if (curIdx >= 0) {
      target = act.ordered[(curIdx + dir + act.ordered.length) % act.ordered.length];
    } else {
      var curT = nowVideoTime();
      if (curT == null) {
        target = dir >= 0 ? act.ordered[0] : act.ordered[act.ordered.length - 1];
      } else {
        var bestIdx = 0;
        var bestDist = Infinity;
        for (var j = 0; j < act.ordered.length; j++) {
          var d = Math.abs(act.ordered[j].t - curT);
          if (d < bestDist) { bestDist = d; bestIdx = j; }
        }
        target = act.ordered[bestIdx];
      }
    }
    trSelectProposal(target.list + ':' + target.idx);
  }

  function trResolveTargetProposal(r) {
    var direct = trFindActiveProposal(r, trSelectedProposal);
    if (direct) return direct;
    var curT = nowVideoTime();
    if (curT == null) return null;
    var act = trActiveProposals(r);
    var best = null;
    var bestDist = TR_PREFILL_NEARBY_WINDOW_S + 1e-6;
    act.ordered.forEach(function (p) {
      var d = Math.abs(p.t - curT);
      if (d <= bestDist) { bestDist = d; best = p; }
    });
    return best;
  }

  function trAcceptProposal() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    if (isTouchReviewStale(r)) { trError = 'Revisión obsoleta: reinicia antes de aceptar.'; renderTouchReviewPanel(); return; }
    var target = trResolveTargetProposal(r);
    if (!target) {
      trError = 'Selecciona una propuesta ([ / ]) o sitúa el video cerca (≤ 0.50 s) para aceptarla.';
      renderTouchReviewPanel();
      return;
    }
    var err = trCheckTime(target.t, r);
    if (err) { trError = err; renderTouchReviewPanel(); return; }
    var tr = trEnsureWorking(r);
    var tp = copyTouchPrefill(r.touchPrefill);
    var usedCids = trReviewedContactIds(r);
    if (usedCids[String(target.contact_id)]) {
      if (target.list === 'own' && tp && tp.own[target.idx]) tp.own[target.idx].dismissed = true;
      else if (target.list === 'rival' && tp && tp.rival[target.idx]) tp.rival[target.idx].dismissed = true;
      trSelectedProposal = null;
      trError = 'Ese contacto ya está registrado en la revisión.';
      setActiveTouchPrefill(tp);
      saveDraftNow();
      renderTouchReviewPanel();
      return;
    }
    if (target.list === 'own') {
      var ordErr = trCheckOwnOrder(tr.own, target.idx, target.t);
      if (ordErr) { trError = ordErr; renderTouchReviewPanel(); return; }
      trPushUndo(r);
      tr.own[target.idx] = { t: vaRound3(target.t), source: 'prefill', contact_id: target.contact_id };
      if (tp && tp.own[target.idx]) tp.own[target.idx].dismissed = true;
    } else {
      trPushUndo(r);
      var ins = trInsertSortedTime(tr.rival, { t: target.t, source: 'prefill', contact_id: target.contact_id });
      tr.rival = ins.list;
      if (tp && tp.rival[target.idx]) tp.rival[target.idx].dismissed = true;
    }
    tr.status = 'partial';
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    setActiveTouchPrefill(tp);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trRejectProposal() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    var target = trResolveTargetProposal(r);
    if (!target) {
      trError = 'Selecciona una propuesta ([ / ]) o sitúa el video cerca (≤ 0.50 s) para rechazarla.';
      renderTouchReviewPanel();
      return;
    }
    var tp = copyTouchPrefill(r.touchPrefill);
    if (!tp) return;
    trPushUndo(r);
    if (target.list === 'own' && tp.own[target.idx]) tp.own[target.idx].dismissed = true;
    else if (target.list === 'rival' && tp.rival[target.idx]) tp.rival[target.idx].dismissed = true;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    setActiveTouchPrefill(tp);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trAcceptHighConfidenceProposals() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive() || !r.touchPrefill || isTouchPrefillStale(r)) return;
    if (isTouchReviewStale(r)) { trError = 'Revisión obsoleta: reinicia antes de aceptar.'; renderTouchReviewPanel(); return; }
    var act = trActiveProposals(r);
    var candidates = act.ordered.filter(function (p) {
      return p.confidence >= TR_PREFILL_CONFIDENCE_THRESHOLD;
    });
    if (!candidates.length) {
      trError = 'No hay propuestas con confianza ≥ ' + Math.round(TR_PREFILL_CONFIDENCE_THRESHOLD * 100) + '%.';
      renderTouchReviewPanel();
      return;
    }
    var tr = trEnsureWorking(r);
    var tp = copyTouchPrefill(r.touchPrefill);
    var usedCids = trReviewedContactIds(r);
    var accepted = 0;
    var skipped = 0;
    var snapshot = {
      tr: r.touchReview ? copyTouchReview(r.touchReview) : null,
      tp: copyTouchPrefill(r.touchPrefill)
    };
    candidates.forEach(function (p) {
      var cidKey = String(p.contact_id);
      if (usedCids[cidKey]) {
        if (p.list === 'own' && tp.own[p.idx]) tp.own[p.idx].dismissed = true;
        else if (p.list === 'rival' && tp.rival[p.idx]) tp.rival[p.idx].dismissed = true;
        skipped += 1;
        return;
      }
      if (trCheckTime(p.t, r)) { skipped += 1; return; }
      if (p.list === 'own') {
        if (trCheckOwnOrder(tr.own, p.idx, p.t)) { skipped += 1; return; }
        tr.own[p.idx] = { t: vaRound3(p.t), source: 'prefill', contact_id: p.contact_id };
        if (tp.own[p.idx]) tp.own[p.idx].dismissed = true;
        usedCids[cidKey] = true;
        accepted += 1;
      } else {
        var ins = trInsertSortedTime(tr.rival, { t: p.t, source: 'prefill', contact_id: p.contact_id });
        tr.rival = ins.list;
        if (tp.rival[p.idx]) tp.rival[p.idx].dismissed = true;
        usedCids[cidKey] = true;
        accepted += 1;
      }
    });
    if (!accepted) {
      trError = 'No se aceptó ninguna propuesta (orden o ventana en conflicto).';
      renderTouchReviewPanel();
      return;
    }
    trUndoStack.push(snapshot);
    if (trUndoStack.length > 60) trUndoStack.shift();
    tr.status = 'partial';
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trNotice = '';
    trError = skipped
      ? ('Se aceptaron ' + accepted + ' propuesta(s); se omitieron ' + skipped + ' por conflicto de orden o ventana.')
      : '';
    setActiveTouchReview(tr);
    setActiveTouchPrefill(tp);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trProposalTargetLabel(p, tokens) {
    if (!p) return '';
    if (p.list === 'own') {
      var list = Array.isArray(tokens) ? tokens : [];
      var tok = list[p.idx] || 'Propio';
      return '→ ' + tok + ' (propio ' + (p.idx + 1) + '/' + list.length + ')';
    }
    return '→ Rival';
  }

  function trRetargetTimingInfo(selProp, rawT) {
    var propT = vaRound3(selProp.t);
    if (rawT == null || !isFinite(rawT)) {
      return { t: propT, usesPlayhead: false, outsideTolerance: false, playheadT: null };
    }
    var curT = vaRound3(rawT);
    var within = Math.abs(curT - propT) <= TR_PREFILL_ADJUST_WINDOW_S + 1e-6;
    return {
      t: within ? curT : propT,
      usesPlayhead: within,
      outsideTolerance: !within,
      playheadT: curT
    };
  }

  function trProposalRetargetDisplay(selProp, r, tr, rawT) {
    var tokens = (tr && Array.isArray(tr.tokens)) ? tr.tokens : ((r && r.tokens) || []);
    var tgtLabel = trProposalTargetLabel(selProp, tokens);
    var nextIdx = trNextPendingIndex(tr);
    var nextTok = (nextIdx >= 0 && tokens[nextIdx]) ? tokens[nextIdx] : '';
    var info = trRetargetTimingInfo(selProp, rawT);
    var rtLabel = fmtClockDec2(info.t);
    var jRetargets = !!(nextTok && (selProp.list === 'rival' || selProp.idx !== nextIdx));
    var kRetargets = selProp.list === 'own';
    var parts = ['Y: aceptar ' + tgtLabel];
    if (jRetargets) {
      parts.push('J: reasignar a ' + nextTok + ' (propio ' + (nextIdx + 1) + '/' + tokens.length + ') en ' + rtLabel);
    } else if (nextTok) {
      parts.push('J: marcar ' + nextTok + ' en cursor');
    }
    if (kRetargets) {
      parts.push('K: reasignar a Rival en ' + rtLabel);
    } else {
      parts.push('K: marcar Rival en cursor');
    }
    parts.push('U: rechazar');
    var warnText = '';
    if (info.outsideTolerance && (jRetargets || kRetargets)) {
      var keysLabel = (jRetargets && kRetargets) ? 'J/K' : (jRetargets ? 'J' : 'K');
      warnText = 'Cursor en ' + fmtClockDec2(info.playheadT) +
        ' (> 0.30 s de la propuesta): ' + keysLabel + ' reasignará en ' + rtLabel +
        '. Pulsa Esc o Deseleccionar para marcar en el cursor.';
    }
    return { hintText: parts.join(' · '), warnText: warnText };
  }

  function trResolveOwnTargetIdx(r, tr) {
    if (trSelectedProposal && trSelectedProposal.list === 'own') {
      var selOwnProp = trFindActiveProposal(r, trSelectedProposal);
      if (selOwnProp) return selOwnProp.idx;
    }
    return trNextPendingIndex(tr);
  }

  function trMarkOwn() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    if (isTouchReviewStale(r)) { trError = 'Revisión obsoleta: reinicia antes de marcar.'; renderTouchReviewPanel(); return; }
    var rawT = nowVideoTime();
    var tr = trEnsureWorking(r);
    var selProp = trFindActiveProposal(r, trSelectedProposal);
    var nextIdx = trNextPendingIndex(tr);
    if (selProp && (selProp.list === 'rival' || selProp.idx !== nextIdx)) {
      if (nextIdx < 0) {
        trError = 'No quedan tokens propios pendientes; usa H para extra.';
        renderTouchReviewPanel();
        return;
      }
      var rtInfo = trRetargetTimingInfo(selProp, rawT);
      var rt = rtInfo.t;
      var rtErr = trCheckTime(rt, r);
      if (rtErr) { trError = rtErr; renderTouchReviewPanel(); return; }
      var rtOrdErr = trCheckOwnOrder(tr.own, nextIdx, rt);
      if (rtOrdErr) { trError = rtOrdErr; renderTouchReviewPanel(); return; }
      var tpRt = copyTouchPrefill(r.touchPrefill);
      var usedRt = trReviewedContactIds(r);
      if (usedRt[String(selProp.contact_id)]) {
        if (selProp.list === 'own' && tpRt && tpRt.own[selProp.idx]) tpRt.own[selProp.idx].dismissed = true;
        else if (selProp.list === 'rival' && tpRt && tpRt.rival[selProp.idx]) tpRt.rival[selProp.idx].dismissed = true;
        trSelectedProposal = null;
        trError = 'Ese contacto ya está registrado en la revisión.';
        trNotice = '';
        setActiveTouchPrefill(tpRt);
        saveDraftNow();
        renderTouchReviewPanel();
        return;
      }
      trPushUndo(r);
      tr.own[nextIdx] = { t: rt, source: 'prefill_adjusted', contact_id: selProp.contact_id };
      if (selProp.list === 'own' && tpRt && tpRt.own[selProp.idx]) tpRt.own[selProp.idx].dismissed = true;
      else if (selProp.list === 'rival' && tpRt && tpRt.rival[selProp.idx]) tpRt.rival[selProp.idx].dismissed = true;
      tr.status = 'partial';
      trSelected = null;
      trSelectedProposal = null;
      trCompleteConfirm = false;
      trError = '';
      trNotice = rtInfo.outsideTolerance
        ? ('Propuesta reasignada en ' + fmtClockDec2(rt) + ' (el cursor en ' + fmtClockDec2(rtInfo.playheadT) +
            ' superaba ±0.30 s; pulsa Retroceso para deshacer y Esc para marcar en el cursor).')
        : '';
      setActiveTouchReview(tr);
      if (tpRt) setActiveTouchPrefill(tpRt);
      saveDraftNow();
      renderTouchReviewPanel();
      renderRallies();
      renderTouchReviewSummary();
      return;
    }
    if (rawT == null) { trError = 'El video local no está listo.'; renderTouchReviewPanel(); return; }
    var t = vaRound3(rawT);
    var err = trCheckTime(t, r);
    if (err) { trError = err; renderTouchReviewPanel(); return; }
    if (nextIdx < 0) {
      trError = 'No quedan tokens propios pendientes; usa H para extra.';
      renderTouchReviewPanel();
      return;
    }
    var ordErr = trCheckOwnOrder(tr.own, nextIdx, t);
    if (ordErr) { trError = ordErr; renderTouchReviewPanel(); return; }
    trPushUndo(r);
    var tp = (r.touchPrefill && !isTouchPrefillStale(r)) ? copyTouchPrefill(r.touchPrefill) : null;
    var activeProp = tp && trActiveProposals(r).ownByIdx[nextIdx];
    if (activeProp && Math.abs(t - activeProp.t) <= TR_PREFILL_ADJUST_WINDOW_S + 1e-6) {
      tr.own[nextIdx] = { t: t, source: 'prefill_adjusted', contact_id: activeProp.contact_id };
    } else {
      tr.own[nextIdx] = { t: t };
    }
    if (activeProp) tp.own[nextIdx].dismissed = true;
    tr.status = 'partial';
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    if (tp) setActiveTouchPrefill(tp);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trSkipOwn(reason) {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive() || TR_SKIP_REASONS.indexOf(reason) === -1) return;
    if (isTouchReviewStale(r)) { trError = 'Revisión obsoleta: reinicia antes de marcar.'; renderTouchReviewPanel(); return; }
    var tr = trEnsureWorking(r);
    var nextIdx = trResolveOwnTargetIdx(r, tr);
    if (nextIdx < 0) {
      trError = 'No quedan tokens propios pendientes.';
      renderTouchReviewPanel();
      return;
    }
    trPushUndo(r);
    var tp = (r.touchPrefill && !isTouchPrefillStale(r)) ? copyTouchPrefill(r.touchPrefill) : null;
    if (tp && tp.own[nextIdx]) tp.own[nextIdx].dismissed = true;
    tr.own[nextIdx] = { t: null, skip: reason };
    tr.status = 'partial';
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    if (tp) setActiveTouchPrefill(tp);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trMarkList(listKey) {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    if (isTouchReviewStale(r)) { trError = 'Revisión obsoleta: reinicia antes de marcar.'; renderTouchReviewPanel(); return; }
    var rawT = nowVideoTime();
    var tr = trEnsureWorking(r);
    if (listKey === 'rival') {
      var selOwn = trFindActiveProposal(r, trSelectedProposal);
      if (selOwn && selOwn.list === 'own') {
        var rtInfoOwn = trRetargetTimingInfo(selOwn, rawT);
        var rt = rtInfoOwn.t;
        var rtErr = trCheckTime(rt, r);
        if (rtErr) { trError = rtErr; renderTouchReviewPanel(); return; }
        var tpOwn = copyTouchPrefill(r.touchPrefill);
        var usedOwn = trReviewedContactIds(r);
        if (usedOwn[String(selOwn.contact_id)]) {
          if (tpOwn && tpOwn.own[selOwn.idx]) tpOwn.own[selOwn.idx].dismissed = true;
          trSelectedProposal = null;
          trError = 'Ese contacto ya está registrado en la revisión.';
          trNotice = '';
          setActiveTouchPrefill(tpOwn);
          saveDraftNow();
          renderTouchReviewPanel();
          return;
        }
        trPushUndo(r);
        var insOwn = trInsertSortedTime(tr.rival, {
          t: rt, source: 'prefill_adjusted', contact_id: selOwn.contact_id
        });
        tr.rival = insOwn.list;
        if (tpOwn && tpOwn.own[selOwn.idx]) tpOwn.own[selOwn.idx].dismissed = true;
        tr.status = 'partial';
        trSelected = null;
        trSelectedProposal = null;
        trCompleteConfirm = false;
        trError = '';
        trNotice = rtInfoOwn.outsideTolerance
          ? ('Propuesta reasignada en ' + fmtClockDec2(rt) + ' (el cursor en ' + fmtClockDec2(rtInfoOwn.playheadT) +
              ' superaba ±0.30 s; pulsa Retroceso para deshacer y Esc para marcar en el cursor).')
          : '';
        setActiveTouchReview(tr);
        if (tpOwn) setActiveTouchPrefill(tpOwn);
        saveDraftNow();
        renderTouchReviewPanel();
        renderRallies();
        renderTouchReviewSummary();
        return;
      }
    }
    if (rawT == null) { trError = 'El video local no está listo.'; renderTouchReviewPanel(); return; }
    var t = vaRound3(rawT);
    var err = trCheckTime(t, r);
    if (err) { trError = err; renderTouchReviewPanel(); return; }
    trPushUndo(r);
    var tp = (listKey === 'rival' && r.touchPrefill && !isTouchPrefillStale(r))
      ? copyTouchPrefill(r.touchPrefill) : null;
    var matchedProp = null;
    if (tp) {
      var activeRivals = trActiveProposals(r).rival;
      if (trSelectedProposal && trSelectedProposal.list === 'rival') {
        var sp = trFindActiveProposal(r, trSelectedProposal);
        if (sp && Math.abs(t - sp.t) <= TR_PREFILL_ADJUST_WINDOW_S + 1e-6) {
          matchedProp = sp;
        }
      }
      if (!matchedProp) {
        var bestDist = TR_PREFILL_ADJUST_WINDOW_S + 1e-6;
        activeRivals.forEach(function (rp) {
          var d = Math.abs(t - rp.t);
          if (d <= bestDist) { bestDist = d; matchedProp = rp; }
        });
      }
    }
    var mark = matchedProp
      ? { t: t, source: 'prefill_adjusted', contact_id: matchedProp.contact_id }
      : { t: t };
    if (matchedProp) tp.rival[matchedProp.idx].dismissed = true;
    var inserted = trInsertSortedTime(tr[listKey], mark);
    tr[listKey] = inserted.list;
    tr.status = 'partial';
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    if (tp) setActiveTouchPrefill(tp);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trUndo() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive() || !trUndoStack.length) return;
    var prev = trUndoStack.pop();
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    if (prev && (Object.prototype.hasOwnProperty.call(prev, 'tr') || Object.prototype.hasOwnProperty.call(prev, 'tp'))) {
      setActiveTouchReview(prev.tr);
      setActiveTouchPrefill(prev.tp);
    } else {
      setActiveTouchReview(prev);
    }
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trSelectChip(spec) {
    if (!touchReviewMode) return;
    var parts = String(spec || '').split(':');
    if (parts.length !== 2) return;
    var listKey = parts[0];
    var idx = parseInt(parts[1], 10);
    var r = activeRallyObject();
    if (!r || !r.touchReview || isNaN(idx)) return;
    var arr = r.touchReview[listKey];
    if (!Array.isArray(arr) || idx < 0 || idx >= arr.length) return;
    trSelected = { list: listKey, idx: idx };
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    if (arr[idx] && arr[idx].t != null) {
      videoController.pause();
      videoController.seekTo(arr[idx].t);
    }
    renderTouchReviewPanel();
  }

  function trRetimeSelected() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !r.touchReview || !trSelected || isTouchReviewStale(r)) return;
    var rawT = nowVideoTime();
    if (rawT == null) { trError = 'El video local no está listo.'; renderTouchReviewPanel(); return; }
    var t = vaRound3(rawT);
    var err = trCheckTime(t, r);
    if (err) { trError = err; renderTouchReviewPanel(); return; }
    var tr = copyTouchReview(r.touchReview);
    function nextMark(oldM) {
      if (oldM && (oldM.source === 'prefill' || oldM.source === 'prefill_adjusted') && trIsInt(oldM.contact_id)) {
        return { t: t, source: 'prefill_adjusted', contact_id: oldM.contact_id };
      }
      return { t: t };
    }
    if (trSelected.list === 'own') {
      var ordErr = trCheckOwnOrder(tr.own, trSelected.idx, t);
      if (ordErr) { trError = ordErr; renderTouchReviewPanel(); return; }
      trPushUndo(r);
      tr.own[trSelected.idx] = nextMark(tr.own[trSelected.idx]);
    } else {
      var arr = tr[trSelected.list];
      if (!Array.isArray(arr) || trSelected.idx >= arr.length) return;
      trPushUndo(r);
      var oldM = arr.splice(trSelected.idx, 1)[0];
      var inserted = trInsertSortedTime(arr, nextMark(oldM));
      tr[trSelected.list] = inserted.list;
      trSelected = { list: trSelected.list, idx: inserted.idx };
    }
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    saveDraftNow();
    renderTouchReviewPanel();
    renderTouchReviewSummary();
  }

  function trDeleteSelected() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !r.touchReview || !trSelected || isTouchReviewStale(r)) return;
    var tr = copyTouchReview(r.touchReview);
    trPushUndo(r);
    if (trSelected.list === 'own') {
      tr.own[trSelected.idx] = { t: null };
      tr.status = 'partial';
    } else {
      tr[trSelected.list].splice(trSelected.idx, 1);
    }
    trSelected = null;
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trResetStale() {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    trPushUndo(r);
    trSelected = null;
    trSelectedProposal = null;
    trCompleteConfirm = false;
    trError = '';
    trNotice = '';
    setActiveTouchReview({
      tokens: (r.tokens || []).slice(),
      status: 'partial',
      own: (r.tokens || []).map(function () { return { t: null }; }),
      own_extra: [],
      rival: [],
      note: null
    });
    saveDraftNow();
    renderTouchReviewPanel();
    renderRallies();
    renderTouchReviewSummary();
  }

  function trCompleteAndNext(forceConfirm) {
    if (!touchReviewMode) return;
    var r = activeRallyObject();
    if (!r || !gradingActive()) return;
    if (isTouchReviewStale(r)) {
      trError = 'Revisión obsoleta: reiníciala antes de marcarla como completa.';
      renderTouchReviewPanel();
      return;
    }
    var tr = trEnsureWorking(r);
    var pending = 0;
    tr.own.forEach(function (m) {
      if (!m || (m.t == null && !m.skip)) pending += 1;
    });
    if (pending > 0) {
      trCompleteConfirm = false;
      trError = 'Quedan ' + pending + ' toque(s) propio(s) pendiente(s); márcalos (J), acéptalos (Y) u omítelos (N / ≠) antes de completar.';
      renderTouchReviewPanel();
      return;
    }
    var act = trActiveProposals(r);
    if (act.rival.length > 0 && !forceConfirm && !trCompleteConfirm) {
      trCompleteConfirm = true;
      trError = '';
      renderTouchReviewPanel();
      return;
    }
    trCompleteConfirm = false;
    tr.status = 'complete';
    trSelected = null;
    trSelectedProposal = null;
    trError = '';
    trNotice = '';
    setActiveTouchReview(tr);
    saveDraftNow();
    var curSet = currentSet();
    var nextIdx = trFindNextTimestampedIdx(curSet, analysis.cursor);
    if (nextIdx >= 0) {
      gotoRally(nextIdx);
      return;
    }
    vaNotice = { kind: 'info', lines: ['Revisión de toques terminada para este set.'] };
    gotoRally((curSet && curSet.rallies.length) || 0);
  }

  function trShiftSetMarks(set, oldOffset, newOffset) {
    var delta = vaRound3(oldOffset - newOffset);
    var out = { shiftedRallies: 0, outOfWindow: [] };
    if (!set || !Array.isArray(set.rallies) || Math.abs(delta) <= 1e-6) return out;
    set.rallies.forEach(function (r, ri) {
      if (!r || !r.touchReview) return;
      var tr = copyTouchReview(r.touchReview);
      var anyShifted = false;
      var outside = false;
      var lo = (r.start != null) ? Math.max(0, r.start - TR_PRE_SLACK_S) : 0;
      var hi = (r.end != null)
        ? (r.end + TR_POST_SLACK_S)
        : (r.start != null ? r.start + TR_OPEN_END_SLACK_S : Infinity);
      function shiftMark(m) {
        if (!m || m.t == null) return m;
        anyShifted = true;
        var nextT = vaRound3(m.t + delta);
        if (nextT < 0) { nextT = 0; outside = true; }
        else if (r.start != null && (nextT < lo - 1e-6 || nextT > hi + 1e-6)) outside = true;
        var res = { t: nextT };
        if ((m.source === 'prefill' || m.source === 'prefill_adjusted') && trIsInt(m.contact_id)) {
          res.source = m.source;
          res.contact_id = m.contact_id;
        }
        return res;
      }
      tr.own = tr.own.map(shiftMark);
      tr.own_extra = tr.own_extra.map(shiftMark);
      tr.rival = tr.rival.map(shiftMark);
      if (anyShifted) {
        r.touchReview = copyTouchReview(tr);
        out.shiftedRallies += 1;
        if (outside) out.outOfWindow.push(ri + 1);
      }
    });
    if (gradingActive() && set === currentSet()) {
      var curR = set.rallies[analysis.cursor];
      if (curR && curR.touchReview) analysis.entry.touchReview = copyTouchReview(curR.touchReview);
    }
    return out;
  }

  function trConfirmTiming() {
    var curSet = currentSet();
    if (!curSet) return;
    var offEl = byId('tr-timing-offset');
    var fpsEl = byId('tr-timing-fps');
    var offRaw = offEl ? String(offEl.value || '').trim() : '0';
    var off = offRaw === '' ? 0 : parseFloat(offRaw);
    if (!vaIsFiniteNum(off)) {
      trTimingError = 'Introduce un offset numérico válido en segundos.';
      renderTouchReviewPanel();
      return;
    }
    var fpsRaw = fpsEl ? String(fpsEl.value || '').trim() : '';
    var fpsVal = null;
    if (fpsRaw !== '') {
      var parsedFps = vaRound3(parseFloat(fpsRaw));
      if (!isPosFinite(parsedFps) || parsedFps < 1) {
        trTimingError = 'Los FPS deben ser un número mayor o igual a 1 (o déjalo vacío).';
        renderTouchReviewPanel();
        return;
      }
      fpsVal = parsedFps;
    }
    var wasConfirmed = setHasConfirmedTiming(curSet);
    var prevOffset = getSetTimeOffset(curSet);
    curSet.trTiming = { t_offset_s: vaRound3(off), fps: fpsVal, confirmed: true };
    var newOffset = getSetTimeOffset(curSet);
    var shiftRes = wasConfirmed
      ? trShiftSetMarks(curSet, prevOffset, newOffset)
      : { shiftedRallies: 0, outOfWindow: [] };
    var droppedPf = trInvalidateSetPrefill(curSet, newOffset);
    if (Math.abs(prevOffset - newOffset) > 1e-6) trUndoStack = [];
    var noticeLines = [];
    if (shiftRes.shiftedRallies > 0) {
      var deltaStr = vaRound3(prevOffset - newOffset);
      var msg = 'Offset actualizado (' + prevOffset + ' → ' + newOffset + ' s): se desplazaron ' +
        shiftRes.shiftedRallies + ' rally(s) en ' + (deltaStr > 0 ? '+' : '') + deltaStr + ' s.';
      if (shiftRes.outOfWindow.length) {
        msg += ' Revisa rally(s) fuera de ventana: ' + shiftRes.outOfWindow.join(', ') + '.';
      }
      noticeLines.push(msg);
    }
    if (droppedPf > 0) {
      noticeLines.push('Se descartaron propuestas de pre-llenado en ' + droppedPf +
        ' rally(s) de este set porque el offset cambió.');
    }
    if (noticeLines.length) {
      vaNotice = { kind: (shiftRes.outOfWindow.length || droppedPf > 0) ? 'warn' : 'info', lines: noticeLines };
    }
    trTimingPromptOpen = false;
    trTimingError = '';
    saveDraftNow();
    renderTouchReviewGuide();
    enterTouchReviewMode();
  }

  function handleTouchReviewAction(action) {
    if (action === 'confirm-timing') { trConfirmTiming(); return; }
    if (action === 'cancel-timing') {
      trTimingPromptOpen = false;
      trTimingError = '';
      renderTouchReviewPanel();
      return;
    }
    if (action === 'edit-timing') {
      if (setHasImportedTiming(currentSet())) return;
      if (touchReviewMode) {
        touchReviewMode = false;
        trResetTransient();
      }
      trTimingPromptOpen = true;
      trTimingError = '';
      renderAnalysis();
      return;
    }
    if (action === 'toggle-mode') {
      if (touchReviewMode) exitTouchReviewMode();
      else enterTouchReviewMode();
      return;
    }
    if (action === 'mark-own') { trMarkOwn(); return; }
    if (action === 'mark-rival') { trMarkList('rival'); return; }
    if (action === 'mark-extra') { trMarkList('own_extra'); return; }
    if (action === 'skip-not-visible') { trSkipOwn('not_visible'); return; }
    if (action === 'skip-log-mismatch') { trSkipOwn('log_mismatch'); return; }
    if (action === 'undo') { trUndo(); return; }
    if (action === 'toggle-play') { videoController.togglePlay(); return; }
    if (action === 'prev-proposal') { trJumpProposal(-1); return; }
    if (action === 'next-proposal') { trJumpProposal(1); return; }
    if (action === 'accept-proposal') { trAcceptProposal(); return; }
    if (action === 'reject-proposal') { trRejectProposal(); return; }
    if (action === 'accept-high-conf') { trAcceptHighConfidenceProposals(); return; }
    if (action === 'complete-next') { trCompleteAndNext(false); return; }
    if (action === 'complete-confirm') { trCompleteAndNext(true); return; }
    if (action === 'complete-cancel') { trCompleteConfirm = false; renderTouchReviewPanel(); return; }
    if (action === 'retime-selected') { trRetimeSelected(); return; }
    if (action === 'delete-selected') { trDeleteSelected(); return; }
    if (action === 'deselect') {
      trSelected = null;
      trSelectedProposal = null;
      trCompleteConfirm = false;
      trError = '';
      trNotice = '';
      renderTouchReviewPanel();
      return;
    }
    if (action === 'reset-stale') { trResetStale(); return; }
  }

  function trMiniTimelineBounds(r, tr, act) {
    var lo = (r && r.start != null) ? Math.max(0, r.start - TR_PREROLL_S) : Infinity;
    var hi = (r && r.start != null)
      ? (r.end != null ? r.end + TR_POSTROLL_S : r.start + TR_OPEN_END_SLACK_S)
      : -Infinity;
    function include(t) {
      if (!vaIsFiniteNum(t) || t < 0) return;
      if (t < lo) lo = t;
      if (t > hi) hi = t;
    }
    (tr.own || []).forEach(function (m) { if (m && m.t != null) include(m.t); });
    (tr.own_extra || []).forEach(function (m) { if (m && m.t != null) include(m.t); });
    (tr.rival || []).forEach(function (m) { if (m && m.t != null) include(m.t); });
    (act.ordered || []).forEach(function (p) { include(p.t); });
    (act.unassigned || []).forEach(function (u) { include(u.t); });
    if (!isFinite(lo) || !isFinite(hi)) return { lo: 0, hi: 1 };
    if (hi <= lo) hi = lo + 1;
    return { lo: lo, hi: hi };
  }

  function updateTouchReviewProposalTiming() {
    var hintEl = byId('tr-proposal-target-hint');
    var warnEl = byId('tr-proposal-retarget-warn');
    var warnTextEl = byId('tr-proposal-retarget-warn-text');
    if (!hintEl && !warnEl) return;
    if (!touchReviewMode || !trSelectedProposal) return;
    var r = activeRallyObject();
    if (!r || isTouchReviewStale(r)) return;
    var selProp = trFindActiveProposal(r, trSelectedProposal);
    if (!selProp) return;
    var tr = r.touchReview ? r.touchReview : {
      tokens: (r.tokens || []).slice(),
      own: (r.tokens || []).map(function () { return { t: null }; })
    };
    var disp = trProposalRetargetDisplay(selProp, r, tr, nowVideoTime());
    if (hintEl) hintEl.textContent = disp.hintText;
    if (warnTextEl) warnTextEl.textContent = disp.warnText;
    if (warnEl) warnEl.hidden = !disp.warnText;
  }

  function updateTouchReviewPlayhead() {
    updateTouchReviewProposalTiming();
    var ph = byId('tr-timeline-playhead');
    if (!ph) return;
    var lo = parseFloat(ph.getAttribute('data-lo'));
    var hi = parseFloat(ph.getAttribute('data-hi'));
    var cur = nowVideoTime();
    if (!vaIsFiniteNum(lo) || !vaIsFiniteNum(hi) || hi <= lo || cur == null) {
      ph.hidden = true;
      return;
    }
    var pct = Math.max(0, Math.min(100, ((cur - lo) / (hi - lo)) * 100));
    ph.hidden = false;
    ph.style.left = pct.toFixed(2) + '%';
  }

  function trRenderMiniTimeline(r, tr, act, stale) {
    var b = trMiniTimelineBounds(r, tr, act);
    function pct(t) {
      return Math.max(0, Math.min(100, ((t - b.lo) / (b.hi - b.lo)) * 100)).toFixed(2);
    }
    function tlItem(cls, leftPct, attr, title, label) {
      if (!touchReviewMode) {
        return '<span class="' + cls + ' lg-tr-tl__marker--readonly" style="left:' + leftPct + '%"' +
          ' title="' + esc(title) + '" aria-hidden="true"></span>';
      }
      return '<button type="button" class="' + cls + '" style="left:' + leftPct + '%" ' +
        attr + ' title="' + esc(title) + '" aria-label="' + esc(label) + '"></button>';
    }
    var bits = [];
    (act.unassigned || []).forEach(function (u, i) {
      bits.push(tlItem(
        'lg-tr-tl__tick--unassigned',
        pct(u.t),
        'data-tr-seek-hint="' + esc(String(u.t)) + '"',
        'Pista sin asignar ' + fmtClockDec2(u.t),
        'Pista sin asignar ' + (i + 1) + ' ' + fmtClockDec2(u.t)
      ));
    });
    if (!stale) {
      (tr.own || []).forEach(function (m, i) {
        if (!m || m.t == null) return;
        bits.push(tlItem(
          'lg-tr-tl__marker lg-tr-tl__marker--own',
          pct(m.t),
          'data-tr-select="own:' + i + '"',
          (tr.tokens[i] || 'Propio') + ' ' + fmtClockDec2(m.t),
          'Propio ' + (tr.tokens[i] || '') + ' ' + fmtClockDec2(m.t)
        ));
      });
      (tr.own_extra || []).forEach(function (m, i) {
        bits.push(tlItem(
          'lg-tr-tl__marker lg-tr-tl__marker--extra',
          pct(m.t),
          'data-tr-select="own_extra:' + i + '"',
          'Extra ' + fmtClockDec2(m.t),
          'Extra ' + fmtClockDec2(m.t)
        ));
      });
      (tr.rival || []).forEach(function (m, i) {
        bits.push(tlItem(
          'lg-tr-tl__marker lg-tr-tl__marker--rival',
          pct(m.t),
          'data-tr-select="rival:' + i + '"',
          'Rival ' + fmtClockDec2(m.t),
          'Rival ' + fmtClockDec2(m.t)
        ));
      });
      (act.ordered || []).forEach(function (p) {
        var low = p.confidence < TR_PREFILL_CONFIDENCE_THRESHOLD;
        var isSel = trSelectedProposal && trSelectedProposal.list === p.list && trSelectedProposal.idx === p.idx;
        var cls = 'lg-tr-tl__marker lg-tr-tl__marker--proposal' +
          (p.list === 'rival' ? ' lg-tr-tl__marker--rival-p' : '') +
          (low ? ' is-low-conf' : '') +
          (isSel ? ' is-selected' : '');
        var pTarget = trProposalTargetLabel(p, tr.tokens);
        var pLabel = pTarget + ' · ' + fmtClockDec2(p.t) + ' (' + Math.round(p.confidence * 100) + '%)';
        bits.push(tlItem(
          cls,
          pct(p.t),
          'data-tr-select-proposal="' + p.list + ':' + p.idx + '"',
          pLabel,
          pLabel
        ));
      });
    }
    var cur = nowVideoTime();
    var phPct = (cur != null) ? pct(cur) : '0';
    var phHidden = (cur == null) ? ' hidden' : '';
    var selPropTl = (touchReviewMode && !stale) ? trFindActiveProposal(r, trSelectedProposal) : null;
    var tlTargetHtml = selPropTl
      ? '<span class="lg-tr-tl__target">' + esc(trProposalTargetLabel(selPropTl, tr.tokens)) + '</span>'
      : '';
    return '<div class="lg-tr-timeline" aria-label="Línea de tiempo del rally">' +
      '<div class="lg-tr-timeline__labels"><span>' + esc(fmtClockDec2(b.lo)) + '</span>' +
        tlTargetHtml +
        '<span>' + esc(fmtClockDec2(b.hi)) + '</span></div>' +
      '<div class="lg-tr-timeline__track">' +
        '<div class="lg-tr-tl__rail" aria-hidden="true"></div>' +
        bits.join('') +
        '<div id="tr-timeline-playhead" class="lg-tr-tl__playhead" data-lo="' + b.lo + '" data-hi="' + b.hi +
          '" style="left:' + phPct + '%"' + phHidden + ' aria-hidden="true"></div>' +
      '</div>' +
    '</div>';
  }

  function renderTouchReviewPanel() {
    var host = byId('analysis-touch-review-panel');
    if (!host || !analysis) return;
    var curSet = currentSet();
    if (trTimingPromptOpen && !touchReviewMode) {
      var curOff = (!setHasConfirmedTiming(curSet) && curSet && curSet.trPrefillMeta)
        ? curSet.trPrefillMeta.t_offset_s
        : getSetTimeOffset(curSet);
      var curFps = getSetExplicitFps(curSet);
      var fpsInputVal = curFps != null ? String(curFps) : String(DEFAULT_VIDEO_FPS);
      var pfHint = (!setHasConfirmedTiming(curSet) && curSet && curSet.trPrefillMeta)
        ? '<p class="lg-tr-hint">Pre-llenado cargado con offset sugerido: ' + esc(String(curSet.trPrefillMeta.t_offset_s)) + ' s.</p>'
        : '';
      host.hidden = false;
      host.innerHTML =
        '<div class="lg-tr-timing">' +
          '<p class="lg-tr-timing__title">Sincronización del Set ' + (analysis.currentSet + 1) + '</p>' +
          '<p class="lg-tr-timing__desc">Este set no tiene sugerencias importadas. Confirma el desfase respecto a YouTube (t_local = t_youtube + offset) y los FPS antes de marcar.</p>' +
          pfHint +
          '<p class="lg-tr-hint">Si usas un offset distinto de 0 s, refléjalo también en t_offset_s del manifiesto para eval-touch-review.</p>' +
          '<div class="lg-tr-timing__fields">' +
            '<label class="lg-tr-timing__field">Offset (s)' +
              '<input type="number" id="tr-timing-offset" step="0.01" inputmode="decimal" value="' + esc(String(curOff)) + '">' +
            '</label>' +
            '<label class="lg-tr-timing__field">FPS (opcional, defecto 30)' +
              '<input type="number" id="tr-timing-fps" step="0.01" min="1" inputmode="decimal" value="' + esc(fpsInputVal) + '">' +
            '</label>' +
          '</div>' +
          (trTimingError ? '<p class="lg-error" role="alert" style="display:block">' + esc(trTimingError) + '</p>' : '') +
          '<div class="lg-tr-panel__actions">' +
            '<button type="button" id="tr-timing-confirm" class="btn-primary lg-tr-btn" data-tr-action="confirm-timing">✓ Confirmar y marcar</button>' +
            '<button type="button" id="tr-timing-cancel" class="lg-btn-ghost lg-tr-btn" data-tr-action="cancel-timing">Cancelar</button>' +
          '</div>' +
        '</div>';
      var offFocus = byId('tr-timing-offset');
      if (offFocus && (!document.activeElement || !host.contains(document.activeElement))) {
        try { offFocus.focus(); } catch (e) {}
      }
      return;
    }
    var r = activeRallyObject();
    var act = trActiveProposals(r);
    var show = gradingActive() && (touchReviewMode || !!(r && (r.touchReview || act.hasPrefill)));
    host.hidden = !show;
    if (!show) { host.innerHTML = ''; return; }
    var stale = isTouchReviewStale(r);
    var tr = (!stale && r.touchReview) ? r.touchReview : {
      tokens: (r.tokens || []).slice(),
      status: 'partial',
      own: (r.tokens || []).map(function () { return { t: null }; }),
      own_extra: [],
      rival: [],
      note: null
    };
    var nextIdx = trNextPendingIndex(tr);
    var marked = 0, skipped = 0;
    tr.own.forEach(function (m) {
      if (m && m.t != null) marked += 1;
      else if (m && m.skip) skipped += 1;
    });
    var openEnded = !!(r && r.start != null && r.end == null);
    var statusText = (stale ? 'Obsoleta' : (tr.status === 'complete' ? 'Completa ✓' : 'Parcial')) +
      (openEnded ? ' · sin fin' : '');
    var summary = 'Propios: ' + marked + '/' + tr.tokens.length +
      ' · Omitidos: ' + skipped +
      ' · Extra: ' + tr.own_extra.length +
      ' · Rival: ' + tr.rival.length;

    var offsetHintHtml = '';
    if (touchReviewMode) {
      var curOffsetVal = getSetTimeOffset(curSet);
      var curFpsVal = getSetExplicitFps(curSet);
      var timingText = 'Offset: ' + curOffsetVal + ' s · FPS: ' + (curFpsVal != null ? curFpsVal : '—') +
        (setHasImportedTiming(curSet) ? ' (sugerencias)' : (setHasConfirmedTiming(curSet) ? ' (confirmado)' : ' (asumido)'));
      offsetHintHtml =
        '<div class="lg-tr-panel__head">' +
          '<p class="lg-tr-hint">' + esc(timingText) + '</p>' +
          (setHasImportedTiming(curSet)
            ? ''
            : '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="edit-timing">⏱ Ajustar</button>') +
        '</div>';
    }

    var staleHtml = stale
      ? '<div class="lg-tr-stale"><span>Los tokens del rally cambiaron después de marcar. Esta revisión no se exportará.</span>' +
        (touchReviewMode
          ? '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="reset-stale">↻ Reiniciar revisión</button>'
          : '') +
        '</div>'
      : '';

    var prefillBarHtml = '';
    var proposalTargetHtml = '';
    var prefillActionsHtml = '';
    if (act.hasPrefill && !stale) {
      var pfCounter = 'Propuestas ' + act.own.length + '/' + tr.tokens.length +
        ' · faltan ' + act.missingOwn.length +
        ' · rivales ' + act.rival.length +
        (act.unassigned.length ? (' · pistas ' + act.unassigned.length) : '');
      var highConfCount = act.ordered.filter(function (p) {
        return p.confidence >= TR_PREFILL_CONFIDENCE_THRESHOLD;
      }).length;
      prefillBarHtml = '<div class="lg-tr-prefill-bar"><span>' + esc(pfCounter) + '</span></div>';
      var selProp = touchReviewMode ? trFindActiveProposal(r, trSelectedProposal) : null;
      if (selProp) {
        var tgtLabel = trProposalTargetLabel(selProp, tr.tokens);
        var rtDisp = trProposalRetargetDisplay(selProp, r, tr, nowVideoTime());
        proposalTargetHtml =
          '<div class="lg-tr-proposal-target" role="status" aria-live="polite">' +
            '<span>Propuesta seleccionada: ' + esc(fmtClockDec2(selProp.t)) + ' (' +
              Math.round(selProp.confidence * 100) + '%) <strong>' + esc(tgtLabel) + '</strong></span>' +
            '<span id="tr-proposal-target-hint" class="lg-tr-proposal-target__hint">' +
              esc(rtDisp.hintText) +
            '</span>' +
            '<div id="tr-proposal-retarget-warn" class="lg-tr-proposal-target__warn" role="alert"' +
              (rtDisp.warnText ? '' : ' hidden') + '>' +
              '<span id="tr-proposal-retarget-warn-text">' + esc(rtDisp.warnText) + '</span>' +
              '<button type="button" class="lg-btn-ghost lg-tr-btn lg-tr-proposal-target__deselect"' +
                ' data-tr-action="deselect">Deseleccionar (Esc)</button>' +
            '</div>' +
          '</div>';
      }
      if (touchReviewMode && (act.ordered.length > 0)) {
        prefillActionsHtml =
          '<div class="lg-tr-panel__actions">' +
            '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="prev-proposal">← Propuesta ([)</button>' +
            '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="next-proposal">Propuesta → (])</button>' +
            '<button type="button" class="btn-primary lg-tr-btn" data-tr-action="accept-proposal">✓ Aceptar (Y)</button>' +
            '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="reject-proposal">✕ Rechazar (U)</button>' +
            '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="accept-high-conf"' +
              (highConfCount ? '' : ' disabled') + '>✓✓ Aceptar propuestas ≥ ' +
              Math.round(TR_PREFILL_CONFIDENCE_THRESHOLD * 100) + '%</button>' +
          '</div>';
      }
    }

    var timelineHtml = (r.start != null || act.hasPrefill || tr.tokens.length)
      ? trRenderMiniTimeline(r, tr, act, stale) : '';

    var actionsHtml = (touchReviewMode && !stale)
      ? '<div class="lg-tr-panel__actions">' +
          '<button type="button" class="btn-primary lg-tr-btn" data-tr-action="mark-own">J · Propio</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="mark-rival">K · Rival</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="mark-extra">H · Propio extra</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="skip-not-visible">N · No visible</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="skip-log-mismatch">≠ No coincide</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="undo"' + (trUndoStack.length ? '' : ' disabled') + '>⌫ Deshacer</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="toggle-play">Space · Play/Pausa</button>' +
          '<button type="button" class="btn-success lg-tr-btn" data-tr-action="complete-next">Enter · Revisado ▶</button>' +
        '</div>'
      : '';

    var confirmHtml = (touchReviewMode && trCompleteConfirm && !stale)
      ? '<div class="lg-tr-confirm" role="alert">' +
          '<span>Quedan ' + act.rival.length + ' propuesta(s) rival(es) sin revisar (no se exportarán). ¿Marcar rally como completo?</span>' +
          '<div class="lg-tr-panel__actions">' +
            '<button type="button" class="btn-success lg-tr-btn" data-tr-action="complete-confirm">✓ Sí, completar</button>' +
            '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="complete-cancel">Cancelar</button>' +
          '</div>' +
        '</div>'
      : '';

    function srcTag(m) {
      if (m.source === 'prefill') return ' · IA';
      if (m.source === 'prefill_adjusted') return ' · IA*';
      return '';
    }

    var ownChips = tr.tokens.map(function (tok, i) {
      var m = tr.own[i] || { t: null };
      var prop = (!stale && act.hasPrefill) ? act.ownByIdx[i] : null;
      var cls = 'lg-tr-chip';
      var state = 'pendiente';
      var isPropSel = touchReviewMode && trSelectedProposal &&
        trSelectedProposal.list === 'own' && trSelectedProposal.idx === i;
      var isSel = touchReviewMode && trSelected && trSelected.list === 'own' && trSelected.idx === i;
      if (m.t != null) {
        cls += ' lg-tr-chip--marked';
        state = '✓ ' + fmtClockDec2(m.t) + srcTag(m);
      } else if (m.skip === 'not_visible') {
        cls += ' lg-tr-chip--skipped';
        state = '⊘ no visible';
      } else if (m.skip === 'log_mismatch') {
        cls += ' lg-tr-chip--skipped';
        state = '≠ no coincide';
      } else if (prop) {
        cls += ' lg-tr-chip--proposal' + (prop.confidence < TR_PREFILL_CONFIDENCE_THRESHOLD ? ' lg-tr-chip--low-conf' : '');
        state = '◌ ' + fmtClockDec2(prop.t) + ' (' + Math.round(prop.confidence * 100) + '%)';
        if (isPropSel) cls += ' is-selected';
        if (!touchReviewMode) {
          return '<span class="' + cls + ' lg-tr-chip--readonly">' +
            '<span class="lg-tr-chip__main">' + esc(tok) + '</span>' +
            '<span class="lg-tr-chip__state">' + esc(state) + '</span></span>';
        }
        return '<button type="button" class="' + cls + '" data-tr-select-proposal="own:' + i + '" aria-pressed="' + (isPropSel ? 'true' : 'false') + '">' +
          '<span class="lg-tr-chip__main">' + esc(tok) + '</span>' +
          '<span class="lg-tr-chip__state">' + esc(state) + '</span></button>';
      } else if (act.hasPrefill && !stale) {
        cls += ' lg-tr-chip--missing';
        state = 'falta marcar';
      } else if (i === nextIdx && !stale && touchReviewMode) {
        cls += ' lg-tr-chip--next';
        state = '▶ siguiente';
      }
      if (isSel) cls += ' is-selected';
      if (!touchReviewMode) {
        return '<span class="' + cls + ' lg-tr-chip--readonly">' +
          '<span class="lg-tr-chip__main">' + esc(tok) + '</span>' +
          '<span class="lg-tr-chip__state">' + esc(state) + '</span></span>';
      }
      return '<button type="button" class="' + cls + '" data-tr-select="own:' + i + '" aria-pressed="' + (isSel ? 'true' : 'false') + '">' +
        '<span class="lg-tr-chip__main">' + esc(tok) + '</span>' +
        '<span class="lg-tr-chip__state">' + esc(state) + '</span></button>';
    }).join('');

    var extraChips = tr.own_extra.map(function (m, i) {
      var isSel = touchReviewMode && trSelected && trSelected.list === 'own_extra' && trSelected.idx === i;
      if (!touchReviewMode) {
        return '<span class="lg-tr-chip lg-tr-chip--extra lg-tr-chip--readonly">' +
          '<span class="lg-tr-chip__main">Extra</span>' +
          '<span class="lg-tr-chip__state">' + esc(fmtClockDec2(m.t) + srcTag(m)) + '</span></span>';
      }
      return '<button type="button" class="lg-tr-chip lg-tr-chip--extra' + (isSel ? ' is-selected' : '') +
        '" data-tr-select="own_extra:' + i + '" aria-pressed="' + (isSel ? 'true' : 'false') + '">' +
        '<span class="lg-tr-chip__main">Extra</span>' +
        '<span class="lg-tr-chip__state">' + esc(fmtClockDec2(m.t) + srcTag(m)) + '</span></button>';
    }).join('');

    var rivalChips = tr.rival.map(function (m, i) {
      var isSel = touchReviewMode && trSelected && trSelected.list === 'rival' && trSelected.idx === i;
      if (!touchReviewMode) {
        return '<span class="lg-tr-chip lg-tr-chip--rival lg-tr-chip--readonly">' +
          '<span class="lg-tr-chip__main">Rival</span>' +
          '<span class="lg-tr-chip__state">' + esc(fmtClockDec2(m.t) + srcTag(m)) + '</span></span>';
      }
      return '<button type="button" class="lg-tr-chip lg-tr-chip--rival' + (isSel ? ' is-selected' : '') +
        '" data-tr-select="rival:' + i + '" aria-pressed="' + (isSel ? 'true' : 'false') + '">' +
        '<span class="lg-tr-chip__main">Rival</span>' +
        '<span class="lg-tr-chip__state">' + esc(fmtClockDec2(m.t) + srcTag(m)) + '</span></button>';
    }).join('');

    var rivalPropChips = (!stale && act.rival.length) ? act.rival.map(function (rp) {
      var isPropSel = touchReviewMode && trSelectedProposal &&
        trSelectedProposal.list === 'rival' && trSelectedProposal.idx === rp.idx;
      var cls = 'lg-tr-chip lg-tr-chip--proposal' +
        (rp.confidence < TR_PREFILL_CONFIDENCE_THRESHOLD ? ' lg-tr-chip--low-conf' : '') +
        (isPropSel ? ' is-selected' : '');
      var state = '◌ ' + fmtClockDec2(rp.t) + ' (' + Math.round(rp.confidence * 100) + '%)';
      if (!touchReviewMode) {
        return '<span class="' + cls + ' lg-tr-chip--readonly">' +
          '<span class="lg-tr-chip__main">Rival?</span>' +
          '<span class="lg-tr-chip__state">' + esc(state) + '</span></span>';
      }
      return '<button type="button" class="' + cls + '" data-tr-select-proposal="rival:' + rp.idx + '" aria-pressed="' + (isPropSel ? 'true' : 'false') + '">' +
        '<span class="lg-tr-chip__main">Rival?</span>' +
        '<span class="lg-tr-chip__state">' + esc(state) + '</span></button>';
    }).join('') : '';

    var hintPills = (!stale && act.unassigned.length) ? act.unassigned.map(function (u) {
      return '<button type="button" class="lg-tr-hint-pill" data-tr-seek-hint="' + esc(String(u.t)) +
        '" title="Pista sin asignar (solo salto)">? ' + esc(fmtClockDec2(u.t)) + '</button>';
    }).join('') : '';

    var editorHtml = '';
    if (touchReviewMode && trSelected && !stale) {
      editorHtml =
        '<div class="lg-tr-panel__editor">' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="retime-selected"' +
            (videoController.isReady() ? '' : ' disabled') + '>⏱ Usar tiempo actual</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn lg-va-btn--danger" data-tr-action="delete-selected">✕ Borrar marca</button>' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-tr-action="deselect">Listo</button>' +
        '</div>';
    }

    var errHtml = trError
      ? '<p class="lg-error" role="alert" style="display:block">' + esc(trError) + '</p>'
      : '';

    var noticeHtml = trNotice
      ? '<p class="lg-tr-notice" role="status" aria-live="polite">' + esc(trNotice) + '</p>'
      : '';

    var noteHtml = '';
    if (!stale && touchReviewMode) {
      noteHtml = '<input type="text" id="tr-note" class="lg-va-note-input" placeholder="Nota opcional sobre los toques…" aria-label="Nota de toques" value="' + esc(tr.note || '') + '">';
    } else if (!stale && tr.note) {
      noteHtml = '<p class="lg-tr-note-readonly">Nota: ' + esc(tr.note) + '</p>';
    }

    host.innerHTML =
      '<div class="lg-tr-panel__head">' +
        '<div class="lg-va-strip__meta">' +
          '<span class="lg-va-strip__title">Toques del rally</span>' +
          '<span class="lg-va-strip__summary">' + esc(statusText) + '</span>' +
        '</div>' +
        '<span class="lg-va-status">' + esc(summary) + '</span>' +
      '</div>' +
      offsetHintHtml + staleHtml + prefillBarHtml + timelineHtml +
      actionsHtml + proposalTargetHtml + prefillActionsHtml + confirmHtml +
      '<div class="lg-tr-chips">' + (ownChips || '<span class="lg-chips__empty">Rally sin tokens propios (solo rival / extra).</span>') + '</div>' +
      ((extraChips || rivalChips || rivalPropChips) ? '<div class="lg-tr-chips">' + extraChips + rivalChips + rivalPropChips + '</div>' : '') +
      (hintPills ? '<div class="lg-tr-chips"><span class="lg-tr-group-label">Pistas sin asignar</span>' + hintPills + '</div>' : '') +
      editorHtml + errHtml + noticeHtml + noteHtml;
  }

  function trCollectStats() {
    var out = { total: 0, complete: 0, partial: 0, stale: [] };
    if (!analysis) return out;
    analysis.sets.forEach(function (set, si) {
      (set.rallies || []).forEach(function (r, ri) {
        if (!r || !r.touchReview) return;
        if (isTouchReviewStale(r)) {
          out.stale.push('Set ' + (si + 1) + ' rally ' + (ri + 1));
          return;
        }
        out.total += 1;
        if (r.touchReview.status === 'complete') out.complete += 1;
        else out.partial += 1;
      });
    });
    return out;
  }

  function buildTouchReviewExport() {
    if (!analysis || !session) return null;
    var dataset = (analysis.vaMeta && analysis.vaMeta.dataset) || vaSessionDataset();
    var matchFile = (analysis.vaMeta && analysis.vaMeta.match_file) || vaSessionMatchFile();
    if (!matchFile) return null;
    var hasPrefillSource = false;
    var outSets = [];
    analysis.sets.forEach(function (set, si) {
      var outRallies = [];
      (set.rallies || []).forEach(function (r, ri) {
        if (!r || !r.touchReview || isTouchReviewStale(r)) return;
        var tr = copyTouchReview(r.touchReview);
        function checkList(list) {
          (list || []).forEach(function (m) {
            if (m && (m.source === 'prefill' || m.source === 'prefill_adjusted')) {
              hasPrefillSource = true;
            }
          });
        }
        checkList(tr.own);
        checkList(tr.own_extra);
        checkList(tr.rival);
        outRallies.push({
          rally_index: ri + 1,
          tokens: tr.tokens,
          status: tr.status,
          own: tr.own,
          own_extra: tr.own_extra,
          rival: tr.rival,
          note: tr.note
        });
      });
      if (!outRallies.length) return;
      outSets.push({
        set_index: si + 1,
        fps: getSetExplicitFps(set),
        t_offset_s: getSetTimeOffset(set),
        rallies: outRallies
      });
    });
    if (!outSets.length) return null;
    var doc = {
      kind: VA_TOUCH_REVIEW_KIND,
      schema_version: hasPrefillSource ? VA_TOUCH_REVIEW_V2_SCHEMA_VERSION : VA_SCHEMA_VERSION
    };
    if (dataset) doc.dataset = dataset;
    doc.match_file = matchFile;
    doc.sets = outSets;
    return doc;
  }

  function formatTouchReviewJson(doc) {
    // Keep compact { "t": ... } mark objects on single lines to stay well under 200 KB.
    var raw = JSON.stringify(doc, null, 2);
    return raw.replace(
      /\{\s*"t":\s*([^,\n}]+)(?:,\s*"skip":\s*"([^"]+)")?(?:,\s*"source":\s*"([^"]+)",\s*"contact_id":\s*(-?\d+))?\s*\}/g,
      function (_, t, sk, src, cid) {
        if (sk) return '{"t": ' + t + ', "skip": "' + sk + '"}';
        if (src) return '{"t": ' + t + ', "source": "' + src + '", "contact_id": ' + cid + '}';
        return '{"t": ' + t + '}';
      }
    ) + '\n';
  }

  function exportTouchReviewFile() {
    var doc = buildTouchReviewExport();
    if (!doc) {
      showVaError('No hay revisiones de toques vigentes para exportar.');
      return;
    }
    var jsonText = formatTouchReviewJson(doc);
    var blob = new Blob([jsonText], { type: 'application/json;charset=utf-8' });
    if (blob.size > TR_MAX_BYTES) {
      vaNotice = {
        kind: 'warn',
        lines: ['Aviso: el archivo touch-review.json pesa ' + Math.round(blob.size / 1024) +
          ' KB y supera el límite recomendado de 200 KB (R15).']
      };
      renderVaBanner();
      vaRenderReview();
    }
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = doc.match_file + '.touch-review.json';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 0);
  }

  function trFindForbiddenKey(obj, path, allowMarkMeta) {
    if (!obj || typeof obj !== 'object') return null;
    if (Array.isArray(obj)) {
      for (var i = 0; i < obj.length; i++) {
        var f = trFindForbiddenKey(obj[i], path + '[' + i + ']', false);
        if (f) return f;
      }
      return null;
    }
    var keys = Object.keys(obj);
    for (var j = 0; j < keys.length; j++) {
      var k = keys[j];
      var isMarkAllowed = allowMarkMeta && (k === 'source' || k === 'contact_id');
      if (!isMarkAllowed && TR_FORBIDDEN_KEYS.indexOf(k) !== -1) return path + '.' + k;
      var nested = trFindForbiddenKey(obj[k], path + '.' + k, false);
      if (nested) return nested;
    }
    return null;
  }

  function trFindForbiddenKeyV2(doc) {
    var keys = Object.keys(doc);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (k === 'sets') continue;
      if (TR_FORBIDDEN_KEYS.indexOf(k) !== -1) return '$.' + k;
      var nf = trFindForbiddenKey(doc[k], '$.' + k, false);
      if (nf) return nf;
    }
    if (!Array.isArray(doc.sets)) return null;
    for (var si = 0; si < doc.sets.length; si++) {
      var s = doc.sets[si];
      if (!s || typeof s !== 'object' || Array.isArray(s)) continue;
      var sp = '$.sets[' + si + ']';
      var sKeys = Object.keys(s);
      for (var sk = 0; sk < sKeys.length; sk++) {
        var sKey = sKeys[sk];
        if (sKey === 'rallies') continue;
        if (TR_FORBIDDEN_KEYS.indexOf(sKey) !== -1) return sp + '.' + sKey;
        var snf = trFindForbiddenKey(s[sKey], sp + '.' + sKey, false);
        if (snf) return snf;
      }
      if (!Array.isArray(s.rallies)) continue;
      for (var ri = 0; ri < s.rallies.length; ri++) {
        var r = s.rallies[ri];
        if (!r || typeof r !== 'object' || Array.isArray(r)) continue;
        var rp = sp + '.rallies[' + ri + ']';
        var rKeys = Object.keys(r);
        for (var rk = 0; rk < rKeys.length; rk++) {
          var rKey = rKeys[rk];
          if (rKey === 'own' || rKey === 'own_extra' || rKey === 'rival') {
            var arr = r[rKey];
            if (Array.isArray(arr)) {
              for (var mi = 0; mi < arr.length; mi++) {
                var mf = trFindForbiddenKey(arr[mi], rp + '.' + rKey + '[' + mi + ']', true);
                if (mf) return mf;
              }
            } else {
              var af = trFindForbiddenKey(arr, rp + '.' + rKey, false);
              if (af) return af;
            }
          } else {
            if (TR_FORBIDDEN_KEYS.indexOf(rKey) !== -1) return rp + '.' + rKey;
            var rnf = trFindForbiddenKey(r[rKey], rp + '.' + rKey, false);
            if (rnf) return rnf;
          }
        }
      }
    }
    return null;
  }

  function stripPendingStem(filename) {
    return String(filename || '')
      .replace(/\.(touch-review|touch-prefill|suggestions)\.json$/i, '')
      .replace(/\.(txt|json)$/i, '')
      .trim();
  }

  function parseMatchStemParts(stem) {
    var m = /^(\d+)_(.+)$/.exec(String(stem || '').trim());
    if (!m) return null;
    return { order: m[1], opponent: titleFromSlug(m[2]) };
  }

  function inferDatasetKeyFromSets(sets) {
    var keys = Object.keys(datasetIndex);
    if (keys.length === 1) return keys[0];
    if (!keys.length) return '';
    var nums = {};
    (sets || []).forEach(function (s) {
      (s.rallies || []).forEach(function (r) {
        (r.tokens || []).forEach(function (tok) {
          var m = RE_PLAY.exec(tok);
          if (m && m[1]) nums[m[1]] = true;
        });
      });
    });
    var numList = Object.keys(nums);
    if (!numList.length) return '';
    var matches = keys.filter(function (k) {
      var roster = (datasetIndex[k] && datasetIndex[k].roster) || {};
      return numList.every(function (n) { return !!roster[n]; });
    });
    return matches.length === 1 ? matches[0] : '';
  }

  var PENDING_IMPORT_ORDER = ['log', 'suggestions', 'touch-review', 'touch-prefill'];

  function emptyPendingImports() {
    return { log: null, suggestions: null, 'touch-review': null, 'touch-prefill': null };
  }

  function loadPendingImportsFromDraft(d) {
    var next = emptyPendingImports();
    if (d && d.pendingImports && typeof d.pendingImports === 'object') {
      PENDING_IMPORT_ORDER.forEach(function (k) {
        if (d.pendingImports[k] && typeof d.pendingImports[k].text === 'string') {
          next[k] = d.pendingImports[k];
        }
      });
    } else if (d && d.pendingImport && typeof d.pendingImport.text === 'string') {
      var lk = d.pendingImport.kind;
      if (PENDING_IMPORT_ORDER.indexOf(lk) !== -1) {
        next[lk] = d.pendingImport;
      }
    }
    pendingImports = next;
    pendingImportMismatch = false;
    pendingImportNotice = '';
  }

  function pendingImportList() {
    var out = [];
    PENDING_IMPORT_ORDER.forEach(function (k) {
      if (pendingImports[k]) out.push(pendingImports[k]);
    });
    return out;
  }

  function syncPendingImportsToDraft() {
    if (!draft) return;
    delete draft.pendingImport;
    if (pendingImportList().length) {
      draft.pendingImports = {
        log: pendingImports.log,
        suggestions: pendingImports.suggestions,
        'touch-review': pendingImports['touch-review'],
        'touch-prefill': pendingImports['touch-prefill']
      };
    } else {
      delete draft.pendingImports;
    }
  }

  function normalizeMatchStem(stem) {
    var m = /^(\d+)_(.+)$/.exec(String(stem || '').trim());
    if (!m) return '';
    return pad2(m[1]) + '_' + slugify(m[2]);
  }

  function prefillDraftFromLog(filename, text) {
    if (!draft) draft = newDraft();
    var sets = parseLogToSets(text);
    var inferred = inferDatasetKeyFromSets(sets);
    if (inferred) {
      draft.datasetKey = inferred;
    } else if (pendingImports.log && draft.datasetKey && datasetIndex[draft.datasetKey]) {
      // Replacing an earlier log: clear a stale dataset if the new roster doesn't fit.
      var roster = (datasetIndex[draft.datasetKey] && datasetIndex[draft.datasetKey].roster) || {};
      var fits = true;
      sets.forEach(function (s) {
        (s.rallies || []).forEach(function (r) {
          (r.tokens || []).forEach(function (tok) {
            var m = RE_PLAY.exec(tok);
            if (m && m[1] && !roster[m[1]]) fits = false;
          });
        });
      });
      if (!fits) draft.datasetKey = '';
    }
    var parts = parseMatchStemParts(stripPendingStem(filename));
    if (parts) {
      draft.order = parts.order;
      draft.opponent = parts.opponent;
    }
    var dm = /^@date:\s*(\d{4}-\d{2}-\d{2})\s*$/im.exec(String(text || ''));
    if (dm) draft.date = normalizeDate(dm[1]);
    if (sets.length) {
      draft.sets = sets.map(function (s) {
        var finalScore = (s.score || '-').split('-');
        var initScore = (s.start_score || '-').split('-');
        return {
          v: finalScore[0] || '',
          r: finalScore[1] || '',
          sv: initScore[0] || '',
          sr: initScore[1] || '',
          video: s.video_url || ''
        };
      });
    }
    draft.updatedAt = Date.now();
  }

  function prefillDraftFromJsonSidecar(filename, data) {
    if (!draft) draft = newDraft();
    if (data && typeof data.dataset === 'string' && datasetIndex[data.dataset]) {
      draft.datasetKey = data.dataset;
    }
    var stem = (data && typeof data.match_file === 'string' && data.match_file)
      ? data.match_file
      : stripPendingStem(filename);
    var parts = parseMatchStemParts(stem);
    if (parts) {
      draft.order = parts.order;
      draft.opponent = parts.opponent;
    }
    draft.updatedAt = Date.now();
  }

  function queuePendingImport(kind, file, text, meta) {
    var prev = pendingImports[kind];
    pendingImportNotice = prev
      ? ('Se reemplazó el archivo pendiente anterior (' + prev.filename + ') por ' + (file.name || kind) + '.')
      : '';
    pendingImports[kind] = {
      kind: kind,
      filename: file.name || kind,
      matchStem: (meta && meta.matchStem) || stripPendingStem(file.name),
      dataset: (meta && meta.dataset) || '',
      text: text
    };
    pendingImportMismatch = false;
    if (!draft) draft = newDraft();
    syncPendingImportsToDraft();
    draftToForm();
    saveDraftNow();
    renderSetupPendingBanner();
    window.location.hash = '#setup';
  }

  function renderSetupPendingBanner() {
    var host = byId('setup-pending-import');
    if (!host) return;
    var items = pendingImportList();
    if (!items.length) {
      host.hidden = true;
      host.innerHTML = '';
      host.className = 'lg-notice lg-pending-import';
      return;
    }
    host.hidden = false;
    var kindLabels = {
      log: 'Registro .txt',
      suggestions: 'Sugerencias',
      'touch-review': 'Toques',
      'touch-prefill': 'Pre-llenado'
    };
    var listHtml = items.map(function (it) {
      return '<div class="lg-tr-guide__row">' +
        '<span class="lg-pending-import__text">' + esc(kindLabels[it.kind] || it.kind) +
          ': <strong>' + esc(it.filename) + '</strong></span>' +
        '<button type="button" class="lg-btn-ghost lg-tr-btn" data-pending-clear-kind="' +
          esc(it.kind) + '">✕ Quitar</button>' +
      '</div>';
    }).join('');
    var noticeHtml = pendingImportNotice
      ? '<p class="lg-pending-import__text">' + esc(pendingImportNotice) + '</p>'
      : '';
    var jsonOnlyHint = (!pendingImports.log &&
      (pendingImports.suggestions || pendingImports['touch-review'] || pendingImports['touch-prefill']))
      ? '<p class="lg-pending-import__text">Nota: para aplicar sugerencias, touch-review.json o pre-llenado necesitas cargar también el registro .txt del partido.</p>'
      : '';
    if (pendingImportMismatch && typeof pendingImportMismatch === 'object') {
      var names = [];
      if (pendingImportMismatch.logMismatch) names.push(pendingImportMismatch.logMismatch);
      (pendingImportMismatch.jsonMismatches || []).forEach(function (n) { names.push(n); });
      var hasJsonMismatch = !!(pendingImportMismatch.jsonMismatches && pendingImportMismatch.jsonMismatches.length);
      var warnMsg = 'Aviso: ' + names.join(', ') + ' no coincide con el partido configurado (' +
        (pendingImportMismatch.cfgLabel || '—') + '). ' +
        (hasJsonMismatch
          ? 'Corrige Equipo/Partido en Configuración para que coincida, o descarta el archivo para continuar.'
          : '¿Aplicarlo de todos modos?');
      host.className = 'lg-notice lg-pending-import lg-pending-import--warn';
      host.innerHTML =
        '<p class="lg-pending-import__text">' + esc(warnMsg) + '</p>' +
        listHtml +
        '<div class="lg-pending-import__actions">' +
          (hasJsonMismatch
            ? ''
            : '<button type="button" class="btn-primary lg-tr-btn" data-pending-action="apply-force">Aplicar de todos modos</button>') +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-pending-action="discard-continue">Descartar y continuar</button>' +
        '</div>';
      return;
    }
    host.className = 'lg-notice lg-pending-import';
    host.innerHTML =
      '<p class="lg-pending-import__text">Archivo(s) pendiente(s): confirma Configuración y pulsa «Comenzar análisis» para cargarlos automáticamente.</p>' +
      noticeHtml + listHtml + jsonOnlyHint +
      '<div class="lg-pending-import__actions">' +
        '<button type="button" class="lg-btn-ghost lg-tr-btn" data-pending-action="clear">✕ Descartar archivo</button>' +
      '</div>';
  }

  function applyImportedTouchReviewText(text) {
      var data;
      try { data = JSON.parse(String(text || '')); }
      catch (err) { showVaError('El archivo touch-review.json no es JSON válido.'); return false; }
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        showVaError('El archivo touch-review.json debe ser un objeto JSON.');
        return false;
      }
      var sv = data.schema_version;
      if (data.kind !== VA_TOUCH_REVIEW_KIND ||
          (sv !== VA_SCHEMA_VERSION && sv !== VA_TOUCH_REVIEW_V2_SCHEMA_VERSION) ||
          !Array.isArray(data.sets)) {
        showVaError('Formato no soportado: se espera va-touch-review v1 o v2.');
        return false;
      }
      var forbidden = sv === VA_TOUCH_REVIEW_V2_SCHEMA_VERSION
        ? trFindForbiddenKeyV2(data)
        : trFindForbiddenKey(data, '$', false);
      if (forbidden) {
        showVaError('Archivo rechazado: contiene campo prohibido (' + forbidden + ').');
        return false;
      }
      var curMatch = vaSessionMatchFile();
      if (data.match_file !== curMatch) {
        showVaError('El partido no coincide (archivo: ' + (data.match_file || '—') +
          ', sesión actual: ' + (curMatch || '—') + ').');
        return false;
      }
      var curDs = vaSessionDataset();
      if (data.dataset && curDs && data.dataset !== curDs) {
        showVaError('El dataset no coincide (archivo: ' + data.dataset + ', sesión actual: ' + curDs + ').');
        return false;
      }
      ensureAnalysis();
      var attached = 0;
      var warnings = [];
      var seenSets = {};
      var hasOwn = Object.prototype.hasOwnProperty;
      function isPlainObj(v) { return !!v && typeof v === 'object' && !Array.isArray(v); }
      function attachV2Meta(outMark, rawMark, label) {
        if (sv !== VA_TOUCH_REVIEW_V2_SCHEMA_VERSION) return;
        var hasSrc = hasOwn.call(rawMark, 'source');
        var hasCid = hasOwn.call(rawMark, 'contact_id');
        if (!hasSrc && !hasCid) return;
        if (outMark.t === null) {
          warnings.push(label + ': marca sin tiempo con metadatos de pre-llenado (ignorados).');
          return;
        }
        var src = hasSrc ? rawMark.source : 'human';
        if (TR_VALID_SOURCES.indexOf(src) === -1) {
          warnings.push(label + ': source desconocido ' + JSON.stringify(src) + ' (tratado como human).');
          return;
        }
        if (src === 'human') {
          if (hasCid) warnings.push(label + ': marca human no puede incluir contact_id (ignorado).');
          return;
        }
        if (!hasCid || !trIsInt(rawMark.contact_id)) {
          warnings.push(label + ': source ' + src + ' requiere contact_id entero (metadatos ignorados).');
          return;
        }
        outMark.source = src;
        outMark.contact_id = rawMark.contact_id;
      }
      function validateTimeList(rawList, fieldName, winLo, winHi, tag) {
        if (rawList === undefined) return { ok: true, list: [], sorted: false };
        if (!Array.isArray(rawList)) {
          warnings.push(tag + ': ' + fieldName + ' no es una lista (omitido).');
          return { ok: false };
        }
        var out = [];
        var prevT = null;
        var reordered = false;
        for (var i = 0; i < rawList.length; i++) {
          var m = rawList[i];
          if (!isPlainObj(m) || !hasOwn.call(m, 't') || !vaIsFiniteNum(m.t) || m.t < 0 ||
              hasOwn.call(m, 'skip')) {
            warnings.push(tag + ': ' + fieldName + '[' + i + '] tiene formato inválido (omitido).');
            return { ok: false };
          }
          if (m.t < winLo - 1e-6 || m.t > winHi + 1e-6) {
            warnings.push(tag + ': ' + fieldName + '[' + i + '] (' + fmtClockDec2(m.t) +
              ') está fuera de la ventana del rally (omitido).');
            return { ok: false };
          }
          if (prevT != null && m.t < prevT) reordered = true;
          prevT = m.t;
          var cleanM = { t: vaRound3(m.t) };
          attachV2Meta(cleanM, m, tag + ': ' + fieldName + '[' + i + ']');
          out.push(cleanM);
        }
        if (reordered) {
          out.sort(function (a, b) { return a.t - b.t; });
          warnings.push(tag + ': ' + fieldName + ' estaba desordenado y se reordenó.');
        }
        return { ok: true, list: out, sorted: reordered };
      }
      data.sets.forEach(function (sEntry) {
        if (!sEntry || typeof sEntry.set_index !== 'number' || !isFinite(sEntry.set_index) ||
            Math.floor(sEntry.set_index) !== sEntry.set_index || sEntry.set_index < 1 ||
            !Array.isArray(sEntry.rallies)) {
          warnings.push('Entrada de set inválida.');
          return;
        }
        if (seenSets[sEntry.set_index]) {
          warnings.push('Set ' + sEntry.set_index + ': duplicado en el archivo (omitido).');
          return;
        }
        seenSets[sEntry.set_index] = true;
        var localSet = analysis.sets[sEntry.set_index - 1];
        if (!localSet) {
          warnings.push('Set ' + sEntry.set_index + ' no existe en el registro actual.');
          return;
        }
        var setMaxTs = trSetMaxTs(localSet);
        var seenRallies = {};
        sEntry.rallies.forEach(function (rr) {
          var tag = 'Set ' + sEntry.set_index + ' rally ' + (rr && rr.rally_index);
          if (!rr || typeof rr.rally_index !== 'number' || !isFinite(rr.rally_index) ||
              Math.floor(rr.rally_index) !== rr.rally_index || rr.rally_index < 1 ||
              (rr.status !== 'complete' && rr.status !== 'partial') ||
              !Array.isArray(rr.tokens) || !Array.isArray(rr.own) || rr.own.length !== rr.tokens.length) {
            warnings.push(tag + ': formato inválido (omitido).');
            return;
          }
          if (seenRallies[rr.rally_index]) {
            warnings.push(tag + ': duplicado en el archivo (omitido).');
            return;
          }
          seenRallies[rr.rally_index] = true;
          var localRally = localSet.rallies[rr.rally_index - 1];
          if (!localRally) {
            warnings.push(tag + ': no existe en el registro actual.');
            return;
          }
          if (!trTokensEqual(rr.tokens, localRally.tokens || [])) {
            warnings.push(tag + ': los tokens no coinciden (omitido).');
            return;
          }
          var winLo = 0;
          var winHi = Infinity;
          if (localRally.start != null && localRally.end != null) {
            winLo = Math.max(0, localRally.start - TR_PRE_SLACK_S);
            winHi = localRally.end + TR_POST_SLACK_S;
          } else if (setMaxTs != null) {
            winHi = setMaxTs + TR_OPEN_END_SLACK_S;
          }
          var cleanOwn = [];
          var prevOwnT = null;
          var hasPending = false;
          for (var i = 0; i < rr.own.length; i++) {
            var om = rr.own[i];
            if (!isPlainObj(om) || !hasOwn.call(om, 't')) {
              warnings.push(tag + ': own[' + i + '] sin clave t (omitido).');
              return;
            }
            if (om.t === null) {
              if (hasOwn.call(om, 'skip')) {
                if (typeof om.skip !== 'string' || TR_SKIP_REASONS.indexOf(om.skip) === -1) {
                  warnings.push(tag + ': own[' + i + '] tiene skip inválido (omitido).');
                  return;
                }
                var skipM = { t: null, skip: om.skip };
                attachV2Meta(skipM, om, tag + ': own[' + i + ']');
                cleanOwn.push(skipM);
              } else {
                hasPending = true;
                var pendM = { t: null };
                attachV2Meta(pendM, om, tag + ': own[' + i + ']');
                cleanOwn.push(pendM);
              }
            } else if (vaIsFiniteNum(om.t) && om.t >= 0 && !hasOwn.call(om, 'skip')) {
              if (om.t < winLo - 1e-6 || om.t > winHi + 1e-6) {
                warnings.push(tag + ': own[' + i + '] (' + fmtClockDec2(om.t) +
                  ') está fuera de la ventana del rally (omitido).');
                return;
              }
              if (prevOwnT != null && om.t < prevOwnT) {
                warnings.push(tag + ': tiempos propios no monótonos (omitido).');
                return;
              }
              prevOwnT = om.t;
              var ownM = { t: vaRound3(om.t) };
              attachV2Meta(ownM, om, tag + ': own[' + i + ']');
              cleanOwn.push(ownM);
            } else {
              warnings.push(tag + ': own[' + i + '] tiene formato inválido (omitido).');
              return;
            }
          }
          var extraRes = validateTimeList(rr.own_extra, 'own_extra', winLo, winHi, tag);
          if (!extraRes.ok) return;
          var rivalRes = validateTimeList(rr.rival, 'rival', winLo, winHi, tag);
          if (!rivalRes.ok) return;
          var status = rr.status;
          if (status === 'complete' && hasPending) {
            status = 'partial';
            warnings.push(tag + ': marcado como parcial por toques propios pendientes.');
          }
          var note = null;
          if (rr.note !== undefined && rr.note !== null) {
            if (typeof rr.note === 'string') note = rr.note;
            else warnings.push(tag + ': nota inválida ignorada.');
          }
          localRally.touchReview = copyTouchReview({
            tokens: rr.tokens,
            status: status,
            own: cleanOwn,
            own_extra: extraRes.list,
            rival: rivalRes.list,
            note: note
          });
          attached += 1;
        });
      });
      if (!attached) {
        showVaError('Ningún rally coincidió al importar touch-review.json.' + (warnings.length ? ' ' + warnings.join(' ') : ''));
        return false;
      }
      if (gradingActive()) {
        var activeR = currentSet().rallies[analysis.cursor];
        if (activeR) analysis.entry.touchReview = activeR.touchReview ? copyTouchReview(activeR.touchReview) : null;
      }
      vaNotice = warnings.length
        ? { kind: 'warn', lines: ['Se importaron ' + attached + ' rally(s) de toques con avisos:'].concat(warnings) }
        : { kind: 'info', lines: ['Se importaron ' + attached + ' rally(s) de toques.'] };
      saveDraftNow();
      renderAnalysis();
      vaRenderReview();
      return true;
  }

  function validateTouchPrefillObject(doc) {
    var errors = [];
    var hasOwn = Object.prototype.hasOwnProperty;
    function isPlain(v) { return !!v && typeof v === 'object' && !Array.isArray(v); }
    function checkKeys(obj, expected, path) {
      expected.forEach(function (k) {
        if (!hasOwn.call(obj, k)) errors.push(path + ' falta clave requerida "' + k + '"');
      });
      Object.keys(obj).forEach(function (k) {
        if (expected.indexOf(k) === -1) errors.push(path + ' tiene clave no soportada "' + k + '"');
      });
    }
    if (!isPlain(doc)) return ['El pre-llenado debe ser un objeto JSON.'];
    checkKeys(doc, ['kind', 'schema_version', 'dataset', 'match_file', 'generator', 'sets'], '$');
    if (doc.kind !== VA_TOUCH_PREFILL_KIND) errors.push('$.kind debe ser ' + VA_TOUCH_PREFILL_KIND);
    if (doc.schema_version !== VA_TOUCH_PREFILL_SCHEMA_VERSION) {
      errors.push('$.schema_version debe ser ' + VA_TOUCH_PREFILL_SCHEMA_VERSION);
    }
    if (typeof doc.dataset !== 'string' || !doc.dataset.trim()) errors.push('$.dataset inválido');
    if (typeof doc.match_file !== 'string' || !doc.match_file.trim()) errors.push('$.match_file inválido');
    if (!isPlain(doc.generator)) {
      errors.push('$.generator debe ser un objeto');
    } else {
      checkKeys(doc.generator, ['aligner', 'aligner_version', 'config_sha'], '$.generator');
      if (typeof doc.generator.aligner !== 'string' || !doc.generator.aligner.trim()) {
        errors.push('$.generator.aligner inválido');
      }
      if (typeof doc.generator.aligner_version !== 'string' || !doc.generator.aligner_version.trim()) {
        errors.push('$.generator.aligner_version inválido');
      }
      if (doc.generator.config_sha !== null &&
          (typeof doc.generator.config_sha !== 'string' || !doc.generator.config_sha.trim())) {
        errors.push('$.generator.config_sha inválido');
      }
    }
    if (!Array.isArray(doc.sets)) {
      errors.push('$.sets debe ser una lista');
      return errors;
    }
    var prevSet = 0;
    doc.sets.forEach(function (s, si) {
      var sp = '$.sets[' + si + ']';
      if (!isPlain(s)) { errors.push(sp + ' debe ser un objeto'); return; }
      checkKeys(s, ['set_index', 't_offset_s', 'rallies'], sp);
      if (typeof s.set_index !== 'number' || !isFinite(s.set_index) ||
          Math.floor(s.set_index) !== s.set_index || s.set_index < 1) {
        errors.push(sp + '.set_index inválido');
      } else if (s.set_index <= prevSet) {
        errors.push(sp + '.set_index debe ser único y ascendente');
      } else {
        prevSet = s.set_index;
      }
      if (!vaIsFiniteNum(s.t_offset_s)) errors.push(sp + '.t_offset_s debe ser numérico');
      if (!Array.isArray(s.rallies)) { errors.push(sp + '.rallies debe ser una lista'); return; }
      var prevR = 0;
      s.rallies.forEach(function (rr, ri) {
        var rp = sp + '.rallies[' + ri + ']';
        if (!isPlain(rr)) { errors.push(rp + ' debe ser un objeto'); return; }
        checkKeys(rr, ['rally_index', 'tokens', 'own', 'rival', 'unassigned'], rp);
        if (typeof rr.rally_index !== 'number' || !isFinite(rr.rally_index) ||
            Math.floor(rr.rally_index) !== rr.rally_index || rr.rally_index < 1) {
          errors.push(rp + '.rally_index inválido');
        } else if (rr.rally_index <= prevR) {
          errors.push(rp + '.rally_index debe ser único y ascendente');
        } else {
          prevR = rr.rally_index;
        }
        if (!Array.isArray(rr.tokens) || !rr.tokens.every(function (tk) { return typeof tk === 'string'; })) {
          errors.push(rp + '.tokens debe ser lista de strings');
          return;
        }
        if (!Array.isArray(rr.own)) {
          errors.push(rp + '.own debe ser lista');
        } else {
          if (rr.own.length !== rr.tokens.length) errors.push(rp + '.own longitud distinta de tokens');
          rr.own.forEach(function (m, mi) {
            if (m === null) return;
            var mp = rp + '.own[' + mi + ']';
            if (!isPlain(m)) { errors.push(mp + ' debe ser objeto o null'); return; }
            checkKeys(m, ['t', 'contact_id', 'confidence'], mp);
            if (!vaIsFiniteNum(m.t) || m.t < 0) errors.push(mp + '.t inválido');
            if (!trIsInt(m.contact_id)) errors.push(mp + '.contact_id debe ser entero');
            if (!vaIsFiniteNum(m.confidence) || m.confidence < 0 || m.confidence > 1) {
              errors.push(mp + '.confidence debe estar en [0, 1]');
            }
          });
        }
        ['rival', 'unassigned'].forEach(function (field) {
          var isRival = field === 'rival';
          if (!Array.isArray(rr[field])) { errors.push(rp + '.' + field + ' debe ser lista'); return; }
          rr[field].forEach(function (m, mi) {
            var mp = rp + '.' + field + '[' + mi + ']';
            if (!isPlain(m)) { errors.push(mp + ' debe ser objeto'); return; }
            checkKeys(m, isRival ? ['t', 'contact_id', 'confidence'] : ['t', 'contact_id'], mp);
            if (!vaIsFiniteNum(m.t) || m.t < 0) errors.push(mp + '.t inválido');
            if (!trIsInt(m.contact_id)) errors.push(mp + '.contact_id debe ser entero');
            if (isRival && (!vaIsFiniteNum(m.confidence) || m.confidence < 0 || m.confidence > 1)) {
              errors.push(mp + '.confidence debe estar en [0, 1]');
            }
          });
        });
      });
    });
    return errors;
  }

  function applyImportedTouchPrefillText(text) {
    var data;
    try { data = JSON.parse(String(text || '')); }
    catch (err) { showVaError('El archivo touch-prefill.json no es JSON válido.'); return false; }
    var errors = validateTouchPrefillObject(data);
    if (errors.length) {
      showVaError('Pre-llenado inválido: ' + errors.slice(0, 3).join('; '));
      return false;
    }
    var curMatch = vaSessionMatchFile();
    if (data.match_file !== curMatch) {
      showVaError('El partido no coincide (pre-llenado: ' + data.match_file +
        ', sesión actual: ' + (curMatch || '—') + ').');
      return false;
    }
    var curDs = vaSessionDataset();
    if (curDs && data.dataset !== curDs) {
      showVaError('El dataset no coincide (pre-llenado: ' + data.dataset +
        ', sesión actual: ' + curDs + ').');
      return false;
    }
    ensureAnalysis();
    var attached = 0;
    var staleSkipped = 0;
    var offsetSkippedSets = [];
    var warnings = [];
    data.sets.forEach(function (sEntry) {
      var localSet = analysis.sets[sEntry.set_index - 1];
      if (!localSet) {
        warnings.push('Set ' + sEntry.set_index + ' no existe en el registro actual.');
        return;
      }
      if (setHasConfirmedTiming(localSet) &&
          Math.abs(sEntry.t_offset_s - getSetTimeOffset(localSet)) > 1e-3) {
        offsetSkippedSets.push(sEntry.set_index);
        warnings.push('Set ' + sEntry.set_index + ': offset del pre-llenado (' + sEntry.t_offset_s +
          ' s) difiere del offset confirmado (' + getSetTimeOffset(localSet) + ' s); set omitido.');
        return;
      }
      var prevMeta = localSet.trPrefillMeta;
      var sameArtifact = trSamePrefillArtifact(prevMeta, sEntry.t_offset_s, data.generator);
      var droppedPrev = trInvalidateSetPrefill(localSet, sEntry.t_offset_s);
      if (droppedPrev > 0) {
        warnings.push('Set ' + sEntry.set_index + ': el offset del pre-llenado cambió (' +
          prevMeta.t_offset_s + ' → ' + sEntry.t_offset_s + ' s); se descartaron ' +
          droppedPrev + ' rally(s) previos.');
      }
      localSet.trPrefillMeta = {
        t_offset_s: vaRound3(sEntry.t_offset_s),
        generator: {
          aligner: data.generator.aligner,
          aligner_version: data.generator.aligner_version,
          config_sha: data.generator.config_sha
        }
      };
      sEntry.rallies.forEach(function (rr) {
        var localRally = localSet.rallies[rr.rally_index - 1];
        if (!localRally) {
          warnings.push('Set ' + sEntry.set_index + ' rally ' + rr.rally_index + ': no existe en el registro.');
          return;
        }
        if (!trTokensEqual(rr.tokens, localRally.tokens || [])) {
          staleSkipped += 1;
          warnings.push('Set ' + sEntry.set_index + ' rally ' + rr.rally_index +
            ': tokens desactualizados (omitido).');
          return;
        }
        var nextTp = copyTouchPrefill({
          tokens: rr.tokens,
          own: rr.own,
          rival: rr.rival,
          unassigned: rr.unassigned
        });
        if (sameArtifact && localRally.touchPrefill &&
            trTokensEqual(localRally.touchPrefill.tokens, rr.tokens)) {
          var prevTp = localRally.touchPrefill;
          nextTp.own.forEach(function (p, i) {
            var oldP = prevTp.own && prevTp.own[i];
            if (p && oldP && oldP.dismissed &&
                oldP.contact_id === p.contact_id && Math.abs(oldP.t - p.t) <= 1e-6) {
              p.dismissed = true;
            }
          });
          nextTp.rival.forEach(function (p) {
            var wasDismissed = (prevTp.rival || []).some(function (oldP) {
              return oldP && oldP.dismissed &&
                oldP.contact_id === p.contact_id && Math.abs(oldP.t - p.t) <= 1e-6;
            });
            if (wasDismissed) p.dismissed = true;
          });
        }
        if (localSet === currentSet() && gradingActive() &&
            rr.rally_index - 1 === analysis.cursor &&
            JSON.stringify(localRally.touchPrefill) !== JSON.stringify(nextTp)) {
          trResetTransient();
        }
        localRally.touchPrefill = nextTp;
        attached += 1;
      });
    });
    if (gradingActive()) {
      var activeR = currentSet().rallies[analysis.cursor];
      if (activeR) {
        analysis.entry.touchPrefill = activeR.touchPrefill ? copyTouchPrefill(activeR.touchPrefill) : null;
      }
    }
    var summaryParts = ['Pre-llenado cargado: ' + attached + ' rally(s).'];
    if (staleSkipped) summaryParts.push(staleSkipped + ' omitido(s) por tokens obsoletos.');
    if (offsetSkippedSets.length) {
      summaryParts.push('Set(s) omitido(s) por offset distinto: ' + offsetSkippedSets.join(', ') + '.');
    }
    vaNotice = warnings.length
      ? { kind: 'warn', lines: [summaryParts.join(' ')].concat(warnings) }
      : { kind: 'info', lines: [summaryParts.join(' ')] };
    saveDraftNow();
    renderAnalysis();
    vaRenderReview();
    return attached > 0 || warnings.length > 0;
  }

  function handleImportTouchPrefill(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var text = String(reader.result || '');
      if (!session) {
        var parsed = null;
        try { parsed = JSON.parse(text); } catch (e) {}
        prefillDraftFromJsonSidecar(file.name, parsed);
        queuePendingImport('touch-prefill', file, text, {
          matchStem: (parsed && typeof parsed.match_file === 'string') ? parsed.match_file : stripPendingStem(file.name),
          dataset: (parsed && typeof parsed.dataset === 'string') ? parsed.dataset : ''
        });
        return;
      }
      applyImportedTouchPrefillText(text);
    };
    reader.readAsText(file);
  }

  function handleImportTouchReview(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var text = String(reader.result || '');
      if (!session) {
        var parsed = null;
        try { parsed = JSON.parse(text); } catch (e) {}
        prefillDraftFromJsonSidecar(file.name, parsed);
        queuePendingImport('touch-review', file, text, {
          matchStem: (parsed && typeof parsed.match_file === 'string') ? parsed.match_file : stripPendingStem(file.name),
          dataset: (parsed && typeof parsed.dataset === 'string') ? parsed.dataset : ''
        });
        return;
      }
      applyImportedTouchReviewText(text);
    };
    reader.readAsText(file);
  }

  function renderTouchReviewGuide() {
    var host = byId('review-tr-guide');
    if (!host) return;
    if (!analysis || !Array.isArray(analysis.sets)) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    host.hidden = false;
    var totalTs = 0;
    analysis.sets.forEach(function (s) {
      (s.rallies || []).forEach(function (r) { if (r && r.start != null) totalTs += 1; });
    });
    var logOk = totalTs > 0;
    var logStatus = logOk
      ? ('✓ Registro cargado (' + analysis.sets.length + ' set(s), ' + totalTs + ' rally(s) con @t:)')
      : '○ Falta un registro con marcas @t:';

    var setVideoRows = analysis.sets.map(function (s, si) {
      var local = localVideos[si];
      var tsCount = 0;
      (s.rallies || []).forEach(function (r) { if (r && r.start != null) tsCount += 1; });
      var vCls = 'lg-tr-guide__status';
      var vLabel = '○ Sin video local';
      if (local) {
        if (local.state === 'error') {
          vCls += ' lg-tr-guide__status--err';
          vLabel = '⚠ Error de formato (usa H.264 MP4)';
        } else if (local.state === 'loading') {
          vCls += ' lg-tr-guide__status--warn';
          vLabel = '⏳ Cargando: ' + local.name;
        } else if (local.state === 'pending' && !local.probed) {
          vCls += ' lg-tr-guide__status--warn';
          vLabel = '◌ ' + local.name + ' (sin verificar)';
        } else {
          vCls += ' lg-tr-guide__status--ok';
          vLabel = '✓ ' + local.name;
        }
      }
      var tsNote = tsCount ? (tsCount + ' @t:') : 'sin @t:';
      return '<div class="lg-tr-guide__set-row">' +
        '<span class="' + vCls + '">Set ' + (si + 1) + ' (' + esc(tsNote) + '): ' + esc(vLabel) + '</span>' +
        '<div class="lg-tr-guide__actions">' +
          '<button type="button" class="lg-btn-ghost lg-tr-btn" data-guide-pick-video="' + si + '">' +
            (local ? 'Cambiar' : ('🎬 Video Set ' + (si + 1))) + '</button>' +
          (local
            ? '<button type="button" class="lg-btn-ghost lg-tr-btn" data-guide-clear-video="' + si + '" aria-label="Quitar video del Set ' + (si + 1) + '">✕</button>'
            : '') +
        '</div>' +
      '</div>';
    }).join('');

    var setTimingRows = analysis.sets.map(function (s, si) {
      var hasImp = setHasImportedTiming(s);
      var hasConf = setHasConfirmedTiming(s);
      var off = getSetTimeOffset(s);
      var fps = getSetExplicitFps(s);
      var tCls = 'lg-tr-guide__status';
      var tText;
      if (hasImp) {
        tCls += ' lg-tr-guide__status--ok';
        tText = '✓ sugerencias (' + off + ' s, ' + (fps != null ? fps + ' fps' : 'fps —') + ')';
      } else if (hasConf) {
        tCls += ' lg-tr-guide__status--ok';
        tText = '✓ confirmado (' + off + ' s, ' + (fps != null ? fps + ' fps' : 'fps —') + ')';
      } else {
        tCls += ' lg-tr-guide__status--warn';
        tText = '○ pendiente (defecto 0 s, 30 fps)';
      }
      var launchReason = getTouchReviewDisabledReason(si, true);
      return '<div class="lg-tr-guide__set-row">' +
        '<span class="' + tCls + '">Set ' + (si + 1) + ': ' + esc(tText) + '</span>' +
        '<div class="lg-tr-guide__actions">' +
          (hasImp ? '' : ('<button type="button" class="lg-btn-ghost lg-tr-btn" data-guide-timing="' + si + '">⏱ Offset/FPS</button>')) +
          '<button type="button" class="btn-primary lg-tr-btn" data-guide-start-tr="' + si + '"' +
            (launchReason ? (' disabled title="' + esc(launchReason) + '" aria-describedby="guide-reason-' + si + '"') : '') +
            '>👆 Marcar Set ' + (si + 1) + '</button>' +
        '</div>' +
        (launchReason ? ('<p id="guide-reason-' + si + '" class="lg-tr-guide__reason">' + esc(launchReason) + '</p>') : '') +
      '</div>';
    }).join('');

    host.innerHTML =
      '<h2 id="review-tr-guide-title" class="lg-panel__title">Guía para marcar toques</h2>' +
      '<p class="lg-tr-guide__note">Los archivos de video local se cargan por set (un archivo distinto para cada set).</p>' +
      '<ul class="lg-tr-guide__list">' +
        '<li class="lg-tr-guide__item">' +
          '<div class="lg-tr-guide__row">' +
            '<span class="lg-tr-guide__status ' + (logOk ? 'lg-tr-guide__status--ok' : 'lg-tr-guide__status--warn') + '">' + esc(logStatus) + '</span>' +
            (logOk ? '' : '<button type="button" class="lg-btn-ghost lg-tr-btn" data-guide-action="import-log">📄 Importar .txt</button>') +
          '</div>' +
        '</li>' +
        '<li class="lg-tr-guide__item">' +
          '<span class="lg-tr-guide__status">2 · Video local por set</span>' +
          '<div class="lg-tr-guide__sets">' + setVideoRows + '</div>' +
        '</li>' +
        '<li class="lg-tr-guide__item">' +
          '<div class="lg-tr-guide__row">' +
            '<span class="lg-tr-guide__status">3 · Offset y FPS por set</span>' +
            '<div class="lg-tr-guide__actions">' +
              '<button type="button" class="lg-btn-ghost lg-tr-btn" data-guide-action="import-suggestions">🤖 Importar sugerencias</button>' +
              '<button type="button" class="lg-btn-ghost lg-tr-btn" data-guide-action="import-touch-prefill">✨ Pre-llenado</button>' +
            '</div>' +
          '</div>' +
          '<div class="lg-tr-guide__sets">' + setTimingRows + '</div>' +
        '</li>' +
      '</ul>';
  }

  function renderTouchReviewSummary() {
    renderTouchReviewGuide();
    var summaryEl = byId('review-tr-summary');
    var btn = byId('review-export-touch-review');
    var stats = trCollectStats();
    if (btn) btn.hidden = stats.total <= 0;
    if (summaryEl) {
      if (stats.total > 0 || stats.stale.length > 0) {
        summaryEl.hidden = false;
        var text = 'Revisión de toques: ' + stats.complete + ' completa(s), ' +
          stats.partial + ' parcial(es).';
        if (stats.stale.length) {
          text += ' Obsoletas (excluidas): ' + stats.stale.join(', ') + '.';
        }
        summaryEl.textContent = text;
      } else {
        summaryEl.hidden = true;
        summaryEl.textContent = '';
      }
    }
  }

  // ---------------------------------------------------------------
  // Phase 1 assisted review (#77 v1) — pure client-side sidecar over
  // analysis.sets[].rallies[].va. Never alters buildLog() .txt output.
  // ---------------------------------------------------------------
  function vaResetTransient() {
    vaSelectedKey = null;
    vaAddOpen = false;
    vaAddDraft = null;
    vaEditorError = '';
  }

  function vaIsFiniteNum(v) { return typeof v === 'number' && isFinite(v); }
  function vaRound3(v) { return Math.round(v * 1000) / 1000; }

  function fmtClockDec(sec) {
    if (!vaIsFiniteNum(sec)) return '—';
    var clamped = Math.max(0, sec);
    var m = Math.floor(clamped / 60);
    var r = Math.round((clamped - m * 60) * 10) / 10;
    if (r >= 60) { m += 1; r -= 60; }
    var whole = Math.floor(r);
    var dec = Math.round((r - whole) * 10);
    return m + ':' + (whole < 10 ? '0' : '') + whole + '.' + dec;
  }

  function vaFindForbiddenKey(obj, path) {
    if (!obj || typeof obj !== 'object') return null;
    if (Array.isArray(obj)) {
      for (var i = 0; i < obj.length; i++) {
        var f = vaFindForbiddenKey(obj[i], path + '[' + i + ']');
        if (f) return f;
      }
      return null;
    }
    var keys = Object.keys(obj);
    for (var j = 0; j < keys.length; j++) {
      var k = keys[j];
      if (VA_FORBIDDEN_KEYS.indexOf(k) !== -1) return path + '.' + k;
      var nested = vaFindForbiddenKey(obj[k], path + '.' + k);
      if (nested) return nested;
    }
    return null;
  }

  function vaValidWindow(win) {
    return Array.isArray(win) && win.length === 2 &&
      vaIsFiniteNum(win[0]) && vaIsFiniteNum(win[1]) && win[0] <= win[1];
  }

  function vaSessionDataset() {
    if (!session || !session.team_slug || !session.tournament_slug) return '';
    return session.team_slug + '/' + session.tournament_slug;
  }

  function vaSessionMatchFile() {
    if (!session || !session.filename) return '';
    return String(session.filename).replace(/\.txt$/i, '');
  }

  function vaReasonLabel(reason) {
    return VA_REASON_LABELS[reason] || reason;
  }

  function vaDeleteReasonLabel(code) {
    for (var i = 0; i < VA_DELETE_REASONS.length; i++) {
      if (VA_DELETE_REASONS[i][0] === code) return VA_DELETE_REASONS[i][1];
    }
    return code || 'Otro';
  }

  function vaActiveVa() {
    if (!analysis) return null;
    if (gradingActive()) {
      var set = currentSet();
      var r = set && set.rallies[analysis.cursor];
      return (r && r.va) ? r.va : null;
    }
    return (analysis.entry && analysis.entry.va) ? analysis.entry.va : null;
  }

  function vaPendingCount(va) {
    if (!va || va.status === 'ignored') return 0;
    var pending = 0;
    (va.items || []).forEach(function (it) {
      if (it.decision === null) pending += 1;
    });
    return pending;
  }

  function vaCurrentSetVas() {
    var vas = [];
    var set = currentSet();
    if (set) {
      set.rallies.forEach(function (r) {
        if (r && r.va && vas.indexOf(r.va) === -1) vas.push(r.va);
      });
    }
    if (!gradingActive() && analysis && analysis.entry && analysis.entry.va &&
        vas.indexOf(analysis.entry.va) === -1) {
      vas.push(analysis.entry.va);
    }
    return vas;
  }

  function vaIsEditAgainstOriginal(item) {
    if (!item || !item.original) return false;
    var orig = item.original;
    if (item.team !== orig.team) return true;
    if (orig.jersey != null && item.jersey !== orig.jersey) return true;
    if (orig.needs_review) return Math.abs(item.t - orig.t) > VA_TIMING_TOLERANCE_S;
    return vaRound3(item.t) !== vaRound3(orig.t);
  }

  function vaClearPendingNotice() {
    if (vaNotice && vaNotice.code === 'pending-va') vaNotice = null;
  }

  function vaCanAdvance() {
    var va = vaActiveVa();
    var pending = vaPendingCount(va);
    if (pending <= 0) {
      vaClearPendingNotice();
      return true;
    }
    vaNotice = {
      kind: 'error',
      code: 'pending-va',
      lines: [
        'Quedan ' + pending + ' sugerencia(s) sin resolver en este rally. ' +
        'Confírmalas, edítalas, elimínalas o ignora las sugerencias antes de avanzar.'
      ]
    };
    renderVaBanner();
    return false;
  }

  function vaCopyOriginal(orig) {
    return {
      t: orig.t,
      team: orig.team,
      jersey: orig.jersey == null ? null : String(orig.jersey),
      needs_review: !!orig.needs_review
    };
  }

  function vaFindItem(va, key) {
    if (!va || !key) return null;
    for (var i = 0; i < va.items.length; i++) {
      if (va.items[i].local_key === key) return va.items[i];
    }
    return null;
  }

  function vaNextAddedKey(va) {
    va.next_add_seq = (va.next_add_seq || 0) + 1;
    return 'a:' + va.next_add_seq;
  }

  function vaCountSummary() {
    var out = { rallies: 0, ignored: 0, pendingFlagged: 0, decided: 0, hasTouches: false };
    if (!analysis) return out;
    analysis.sets.forEach(function (set) {
      set.rallies.forEach(function (r) {
        if (!r.va) return;
        out.rallies += 1;
        if (r.va.status === 'ignored') { out.ignored += 1; return; }
        r.va.items.forEach(function (item) {
          if (item.decision !== null) out.decided += 1;
          else if (item.needs_review) out.pendingFlagged += 1;
        });
      });
    });
    var tDoc = buildTouchesExport();
    out.hasTouches = !!(tDoc && tDoc.sets.length);
    return out;
  }

  function vaNoticeHtml(kind, lines) {
    var cls = kind === 'error' ? 'lg-va-banner--error'
      : (kind === 'warn' ? 'lg-va-banner--warn' : 'lg-va-banner--info');
    var items = (lines || []).map(function (ln) { return '<li>' + esc(ln) + '</li>'; }).join('');
    return { cls: cls, html: '<ul class="lg-va-banner__list">' + items + '</ul>' };
  }

  function renderVaBanner() {
    var el = byId('analysis-va-banner');
    if (!el) return;
    var lines = [];
    var kind = 'warn';
    if (vaNotice && vaNotice.lines && vaNotice.lines.length) {
      kind = vaNotice.kind;
      lines = lines.concat(vaNotice.lines);
    }
    var va = vaActiveVa();
    if (va && va.rotation_status && va.rotation_status !== 'known' && va.status !== 'ignored') {
      var rLabel = VA_ROTATION_LABELS[va.rotation_status] || va.rotation_status;
      lines.push('Aviso de rotación en este rally: ' + rLabel + '.');
    }
    if (!lines.length) {
      el.hidden = true;
      el.innerHTML = '';
      el.className = 'lg-notice lg-va-banner';
      return;
    }
    var rendered = vaNoticeHtml(kind, lines);
    el.hidden = false;
    el.className = 'lg-notice lg-va-banner ' + rendered.cls;
    el.innerHTML = rendered.html;
  }

  function renderVaToolbar() {
    var status = byId('analysis-va-status');
    var ignoreSetBtn = byId('analysis-ignore-set-va');
    var setVas = vaCurrentSetVas();
    if (ignoreSetBtn) {
      if (!setVas.length) {
        ignoreSetBtn.hidden = true;
      } else {
        var allIgnored = setVas.every(function (v) { return v.status === 'ignored'; });
        ignoreSetBtn.hidden = false;
        ignoreSetBtn.setAttribute('data-va-action', allIgnored ? 'unignore-set' : 'ignore-set');
        ignoreSetBtn.textContent = allIgnored
          ? 'Restaurar sugerencias del set'
          : 'Ignorar sugerencias del set';
      }
    }
    if (!status) return;
    var meta = analysis && analysis.vaMeta;
    if (!meta) {
      status.hidden = true;
      status.textContent = '';
      return;
    }
    var stats = vaCountSummary();
    status.hidden = false;
    status.textContent = stats.rallies + ' rally(s) con sugerencias · ' +
      stats.decided + ' decisión(es) · ' + stats.pendingFlagged + ' por revisar';
  }

  function vaItemStateInfo(item) {
    if (item.decision === 'delete') {
      return {
        cls: 'lg-va-chip--deleted',
        badge: '✕ Eliminado · ' + vaDeleteReasonLabel(item.delete_reason)
      };
    }
    if (item.decision === 'add') return { cls: 'lg-va-chip--added', badge: '+ Añadido' };
    if (item.decision === 'edit') return { cls: 'lg-va-chip--edited', badge: '✎ Editado' };
    if (item.decision === 'confirm') return { cls: 'lg-va-chip--confirmed', badge: '✓ Confirmado' };
    if (item.needs_review) {
      var why = (item.review_reasons || []).map(vaReasonLabel).join(', ');
      return { cls: 'lg-va-chip--flagged', badge: '⚠ Revisar' + (why ? ' · ' + why : '') };
    }
    return { cls: '', badge: 'Confiable' };
  }

  function vaRenderEditor(va, item) {
    var orig = item.original;
    var origText = orig
      ? ('Predicción original: #' + (orig.jersey || '?') + ' · ' + orig.team + ' · ' +
         fmtClockDec(orig.t) + (orig.needs_review ? ' (marcada)' : ''))
      : 'Toque añadido manualmente';
    var reasons = (item.review_reasons || []).map(vaReasonLabel);
    var reasonHtml = reasons.length
      ? '<p class="lg-va-editor__reasons">Motivo: ' + esc(reasons.join(', ')) + '</p>'
      : '';
    var nudgeHint = (item.needs_review && item.decision === null && item.nudged_only)
      ? '<p class="lg-va-editor__hint">Ajustar el tiempo no confirma un toque marcado; confirma o elige jugadora.</p>'
      : '';
    var errHtml = vaEditorError
      ? '<p class="lg-error lg-va-editor__error" role="alert" style="display:block">' + esc(vaEditorError) + '</p>'
      : '';

    var seen = {};
    var jerseyBtns = [];
    (item.candidates || []).forEach(function (cand) {
      var j = cand && cand.jersey != null ? String(cand.jersey) : '';
      if (!j || seen[j] || !isRosterNumber(j)) return;
      seen[j] = true;
      var pct = vaIsFiniteNum(cand.score) ? (' ' + Math.round(cand.score * 100) + '%') : '';
      var active = (item.team === 'own' && item.jersey === j) ? ' is-selected' : '';
      jerseyBtns.push(
        '<button type="button" class="lg-btn-ghost lg-va-jbtn lg-va-jbtn--cand' + active +
        '" data-va-jersey="' + esc(j) + '">#' + esc(j) + esc(pct) + '</button>'
      );
    });
    rosterNums().sort(function (a, b) { return (+a) - (+b); }).forEach(function (j) {
      if (seen[j]) return;
      var active = (item.team === 'own' && item.jersey === j) ? ' is-selected' : '';
      jerseyBtns.push(
        '<button type="button" class="lg-btn-ghost lg-va-jbtn' + active +
        '" data-va-jersey="' + esc(j) + '">#' + esc(j) + '</button>'
      );
    });

    var canConfirm = item.team === 'own' && !!item.jersey && isRosterNumber(item.jersey);
    var reasonOpts = VA_DELETE_REASONS.map(function (pair) {
      var selAttr = (item.delete_reason || 'pickup') === pair[0] ? ' selected' : '';
      return '<option value="' + esc(pair[0]) + '"' + selAttr + '>' + esc(pair[1]) + '</option>';
    }).join('');
    var videoBtnDisabled = videoController.isReady() ? '' : ' disabled';
    var winText = vaValidWindow(va.run_window)
      ? ('Rango válido: ' + fmtClockDec(va.run_window[0]) + '–' + fmtClockDec(va.run_window[1]) +
         ' (' + vaRound3(va.run_window[0]) + '–' + vaRound3(va.run_window[1]) + ' s)')
      : '';

    var actionsHtml = (item.decision === 'delete')
      ? '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="restore-item">↩ Restaurar toque</button>'
      : '<button type="button" class="btn-success lg-va-btn" data-va-action="confirm-item"' +
        (canConfirm ? '' : ' disabled') + '>✓ Confirmar</button>';

    var deleteBlock = (item.decision === 'delete') ? '' : (
      '<div class="lg-va-delete-row">' +
        '<select id="va-delete-reason" aria-label="Motivo de eliminación">' + reasonOpts + '</select>' +
        '<button type="button" class="lg-btn-ghost lg-va-btn lg-va-btn--danger" data-va-action="delete-item">🗑 Eliminar toque</button>' +
      '</div>'
    );

    return '<div class="lg-va-editor" role="region" aria-label="Editor de toque">' +
      '<div class="lg-va-editor__head">' +
        '<span class="lg-va-editor__orig">' + esc(origText) + '</span>' +
        '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="close-editor">Cerrar</button>' +
      '</div>' +
      reasonHtml + nudgeHint +
      '<div class="lg-va-editor__section">' +
        '<span class="lg-field__label">Jugadora</span>' +
        '<div class="lg-va-jerseys">' + jerseyBtns.join('') + '</div>' +
      '</div>' +
      '<div class="lg-va-editor__section">' +
        '<label for="va-edit-time" class="lg-field__label">Tiempo (s) ' + esc(winText) + '</label>' +
        '<div class="lg-va-time-row">' +
          '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-nudge="-0.1">−0.1 s</button>' +
          '<input type="number" id="va-edit-time" step="0.05" value="' + esc(vaRound3(item.t)) + '">' +
          '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-nudge="0.1">+0.1 s</button>' +
          '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="use-video-time"' + videoBtnDisabled + '>⏱ Tiempo actual</button>' +
        '</div>' +
      '</div>' +
      '<div class="lg-va-editor__section">' +
        '<label for="va-edit-note" class="lg-field__label">Nota (opcional)</label>' +
        '<input type="text" id="va-edit-note" class="lg-va-note-input" placeholder="Nota opcional…" value="' + esc(item.note || '') + '">' +
      '</div>' +
      errHtml +
      '<div class="lg-va-editor__actions">' + actionsHtml + '</div>' +
      deleteBlock +
    '</div>';
  }

  function vaRenderAddForm(va) {
    if (!vaAddDraft) {
      var defT = vaValidWindow(va.run_window) ? vaRound3(va.run_window[0]) : 0;
      vaAddDraft = { jersey: '', t: String(defT), note: '', error: '' };
    }
    var jerseyBtns = rosterNums().sort(function (a, b) { return (+a) - (+b); }).map(function (j) {
      var active = vaAddDraft.jersey === j ? ' is-selected' : '';
      return '<button type="button" class="lg-btn-ghost lg-va-jbtn' + active +
        '" data-va-add-jersey="' + esc(j) + '">#' + esc(j) + '</button>';
    }).join('');
    var videoBtnDisabled = videoController.isReady() ? '' : ' disabled';
    var winText = vaValidWindow(va.run_window)
      ? ('Rango válido: ' + vaRound3(va.run_window[0]) + '–' + vaRound3(va.run_window[1]) + ' s')
      : '';
    var errHtml = vaAddDraft.error
      ? '<p id="va-add-error" class="lg-error lg-va-editor__error" role="alert" style="display:block">' +
        esc(vaAddDraft.error) + '</p>'
      : '<p id="va-add-error" class="lg-error lg-va-editor__error" role="alert"></p>';
    return '<div class="lg-va-editor" role="region" aria-label="Añadir toque">' +
      '<div class="lg-va-editor__head">' +
        '<span class="lg-va-editor__orig">Añadir toque perdido</span>' +
        '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="cancel-add">Cancelar</button>' +
      '</div>' +
      '<div class="lg-va-editor__section">' +
        '<span class="lg-field__label">Jugadora</span>' +
        '<div class="lg-va-jerseys">' + jerseyBtns + '</div>' +
      '</div>' +
      '<div class="lg-va-editor__section">' +
        '<label for="va-add-time" class="lg-field__label">Tiempo (s) ' + esc(winText) + '</label>' +
        '<div class="lg-va-time-row">' +
          '<input type="number" id="va-add-time" step="0.05" value="' + esc(vaAddDraft.t) + '">' +
          '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="add-use-video-time"' + videoBtnDisabled + '>⏱ Tiempo actual</button>' +
        '</div>' +
      '</div>' +
      '<div class="lg-va-editor__section">' +
        '<label for="va-add-note" class="lg-field__label">Nota (opcional)</label>' +
        '<input type="text" id="va-add-note" class="lg-va-note-input" placeholder="Nota opcional…" value="' + esc(vaAddDraft.note) + '">' +
      '</div>' +
      errHtml +
      '<div class="lg-va-editor__actions">' +
        '<button type="button" class="btn-success lg-va-btn" data-va-action="save-add">✓ Guardar toque</button>' +
      '</div>' +
    '</div>';
  }

  function renderVaStrip() {
    var host = byId('analysis-va-strip');
    if (!host) return;
    var va = vaActiveVa();
    if (!va) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    host.hidden = false;
    var isIgnored = va.status === 'ignored';
    var confirmed = 0, edited = 0, added = 0, pendingFlag = 0;
    va.items.forEach(function (it) {
      if (it.decision === 'confirm') confirmed += 1;
      else if (it.decision === 'edit') edited += 1;
      else if (it.decision === 'add') added += 1;
      else if (it.decision === null && it.needs_review) pendingFlag += 1;
    });

    var rotBadge = (va.rotation_status && va.rotation_status !== 'known' && !isIgnored)
      ? '<span class="lg-va-rot-badge">⚠ ' + esc(VA_ROTATION_LABELS[va.rotation_status] || va.rotation_status) + '</span>'
      : '';
    var summary = isIgnored
      ? 'Sugerencias ignoradas para este rally'
      : (confirmed + edited + added) + ' listo(s) · ' + pendingFlag + ' por revisar';

    var headerBtns = isIgnored
      ? '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="unignore">Restaurar sugerencias</button>'
      : '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="accept-reliable">✓ Aceptar confiables</button>' +
        '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="open-add">➕ Añadir toque</button>' +
        '<button type="button" class="lg-btn-ghost lg-va-btn" data-va-action="ignore">Ignorar sugerencias</button>';

    var body = '';
    if (!isIgnored) {
      var entries = [];
      va.items.forEach(function (it) {
        entries.push({ kind: 'own', t: it.t, item: it });
      });
      (va.opponent_contacts || []).forEach(function (op) {
        entries.push({ kind: 'opp', t: op.t, opp: op });
      });
      entries.sort(function (a, b) { return a.t - b.t; });
      var chips = entries.map(function (entry) {
        if (entry.kind === 'opp') {
          return '<button type="button" class="lg-va-opp" data-va-seek="' + esc(entry.t) +
            '" title="Contacto rival (solo contexto)">Rival · ' + esc(fmtClockDec(entry.t)) + '</button>';
        }
        var it = entry.item;
        var info = vaItemStateInfo(it);
        var selected = vaSelectedKey === it.local_key;
        var label = '#' + (it.jersey || '?') + ' · ' + fmtClockDec(it.t);
        return '<button type="button" class="lg-va-chip ' + info.cls +
          (selected ? ' is-selected' : '') + '" data-va-select="' + esc(it.local_key) +
          '" aria-pressed="' + (selected ? 'true' : 'false') + '">' +
          '<span class="lg-va-chip__main">' + esc(label) + '</span>' +
          '<span class="lg-va-chip__badge">' + esc(info.badge) + '</span></button>';
      }).join('');
      body += '<div class="lg-va-chips">' + (chips || '<span class="lg-chips__empty">Sin sugerencias para este rally.</span>') + '</div>';
      var activeItem = vaFindItem(va, vaSelectedKey);
      if (activeItem) body += vaRenderEditor(va, activeItem);
      if (vaAddOpen) body += vaRenderAddForm(va);
    }

    host.innerHTML =
      '<div class="lg-va-strip__head">' +
        '<div class="lg-va-strip__meta">' +
          '<span class="lg-va-strip__title">Sugerencias Fase 1</span>' +
          '<span class="lg-va-strip__summary">' + esc(summary) + '</span>' +
          rotBadge +
        '</div>' +
        '<div class="lg-va-strip__actions">' + headerBtns + '</div>' +
      '</div>' + body;
  }

  function vaRenderReview() {
    var summaryEl = byId('review-va-summary');
    var bannerEl = byId('review-va-banner');
    var touchesBtn = byId('review-export-touches');
    var feedbackBtn = byId('review-export-feedback');
    var stats = vaCountSummary();
    var hasMeta = !!(analysis && analysis.vaMeta && stats.rallies > 0);
    if (touchesBtn) touchesBtn.hidden = !stats.hasTouches;
    if (feedbackBtn) feedbackBtn.hidden = !hasMeta;
    if (summaryEl) {
      if (hasMeta) {
        summaryEl.hidden = false;
        summaryEl.textContent = 'Asistido: ' + stats.rallies + ' rally(s) · ' +
          stats.decided + ' decisión(es) · ' + stats.ignored + ' ignorado(s) · ' +
          stats.pendingFlagged + ' por revisar' +
          (stats.hasTouches ? ' · touches.json listo' : ' · touches.json pendiente (requiere línea de tiempo completa)');
      } else {
        summaryEl.hidden = true;
        summaryEl.textContent = '';
      }
    }
    if (bannerEl) {
      if (vaNotice && vaNotice.lines && vaNotice.lines.length) {
        var r = vaNoticeHtml(vaNotice.kind, vaNotice.lines);
        bannerEl.hidden = false;
        bannerEl.className = 'lg-notice lg-va-banner ' + r.cls;
        bannerEl.innerHTML = r.html;
      } else {
        bannerEl.hidden = true;
        bannerEl.innerHTML = '';
      }
    }
    renderLandingsReview();
  }

  function vaValidateAndSetTime(va, item, rawVal) {
    var num = parseFloat(rawVal);
    if (!vaIsFiniteNum(num) || num < 0) {
      vaEditorError = 'Introduce un tiempo válido en segundos (>= 0).';
      return false;
    }
    if (vaValidWindow(va.run_window) && (num < va.run_window[0] || num > va.run_window[1])) {
      vaEditorError = 'El tiempo ' + vaRound3(num) + ' s está fuera de run_window [' +
        vaRound3(va.run_window[0]) + ', ' + vaRound3(va.run_window[1]) + '].';
      return false;
    }
    vaEditorError = '';
    item.t = vaRound3(num);
    if (item.decision !== 'add' && item.needs_review && item.decision === null) {
      // Time-only nudge on a flagged touch never confirms identity.
      item.nudged_only = true;
    } else if (item.decision !== 'add' && item.original) {
      if (vaIsEditAgainstOriginal(item)) item.decision = 'edit';
      else if (item.decision === 'edit') item.decision = 'confirm';
    }
    return true;
  }

  function vaHandleAction(action, el) {
    if (action === 'ignore-set' || action === 'unignore-set') {
      var setVas = vaCurrentSetVas();
      if (!setVas.length) return;
      var nextStatus = action === 'ignore-set' ? 'ignored' : 'reviewed';
      setVas.forEach(function (v) { v.status = nextStatus; });
      if (nextStatus === 'ignored') {
        vaResetTransient();
        vaClearPendingNotice();
      }
      saveDraftNow();
      renderAnalysis();
      vaRenderReview();
      return;
    }
    var va = vaActiveVa();
    if (!va) return;
    if (action === 'ignore') {
      va.status = 'ignored';
      vaResetTransient();
      vaClearPendingNotice();
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (action === 'unignore') {
      va.status = 'reviewed';
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (action === 'accept-reliable') {
      va.items.forEach(function (it) {
        if (!it.needs_review && it.decision === null && it.team === 'own' &&
            it.jersey && isRosterNumber(it.jersey)) {
          it.decision = 'confirm';
          it.nudged_only = false;
        }
      });
      if (vaPendingCount(va) === 0) vaClearPendingNotice();
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (action === 'open-add') {
      vaSelectedKey = null;
      vaEditorError = '';
      vaAddOpen = true;
      var curT = nowVideoTime();
      var defT = (curT != null && vaValidWindow(va.run_window) &&
        curT >= va.run_window[0] && curT <= va.run_window[1])
        ? vaRound3(curT)
        : (vaValidWindow(va.run_window) ? vaRound3(va.run_window[0]) : 0);
      vaAddDraft = { jersey: '', t: String(defT), note: '', error: '' };
      renderVaStrip();
      return;
    }
    if (action === 'cancel-add') {
      vaAddOpen = false;
      vaAddDraft = null;
      renderVaStrip();
      return;
    }
    if (action === 'add-use-video-time') {
      var vt = nowVideoTime();
      if (vt != null && vaAddDraft) {
        vaAddDraft.t = String(vaRound3(vt));
        vaAddDraft.error = '';
        renderVaStrip();
      }
      return;
    }
    if (action === 'save-add') {
      if (!vaAddDraft) return;
      var tInput = byId('va-add-time');
      var nInput = byId('va-add-note');
      if (tInput) vaAddDraft.t = tInput.value;
      if (nInput) vaAddDraft.note = nInput.value;
      if (!vaAddDraft.jersey || !isRosterNumber(vaAddDraft.jersey)) {
        vaAddDraft.error = 'Selecciona una jugadora del roster.';
        renderVaStrip();
        return;
      }
      var addT = parseFloat(vaAddDraft.t);
      if (!vaIsFiniteNum(addT) || addT < 0) {
        vaAddDraft.error = 'Introduce un tiempo válido en segundos (>= 0).';
        renderVaStrip();
        return;
      }
      if (vaValidWindow(va.run_window) && (addT < va.run_window[0] || addT > va.run_window[1])) {
        vaAddDraft.error = 'El tiempo ' + vaRound3(addT) + ' s está fuera de run_window [' +
          vaRound3(va.run_window[0]) + ', ' + vaRound3(va.run_window[1]) + '].';
        renderVaStrip();
        return;
      }
      va.items.push({
        local_key: vaNextAddedKey(va),
        contact_id: null,
        t: vaRound3(addT),
        team: 'own',
        jersey: vaAddDraft.jersey,
        needs_review: false,
        review_reasons: [],
        candidates: [],
        source: 'human',
        original: null,
        decision: 'add',
        delete_reason: null,
        note: (vaAddDraft.note || '').trim(),
        nudged_only: false
      });
      vaAddOpen = false;
      vaAddDraft = null;
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (action === 'close-editor') {
      vaSelectedKey = null;
      vaEditorError = '';
      renderVaStrip();
      return;
    }

    var item = vaFindItem(va, vaSelectedKey);
    if (!item) return;

    if (action === 'use-video-time') {
      var cur = nowVideoTime();
      if (cur != null) {
        vaValidateAndSetTime(va, item, cur);
        saveDraftNow();
        renderAnalysis();
      }
      return;
    }
    if (action === 'confirm-item') {
      if (item.team !== 'own' || !item.jersey || !isRosterNumber(item.jersey)) {
        vaEditorError = 'Elige una jugadora del roster antes de confirmar.';
        renderVaStrip();
        return;
      }
      item.nudged_only = false;
      vaEditorError = '';
      if (item.decision === 'add') {
        item.decision = 'add';
      } else if (vaIsEditAgainstOriginal(item)) {
        item.decision = 'edit';
      } else {
        item.decision = 'confirm';
      }
      if (vaPendingCount(va) === 0) vaClearPendingNotice();
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (action === 'delete-item') {
      if (item.decision === 'add') {
        va.items = va.items.filter(function (x) { return x.local_key !== item.local_key; });
        vaSelectedKey = null;
        vaEditorError = '';
      } else {
        var selReason = byId('va-delete-reason');
        var noteEl = byId('va-edit-note');
        item.delete_reason = (selReason && selReason.value) || 'pickup';
        if (noteEl) item.note = noteEl.value.trim();
        item.decision = 'delete';
        item.nudged_only = false;
        vaEditorError = '';
      }
      if (vaPendingCount(va) === 0) vaClearPendingNotice();
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (action === 'restore-item') {
      item.decision = null;
      item.delete_reason = null;
      item.nudged_only = false;
      vaEditorError = '';
      saveDraftNow();
      renderAnalysis();
      return;
    }
  }

  function vaHandleSelectChip(key) {
    var va = vaActiveVa();
    if (!va) return;
    var item = vaFindItem(va, key);
    if (!item) return;
    vaSelectedKey = key;
    vaAddOpen = false;
    vaEditorError = '';
    videoController.seekTo(Math.max(0, item.t - 1.0));
    if (item.team === 'own' && item.jersey && isRosterNumber(item.jersey)) {
      selectPlayer(item.jersey);
    }
    renderVaStrip();
  }

  function vaHandlePickJersey(jersey) {
    var va = vaActiveVa();
    if (!va) return;
    var item = vaFindItem(va, vaSelectedKey);
    if (!item || !isRosterNumber(jersey)) return;
    item.team = 'own';
    item.jersey = jersey;
    item.nudged_only = false;
    vaEditorError = '';
    if (item.decision === 'add') {
      item.decision = 'add';
    } else if (vaIsEditAgainstOriginal(item)) {
      item.decision = 'edit';
    } else {
      item.decision = 'confirm';
    }
    if (vaPendingCount(va) === 0) vaClearPendingNotice();
    saveDraftNow();
    renderAnalysis();
  }

  function vaHandleNudge(delta) {
    var va = vaActiveVa();
    if (!va) return;
    var item = vaFindItem(va, vaSelectedKey);
    if (!item || !vaIsFiniteNum(delta)) return;
    vaValidateAndSetTime(va, item, item.t + delta);
    saveDraftNow();
    renderAnalysis();
  }

  function onAnalysisChange(e) {
    var t = e.target;
    if (!t || !t.id) return;
    if (t.id === 'tr-note') {
      if (!touchReviewMode) return;
      var curR = activeRallyObject();
      if (curR && !isTouchReviewStale(curR)) {
        var trDoc = trEnsureWorking(curR);
        trDoc.note = t.value === '' ? null : t.value;
        setActiveTouchReview(trDoc);
        saveDraftSoon();
      }
      return;
    }
    if (t.id === 'landing-note') {
      var curLand = activeLanding();
      if (curLand) {
        var updated = copyLanding(curLand);
        updated.note = t.value;
        setActiveLanding(updated);
        saveDraftSoon();
      }
      return;
    }
    var va = vaActiveVa();
    if (!va) return;
    if (t.id === 'va-edit-time') {
      var item = vaFindItem(va, vaSelectedKey);
      if (!item) return;
      vaValidateAndSetTime(va, item, t.value);
      saveDraftNow();
      renderAnalysis();
      return;
    }
    if (t.id === 'va-delete-reason') {
      var ditem = vaFindItem(va, vaSelectedKey);
      if (ditem) { ditem.delete_reason = t.value; saveDraftSoon(); }
      return;
    }
    if (t.id === 'va-edit-note') {
      var nitem = vaFindItem(va, vaSelectedKey);
      if (nitem) { nitem.note = t.value.trim(); saveDraftSoon(); }
      return;
    }
    if (t.id === 'va-add-time' && vaAddDraft) { vaAddDraft.t = t.value; return; }
    if (t.id === 'va-add-note' && vaAddDraft) { vaAddDraft.note = t.value; return; }
  }

  function buildVaRallyData(sr) {
    var originals = [];
    var items = [];
    (sr.contacts || []).forEach(function (c) {
      var orig = {
        t: c.t,
        team: c.team,
        jersey: c.jersey == null ? null : String(c.jersey),
        needs_review: !!c.needs_review
      };
      originals.push(orig);
      var preJersey = c.jersey != null ? String(c.jersey) : null;
      var preTeam = c.team;
      if (c.needs_review && preJersey === null && c.team === 'own' &&
          Array.isArray(c.candidates) && c.candidates.length &&
          c.candidates[0] && c.candidates[0].jersey != null) {
        preJersey = String(c.candidates[0].jersey);
      }
      items.push({
        local_key: 'c:' + c.id,
        contact_id: c.id,
        t: c.t,
        team: preTeam,
        jersey: preJersey,
        needs_review: !!c.needs_review,
        review_reasons: Array.isArray(c.review_reasons) ? c.review_reasons.slice() : [],
        candidates: Array.isArray(c.candidates)
          ? c.candidates.map(function (cd) { return { jersey: String(cd.jersey), score: cd.score }; })
          : [],
        source: c.source || 'model',
        original: vaCopyOriginal(orig),
        decision: null,
        delete_reason: null,
        note: '',
        nudged_only: false
      });
    });
    return {
      rally_id: sr.rally_id,
      rally_index: sr.rally_index,
      window: Array.isArray(sr.window) ? sr.window.slice() : null,
      run_window: sr.run_window.slice(),
      own_side: sr.own_side || null,
      serving: sr.serving || null,
      rotation_status: sr.rotation_status || 'unknown',
      config_sha: sr.config_sha || null,
      contacts_sha256: sr.contacts_sha256,
      corrections_sha256: sr.corrections_sha256 === undefined ? null : sr.corrections_sha256,
      status: 'reviewed',
      originals: originals,
      items: items,
      opponent_contacts: Array.isArray(sr.opponent_contacts)
        ? sr.opponent_contacts.map(function (o) {
            return { id: o.id, t: o.t, needs_review: !!o.needs_review };
          })
        : [],
      floor_homography: isValidHomography(sr.floor_homography)
        ? sr.floor_homography.map(function (row) { return row.slice(); })
        : null,
      landing_suggestion: copySuggestion(sr.landing_suggestion),
      next_add_seq: 0
    };
  }

  function showVaError(msg) {
    vaNotice = { kind: 'error', lines: [msg] };
    renderVaBanner();
    vaRenderReview();
  }

  function applyImportedSuggestionsText(text) {
      var data;
      try {
        data = JSON.parse(String(text || ''));
      } catch (err) {
        showVaError('El archivo de sugerencias no es JSON válido.');
        return false;
      }
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        showVaError('El archivo de sugerencias debe ser un objeto JSON.');
        return false;
      }
      if (data.schema_version !== VA_SCHEMA_VERSION ||
          data.kind !== VA_SUGGESTIONS_KIND || data.phase !== 1) {
        showVaError('Formato no soportado: se espera va-suggestions v1 de Fase 1.');
        return false;
      }
      var forbidden = vaFindForbiddenKey(data, '$');
      if (forbidden) {
        showVaError('Archivo rechazado: contiene campo prohibido de Fase 2/3 (' + forbidden + ').');
        return false;
      }
      if (!VA_HEX64.test(String(data.source_log_sha256 || '')) || !Array.isArray(data.sets)) {
        showVaError('Archivo inválido: falta source_log_sha256 válido o la lista sets.');
        return false;
      }
      var curDataset = vaSessionDataset();
      if (data.dataset !== curDataset) {
        showVaError('El dataset no coincide (archivo: ' + (data.dataset || '—') +
          ', sesión actual: ' + (curDataset || '—') + ').');
        return false;
      }
      var curMatch = vaSessionMatchFile();
      if (data.match_file !== curMatch) {
        showVaError('El partido no coincide (archivo: ' + (data.match_file || '—') +
          ', sesión actual: ' + (curMatch || '—') + ').');
        return false;
      }

      var targetSets = (analysis && Array.isArray(analysis.sets))
        ? analysis.sets
        : [];
      var warnings = [];
      var matched = [];
      var vaSetsMeta = [];

      data.sets.forEach(function (sEntry) {
        if (!sEntry || typeof sEntry.set_index !== 'number' || !Array.isArray(sEntry.rallies)) {
          warnings.push('Entrada de set inválida en sugerencias.');
          return;
        }
        var localSet = targetSets[sEntry.set_index - 1];
        if (!localSet) {
          warnings.push('Set ' + sEntry.set_index + ' no existe en el registro actual.');
          return;
        }
        var setCal = null;
        if (vaIsFiniteNum(sEntry.t_offset_s) || isValidImageSize(sEntry.image_size) ||
            isPosFinite(sEntry.fps) ||
            sEntry.own_side === 'near' || sEntry.own_side === 'far' ||
            (typeof sEntry.calibration_sha256 === 'string' && sEntry.calibration_sha256) ||
            isValidHomography(sEntry.floor_homography)) {
          setCal = {
            t_offset_s: vaIsFiniteNum(sEntry.t_offset_s) ? sEntry.t_offset_s : 0,
            image_size: isValidImageSize(sEntry.image_size) ? sEntry.image_size.slice() : null,
            fps: isPosFinite(sEntry.fps) ? sEntry.fps : null,
            own_side: (sEntry.own_side === 'near' || sEntry.own_side === 'far') ? sEntry.own_side : null,
            calibration_sha256: (typeof sEntry.calibration_sha256 === 'string' && sEntry.calibration_sha256)
              ? sEntry.calibration_sha256 : null,
            floor_homography: isValidHomography(sEntry.floor_homography)
              ? sEntry.floor_homography.map(function (row) { return row.slice(); }) : null
          };
          vaSetsMeta.push({ setIdx: sEntry.set_index - 1, vaSet: setCal });
        }
        var localVid = localSet.video_url ? extractYouTubeId(localSet.video_url) : null;
        if (sEntry.video_id && localVid && sEntry.video_id !== localVid) {
          warnings.push('Set ' + sEntry.set_index + ': el video_id de YouTube no coincide.');
        }
        sEntry.rallies.forEach(function (sr) {
          if (!sr || typeof sr.rally_index !== 'number' || sr.rally_index < 1 ||
              !VA_HEX64.test(String(sr.contacts_sha256 || '')) ||
              (sr.corrections_sha256 != null && !VA_HEX64.test(String(sr.corrections_sha256))) ||
              !vaValidWindow(sr.run_window)) {
            warnings.push('Set ' + sEntry.set_index + ' rally ' + (sr && sr.rally_index) +
              ': datos de rally inválidos.');
            return;
          }
          var localRally = localSet.rallies[sr.rally_index - 1];
          if (!localRally) {
            warnings.push('Set ' + sEntry.set_index + ' rally ' + sr.rally_index +
              ': no existe en el registro actual.');
            return;
          }
          var sugWin = vaValidWindow(sr.window) ? sr.window : sr.run_window;
          if (localRally.start != null) {
            var lStart = localRally.start;
            var lEnd = localRally.end != null ? localRally.end : lStart;
            if (lEnd < sugWin[0] || sugWin[1] < lStart) {
              warnings.push('Set ' + sEntry.set_index + ' rally ' + sr.rally_index +
                ': sin solapamiento de ventana temporal (omitido).');
              return;
            }
            var diff = Math.abs(lStart - sugWin[0]);
            if (diff > 1.0) {
              warnings.push('Set ' + sEntry.set_index + ' rally ' + sr.rally_index +
                ': el inicio difiere en ' + (Math.round(diff * 10) / 10) + ' s.');
            }
          }
          matched.push({ setIdx: sEntry.set_index - 1, rallyIdx: sr.rally_index - 1, sr: sr });
        });
      });

      if (!matched.length) {
        showVaError('Ningún rally coincidió con el registro actual.' +
          (warnings.length ? ' ' + warnings.join(' ') : ''));
        return false;
      }

      ensureAnalysis();
      vaSetsMeta.forEach(function (sm) {
        var st = analysis.sets[sm.setIdx];
        if (!st) return;
        var wasConfirmed = setHasConfirmedTiming(st);
        var prevOff = getSetTimeOffset(st);
        st.vaSet = sm.vaSet;
        var nextOff = getSetTimeOffset(st);
        if (Math.abs(prevOff - nextOff) > 1e-6) {
          if (wasConfirmed) {
            var sr = trShiftSetMarks(st, prevOff, nextOff);
            if (sr.shiftedRallies > 0) {
              var dStr = vaRound3(prevOff - nextOff);
              warnings.push('Set ' + (sm.setIdx + 1) + ': offset cambió (' + prevOff + ' → ' +
                nextOff + ' s); se desplazaron ' + sr.shiftedRallies + ' rally(s) en ' +
                (dStr > 0 ? '+' : '') + dStr + ' s.');
            }
          }
          var droppedPf = trInvalidateSetPrefill(st, nextOff);
          if (droppedPf > 0) {
            warnings.push('Set ' + (sm.setIdx + 1) + ': se descartaron propuestas de pre-llenado en ' +
              droppedPf + ' rally(s) porque el offset cambió.');
          }
          if (st === currentSet()) {
            trResetTransient();
            if (gradingActive()) {
              var curR = st.rallies[analysis.cursor];
              if (curR) {
                analysis.entry.touchReview = curR.touchReview ? copyTouchReview(curR.touchReview) : null;
                analysis.entry.touchPrefill = curR.touchPrefill ? copyTouchPrefill(curR.touchPrefill) : null;
              }
            }
          }
        }
      });
      matched.forEach(function (m) {
        analysis.sets[m.setIdx].rallies[m.rallyIdx].va = buildVaRallyData(m.sr);
      });
      analysis.vaMeta = {
        schema_version: data.schema_version,
        dataset: data.dataset,
        match_file: data.match_file,
        source_log_sha256: data.source_log_sha256,
        config_sha: (data.generator && data.generator.config_sha) || null,
        review_threshold: data.review_threshold,
        roster: Array.isArray(data.roster) ? data.roster.slice() : [],
        warnings: warnings.slice()
      };
      vaNotice = warnings.length
        ? { kind: 'warn', lines: ['Se importaron ' + matched.length + ' rally(s) con avisos:'].concat(warnings) }
        : { kind: 'info', lines: ['Se importaron sugerencias para ' + matched.length + ' rally(s).'] };
      vaResetTransient();
      saveDraftNow();
      window.location.hash = '#analysis';
      var curMatched = matched.filter(function (m) { return m.setIdx === analysis.currentSet; });
      if (curMatched.length && !gradingActive()) {
        loadCursor(curMatched[0].rallyIdx);
      } else {
        if (gradingActive()) {
          var activeSet = currentSet();
          var activeR = activeSet && activeSet.rallies[analysis.cursor];
          if (activeR) analysis.entry.va = activeR.va || null;
        }
        renderAnalysis();
      }
      vaRenderReview();
      return true;
  }

  function handleImportSuggestions(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var text = String(reader.result || '');
      if (!session) {
        var parsed = null;
        try { parsed = JSON.parse(text); } catch (e) {}
        prefillDraftFromJsonSidecar(file.name, parsed);
        queuePendingImport('suggestions', file, text, {
          matchStem: (parsed && typeof parsed.match_file === 'string') ? parsed.match_file : stripPendingStem(file.name),
          dataset: (parsed && typeof parsed.dataset === 'string') ? parsed.dataset : ''
        });
        return;
      }
      applyImportedSuggestionsText(text);
    };
    reader.readAsText(file);
  }

  function buildFeedbackExport() {
    if (!analysis || !analysis.vaMeta) return null;
    var meta = analysis.vaMeta;
    var outSets = [];
    analysis.sets.forEach(function (set, si) {
      var outRallies = [];
      set.rallies.forEach(function (r) {
        var va = r.va;
        if (!va) return;
        if (va.status === 'ignored') {
          outRallies.push({
            rally_id: va.rally_id,
            rally_index: va.rally_index,
            window: va.window,
            run_window: va.run_window,
            contacts_sha256: va.contacts_sha256,
            corrections_sha256: va.corrections_sha256,
            config_sha: va.config_sha,
            status: 'ignored',
            decisions: []
          });
          return;
        }
        var decisions = [];
        va.items.forEach(function (it) {
          if (it.decision === null) return;
          if (it.decision === 'delete') {
            var dObj = {
              op: 'delete',
              contact_id: it.contact_id,
              delete_reason: it.delete_reason || 'other',
              original: vaCopyOriginal(it.original)
            };
            if (it.note) dObj.note = it.note;
            decisions.push(dObj);
            return;
          }
          if (it.decision === 'add') {
            var aObj = {
              op: 'add',
              contact_id: null,
              final: { t: vaRound3(it.t), team: it.team, jersey: it.jersey }
            };
            if (it.note) aObj.note = it.note;
            decisions.push(aObj);
            return;
          }
          var orig = it.original;
          var isEdit = it.decision === 'edit' || vaIsEditAgainstOriginal(it);
          var obj = {
            op: isEdit ? 'edit' : 'confirm',
            contact_id: it.contact_id,
            original: vaCopyOriginal(orig),
            final: { t: vaRound3(it.t), team: it.team, jersey: it.jersey }
          };
          if (it.note) obj.note = it.note;
          decisions.push(obj);
        });
        if (decisions.length) {
          outRallies.push({
            rally_id: va.rally_id,
            rally_index: va.rally_index,
            window: va.window,
            run_window: va.run_window,
            contacts_sha256: va.contacts_sha256,
            corrections_sha256: va.corrections_sha256,
            config_sha: va.config_sha,
            status: 'reviewed',
            decisions: decisions
          });
        }
      });
      if (outRallies.length) outSets.push({ set_index: si + 1, rallies: outRallies });
    });
    if (!outSets.length) return null;
    return {
      schema_version: VA_SCHEMA_VERSION,
      kind: VA_FEEDBACK_KIND,
      dataset: meta.dataset,
      match_file: meta.match_file,
      exported_at: new Date().toISOString(),
      suggestions_ref: {
        schema_version: meta.schema_version || VA_SCHEMA_VERSION,
        config_sha: meta.config_sha || null,
        source_log_sha256: meta.source_log_sha256
      },
      sets: outSets
    };
  }

  function buildTouchesExport() {
    if (!analysis || !session) return null;
    var dataset = (analysis.vaMeta && analysis.vaMeta.dataset) || vaSessionDataset();
    var matchFile = (analysis.vaMeta && analysis.vaMeta.match_file) || vaSessionMatchFile();
    if (!dataset || !matchFile) return null;
    var outSets = [];
    analysis.sets.forEach(function (set, si) {
      var outRallies = [];
      set.rallies.forEach(function (r) {
        var va = r.va;
        if (!va || va.status === 'ignored') return;
        var own = va.items.filter(function (it) {
          return it.decision !== 'delete' && it.team === 'own';
        });
        if (!own.length || !r.tokens || !r.tokens.length || r.tokens.length !== own.length) return;
        var allReady = own.every(function (it) {
          return (it.decision === 'confirm' || it.decision === 'edit' || it.decision === 'add') &&
            it.jersey && isRosterNumber(it.jersey) && vaIsFiniteNum(it.t) && it.t >= 0 &&
            (!vaValidWindow(va.run_window) || (it.t >= va.run_window[0] && it.t <= va.run_window[1]));
        });
        if (!allReady) return;
        own = own.slice().sort(function (a, b) { return a.t - b.t; });
        var aligned = true;
        var times = [];
        for (var i = 0; i < own.length; i++) {
          var mt = RE_PLAY.exec(r.tokens[i]);
          if (mt && mt[1] && mt[1] !== own[i].jersey) { aligned = false; break; }
          var tv = vaRound3(own[i].t);
          if (i > 0 && tv < times[i - 1]) { aligned = false; break; }
          times.push(tv);
        }
        if (!aligned) return;
        outRallies.push({
          rally_id: va.rally_id,
          rally_index: va.rally_index,
          window: va.window,
          run_window: va.run_window,
          tokens: r.tokens.slice(),
          t: times
        });
      });
      if (outRallies.length) outSets.push({ set_index: si + 1, rallies: outRallies });
    });
    return {
      schema_version: VA_SCHEMA_VERSION,
      kind: VA_TOUCHES_KIND,
      dataset: dataset,
      match_file: matchFile,
      sets: outSets
    };
  }

  function downloadJson(filename, payload) {
    var blob = new Blob([JSON.stringify(payload, null, 2) + '\n'], { type: 'application/json;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 0);
  }

  function exportFeedbackFile() {
    var doc = buildFeedbackExport();
    if (!doc) {
      showVaError('No hay decisiones de revisión para exportar todavía.');
      return;
    }
    downloadJson(doc.match_file + '.feedback.json', doc);
  }

  function exportTouchesFile() {
    var doc = buildTouchesExport();
    if (!doc || !doc.sets.length) {
      showVaError('No hay rallies con línea de tiempo completa confirmada para exportar.');
      return;
    }
    downloadJson(doc.match_file + '.touches.json', doc);
  }

  // ---------------------------------------------------------------
  // Export / import / review — canonical .txt is the source of truth
  // ---------------------------------------------------------------
  function buildLog(a) {
    if (!a) return '';
    var body = a.sets.map(function (set) {
      var lines = [];
      if (set.score) lines.push('@set: ' + set.score);
      if (set.start_score && set.start_score !== '0-0') lines.push('@start: ' + set.start_score);
      if (set.video_url) lines.push('@youtube: ' + set.video_url);
      (set.roles || []).forEach(function (role) { lines.push(role); });
      set.rallies.forEach(function (r) {
        var parts = r.tokens.slice();
        if (r.outcome) parts.push(outcomeToken(r.outcome));
        if (r.start != null) parts.push(tsToken(r.start, r.end));
        lines.push(parts.join(' '));
      });
      return lines.join('\n');
    }).join('\n---\n');
    // Match-level date header (optional) precedes the first set block.
    return a.date ? ('@date: ' + a.date + '\n' + body) : body;
  }

  function renderReview() {
    var pre = byId('review-log');
    if (!pre) return;
    var text = analysis ? buildLog(analysis) : '';
    pre.textContent = text || 'El registro aparecerá aquí cuando etiquetes rallies.';
    vaRenderReview();
  }

  function downloadLog() {
    if (!analysis) return;
    var blob = new Blob([buildLog(analysis) + '\n'], { type: 'text/plain;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = (session && session.filename) || 'partido.txt';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 0);
  }

  function parseOutcomeToken(token) {
    var m = RE_OUTCOME.exec(token);
    if (!m) return null;
    var result = m[1].toLowerCase();
    return { result: result, cause: (result === 'lost' || !m[2]) ? null : m[2].toLowerCase() };
  }

  function parseLogToSets(text) {
    var sets = [];
    var cur = { score: null, start_score: null, video_url: null, roles: [], rallies: [] };
    String(text || '').replace(/\r/g, '').split('\n').forEach(function (raw) {
      var line = raw.trim();
      if (line === '---') { sets.push(cur); cur = { score: null, start_score: null, video_url: null, roles: [], rallies: [] }; return; }
      if (!line) return;
      if (line.toLowerCase().indexOf('@youtube:') === 0) {
        var url = line.slice(9).trim();
        if (RE_YT.test(url)) cur.video_url = url;
        return;
      }
      var ms = /^@set:\s*(\d+)-(\d+)$/i.exec(line);
      if (ms) { cur.score = parseInt(ms[1], 10) + '-' + parseInt(ms[2], 10); return; }
      var initial = RE_START.exec(line);
      if (initial) { cur.start_score = parseInt(initial[1], 10) + '-' + parseInt(initial[2], 10); return; }
      // Per-set role overrides are kept verbatim; there is no UI to edit them.
      if (line.toLowerCase().indexOf('@role:') === 0) {
        if (RE_ROLE.test(line)) cur.roles.push(line);
        return;
      }
      var plays = [], outcome = null, start = null, end = null;
      line.split(/\s+/).forEach(function (tok) {
        var mt = RE_TS.exec(tok);
        if (mt) { if (start == null) { start = parseFloat(mt[1]); end = (mt[2] != null ? parseFloat(mt[2]) : null); } return; }
        var oc = parseOutcomeToken(tok);
        if (oc) { if (!outcome) outcome = oc; return; }
        if (RE_PLAY.test(tok)) plays.push(tok.toUpperCase());
      });
      if (plays.length || outcome || start != null) {
        cur.rallies.push({ tokens: plays, outcome: outcome, start: start, end: end });
      }
    });
    sets.push(cur);
    return sets;
  }

  function applyImportedLogText(text) {
      ensureAnalysis();
      var body = String(text || '');
      analysis.sets = parseLogToSets(body);
      if (!analysis.sets.length) analysis.sets = newAnalysis(session).sets;
      var dm = /^@date:\s*(\d{4}-\d{2}-\d{2})\s*$/im.exec(body);
      analysis.date = dm ? normalizeDate(dm[1]) : null;
      analysis.currentSet = 0;
      analysis.entry = emptyEntry();
      analysis.cursor = -1;
      analysis.vaMeta = null;
      touchReviewMode = false;
      trTimingPromptOpen = false;
      trTimingError = '';
      trAutoEnterSetIdx = null;
      revokeAllLocalVideos();
      vaResetTransient();
      resetLandingTransient();
      trResetTransient();
      vaNotice = null;
      resetSelection();
      if (draft) {
        draft.analysis = analysis;
        // Keep setup metadata aligned with imported sets, including on reload.
        draft.sets = analysis.sets.map(function (set) {
          var final = (set.score || '-').split('-');
          var initial = (set.start_score || '-').split('-');
          return { v: final[0], r: final[1], sv: initial[0], sr: initial[1], video: set.video_url || '' };
        });
        draftToForm();
      }
      saveDraftNow();
      renderAnalysis();
      renderReview();
      window.location.hash = '#analysis';
      // A file carrying pre-marked segments drops straight into grading at rally 1.
      if (setHasTimestamps()) startReplay();
      return true;
  }

  function handleImportFile(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var text = String(reader.result || '');
      if (!session) {
        prefillDraftFromLog(file.name, text);
        queuePendingImport('log', file, text, {
          matchStem: stripPendingStem(file.name),
          dataset: draft ? (draft.datasetKey || '') : ''
        });
        return;
      }
      applyImportedLogText(text);
    };
    reader.readAsText(file);
  }

  // ---------------------------------------------------------------
  // Analysis event wiring (delegation + keyboard accelerators)
  // ---------------------------------------------------------------
  function onAnalysisClick(e) {
    var t = e.target, el;
    if (!t || !t.closest) return;
    if ((el = t.closest('[data-tr-action]'))) {
      handleTouchReviewAction(el.getAttribute('data-tr-action'));
      if (touchReviewMode && typeof el.blur === 'function') el.blur();
      return;
    }
    if ((el = t.closest('[data-tr-select]'))) { trSelectChip(el.getAttribute('data-tr-select')); return; }
    if ((el = t.closest('[data-tr-select-proposal]'))) { trSelectProposal(el.getAttribute('data-tr-select-proposal')); return; }
    if ((el = t.closest('[data-tr-seek-hint]'))) {
      var ht = parseFloat(el.getAttribute('data-tr-seek-hint'));
      if (vaIsFiniteNum(ht)) {
        videoController.pause();
        videoController.seekTo(Math.max(0, ht));
      }
      if (touchReviewMode && typeof el.blur === 'function') el.blur();
      return;
    }
    if (t.closest('#analysis-video-overlay')) { handleOverlayClick(e); return; }
    if ((el = t.closest('[data-video-action]'))) {
      handleVideoAction(el.getAttribute('data-video-action'));
      if (touchReviewMode && typeof el.blur === 'function') el.blur();
      return;
    }
    if ((el = t.closest('[data-video-step]'))) {
      videoController.stepFrames(parseInt(el.getAttribute('data-video-step'), 10), getSetFps(currentSet()));
      if (touchReviewMode && typeof el.blur === 'function') el.blur();
      return;
    }
    if ((el = t.closest('[data-video-rate]'))) {
      videoController.setPlaybackRate(parseFloat(el.getAttribute('data-video-rate')));
      if (touchReviewMode && typeof el.blur === 'function') el.blur();
      return;
    }
    if ((el = t.closest('[data-landing-action]'))) { handleLandingAction(el.getAttribute('data-landing-action')); return; }
    if ((el = t.closest('[data-landing-kind]'))) { handleLandingKind(el.getAttribute('data-landing-kind')); return; }
    if (t.closest('#analysis-import-suggestions')) {
      var sugIn = byId('lg-import-suggestions');
      if (sugIn) sugIn.click();
      return;
    }
    if ((el = t.closest('[data-va-select]'))) { vaHandleSelectChip(el.getAttribute('data-va-select')); return; }
    if ((el = t.closest('[data-va-seek]'))) {
      var seekT = parseFloat(el.getAttribute('data-va-seek'));
      if (vaIsFiniteNum(seekT)) videoController.seekTo(Math.max(0, seekT - 1.0));
      return;
    }
    if ((el = t.closest('[data-va-jersey]'))) { vaHandlePickJersey(el.getAttribute('data-va-jersey')); return; }
    if ((el = t.closest('[data-va-add-jersey]'))) {
      if (vaAddDraft) { vaAddDraft.jersey = el.getAttribute('data-va-add-jersey'); vaAddDraft.error = ''; renderVaStrip(); }
      return;
    }
    if ((el = t.closest('[data-va-nudge]'))) { vaHandleNudge(parseFloat(el.getAttribute('data-va-nudge'))); return; }
    if ((el = t.closest('[data-va-action]'))) { vaHandleAction(el.getAttribute('data-va-action'), el); return; }
    if ((el = t.closest('[data-player]'))) { selectPlayer(el.getAttribute('data-player')); return; }
    if ((el = t.closest('[data-action]'))) { selectAction(el.getAttribute('data-action')); return; }
    if ((el = t.closest('[data-grade]'))) { selectGrade(el.getAttribute('data-grade')); return; }
    if ((el = t.closest('[data-outcome]'))) { selectOutcome(el.getAttribute('data-outcome')); return; }
    if ((el = t.closest('[data-del-set]'))) { removeSet(parseInt(el.getAttribute('data-del-set'), 10)); return; }
    if ((el = t.closest('[data-set]'))) { switchSet(parseInt(el.getAttribute('data-set'), 10)); return; }
    if (t.closest('#analysis-add-set')) { addSet(); return; }
    if (t.closest('#analysis-mark')) { markToggle(); return; }
    if (t.closest('#replay-start')) { startReplay(); return; }
    if (t.closest('#replay-prev')) { prevRally(); return; }
    if (t.closest('#replay-next')) { nextRally(); return; }
    if (t.closest('#analysis-undo')) { undoToken(); return; }
    if (t.closest('#analysis-send')) { sendRally(); return; }
    if (t.closest('[data-rally-toggle]')) { toggleRallies(); return; }
    if ((el = t.closest('[data-edit]'))) { editRally(parseInt(el.getAttribute('data-edit'), 10)); return; }
    if ((el = t.closest('[data-del]'))) { deleteRally(parseInt(el.getAttribute('data-del'), 10)); return; }
  }

  function onAnalysisKey(e) {
    if (currentScreen() !== 'analysis' || !analysis) return;
    if (trTimingPromptOpen && !touchReviewMode && e.target &&
        (e.target.id === 'tr-timing-offset' || e.target.id === 'tr-timing-fps')) {
      if (e.key === 'Enter') { trConfirmTiming(); e.preventDefault(); return; }
      if (e.key === 'Escape') {
        trTimingPromptOpen = false;
        trTimingError = '';
        renderTouchReviewPanel();
        e.preventDefault();
        return;
      }
      return;
    }
    var tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var k = e.key;
    if (touchReviewMode) {
      var low = k.length === 1 ? k.toLowerCase() : k;
      if (low === 'j') { trMarkOwn(); e.preventDefault(); return; }
      if (low === 'k') { trMarkList('rival'); e.preventDefault(); return; }
      if (low === 'h') { trMarkList('own_extra'); e.preventDefault(); return; }
      if (low === 'n') { trSkipOwn('not_visible'); e.preventDefault(); return; }
      if (k === 'Backspace') { trUndo(); e.preventDefault(); return; }
      if (k === ' ') { videoController.togglePlay(); e.preventDefault(); return; }
      if (k === ',' && videoActive()) { videoController.stepFrames(-1, getSetFps(currentSet())); e.preventDefault(); return; }
      if (k === '.' && videoActive()) { videoController.stepFrames(1, getSetFps(currentSet())); e.preventDefault(); return; }
      if (k === '[') { trJumpProposal(-1); e.preventDefault(); return; }
      if (k === ']') { trJumpProposal(1); e.preventDefault(); return; }
      if (low === 'y') { trAcceptProposal(); e.preventDefault(); return; }
      if (low === 'u') { trRejectProposal(); e.preventDefault(); return; }
      if (k === 'Escape') {
        trSelected = null;
        trSelectedProposal = null;
        trCompleteConfirm = false;
        trError = '';
        trNotice = '';
        renderTouchReviewPanel();
        e.preventDefault();
        return;
      }
      if (k === 'Enter') {
        if (tag === 'button' || tag === 'a' ||
            (e.target && e.target.closest && e.target.closest('button, a, [role="button"]'))) {
          return;
        }
        trCompleteAndNext();
        e.preventDefault();
        return;
      }
      return;   // exclusive mode: ignore all grading keys
    }
    if (k.length === 1 && k >= '0' && k <= '9') { playerDigit(k); e.preventDefault(); return; }
    if (k.length === 1 && 'SREADB'.indexOf(k.toUpperCase()) !== -1) { selectAction(k.toUpperCase()); e.preventDefault(); return; }
    if (k === '#' || k === '+' || k === '!' || k === '-') { selectGrade(k); e.preventDefault(); return; }
    if (k === 'Enter') {
      if (tag === 'button' || tag === 'a' ||
          (e.target && e.target.closest && e.target.closest('button, a, [role="button"]'))) {
        return;
      }
      sendRally();
      e.preventDefault();
      return;
    }
    if (k === 'Escape' && landingPickMode) {
      landingPickMode = false;
      renderVideoOverlay();
      renderLandingPanel();
      e.preventDefault();
      return;
    }
    if (k === ',' && videoActive()) {
      videoController.stepFrames(-1, getSetFps(currentSet()));
      e.preventDefault();
      return;
    }
    if (k === '.' && videoActive()) {
      videoController.stepFrames(1, getSetFps(currentSet()));
      e.preventDefault();
      return;
    }
    if (k === 'Backspace') { undoToken(); e.preventDefault(); return; }
  }

  // ---------------------------------------------------------------
  // Setup form <-> draft
  // ---------------------------------------------------------------
  function renderSets() {
    var host = byId('setup-sets');
    if (!host) return;
    host.innerHTML = '';
    draft.sets.forEach(function (s, i) {
      var no = i + 1;
      var row = document.createElement('div');
      row.className = 'lg-set';
      row.dataset.index = String(i);
      row.innerHTML =
        '<div class="lg-set__head">' +
          '<span class="lg-set__title">Set ' + no + '</span>' +
          '<button type="button" class="lg-set__remove" aria-label="Quitar set ' + no + '">✕</button>' +
        '</div>' +
        '<div class="lg-field-row">' +
          '<div class="lg-field">' +
            '<span class="lg-field__label">Marcador (opcional)</span>' +
            '<div class="lg-score">' +
              '<input type="number" class="lg-set__score-v" min="0" inputmode="numeric" placeholder="25" aria-label="Puntos a favor set ' + no + '">' +
              '<span class="lg-score__sep" aria-hidden="true">–</span>' +
              '<input type="number" class="lg-set__score-r" min="0" inputmode="numeric" placeholder="20" aria-label="Puntos del rival set ' + no + '">' +
            '</div>' +
          '</div>' +
          '<div class="lg-field">' +
            '<span class="lg-field__label">Marcador inicial (opcional)</span>' +
            '<div class="lg-score">' +
              '<input type="number" class="lg-set__start-v" data-start-score="v" min="0" inputmode="numeric" placeholder="0" aria-label="Puntos iniciales a favor set ' + no + '">' +
              '<span class="lg-score__sep" aria-hidden="true">–</span>' +
              '<input type="number" class="lg-set__start-r" data-start-score="r" min="0" inputmode="numeric" placeholder="0" aria-label="Puntos iniciales del rival set ' + no + '">' +
            '</div>' +
            '<p class="lg-error lg-set__start-error" role="alert"></p>' +
          '</div>' +
          '<div class="lg-field lg-field--grow">' +
            '<label>Video YouTube (opcional)</label>' +
            '<input type="url" class="lg-set__video" placeholder="https://youtu.be/…" aria-label="Video set ' + no + '">' +
            '<p class="lg-error lg-set__video-error" role="alert"></p>' +
          '</div>' +
        '</div>';
      row.querySelector('.lg-set__score-v').value = s.v || '';
      row.querySelector('.lg-set__score-r').value = s.r || '';
      row.querySelector('.lg-set__start-v').value = s.sv || '';
      row.querySelector('.lg-set__start-r').value = s.sr || '';
      row.querySelector('.lg-set__video').value = s.video || '';
      host.appendChild(row);
    });
  }

  function updateManualVisibility(key) {
    var box = byId('setup-manual');
    if (box) box.hidden = (key !== MANUAL_KEY);
  }

  function draftToForm() {
    normalizeDraft(draft);
    var sel = byId('setup-dataset');
    if (sel) {
      sel.value = draft.datasetKey || '';
      if (sel.value !== (draft.datasetKey || '')) {   // option missing (stale key)
        sel.value = '';
        draft.datasetKey = '';
      }
    }
    byId('setup-opponent').value = draft.opponent || '';
    byId('setup-order').value = draft.order || '';
    byId('setup-date').value = draft.date || '';
    updateManualVisibility(draft.datasetKey);
    renderSets();
    renderSetupPendingBanner();
    refresh();
  }

  function formToDraft() {
    draft.datasetKey = byId('setup-dataset').value;
    draft.opponent = byId('setup-opponent').value;
    draft.order = byId('setup-order').value;
    draft.date = byId('setup-date').value;
    draft.sets = [];
    var rows = document.querySelectorAll('#setup-sets .lg-set');
    for (var i = 0; i < rows.length; i++) {
      draft.sets.push({
        v: rows[i].querySelector('.lg-set__score-v').value,
        r: rows[i].querySelector('.lg-set__score-r').value,
        sv: rows[i].querySelector('.lg-set__start-v').value,
        sr: rows[i].querySelector('.lg-set__start-r').value,
        video: rows[i].querySelector('.lg-set__video').value
      });
    }
    draft.updatedAt = Date.now();
  }

  // ---------------------------------------------------------------
  // Refresh (validate + reflect in UI + persist)
  // ---------------------------------------------------------------
  function renderChips(roster) {
    var host = byId('setup-roster-preview');
    if (!host) return;
    var nums = roster ? Object.keys(roster).sort(function (a, b) { return (+a) - (+b); }) : [];
    if (!nums.length) {
      host.innerHTML = '<span class="lg-chips__empty">Selecciona un equipo para cargar el roster.</span>';
      return;
    }
    host.innerHTML = nums.map(function (n) {
      var info = roster[n] || {};
      var label = info.name ? (n + ' · ' + info.name) : n;
      return '<span class="lg-chip" title="' + esc(info.position || '') + '">' + esc(label) + '</span>';
    }).join('');
  }

  function applySetErrors(setsResult) {
    var rows = document.querySelectorAll('#setup-sets .lg-set');
    for (var i = 0; i < rows.length; i++) {
      var el = rows[i].querySelector('.lg-set__video-error');
      var msg = setsResult.rows[i] ? setsResult.rows[i].videoError : '';
      el.textContent = msg || '';
      el.style.display = msg ? 'block' : 'none';
      var initial = rows[i].querySelector('.lg-set__start-error');
      var startError = setsResult.rows[i] ? setsResult.rows[i].startError : '';
      initial.textContent = startError || '';
      initial.style.display = startError ? 'block' : 'none';
    }
  }

  function markSteps(v) {
    var states = [v.team.ok, v.team.ok && v.match.ok, v.sets.ok];
    var steps = document.querySelectorAll('#screen-setup .lg-step');
    var activeSet = false;
    for (var i = 0; i < steps.length; i++) {
      steps[i].classList.toggle('lg-step--done', !!states[i]);
      var isActive = !states[i] && !activeSet;
      steps[i].classList.toggle('lg-step--active', isActive);
      if (isActive) activeSet = true;
    }
  }

  function refresh() {
    formToDraft();
    var v = computeValidity(draft);

    renderChips(v.team.ok ? v.team.roster : null);
    setError('setup-step1-error', v.team.ok ? '' : v.team.error);

    if (v.team.ok && v.match.ok) {
      byId('setup-filename').textContent = v.match.filename;
      byId('setup-preview-title').textContent = v.match.title;
    } else {
      byId('setup-filename').textContent = '—';
      byId('setup-preview-title').textContent = '—';
    }
    setError('setup-step2-error', v.team.ok ? (v.match.ok ? '' : v.match.error) : '');

    applySetErrors(v.sets);
    setError('setup-step3-error', v.sets.ok ? '' : v.sets.errors.join(' '));

    markSteps(v);
    byId('setup-start').disabled = !v.ok;

    saveDraftSoon();
  }

  // ---------------------------------------------------------------
  // Home drafts list (resume support)
  // ---------------------------------------------------------------
  function emptyDraftRow() {
    return '<li class="lg-draft lg-draft--empty"><div class="lg-draft__info">' +
      '<span class="lg-draft__name">Sin borradores</span>' +
      '<span class="lg-draft__meta">Los registros guardados aparecerán aquí.</span>' +
      '</div></li>';
  }

  function draftRowHtml(d) {
    var t = resolveTeam(d);
    var teamName = t.ok ? t.team : 'Equipo';
    var opp = (d.opponent || '').trim();
    var name = teamName + ' vs ' + (opp || '¿Rival?');
    var nSets = (d.sets || []).length;
    var when = d.updatedAt ? new Date(d.updatedAt).toLocaleDateString('es-MX') : '';
    return '<li class="lg-draft" data-draft-id="' + esc(d.id) + '">' +
      '<div class="lg-draft__info">' +
        '<span class="lg-draft__name">' + esc(name) + '</span>' +
        '<span class="lg-draft__meta">' + nSets + ' set(s) · ' + esc(when) + '</span>' +
      '</div>' +
      '<div class="lg-draft__actions">' +
        '<button type="button" class="lg-draft__open" data-draft-id="' + esc(d.id) + '">Abrir</button>' +
        '<button type="button" class="lg-draft__del" data-draft-id="' + esc(d.id) + '" aria-label="Eliminar borrador">🗑</button>' +
      '</div>' +
    '</li>';
  }

  function renderDrafts() {
    var host = byId('lg-drafts');
    if (!host) return;
    dbGetAll().then(function (list) {
      if (!list || !list.length) { host.innerHTML = emptyDraftRow(); return; }
      list.sort(function (a, b) { return (b.updatedAt || 0) - (a.updatedAt || 0); });
      host.innerHTML = list.map(draftRowHtml).join('');
    }).catch(function () { host.innerHTML = emptyDraftRow(); });
  }

  function openDraft(id) {
    dbGetAll().then(function (list) {
      var found = (list || []).filter(function (d) { return d.id === id; })[0];
      if (!found) return;
      draft = normalizeDraft(found);
      session = draft.session || null;
      analysis = draft.analysis || null;
      loadPendingImportsFromDraft(draft);
      draftToForm();
      window.location.hash = '#setup';
    }).catch(noop);
  }

  function deleteDraft(id) {
    dbDelete(id).then(function () {
      if (draft && draft.id === id) {
        revokeAllLocalVideos();
        draft = newDraft();
        session = null;
        analysis = null;
        draftToForm();
      }
      renderDrafts();
    }).catch(noop);
  }

  // ---------------------------------------------------------------
  // Event wiring
  // ---------------------------------------------------------------
  function onDatasetPicked() {
    var key = byId('setup-dataset').value;
    updateManualVisibility(key);
  }

  function wire() {
    var setupScreen = byId('screen-setup');
    if (setupScreen) {
      var onChange = function (e) {
        if (e.target && e.target.id === 'setup-dataset') onDatasetPicked();
        pendingImportMismatch = false;
        renderSetupPendingBanner();
        refresh();
      };
      setupScreen.addEventListener('input', onChange);
      setupScreen.addEventListener('change', onChange);
    }

    var pendingBanner = byId('setup-pending-import');
    if (pendingBanner) {
      pendingBanner.addEventListener('click', function (e) {
        var clrBtn = e.target.closest ? e.target.closest('[data-pending-clear-kind]') : null;
        if (clrBtn) {
          var ck = clrBtn.getAttribute('data-pending-clear-kind');
          if (ck === 'log' || ck === 'suggestions' || ck === 'touch-review' || ck === 'touch-prefill') {
            pendingImports[ck] = null;
            pendingImportMismatch = false;
            pendingImportNotice = '';
            syncPendingImportsToDraft();
            saveDraftNow();
            renderSetupPendingBanner();
          }
          return;
        }
        var btn = e.target.closest ? e.target.closest('[data-pending-action]') : null;
        if (!btn) return;
        var act = btn.getAttribute('data-pending-action');
        if (act === 'clear') {
          pendingImports = emptyPendingImports();
          pendingImportMismatch = false;
          pendingImportNotice = '';
          syncPendingImportsToDraft();
          saveDraftNow();
          renderSetupPendingBanner();
        } else if (act === 'apply-force') {
          completeSetup('apply-force');
        } else if (act === 'discard-continue') {
          completeSetup('discard-continue');
        }
      });
    }

    var addBtn = byId('setup-add-set');
    if (addBtn) {
      addBtn.addEventListener('click', function () {
        formToDraft();
        draft.sets.push(emptySet());
        renderSets();
        refresh();
      });
    }

    var setsHost = byId('setup-sets');
    if (setsHost) {
      setsHost.addEventListener('click', function (e) {
        var btn = e.target.closest ? e.target.closest('.lg-set__remove') : null;
        if (!btn) return;
        formToDraft();
        var idx = parseInt(btn.closest('.lg-set').dataset.index, 10);
        if (!isNaN(idx)) draft.sets.splice(idx, 1);
        renderSets();
        refresh();
      });
    }

    var resetBtn = byId('setup-reset');
    if (resetBtn) {
      resetBtn.addEventListener('click', function () {
        revokeAllLocalVideos();
        draft = newDraft();
        session = null;
        analysis = null;
        pendingImports = emptyPendingImports();
        pendingImportMismatch = false;
        pendingImportNotice = '';
        trAutoEnterSetIdx = null;
        draftToForm();
        saveDraftNow();
      });
    }

    function completeSetup(pendingMode) {
      formToDraft();
      var v = computeValidity(draft);
      if (!v.ok) { refresh(); return; }
      var nextSession = buildSession(draft, v);
      var queued = pendingImportList();
      if (queued.length && !pendingMode) {
        var cfgNorm = normalizeMatchStem(stripPendingStem(nextSession.filename || ''));
        var cfgDs = (nextSession.team_slug && nextSession.tournament_slug)
          ? (nextSession.team_slug + '/' + nextSession.tournament_slug) : '';
        var logMismatch = '';
        var jsonMismatches = [];
        queued.forEach(function (it) {
          var itemNorm = normalizeMatchStem(it.matchStem);
          var stemDiff = !!(itemNorm && cfgNorm && itemNorm !== cfgNorm);
          var dsDiff = !!(it.dataset && cfgDs && it.dataset !== cfgDs);
          if (stemDiff || dsDiff) {
            if (it.kind === 'log') logMismatch = it.filename;
            else jsonMismatches.push(it.filename);
          }
        });
        if (logMismatch || jsonMismatches.length) {
          pendingImportMismatch = {
            logMismatch: logMismatch,
            jsonMismatches: jsonMismatches,
            cfgLabel: stripPendingStem(nextSession.filename || '')
          };
          renderSetupPendingBanner();
          return;
        }
      }
      session = nextSession;
      window.RegistroSession = session;    // handoff for Analysis (Brief 3)
      draft.session = session;
      ensureAnalysis();
      syncAnalysisMeta(session);
      draft.analysis = analysis;
      var toApply = (pendingMode === 'discard-continue') ? [] : ['log', 'suggestions', 'touch-review', 'touch-prefill'].map(function (k) {
        return pendingImports[k];
      }).filter(Boolean);
      if (pendingMode === 'discard-continue') {
        pendingImports = emptyPendingImports();
      }
      pendingImportMismatch = false;
      pendingImportNotice = '';
      syncPendingImportsToDraft();
      saveDraftNow();
      renderDrafts();
      renderAnalysis();
      window.location.hash = '#analysis';
      toApply.forEach(function (item) {
        var ok = false;
        if (item.kind === 'log') ok = applyImportedLogText(item.text);
        else if (item.kind === 'suggestions') ok = applyImportedSuggestionsText(item.text);
        else if (item.kind === 'touch-review') ok = applyImportedTouchReviewText(item.text);
        else if (item.kind === 'touch-prefill') ok = applyImportedTouchPrefillText(item.text);
        if (ok) pendingImports[item.kind] = null;
      });
      syncPendingImportsToDraft();
      renderSetupPendingBanner();
      saveDraftNow();
    }

    var startBtn = byId('setup-start');
    if (startBtn) {
      startBtn.addEventListener('click', function () { completeSetup(null); });
    }

    var newBtn = byId('home-new');
    if (newBtn) {
      newBtn.addEventListener('click', function () {
        draft = newDraft();
        session = null;
        analysis = null;
        pendingImports = emptyPendingImports();
        pendingImportMismatch = false;
        pendingImportNotice = '';
        trAutoEnterSetIdx = null;
        draftToForm();
        saveDraftNow();
        // the anchor's href="#setup" performs the navigation
      });
    }

    var trGuide = byId('review-tr-guide');
    if (trGuide) {
      trGuide.addEventListener('click', function (e) {
        var btn = e.target.closest ? e.target.closest('button') : null;
        if (!btn) return;
        var gAct = btn.getAttribute('data-guide-action');
        if (gAct === 'import-log') {
          var logIn = byId('lg-import-file');
          if (logIn) logIn.click();
          return;
        }
        if (gAct === 'import-suggestions') {
          var sgIn = byId('lg-import-suggestions');
          if (sgIn) sgIn.click();
          return;
        }
        if (gAct === 'import-touch-prefill') {
          var pfIn = byId('lg-import-touch-prefill');
          if (pfIn) pfIn.click();
          return;
        }
        var pickIdx = btn.getAttribute('data-guide-pick-video');
        if (pickIdx != null) {
          pendingLocalVideoSetIdx = parseInt(pickIdx, 10);
          var vidIn = byId('lg-local-video-input');
          if (vidIn) vidIn.click();
          return;
        }
        var clrIdx = btn.getAttribute('data-guide-clear-video');
        if (clrIdx != null) {
          var ci = parseInt(clrIdx, 10);
          if (!isNaN(ci)) {
            revokeLocalVideo(ci);
            if (analysis && ci === analysis.currentSet) {
              touchReviewMode = false;
              trTimingPromptOpen = false;
              trTimingError = '';
              trResetTransient();
              destroyPlayer();
            }
            renderReview();
            renderAnalysis();
          }
          return;
        }
        var timIdx = btn.getAttribute('data-guide-timing');
        if (timIdx != null) {
          var ti = parseInt(timIdx, 10);
          if (analysis && !isNaN(ti) && ti >= 0 && ti < analysis.sets.length) {
            if (analysis.currentSet !== ti) switchSet(ti);
            trTimingPromptOpen = true;
            trTimingError = '';
            window.location.hash = '#analysis';
            render();
            renderTouchReviewPanel();
          }
          return;
        }
        var startIdx = btn.getAttribute('data-guide-start-tr');
        if (startIdx != null) {
          var si = parseInt(startIdx, 10);
          if (analysis && !isNaN(si) && si >= 0 && si < analysis.sets.length) {
            if (analysis.currentSet !== si) switchSet(si);
            trAutoEnterSetIdx = si;
            window.location.hash = '#analysis';
            render();
            if (canEnterTouchReview()) {
              trAutoEnterSetIdx = null;
              enterTouchReviewMode();
            } else {
              renderAnalysis();
            }
          }
        }
      });
    }

    // Analysis screen: one delegated click handler + change handler + keyboard accelerators.
    var analysisScreen = byId('screen-analysis');
    if (analysisScreen) {
      analysisScreen.addEventListener('click', onAnalysisClick);
      analysisScreen.addEventListener('change', onAnalysisChange);
    }
    document.addEventListener('keydown', onAnalysisKey);

    // Review export + Import (Home / Review share one hidden file input).
    var exportBtn = byId('review-export');
    if (exportBtn) exportBtn.addEventListener('click', downloadLog);
    var exportTouchesBtn = byId('review-export-touches');
    if (exportTouchesBtn) exportTouchesBtn.addEventListener('click', exportTouchesFile);
    var exportFeedbackBtn = byId('review-export-feedback');
    if (exportFeedbackBtn) exportFeedbackBtn.addEventListener('click', exportFeedbackFile);
    var exportLandingsBtn = byId('review-export-landings');
    if (exportLandingsBtn) exportLandingsBtn.addEventListener('click', exportLandingsFile);
    var exportTrBtn = byId('review-export-touch-review');
    if (exportTrBtn) exportTrBtn.addEventListener('click', exportTouchReviewFile);
    var importTrIn = byId('lg-import-touch-review');
    var importTrBtn = byId('review-import-touch-review');
    if (importTrBtn) {
      importTrBtn.addEventListener('click', function () { if (importTrIn) importTrIn.click(); });
    }
    if (importTrIn) {
      importTrIn.addEventListener('change', function () {
        var trf = importTrIn.files && importTrIn.files[0];
        importTrIn.value = '';
        handleImportTouchReview(trf);
      });
    }
    var importPfIn = byId('lg-import-touch-prefill');
    var importPfBtn = byId('review-import-touch-prefill');
    if (importPfBtn) {
      importPfBtn.addEventListener('click', function () { if (importPfIn) importPfIn.click(); });
    }
    if (importPfIn) {
      importPfIn.addEventListener('change', function () {
        var pff = importPfIn.files && importPfIn.files[0];
        importPfIn.value = '';
        handleImportTouchPrefill(pff);
      });
    }
    var localVideoIn = byId('lg-local-video-input');
    if (localVideoIn) {
      localVideoIn.addEventListener('change', function () {
        var vf = localVideoIn.files && localVideoIn.files[0];
        var targetIdx = pendingLocalVideoSetIdx;
        pendingLocalVideoSetIdx = null;
        localVideoIn.value = '';
        handleLocalVideoFile(vf, targetIdx);
      });
    }
    var importFile = byId('lg-import-file');
    function pickImport() { if (importFile) importFile.click(); }
    var homeImport = byId('home-import');
    if (homeImport) homeImport.addEventListener('click', pickImport);
    var reviewImport = byId('review-import');
    if (reviewImport) reviewImport.addEventListener('click', pickImport);
    if (importFile) {
      importFile.addEventListener('change', function () {
        var f = importFile.files && importFile.files[0];
        importFile.value = '';
        handleImportFile(f);
      });
    }
    var importSug = byId('lg-import-suggestions');
    var reviewImportSug = byId('review-import-suggestions');
    if (reviewImportSug) {
      reviewImportSug.addEventListener('click', function () { if (importSug) importSug.click(); });
    }
    if (importSug) {
      importSug.addEventListener('change', function () {
        var f = importSug.files && importSug.files[0];
        importSug.value = '';
        handleImportSuggestions(f);
      });
    }

    var drafts = byId('lg-drafts');
    if (drafts) {
      drafts.addEventListener('click', function (e) {
        var open = e.target.closest ? e.target.closest('.lg-draft__open') : null;
        var del = e.target.closest ? e.target.closest('.lg-draft__del') : null;
        if (open) { openDraft(open.dataset.draftId); }
        else if (del) { deleteDraft(del.dataset.draftId); }
      });
    }
  }

  // ---------------------------------------------------------------
  // Init
  // ---------------------------------------------------------------
  function init() {
    render();
    if (navigator.storage && navigator.storage.persist) {
      navigator.storage.persist().catch(noop);
    }
    wire();
    loadDatasets().catch(noop).then(function () {
      return dbGetAll().catch(function () { return []; });
    }).then(function (list) {
      if (list && list.length) {
        list.sort(function (a, b) { return (b.updatedAt || 0) - (a.updatedAt || 0); });
        draft = normalizeDraft(list[0]);
        session = draft.session || null;
        analysis = draft.analysis || null;
        loadPendingImportsFromDraft(draft);
      } else {
        draft = newDraft();
      }
      draftToForm();
      renderDrafts();
    });
  }

  window.addEventListener('hashchange', render);
  window.addEventListener('beforeunload', revokeAllLocalVideos);
  window.addEventListener('DOMContentLoaded', init);
})();
