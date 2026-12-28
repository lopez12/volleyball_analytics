"""Volleyball Analytics - HTML rendering engine.

Contains all HTML card builders and page renderers.
No knowledge of SQLite or file I/O.
"""

import json
import math
import re
import statistics
from html import escape as _html_escape

from analytics import (
    ACTIONS,
    FULL_NAMES,
    GRADES,
    POSITION_LABELS,
    calculate_action_stats,
    calculate_efficiency,
    calculate_phase_stats,
    calculate_player_rating,
    calculate_point_stats,
    calculate_rating,
)

# ---------------------------------------------------------------------------
# Collapsible section helper
# ---------------------------------------------------------------------------

_COLLAPSIBLE_JS = """<script>
function toggleSection(el) {
  el.classList.toggle('collapsed');
  var content = el.nextElementSibling;
  content.classList.toggle('collapsed');
}
</script>"""


_CHART_INTERACTION_JS = """<script>
(function () {
  var charts = [];
  var selected = null;
  var touchStart = null;

  function chartForTarget(target) {
    return charts.find(function (chart) {
      return chart.canvas === target || chart.canvas.contains(target);
    }) || null;
  }
  function clearChart(chart) {
    if (!chart || chart.destroyed) return;
    chart.setActiveElements([]);
    if (chart.tooltip) chart.tooltip.setActiveElements([], {x: 0, y: 0});
    chart.update('none');
  }
  function dismiss() {
    if (!selected) return;
    clearChart(selected.chart);
    selected = null;
  }
  function activeAt(chart, index) {
    return chart.data.datasets.reduce(function (active, dataset, datasetIndex) {
      if (chart.isDatasetVisible(datasetIndex) &&
          dataset.data[index] !== null && dataset.data[index] !== undefined) {
        active.push({datasetIndex: datasetIndex, index: index});
      }
      return active;
    }, []);
  }
  function selectPoint(chart, event) {
    var hits = chart.getElementsAtEventForMode(
      event, 'nearest', {intersect: true}, false
    );
    if (!hits.length) {
      dismiss();
      return;
    }
    var index = hits[0].index;
    if (selected && selected.chart === chart && selected.index === index) {
      dismiss();
      return;
    }
    dismiss();
    var active = activeAt(chart, index);
    var point = chart.getDatasetMeta(hits[0].datasetIndex).data[index];
    var position = point.getCenterPoint();
    chart.setActiveElements(active);
    if (chart.tooltip) chart.tooltip.setActiveElements(active, position);
    chart.update('none');
    selected = {chart: chart, index: index};
  }
  window.registerSeasonChart = function (chart) {
    if (!chart || !chart.canvas) return chart;
    charts.push(chart);
    chart.canvas.addEventListener('pointerleave', function (event) {
      if (event.pointerType === 'mouse') {
        if (selected && selected.chart === chart) dismiss();
      }
    });
    return chart;
  };
  document.addEventListener('pointerdown', function (event) {
    if (event.pointerType === 'touch') {
      touchStart = {
        chart: chartForTarget(event.target),
        x: event.clientX,
        y: event.clientY,
        id: event.pointerId
      };
    }
  }, {passive: true});
  document.addEventListener('pointerup', function (event) {
    if (!touchStart || event.pointerType !== 'touch' || touchStart.id !== event.pointerId) return;
    var start = touchStart;
    touchStart = null;
    if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > 10) {
      dismiss();
      return;
    }
    var chart = start.chart;
    if (!chart || chartForTarget(event.target) !== chart) {
      dismiss();
      return;
    }
    selectPoint(chart, event);
  }, {passive: true});
  document.addEventListener('pointermove', function (event) {
    if (!touchStart || event.pointerType !== 'touch' || touchStart.id !== event.pointerId) return;
    if (Math.hypot(event.clientX - touchStart.x, event.clientY - touchStart.y) > 10) {
      touchStart = null;
      dismiss();
    }
  }, {passive: true});
  document.addEventListener('touchmove', function () {
    touchStart = null;
    dismiss();
  }, {passive: true});
  document.addEventListener('pointercancel', function () {
    touchStart = null;
    dismiss();
  }, {passive: true});
  document.addEventListener('touchcancel', function () {
    touchStart = null;
    dismiss();
  }, {passive: true});
  document.addEventListener('scroll', dismiss, true);
  document.addEventListener('wheel', dismiss, {passive: true});
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') dismiss();
  });
  function refreshChartTheme(chart) {
    var style = getComputedStyle(document.documentElement);
    chart.data.datasets.forEach(function (dataset) {
      if (dataset._themeToken) {
        dataset.borderColor = style.getPropertyValue(dataset._themeToken).trim();
        dataset.pointBackgroundColor = dataset.borderColor;
      }
    });
    if (chart._themeLegendToken && chart.options.plugins.legend) {
      chart.options.plugins.legend.labels.color =
        style.getPropertyValue(chart._themeLegendToken).trim();
    }
    chart.update('none');
  }
  var themeObserver = new MutationObserver(function () {
    charts.forEach(refreshChartTheme);
  });
  themeObserver.observe(document.documentElement, {
    attributes: true, attributeFilter: ['data-theme']
  });
  var systemTheme = window.matchMedia('(prefers-color-scheme: dark)');
  if (systemTheme.addEventListener) {
    systemTheme.addEventListener('change', function () {
      themeObserver.takeRecords();
      charts.forEach(refreshChartTheme);
    });
  }
})();
</script>"""


# Inline <head> script: applies a stored theme choice before first paint so the
# page never flashes the wrong colors. Absence of the key leaves the OS
# prefers-color-scheme in charge (handled entirely in CSS).
_THEME_BOOT = """<script>
(function () {
  try {
    var t = localStorage.getItem('va-theme');
    if (t === 'light' || t === 'dark') {
      document.documentElement.setAttribute('data-theme', t);
    }
  } catch (e) {}
})();
</script>"""


# Fixed-position light/dark toggle injected right after <body>. The inline
# script runs synchronously next to the button so its icon matches the effective
# theme without a flash.
_THEME_TOGGLE = """<button type="button" class="theme-toggle" id="themeToggle" aria-label="Cambiar tema" title="Cambiar tema">🌙</button>
<script>
(function () {
  var btn = document.getElementById('themeToggle');
  if (!btn) return;
  function effective() {
    var t = null;
    try { t = localStorage.getItem('va-theme'); } catch (e) {}
    if (t === 'light' || t === 'dark') return t;
    return (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
  }
  function paintIcon() { btn.textContent = effective() === 'dark' ? '☀️' : '🌙'; }
  paintIcon();
  btn.addEventListener('click', function () {
    var next = effective() === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('va-theme', next); } catch (e) {}
    document.documentElement.setAttribute('data-theme', next);
    paintIcon();
  });
})();
</script>"""


# ---------------------------------------------------------------------------
# Shared layout helpers
# ---------------------------------------------------------------------------


def _format_iso_date(iso):
    """Return 'DD/MM/YYYY' for an ISO 'YYYY-MM-DD' string, or '' when falsy/invalid."""
    if not iso:
        return ''
    parts = str(iso).split('-')
    if len(parts) != 3:
        return ''
    y, m, d = parts
    return f'{d}/{m}/{y}'


def _date_span(isos):
    """Return a display span from ISO dates, or '' when none are present.

    A single distinct date renders as 'DD/MM/YYYY'; a range renders as
    'DD/MM/YYYY – DD/MM/YYYY' (earliest to latest).
    """
    valid = sorted(x for x in isos if x)
    if not valid:
        return ''
    lo, hi = _format_iso_date(valid[0]), _format_iso_date(valid[-1])
    return lo if lo == hi else f'{lo} – {hi}'


def _json_for_script(value):
    """Serialize JSON so data cannot terminate or alter an inline script element."""
    payload = json.dumps(value, ensure_ascii=False)
    for char, replacement in (
        ('&', '\\u0026'),
        ('<', '\\u003c'),
        ('>', '\\u003e'),
        ('\u2028', '\\u2028'),
        ('\u2029', '\\u2029'),
    ):
        payload = payload.replace(char, replacement)
    return payload


def _back_link(href='index.html', label='\u2190 Inicio', title=None):
    """Return a top-of-page back-link div, optionally with an accessible title."""
    title_attr = f' title="{_html_escape(title, quote=True)}"' if title else ''
    return (
        f'<div style="margin-bottom:12px;">'
        f'<a href="{href}"{title_attr} style="color:var(--primary);text-decoration:none;'
        f'font-weight:600;font-size:0.88rem;">{label}</a>'
        f'</div>'
    )


def _back_nav(href='index.html', label='← Inicio'):
    """Return a prominent centered bottom navigation button."""
    return (
        f'<div style="margin-top:24px;text-align:center;">'
        f'<a href="{href}" style="display:inline-block;padding:10px 22px;'
        f'background:var(--primary);color:white;border-radius:8px;'
        f'text-decoration:none;font-weight:600;">{label}</a>'
        f'</div>'
    )


# Shared scoring metric descriptions used in match cards and team season trend.
_SCORING_DESCRIPTIONS = {
    'bp': '% Puntos ganados con posesión (saque propio).',
    'so': '% Puntos ganados recibiendo (saque rival).',
}


def _section(title, content_html, collapsed=False):
    """Wrap a section title and its content in a collapsible container."""
    t_cls = 'section-title collapsed' if collapsed else 'section-title'
    c_cls = 'section-content collapsed' if collapsed else 'section-content'
    return (
        f'<h3 class="{t_cls}" onclick="toggleSection(this)">'
        f'<span class="section-title-text">{title}</span>'
        f'<span class="chevron">▾</span>'
        f'</h3>'
        f'<div class="{c_cls}">{content_html}</div>'
    )


# Actions that are less relevant per position and should start collapsed
_POSITION_COLLAPSED_ACTIONS = {
    'L': {'S', 'A', 'B', 'E'},  # Libero: Reception + Defense are primary
    'MB': {'D', 'E'},  # Middle Blocker: Attack + Block + Serve + Reception
    'OH': {'B', 'E'},  # Outside Hitter: Attack + Reception primary
    'OPP': {'B'},  # Opposite: Defensive/all-around + Attack
    'S': {'A', 'R', 'B'},  # Setter: Set is primary; no blocking
    'U': set(),  # Universal: nothing collapsed
}


def _action_efficiency_charts(
    match_stats, chart_labels_json, canvas_prefix, collapsed_actions=None
):
    """Build collapsible complementary positive/regular-error touch charts.

    Args:
        match_stats (list[dict]): Per-match stat rows (player or team).
        chart_labels_json (str): JSON-encoded list of match label strings.
        canvas_prefix (str): Prefix for canvas element IDs (e.g. 'chart-action' or 'chart-team-action').
        collapsed_actions (set | None): Action codes whose section starts collapsed. Defaults to none.

    Returns:
        str: HTML string with one collapsible section per action.
    """
    if collapsed_actions is None:
        collapsed_actions = set()
    season_actions = calculate_action_stats(aggregate_season_data(match_stats))
    charts_html = ''
    for action in ACTIONS:
        a_lower = action.lower()
        season_total = sum(m[f'{a_lower}_tot'] for m in match_stats)
        if season_total < 5:
            continue
        positive_pcts = []
        other_pcts = []
        positive_counts = []
        other_counts = []
        totals = []
        for m in match_stats:
            tot = m[f'{a_lower}_tot']
            good = m[f'{a_lower}_good']
            positive_pct = round(100 * good / tot) if tot > 0 else None
            positive_pcts.append(positive_pct)
            other_pcts.append(100 - positive_pct if positive_pct is not None else None)
            positive_counts.append(good if tot > 0 else None)
            other_counts.append(tot - good if tot > 0 else None)
            totals.append(tot if tot > 0 else None)
        positive_json = _json_for_script(positive_pcts)
        other_json = _json_for_script(other_pcts)
        positive_counts_json = _json_for_script(positive_counts)
        other_counts_json = _json_for_script(other_counts)
        totals_json = _json_for_script(totals)
        action_name = FULL_NAMES[action]
        canvas_id = f'{canvas_prefix}-{a_lower}'
        chart_html = f'''
    <div class="stat-card" style="margin-top:8px;">
      <div class="card-body"><canvas id="{canvas_id}" height="200"></canvas></div>
    </div>
    <script>
    (function() {{
      const labels = {chart_labels_json};
      const positiveCounts = {positive_counts_json};
      const otherCounts = {other_counts_json};
      const totals = {totals_json};
      const positiveColor = getComputedStyle(document.documentElement).getPropertyValue('--success').trim();
      const otherColor = getComputedStyle(document.documentElement).getPropertyValue('--danger').trim();
      const chart = new Chart(document.getElementById('{canvas_id}'), {{
        type: 'line',
        data: {{
          labels: labels,
          datasets: [
            {{ label: 'Positivas (#/+)', data: {positive_json}, borderColor: positiveColor, pointBackgroundColor: positiveColor, pointStyle: 'circle', borderWidth: 2, fill: false, tension: 0.3, cubicInterpolationMode: 'monotone', spanGaps: false, _themeToken: '--success' }},
            {{ label: 'Regulares y errores (!/-)', data: {other_json}, borderColor: otherColor, pointBackgroundColor: otherColor, pointStyle: 'rectRot', borderDash: [6, 3], borderWidth: 2, fill: false, tension: 0.3, cubicInterpolationMode: 'monotone', spanGaps: false, _themeToken: '--danger' }}
          ]
        }},
        options: {{
          responsive: true,
          interaction: {{ mode: 'index', intersect: false }},
          scales: {{ y: {{ min: 0, max: 100, ticks: {{ callback: v => v + '%' }} }} }},
          plugins: {{
            legend: {{ display: true, position: 'bottom', labels: {{
              color: getComputedStyle(document.documentElement).getPropertyValue('--text-main').trim(),
              boxWidth: 12, font: {{ size: 11 }}
            }} }},
            tooltip: {{ callbacks: {{ label: function(ctx) {{
              var value = ctx.parsed.y;
              var count = ctx.datasetIndex === 0 ? positiveCounts[ctx.dataIndex] : otherCounts[ctx.dataIndex];
              var total = totals[ctx.dataIndex];
              return ctx.dataset.label + ': ' + (value !== null
                ? value + '% (' + count + '/' + total + ')' : '—');
            }} }} }}
          }}
        }}
      }});
      chart._themeLegendToken = '--text-main';
      window.registerSeasonChart(chart);
    }})();
    </script>'''
        season_pct = round(season_actions[action]['pos_pct'] * 100)
        season_rating = season_actions[action]['rating']
        charts_html += _section(
            f'{action_name} - Toques positivos (#/+) · {season_pct}% · Nota {season_rating}',
            chart_html,
            collapsed=(action in collapsed_actions),
        )
    return charts_html


# Ordered grade symbol → DB column prefix pairs, used for cross-tab aggregation.
_GRADE_PREFIXES = (('#', 'perfect'), ('+', 'positive'), ('!', 'regular'), ('-', 'error'))


def aggregate_season_data(match_stats):
    """Aggregate per-match stat rows into a season totals dict for build_card_html.

    Args:
        match_stats (list[dict]): Per-match stat rows (player or team).

    Returns:
        dict: Keys 'total', 'grades', 'actions', 'grade_count' — compatible with build_card_html.
    """
    grades = {'#': 0, '+': 0, '!': 0, '-': 0}
    grade_count = {g: {a: 0 for a in ACTIONS} for g in GRADES}
    actions = {a: {'tot': 0, 'good': 0} for a in ACTIONS}
    total = 0
    for m in match_stats:
        total += m['total']
        grades['#'] += m['grade_perfect']
        grades['+'] += m['grade_positive']
        grades['!'] += m['grade_regular']
        grades['-'] += m['grade_error']
        for action in ACTIONS:
            a_lower = action.lower()
            actions[action]['tot'] += m[f'{a_lower}_tot']
            actions[action]['good'] += m[f'{a_lower}_good']
            for grade, prefix in _GRADE_PREFIXES:
                grade_count[grade][action] += m[f'{prefix}_{a_lower}']
    return {'total': total, 'grades': grades, 'actions': actions, 'grade_count': grade_count}


# ---------------------------------------------------------------------------
# HTML helpers
# ---------------------------------------------------------------------------


def _pct(n, total):
    """Calculate an integer percentage, guarding against division by zero.

    Args:
        n (int | float): The part value (numerator).
        total (int | float): The whole value (denominator).

    Returns:
        int: Rounded integer percentage in the range 0–100.
            Returns 0 if `total` is 0.
    """
    return round((n / total) * 100) if total > 0 else 0


def _rating_tier(rating):
    """Use the same high/mid/low cutoffs for themed and legacy rating colors."""
    if rating >= 8:
        return 'high'
    if rating >= 6:
        return 'mid'
    return 'low'


def _rating_pill(value, *, title=None, tier=None):
    """Render a numeric rating without reformatting it; leave other text unboxed."""
    text = _html_escape(str(value))
    if tier is None:
        try:
            tier = _rating_tier(float(value))
        except (TypeError, ValueError):
            return text
    tooltip = f' title="{_html_escape(title)}"' if title is not None else ''
    return f'<span class="rating-pill" data-tier="{tier}"{tooltip}>{text}</span>'


_RATING_COLORS = {'high': '#16a34a', 'mid': '#ca8a04', 'low': '#dc2626'}


def _rating_color(rating):
    """Return a CSS hex colour string that encodes the performance rating tier.

    Tiers:
        rating >= 8.0  →  '#16a34a'  (green  — high performance)
        rating >= 6.0  →  '#ca8a04'  (amber  — average performance)
        rating <  6.0  →  '#dc2626'  (red    — below-average performance)

    Args:
        rating (float): Performance rating on the 1–10 scale from calculate_rating().

    Returns:
        str: A CSS-compatible hex colour string.
    """
    return _RATING_COLORS[_rating_tier(rating)]


# ---------------------------------------------------------------------------
# Card HTML builders
# ---------------------------------------------------------------------------

# Keep the short reception label local to cards; charts use FULL_NAMES.
_CARD_ACTION_NAMES = {**FULL_NAMES, 'R': 'Recepción'}
_ACTION_FOOTNOTE_HTML = (
    '<p class="action-footnote">Recepción: recepción del saque rival. '
    'Defensa: defensa del resto de balones del rival (ataques y balones libres).</p>'
)


def build_card_html(title, data, rating, extra_class=''):
    """Build and return the full HTML string for a single player or team statistics card.

    The card is composed of four sections:
        1. Header: displays the title (e.g. '#7' or 'Equipo') and a colour-coded
           rating pill.
        2. Grade bars: four metric rows (Perfecto, Positivo, Regular, Error) showing
           each grade's share of total actions as a percentage bar.
        3. Action pills: one aligned pill per recorded action with positive count,
           positive percentage and its distinct Nota.
        4. Grade × action cross-tab table: rows are action types, columns are grades.
           The highest value in the good columns (# and +) is highlighted green;
           the highest in Regular is highlighted amber; the highest in Error is red.

    Args:
        title (str): Display label for the card header, e.g. '#7' or 'Equipo'.
        data (dict): Statistics dictionary from parse_log() or _row_to_stats().
            Must contain 'total', 'grades', 'actions', and 'grade_count'.
        rating (float): Pre-calculated performance rating from calculate_rating().
        extra_class (str, optional): Additional CSS class(es) appended to the
            card's root <div>, e.g. 'team-summary-card'. Defaults to ''.

    Returns:
        str: A self-contained HTML string for the card element.
    """
    total = data['total']
    grades = data['grades']
    grade_count = data['grade_count']

    perfect_pct = _pct(grades['#'], total)
    positive_pct = _pct(grades['+'], total)
    regular_pct = _pct(grades['!'], total)
    error_pct = _pct(grades['-'], total)

    # Aligned action pills (scoped grid modifier); the four-grade mix remains below.
    nota_title = (
        'Promedio de los grados de la acción en escala fija; se ajusta al centro '
        'cuando hay pocos intentos, excepto en bloqueo.'
    )
    action_pills = []
    for action, a in calculate_action_stats(data).items():
        if a['tot'] == 0:
            continue
        eff = a['pos_pct']
        tier = _rating_tier(a['rating'])
        pill_class = f'action-pill action-pill--{tier}'
        action_pills.append(
            f'<div class="{pill_class}" data-tier="{tier}">'
            f'<span class="action-name">{_CARD_ACTION_NAMES[action]}</span>'
            f'<span class="action-count">{a["good"]}/{a["tot"]}</span>'
            f'<span class="action-pct">{round(eff * 100)}%</span>'
            f'{_rating_pill(a["rating"], title=nota_title, tier=tier)}'
            f'</div>'
        )
    action_pills_html = (
        ''.join(action_pills)
        if action_pills
        else '<span class="action-empty">Sin acciones registradas</span>'
    )
    action_table = (
        '<div class="action-title">Acciones positivas (#/+) / Total · % · Nota</div>'
        f'<div class="action-grid action-grid--summary">{action_pills_html}</div>'
    )

    # Summary table – highlight max values per column
    max_good = max((max(grade_count['#'][a], grade_count['+'][a]) for a in ACTIONS), default=0)
    max_regular = max((grade_count['!'][a] for a in ACTIONS), default=0)
    max_bad = max((grade_count['-'][a] for a in ACTIONS), default=0)

    rows = []
    for action in ACTIONS:
        perfect = grade_count['#'][action]
        positive = grade_count['+'][action]
        regular = grade_count['!'][action]
        error = grade_count['-'][action]
        action_name = _CARD_ACTION_NAMES[action]
        pc = 'highlight-good' if perfect == max_good and max_good > 0 else ''
        posc = 'highlight-good' if positive == max_good and max_good > 0 else ''
        rc = 'highlight-regular' if regular == max_regular and max_regular > 0 else ''
        ec = 'highlight-bad' if error == max_bad and max_bad > 0 else ''
        rows.append(
            f'<tr><td>{action_name}</td>'
            f'<td class="{pc}">{perfect}</td>'
            f'<td class="{posc}">{positive}</td>'
            f'<td class="{rc}">{regular}</td>'
            f'<td class="{ec}">{error}</td></tr>'
        )
    rows_html = ''.join(rows)

    card_class = f'stat-card {extra_class}'.strip()
    return (
        f'<div class="{card_class}">'
        f'<div class="card-header">'
        f'<span class="player-number">{_html_escape(str(title))}</span>'
        f'{_rating_pill(rating)}'
        f'</div>'
        f'<div class="card-body">'
        f'<div class="metric-row"><span>Perfecto (#)</span><span style="color:var(--success);">{perfect_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{perfect_pct}%;background-color:var(--success);"></div></div>'
        f'<div class="metric-row"><span>Positivo (+)</span><span style="color:var(--primary);">{positive_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{positive_pct}%;background-color:var(--primary);"></div></div>'
        f'<div class="metric-row"><span>Regular (!)</span><span style="color:var(--warning);">{regular_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{regular_pct}%;background-color:var(--warning);"></div></div>'
        f'<div class="metric-row"><span>Error (-)</span><span style="color:var(--danger);">{error_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{error_pct}%;background-color:var(--danger);"></div></div>'
        f'<div class="action-section">'
        f'{action_table}'
        f'</div>'
        f'<div class="action-section" style="margin-top:16px;">'
        f'<div class="action-title" style="margin-bottom:8px;">Resumen por Calidad y Acción</div>'
        f'<div style="overflow-x:auto;">'
        f'<table class="summary-table">'
        f'<thead><tr><th></th><th>Perfecto</th><th>Positivo</th><th>Regular</th><th>Error</th></tr></thead>'
        f'<tbody>{rows_html}</tbody>'
        f'</table></div></div>'
        f'</div></div>'
    )


def build_phase_card_html(phase_stats):
    """Build and return the HTML string for the 'Game Phase Efficiency' summary card.

    Renders one labelled metric row and progress bar for each of the three phases
    that has at least one attempt recorded:
        - Side-Out (Pase Bueno): attacks following a quality reception (R# / R+).
        - Side-Out (Pase Regular): attacks following a poor reception (R!).
        - Transición: attacks following a defensive dig (D).

    Bar colour thresholds (kill %):
        >= 50 %  →  green  (var(--success))
        >= 35 %  →  blue   (var(--primary))
        <  35 %  →  red    (var(--danger))

    If no phase has any attempts, a fallback 'No hay secuencias suficientes' message
    is shown instead of bars.

    Args:
        phase_stats (dict): Output of calculate_phase_stats() or get_phase_stats_from_db().
            Keys: 'so_good', 'so_bad', 'trans', each mapping to
            {'attempts': int, 'kills': int}.

    Returns:
        str: A self-contained HTML string for the phase-efficiency card element.
    """
    phases = [
        ('so_good', 'Side-Out (Pase Bueno)'),
        ('so_bad', 'Side-Out (Pase Regular)'),
        ('trans', 'Transición'),
    ]
    parts = []
    for key, label in phases:
        s = phase_stats[key]
        kills = s['kills']
        attempts = s['attempts']
        if attempts == 0:
            continue
        p = _pct(kills, attempts)
        bar_color = (
            'var(--success)' if p >= 50 else ('var(--primary)' if p >= 35 else 'var(--danger)')
        )
        parts.append(
            f'<div class="metric-row" style="margin-top:12px;">'
            f'<span>{label} <span style="font-weight:normal;color:#6b7280;font-size:0.8em;">({kills}/{attempts} pts)</span></span>'
            f'<span style="color:{bar_color};">{p}%</span></div>'
            f'<div class="bar-container"><div class="bar-fill" style="width:{p}%;background-color:{bar_color};"></div></div>'
        )
    content = ''.join(parts) or (
        '<div style="padding:10px;text-align:center;color:#9ca3af;font-size:0.8rem;">'
        'No hay secuencias suficientes</div>'
    )
    return (
        '<div class="stat-card team-summary-card" style="margin-top:10px;">'
        '<div class="card-header"><span class="player-number">Eficacia por Fase de Juego</span></div>'
        '<div class="card-body">'
        '<div style="margin-bottom:15px;font-size:0.85rem;color:#4b5563;background:#f8fafc;'
        'padding:10px;border-radius:6px;border:1px solid #e2e8f0;line-height:1.4;">'
        '<strong>Side-Out:</strong> Capacidad de ganar puntos tras recibir saque.<br>'
        '<strong>Transición:</strong> Capacidad de ganar puntos tras defender un remate.'
        '</div>'
        '<div class="action-section" style="border-top:none;padding-top:0;">'
        '<div class="action-title">Kill % por Situación</div>'
        f'{content}'
        '</div></div></div>'
    )


def build_scoring_card_html(point_stats):
    """Build and return the HTML string for the 'Point Performance' summary card.

    Displays two metrics as labelled rows with colour-coded progress bars:
        - Break Point %: percentage of points won when the team is serving.
        - Side-Out %: percentage of points won when the team is receiving.

    Colour thresholds:
        Break Point:  >= 40 %  green, >= 30 %  blue, < 30 %  red.
        Side-Out:     >= 60 %  green, >= 50 %  blue, < 50 %  red.

    Each label includes a secondary annotation showing raw counts (won/total).

    Args:
        point_stats (dict): Output of calculate_point_stats() or get_point_stats_from_db().
            Must contain:
                'bp' (dict): {'total': int, 'won': int} for Break Point rallies.
                'so' (dict): {'total': int, 'won': int} for Side-Out rallies.

    Returns:
        str: A self-contained HTML string for the scoring-performance card element.
    """
    bp = point_stats['bp']
    so = point_stats['so']
    bp_won = bp['won']
    bp_total = bp['total']
    so_won = so['won']
    so_total = so['total']
    bp_pct = _pct(bp_won, bp_total)
    so_pct = _pct(so_won, so_total)
    bp_color = (
        'var(--success)'
        if bp_pct >= 40
        else ('var(--primary)' if bp_pct >= 30 else 'var(--danger)')
    )
    so_color = (
        'var(--success)'
        if so_pct >= 60
        else ('var(--primary)' if so_pct >= 50 else 'var(--danger)')
    )
    return (
        '<div class="stat-card team-summary-card" style="margin-top:10px;">'
        '<div class="card-header"><span class="player-number">Rendimiento de Puntos</span></div>'
        '<div class="card-body">'
        '<div style="margin-bottom:15px;font-size:0.85rem;color:#4b5563;background:#f8fafc;'
        'padding:10px;border-radius:6px;border:1px solid #e2e8f0;line-height:1.4;">'
        f'<strong>Break Point:</strong> {_SCORING_DESCRIPTIONS["bp"]}<br>'
        f'<strong>Side-Out:</strong> {_SCORING_DESCRIPTIONS["so"]}'
        '</div>'
        f'<div class="metric-row" style="margin-top:12px;">'
        f'<span>Break Point % <span style="font-weight:normal;color:#6b7280;font-size:0.8em;">({bp_won}/{bp_total} pts)</span></span>'
        f'<span style="color:{bp_color};">{bp_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{bp_pct}%;background-color:{bp_color};"></div></div>'
        f'<div class="metric-row" style="margin-top:12px;">'
        f'<span>Side-Out % <span style="font-weight:normal;color:#6b7280;font-size:0.8em;">({so_won}/{so_total} pts)</span></span>'
        f'<span style="color:{so_color};">{so_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{so_pct}%;background-color:{so_color};"></div></div>'
        '</div></div>'
    )


def build_earned_points_card_html(earned):
    """Build the 'earned vs. gifted points' summary card (Phase 2).

    Separates points the team earned by its own play (a terminal kill) from
    points the opponent gifted (rival errors), and isolates the "free" serve-error
    gifts where the opponent faulted their own serve. This exposes how much of a
    high Side-Out % is genuine attacking versus opponents missing serves.

    For token-less matches (no '@won'/'@lost' markers), a neutral "sin marcadores
    de resultado" note is shown instead of fabricated zeros.

    Args:
        earned (dict | None): Keys 'points_won', 'points_won_kill',
            'points_won_rival_error', 'points_won_serve_error', 'points_lost'.
            When None, or when 'points_won_rival_error' is None, the match is
            treated as not graded for outcomes.

    Returns:
        str: A self-contained HTML string for the earned-points card element.
    """
    graded = earned is not None and earned.get('points_won_rival_error') is not None
    header = (
        '<div class="stat-card team-summary-card" style="margin-top:10px;">'
        '<div class="card-header"><span class="player-number">Puntos: Ganados vs Regalados</span></div>'
        '<div class="card-body">'
    )
    if not graded:
        return (
            header
            + '<div style="padding:10px;text-align:center;color:#9ca3af;font-size:0.82rem;line-height:1.5;">'
            'Sin marcadores de resultado.<br>'
            'Agrega <code>@won</code> / <code>@lost</code> / <code>@won:re</code> a las jugadas '
            'para separar puntos propios de regalados.'
            '</div></div></div>'
        )

    won = earned.get('points_won') or 0
    kill = earned.get('points_won_kill') or 0
    rival = earned.get('points_won_rival_error') or 0
    serve = earned.get('points_won_serve_error') or 0
    lost = earned.get('points_lost') or 0
    rally_gift = rival - serve  # rival errors during a rally (excludes free serve faults)

    kill_pct = _pct(kill, won)
    gift_pct = _pct(rival, won)

    return (
        header
        + '<div style="margin-bottom:15px;font-size:0.85rem;color:#4b5563;background:#f8fafc;'
        'padding:10px;border-radius:6px;border:1px solid #e2e8f0;line-height:1.4;">'
        '<strong>Propios:</strong> puntos ganados por nuestro remate/saque/bloqueo.<br>'
        '<strong>Regalados:</strong> puntos por error del rival (incluye saques fallados).'
        '</div>'
        f'<div class="metric-row" style="margin-top:12px;">'
        f'<span>Propios (kill) <span style="font-weight:normal;color:#6b7280;font-size:0.8em;">({kill}/{won} pts)</span></span>'
        f'<span style="color:var(--success);">{kill_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{kill_pct}%;background-color:var(--success);"></div></div>'
        f'<div class="metric-row" style="margin-top:12px;">'
        f'<span>Regalados (error rival) <span style="font-weight:normal;color:#6b7280;font-size:0.8em;">({rival}/{won} pts)</span></span>'
        f'<span style="color:var(--warning);">{gift_pct}%</span></div>'
        f'<div class="bar-container"><div class="bar-fill" style="width:{gift_pct}%;background-color:var(--warning);"></div></div>'
        '<div style="margin-top:12px;font-size:0.8rem;color:#6b7280;line-height:1.6;">'
        f'De los regalados: <strong>{rally_gift}</strong> en juego, '
        f'<strong>{serve}</strong> por saque fallado del rival (punto libre).<br>'
        f'Puntos perdidos: <strong style="color:var(--danger);">{lost}</strong>.'
        '</div>'
        '</div></div>'
    )


# ---------------------------------------------------------------------------
# Page rendering
# ---------------------------------------------------------------------------


def format_title(stem, team_name):
    """Compose a human-readable match title from a log filename stem.

    Filenames follow the 'NN_<opponent>' convention (e.g. '01_alaba'). The
    leading numeric ordering prefix is stripped, the opponent slug is
    title-cased, and the title is composed as '<team_name> vs <Opponent>'.

    Example:
        format_title('01_alaba', 'Vodkas') -> 'Vodkas vs Alaba'
        format_title('03_san_jose', 'Nova') -> 'Nova vs San Jose'

    Args:
        stem (str): The filename without extension, e.g. '01_alaba'.
        team_name (str): The display name of the home team for this dataset.

    Returns:
        str: A formatted, human-readable match title.
    """
    opponent = re.sub(r'^\d+_', '', stem).replace('_', ' ').title()
    return f'{team_name} vs {opponent}'


def render_match_page(
    match_title, parsed, generated_date, replay=None, watch_href=None, positions=None
):
    """Render a complete static HTML page for a single match report.

    Assembles the full HTML document with the following sections:
        1. Report header: match title, generation date, and an optional YouTube
           banner with stats and per-set links when a watch page or video exists.
        2. Global summary: three stat cards showing team rating, total actions,
           and perfect-efficiency percentage.
        3. Team actions: team card, phase-efficiency card, and scoring card.
        4. Player detail: one card per player who has at least one recorded action,
           sorted by rating descending.
        5. Navigation link back to the index page.

    Phase and point stats are sourced from rallies when available (live parse path),
    or from the '_phase_stats' / '_point_stats' keys injected by generate.py when
    the parsed dict was reconstructed from the database (no rallies stored).

    Args:
        match_title (str): Human-readable match title, e.g. 'Vodkas vs Alaba'.
        parsed (dict): Output of parse_log() or get_match(), containing:
            'players' (dict): Player number → stats dict.
            'team' (dict): Aggregated team stats dict.
            'rallies' (list): Rally token lists; may be empty when reading from DB.
            'youtube_urls' (list[str]): YouTube URLs for the match.
            '_phase_stats' (dict, optional): Pre-computed phase stats from DB.
            '_point_stats' (dict, optional): Pre-computed point stats from DB.
            'match_date' (str, optional): ISO 'YYYY-MM-DD' play date; when
                present a 'Fecha' line is shown above the build date.
        generated_date (str): Date string displayed in the header, 'DD/MM/YYYY'.
        replay (dict | None): Source replay model, separate from DB statistics.
        watch_href (str | None): Relative generated watch page, if eligible.
        positions (dict | None): Roster player number -> position code for
            calculate_player_rating(); missing players use 'U'.

    Returns:
        str: A complete HTML document string (<!DOCTYPE html> … </html>),
            linking to the shared styles.css stylesheet.
    """
    players = parsed['players']
    team = parsed['team']
    rallies = parsed['rallies']
    youtube_urls = parsed['youtube_urls']

    team_rating = calculate_rating(team)
    total_actions = team['total']
    perfect_pct = _pct(team['grades']['#'], total_actions)

    # YouTube banner
    yt_html = ''
    if youtube_urls or watch_href:
        stats_link = (
            '<a class="youtube-set-link youtube-set-link--stats" '
            f'href="{_html_escape(watch_href, quote=True)}">'
            '<span class="youtube-set-link__surface">▶ Ver con estadísticas</span></a>'
            if watch_href
            else ''
        )
        set_links = ''.join(
            f'<a href="{_html_escape(url, quote=True)}" target="_blank" rel="noopener noreferrer" class="youtube-set-link">'
            f'<span class="youtube-set-link__surface">▶ Set {i + 1}</span></a>'
            for i, url in enumerate(youtube_urls)
        )
        links = stats_link + (
            f'<div class="youtube-banner__sets">{set_links}</div>' if set_links else ''
        )
        yt_html = (
            '<div class="youtube-banner" style="display:flex;">'
            '<div class="youtube-banner__label"><span>Ver partido</span></div>'
            f'<div class="youtube-banner__links">{links}</div>'
            '</div>'
        )

    team_card = build_card_html('Equipo', team, team_rating, 'team-summary-card')

    # Use pre-computed stats from DB if rallies are empty
    if rallies:
        phase_stats = calculate_phase_stats(rallies)
        point_stats = calculate_point_stats(rallies)
    else:
        phase_stats = parsed.get(
            '_phase_stats',
            {
                'so_good': {'attempts': 0, 'kills': 0},
                'so_bad': {'attempts': 0, 'kills': 0},
                'trans': {'attempts': 0, 'kills': 0},
            },
        )
        point_stats = parsed.get(
            '_point_stats',
            {
                'bp': {'total': 0, 'won': 0},
                'so': {'total': 0, 'won': 0},
            },
        )

    phase_card = build_phase_card_html(phase_stats)
    scoring_card = build_scoring_card_html(point_stats)
    earned_card = build_earned_points_card_html(parsed.get('_earned_points'))

    positions = positions or {}
    players_sorted = sorted(
        [
            (num, data, calculate_player_rating(data, positions.get(num, 'U')))
            for num, data in players.items()
            if data['total'] > 0
        ],
        key=lambda x: x[2],
        reverse=True,
    )
    player_cards = ''.join(
        build_card_html(f'#{num}', data, rating) for num, data, rating in players_sorted
    )

    match_date = _format_iso_date(parsed.get('match_date'))
    date_line = f'<p>Fecha: {match_date}</p>\n    ' if match_date else ''
    replay_html = _replay_notice(replay, watch_href)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{match_title} - Volleyball Analytics</title>
    <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
  {_COLLAPSIBLE_JS}
</head>
<body>
{_THEME_TOGGLE}
<div class="container">
  {_back_link('matches.html', '← Todos los partidos')}
  <div class="report-header">
    <h1>Reporte: {match_title}</h1>
    {date_line}<p>Generado: {generated_date}</p>
    {yt_html}
    {replay_html}
  </div>

  {
        _section(
            'Resumen Global',
            f'''<div class="general-stats">
    <div class="stat-card"><div class="stat-value">{team_rating}</div><div class="stat-label">Rating Equipo</div></div>
    <div class="stat-card"><div class="stat-value">{total_actions}</div><div class="stat-label">Acciones Totales</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--success)">{perfect_pct}%</div><div class="stat-label">Eficacia Perfecta</div></div>
  </div>''',
        )
    }

  {
        _section(
            'Acciones de Equipo',
            f'''<div class="players-grid">
    {team_card}
    {phase_card}
    {scoring_card}
    {earned_card}
  </div>''',
        )
    }

  {_section('Detalle por Jugador', f'<div class="players-grid">{player_cards}</div>')}

  {_ACTION_FOOTNOTE_HTML}
  {_back_nav('matches.html', '← Todos los partidos')}
</div>
</body>
</html>"""


def _replay_notice(replay, watch_href=None, viewer=False):
    """Render additive eligibility explanations; never infer a watch URL."""
    if replay is None:
        return ''
    items = []
    for item in replay['sets']:
        if not item['eligible']:
            reasons = '; '.join(item['diagnostics'])
            items.append(f'<li>Set {item["number"]}: {_html_escape(reasons)}</li>')
    if watch_href and not viewer and not items:
        return ''
    link = '' if watch_href or viewer else '<p>Reproducción sincronizada no disponible.</p>'
    exclusions = (
        '<details><summary>Sets no disponibles para reproducción sincronizada</summary>'
        f'<ul>{"".join(items)}</ul></details>'
        if items
        else ''
    )
    if not replay['sets']:
        exclusions = '<p>No hay sets con jugadas completas para sincronizar.</p>'
    return f'<aside class="replay-notice">{link}{exclusions}</aside>'


def render_watch_page(
    match_title,
    replay,
    names,
    report_href,
    team_name='Equipo',
    opponent_name='Rival',
    *,
    court_urls=None,
):
    """Render a spoiler-safe, read-only viewer with source-derived snapshots.

    Args:
        match_title (str): Display match title (escaped here).
        replay (dict): Analytics replay model; only eligible sets reach the player.
        names (dict): Dataset player numbers to display names.
        report_href (str): Relative full-report backlink (contains final results).
        team_name (str): Display name for the left side of the scoreboard.
        opponent_name (str): Display name for the right side of the scoreboard.
        court_urls (dict | None): Optional per-set court asset filenames.

    Returns:
        str: A static HTML document; synchronized playback requires HTTP(S).
    """
    sets = []
    for item in replay['sets']:
        if not item['eligible']:
            continue
        entry = {
            key: item[key]
            for key in (
                'id',
                'number',
                'video_id',
                'reconciled',
                'start_score',
                'rallies',
                'snapshots',
            )
        }
        if item.get('touch_events'):
            entry['touch_events'] = item['touch_events']
        if court_urls and item['number'] in court_urls:
            entry['court_url'] = court_urls[item['number']]
        sets.append(entry)
    payload = json.dumps({'sets': sets, 'names': names}, ensure_ascii=False, allow_nan=False)
    # HTML parsers recognize script end tags even in application/json. Escape
    # markup delimiters, not JSON quotes, so JSON.parse recovers the exact data.
    for char, replacement in (
        ('&', '\\u0026'),
        ('<', '\\u003c'),
        ('>', '\\u003e'),
        ('\u2028', '\\u2028'),
        ('\u2029', '\\u2029'),
    ):
        payload = payload.replace(char, replacement)
    options = ''.join(
        f'<option value="{index}">Set {item["number"]}</option>' for index, item in enumerate(sets)
    )
    first_video = sets[0]['video_id'] if sets else ''
    start_score = sets[0]['start_score'] if sets else [0, 0]
    initial_score = ' \u2013 '.join(str(value) for value in start_score)
    offset = start_score != [0, 0]
    scope = 'Estad\u00edsticas registradas en la grabaci\u00f3n' if offset else ''
    scope_hidden = '' if offset else ' hidden'
    reconciliation = (
        ''
        if not sets or sets[0]['reconciled']
        else 'Sin marcador final registrado; no hay reconciliaci\u00f3n independiente del resultado.'
    )
    reconciliation_hidden = '' if reconciliation else ' hidden'
    start_note = (
        f'La grabaci\u00f3n inicia con el marcador {start_score[0]}\u2013{start_score[1]}.'
        if offset
        else ''
    )
    title = _html_escape(match_title)
    safe_report_href = _html_escape(report_href, quote=True)
    top_back = _back_link(
        safe_report_href, '\u2190 Reporte completo', 'Contiene resultados finales'
    )
    bottom_back = _back_nav(safe_report_href, '\u2190 Reporte completo')
    stats_section = _section(
        'Estad\u00edsticas del set',
        f'<p id="replay-scope" class="replay-muted"{scope_hidden}>{scope}</p>'
        f'<p id="replay-reconciliation" class="replay-muted"{reconciliation_hidden}>'
        f'{reconciliation}</p>'
        '<div id="replay-stats"><div class="general-stats replay-cards" id="replay-cards"></div></div>',
    )
    players_section = _section(
        'Jugadores',
        '<div class="replay-spotlight-control">'
        '<label for="replay-spotlight-select">Destacar jugador</label>'
        '<select id="replay-spotlight-select"><option value="">Ninguno</option></select>'
        '</div><div id="replay-spotlight" class="stat-card replay-spotlight" hidden></div>'
        '<p id="replay-table-note" class="replay-muted replay-table-note">'
        'Toques registrados, no estad\u00edsticas del rival</p>'
        '<div class="replay-table-wrap">'
        '<table class="summary-table" aria-describedby="replay-table-note">'
        '<thead><tr><th scope="col">Jugador</th><th scope="col">Toques</th>'
        '<th scope="col">Puntos</th><th scope="col">Errores</th>'
        '<th scope="col">Rating</th></tr></thead><tbody id="replay-players"></tbody>'
        '</table></div>'
        '<p class="replay-muted replay-detail-note">'
        'Detalle por acci\u00f3n (remates, bloqueos, recepci\u00f3n\u2026) en el '
        f'<a href="{safe_report_href}" title="Contiene resultados finales">Reporte completo</a></p>',
    )
    rally_section = _section(
        'Jugadas del set',
        '<p class="replay-muted replay-rally-legend">'
        '+ Punto ganado \u00b7 - Punto perdido \u00b7 Solo jugadas completadas</p>'
        '<div class="replay-rallies action-grid" id="replay-rallies"></div>',
        collapsed=True,
    )
    exclusions = (
        _replay_notice(replay, viewer=True)
        if any(not item['eligible'] for item in replay['sets'])
        else ''
    )
    court_section = ''
    if any('court_url' in item for item in sets):
        court_section = """
  <details id="replay-court" class="replay-court">
    <summary>Vista de cancha</summary>
    <div class="replay-court-body">
      <div class="replay-court-header">
        <p class="replay-muted">Reconstrucción aproximada · Nuestro equipo abajo</p>
        <div class="replay-court-modes" role="group" aria-label="Modo de vista de cancha">
          <button type="button" class="replay-court-mode" data-court-mode="2d" aria-pressed="true">2D</button>
          <button type="button" class="replay-court-mode" data-court-mode="3d" aria-pressed="false">3D</button>
        </div>
      </div>
      <div id="replay-court-status" class="replay-muted" role="status"></div>
      <svg id="replay-court-art" class="replay-court-art" viewBox="-2 -2 13 22"
           role="img" aria-label="Cancha vista desde arriba">
        <g id="replay-court-bg" aria-hidden="true">
          <rect class="replay-court-floor" x="0" y="0" width="9" height="18"/>
          <path class="replay-court-lines" d="M0 6H9 M0 12H9"/>
          <path class="replay-court-net" d="M-0.4 9H9.4"/>
        </g>
        <g id="replay-court-marks" aria-hidden="true"></g>
      </svg>
      <p id="replay-court-touch" class="replay-muted replay-court-touch"></p>
      <p class="replay-muted replay-court-legend"><span>● Equipo</span><span>○ Rival</span><span>◯ Toque</span><span>◌ Estimado</span><span>◇ Cruce de red</span><span>× Caída</span><span class="replay-court-legend-3d" hidden>┆ Altura aprox.</span><span class="replay-court-legend-3d" hidden>◌ Sin altura (plano)</span></p>
    </div>
  </details>"""
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title} \u2014 Ver con estad\u00edsticas</title>
  <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
  {_COLLAPSIBLE_JS}
  <script src="viewer.js" defer></script>
</head>
<body>
{_THEME_TOGGLE}
<main class="container replay-viewer" id="replay-viewer">
  {top_back}
  <header class="report-header">
    <h1>{title}</h1>
  </header>
  <div class="stat-card replay-scoreboard" aria-label="Marcador del set">
    <div class="replay-scoreboard-row">
      <span class="replay-side-label">{_html_escape(team_name)}</span>
      <span id="replay-score" class="stat-value replay-score" aria-live="polite">{initial_score}</span>
      <span class="replay-side-label">{_html_escape(opponent_name)}</span>
    </div>
  </div>
  <div class="replay-workspace">
  <div class="replay-playback">
  <div class="replay-video stat-card"><div class="replay-video-frame"><div id="replay-player"></div></div></div>
  <div class="replay-context">
    <p id="replay-current" class="stat-label replay-current">Antes de la primera jugada</p>
    <p id="replay-start-note" class="replay-start-note"{' ' if offset else ' hidden'}>{start_note}</p>
  </div>
  <nav class="replay-controls" aria-label="Controles de reproducci\u00f3n">
    <div class="replay-control-set"><label for="replay-set">Set</label><select id="replay-set">{options}</select></div>
    <button type="button" data-replay="repeat" aria-label="\u25c0 Repetir jugada" title="Repetir jugada" disabled><span class="replay-label-full">\u25c0 Repetir jugada</span><span class="replay-label-short" aria-hidden="true">\u25c0 Repetir</span></button>
    <button type="button" data-replay="next" aria-label="Siguiente jugada \u25b6" title="Siguiente jugada" disabled><span class="replay-label-full">Siguiente jugada \u25b6</span><span class="replay-label-short" aria-hidden="true">Siguiente \u25b6</span></button>
  </nav>
  <p id="replay-status" class="replay-status" role="status" aria-live="polite">Esperando al reproductor; estad\u00edsticas en cero.</p>
  <a id="replay-youtube" class="replay-link" hidden href="https://www.youtube.com/watch?v={_html_escape(first_video, quote=True)}"
      target="_blank" rel="noopener noreferrer">Abrir el video en YouTube \u2197</a>
  </div>
  <div class="replay-details">{court_section}
  {players_section}
  {stats_section}
  {rally_section}
  </div>
  </div>
  {exclusions}
  <div class="replay-back-nav">{bottom_back}</div>
  <noscript>La sincronizaci\u00f3n requiere JavaScript y una conexi\u00f3n a YouTube. Los controles no est\u00e1n disponibles.</noscript>
</main>
<script id="replay-data" type="application/json">{payload}</script>
</body>
</html>"""


def render_index_page(
    matches,
    generated_date,
    team_name,
    tournament_name,
    team_type='tournament',
    player_summaries=None,
    team_season_summary=None,
    objectives=None,
):
    """Render the static HTML index page as a navigation hub for one dataset.

    Sections (top to bottom): Team Season, Players, Matches.

    Args:
        matches (list[dict]): Ordered list of match metadata dicts.
        generated_date (str): Date string displayed in the page header.
        team_name (str): Display name of the dataset's team (e.g. 'Vodkas').
        tournament_name (str): Display name of the tournament/competition.
        team_type (str): 'tournament' or 'friendly' (controls aggregate label).
        player_summaries (list[dict], optional): Per-player season summary for the Players section.
        team_season_summary (dict, optional): Team season summary for the Team Season link.
        objectives (list, optional): Raw season-goal entries from team.json;
            rendered as progress rings in the hero. Absent/empty omits them.

    Returns:
        str: A complete HTML document string.
    """
    comp_label = 'Amistosos' if team_type == 'friendly' else 'Torneo'
    team_prefix = f'{team_name} vs '
    # --- Hero stats ---
    if team_season_summary:
        ts = team_season_summary
        r_color = _rating_color(ts['rating'])
        wins = ts.get('wins', 0)
        losses = ts.get('losses', 0)
        rating_val = ts['rating']
        matches_played = ts['matches_played']
    else:
        r_color = '#6b7280'
        wins = 0
        losses = 0
        rating_val = 0.0
        matches_played = len(matches)

    # --- Tile data ---
    player_count = len(player_summaries) if player_summaries else 0
    top_player_html = ''
    if player_summaries:
        top = player_summaries[0]
        top_pos = POSITION_LABELS.get(top.get('position', 'U'), 'Universal')
        top_player_html = (
            f'MVP: <strong>{_html_escape(str(top["name"]))}</strong> '
            f'({_html_escape(str(top["rating"]))}) · {_html_escape(str(top_pos))}'
        )

    # --- Season objectives (progress rings) ---
    normalized_objectives = _normalize_objectives(objectives)
    if normalized_objectives:
        rings = ''.join(_objective_ring_html(o) for o in normalized_objectives)
        hub_objectives_html = (
            '<div class="hub-hero-objectives">'
            '<div class="hub-objectives-title">Objetivos de Temporada</div>'
            f'<div class="objectives-grid">{rings}</div>'
            '</div>'
        )
    else:
        hub_objectives_html = ''

    last_match_html = ''
    if matches:
        lm = matches[-1]
        lm_r_color = _rating_color(lm['rating'])
        lm_result = lm.get('result')
        if lm_result == 'W':
            lm_badge = '<span class="result-badge result-win">Victoria</span>'
        elif lm_result == 'L':
            lm_badge = '<span class="result-badge result-loss">Derrota</span>'
        else:
            lm_badge = ''
        last_match_html = (
            f'<div class="hub-last-match">'
            f'<span class="hub-last-match-label">Último Partido</span>'
            f'<span class="hub-last-match-title">{_html_escape(str(lm["title"]))}</span>'
            f'{lm_badge}'
            f'<span class="hub-last-match-rating" style="color:{lm_r_color};">{lm["rating"]}</span>'
            f'<a href="{_html_escape(str(lm["file"]), quote=True)}">Ver Reporte →</a>'
            f'</div>'
        )

    # Last match info for tile
    last_match_tile_stat = ''
    if matches:
        lm = matches[-1]
        lm_result = lm.get('result')
        result_text = 'Victoria' if lm_result == 'W' else ('Derrota' if lm_result == 'L' else '-')
        opponent = lm['title'].replace(team_prefix, '')
        last_match_tile_stat = (
            f'Último: <strong>{result_text}</strong> vs {_html_escape(str(opponent))}'
        )

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{_html_escape(str(team_name))} - {_html_escape(str(tournament_name))}</title>
    <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
</head>
<body class="hub-page hub-dataset">
{_THEME_TOGGLE}
<div class="container">
  <div class="hub-hero">
    <p style="margin:0 0 6px;"><a href="../../index.html" class="back-link">← Equipos</a></p>
    <h1>{_html_escape(str(team_name))} · {_html_escape(str(tournament_name))}</h1>
    <p class="hub-subtitle">Generado: {_html_escape(str(generated_date))}</p>
    <div class="hub-hero-stats">
      <div class="hub-hero-stat">
        <div class="stat-value" style="color:{r_color};">{rating_val}</div>
        <div class="stat-label">Rating</div>
      </div>
      <div class="hub-hero-stat">
        <div class="stat-value">{wins}W - {losses}L</div>
        <div class="stat-label">Récord</div>
      </div>
      <div class="hub-hero-stat">
        <div class="stat-value">{matches_played}</div>
        <div class="stat-label">Partidos</div>
      </div>
    </div>
    {hub_objectives_html}
  </div>

  <nav class="hub-nav" aria-label="Secciones del equipo">
  <a href="team_season.html" class="hub-tile">
    <span class="hub-tile-icon" aria-hidden="true">📊</span>
    <span class="hub-tile-title">Equipo</span>
    <span class="hub-tile-stat">Rating <strong>{rating_val}</strong> · {wins}W-{losses}L · {matches_played} partidos</span>
    <span class="hub-tile-btn">Ver {comp_label}</span>
    </a>
    <a href="players.html" class="hub-tile">
      <span class="hub-tile-icon" aria-hidden="true">👥</span>
      <span class="hub-tile-title">Jugadores</span>
      <span class="hub-tile-stat">{player_count} jugadores · {top_player_html}</span>
    <span class="hub-tile-btn">Ver jugadores</span>
    </a>
    <a href="matches.html" class="hub-tile">
      <span class="hub-tile-icon" aria-hidden="true">📅</span>
      <span class="hub-tile-title">Partidos</span>
      <span class="hub-tile-stat">{len(matches)} partidos · {last_match_tile_stat}</span>
    <span class="hub-tile-btn">Ver partidos</span>
    </a>
  </nav>

  {last_match_html}
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Player Season Page
# ---------------------------------------------------------------------------


def render_player_season_page(
    player_num,
    match_stats,
    team_match_ratings,
    generated_date,
    positions,
    names,
    team_name,
    tournament_name,
    team_type='tournament',
):
    """Render a complete season analytics page for a single player.

    Args:
        player_num (str): The player number.
        match_stats (list[dict]): Output of get_player_season_stats().
        team_match_ratings (list[float]): Team rating for each match (same order as match_stats matches).
        generated_date (str): Date string for the header.
        positions (dict): Maps player number -> position code (from team.json).
        names (dict): Maps player number -> display name (from team.json).
        team_name (str): Display name of the dataset's team (e.g. 'Vodkas').
        tournament_name (str): Display name of the tournament/competition.
        team_type (str): 'tournament' or 'friendly' (controls aggregate label).

    Returns:
        str: Complete HTML document.
    """
    comp_label = 'Amistosos' if team_type == 'friendly' else 'Torneo'
    team_prefix = f'{team_name} vs '
    pos_code = positions.get(player_num, 'U')
    pos_label = POSITION_LABELS.get(pos_code, 'Universal')
    display_name = names.get(player_num, f'#{player_num}')
    display_name_html = _html_escape(str(display_name))
    team_name_html = _html_escape(str(team_name))
    tournament_name_html = _html_escape(str(tournament_name))

    # Season aggregations
    ratings = [m['rating'] for m in match_stats]
    season_rating = round(sum(ratings) / len(ratings), 1) if ratings else 0.0
    matches_played = len(match_stats)
    total_actions = sum(m['total'] for m in match_stats)

    best_match = max(match_stats, key=lambda m: m['rating'])
    worst_match = min(match_stats, key=lambda m: m['rating'])

    # Consistency
    if len(ratings) >= 2:
        std_dev = round(statistics.stdev(ratings), 2)
        if std_dev < 0.5:
            consistency_label = 'Consistente'
            consistency_color = 'var(--success)'
        elif std_dev < 1.0:
            consistency_label = 'Moderado'
            consistency_color = 'var(--warning)'
        else:
            consistency_label = 'Variable'
            consistency_color = 'var(--danger)'
    else:
        std_dev = 0.0
        consistency_label = 'N/A'
        consistency_color = '#6b7280'

    # Chart data
    chart_labels = _json_for_script(
        [m['match_title'].replace(team_prefix, '') for m in match_stats]
    )
    player_name_json = _json_for_script(display_name)
    chart_ratings = json.dumps(ratings)
    chart_team_ratings = json.dumps(team_match_ratings)

    # Action efficiency trends (per match) — each action is its own collapsible section
    collapsed_actions = _POSITION_COLLAPSED_ACTIONS.get(pos_code, set())
    action_charts_html = _action_efficiency_charts(
        match_stats, chart_labels, 'chart-action', collapsed_actions
    )

    # Season totals cross-tab
    season_data = aggregate_season_data(match_stats)
    season_efficiency = calculate_efficiency(season_data)

    season_card = build_card_html(
        f'{display_name} - {comp_label}', season_data, season_rating, 'team-summary-card'
    )

    # Strengths & Improvement Areas
    action_effs = []
    for action, a in calculate_action_stats(season_data).items():
        if a['tot'] >= 10:
            action_effs.append((FULL_NAMES[action], round(a['pos_pct'] * 100), a['rating']))
    action_effs.sort(key=lambda x: x[1], reverse=True)

    strengths_html = ''
    if action_effs:
        strengths = action_effs[:2]
        weaknesses = action_effs[-2:] if len(action_effs) >= 4 else action_effs[-1:]
        s_items = ''.join(
            f'<div class="metric-row"><span>{name}</span><span><span style="color:var(--success);">{eff}%</span>'
            f' · <span style="color:{_rating_color(rating)};font-weight:600;">{rating}</span></span></div>'
            for name, eff, rating in strengths
        )
        w_items = ''.join(
            f'<div class="metric-row"><span>{name}</span><span><span style="color:var(--danger);">{eff}%</span>'
            f' · <span style="color:{_rating_color(rating)};font-weight:600;">{rating}</span></span></div>'
            for name, eff, rating in weaknesses
        )
        strengths_html = (
            '<div class="stat-card" style="margin-top:16px;">'
            '<div class="card-header"><span class="player-number">Fortalezas y Áreas de Mejora</span></div>'
            '<div class="card-body">'
            '<div class="action-title" style="margin-bottom:8px;">Fortalezas (mayor eficiencia)</div>'
            f'{s_items}'
            '<div class="action-title" style="margin-top:16px;margin-bottom:8px;">Áreas de Mejora (menor eficiencia)</div>'
            f'{w_items}'
            '</div></div>'
        )

    # Match-by-match table
    match_rows = []
    for m in match_stats:
        opponent = m['match_title'].replace(team_prefix, '')
        rating = m['rating']
        r_color = _rating_color(rating)
        perfect_pct = _pct(m['grade_perfect'], m['total'])
        error_pct = _pct(m['grade_error'], m['total'])
        href = f'{m["match_stem"]}.html'
        match_rows.append(
            f'<tr>'
            f'<td><a href="{_html_escape(str(href), quote=True)}" style="color:var(--primary);text-decoration:none;font-weight:500;">{_html_escape(str(opponent))}</a></td>'
            f'<td style="color:{r_color};font-weight:600;">{rating}</td>'
            f'<td>{m["total"]}</td>'
            f'<td style="color:var(--success);">{perfect_pct}%</td>'
            f'<td style="color:var(--danger);">{error_pct}%</td>'
            f'</tr>'
        )
    match_table_html = ''.join(match_rows)

    r_color = _rating_color(season_rating)

    date_span = _date_span([m.get('match_date') for m in match_stats])
    span_line = f'<p>Fechas: {date_span}</p>\n    ' if date_span else ''

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{display_name_html} - {tournament_name_html} - {team_name_html}</title>
    <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  {_CHART_INTERACTION_JS}
  {_COLLAPSIBLE_JS}
</head>
<body>
{_THEME_TOGGLE}
<div class="container">
  {_back_link('players.html', '← Todos los jugadores')}
  <div class="report-header">
    <h1>{display_name_html} <span class="position-badge">{pos_label}</span></h1>
    {span_line}<p>{tournament_name_html} - Generado: {_html_escape(str(generated_date))}</p>
  </div>

  {
        _section(
            'Resumen de ' + comp_label,
            f'''<div class="general-stats">
    <div class="stat-card"><div class="stat-value" style="color:{r_color}">{season_rating}</div><div class="stat-label">Rating {comp_label}</div></div>
    <div class="stat-card"><div class="stat-value">{matches_played}</div><div class="stat-label">Partidos Jugados</div></div>
    <div class="stat-card"><div class="stat-value">{total_actions}</div><div class="stat-label">Acciones Totales</div></div>
    <div class="stat-card"><div class="stat-value" style="color:{consistency_color};font-size:1.2rem;word-break:break-word;">{consistency_label}<span style="display:block;font-size:0.75em;color:#6b7280;font-weight:normal;">σ={std_dev}</span></div><div class="stat-label" title="Desviación estándar del rating entre partidos. σ &lt; 0.5: Consistente | σ &lt; 1.0: Moderado | σ ≥ 1.0: Variable">Consistencia ⓘ</div></div>
  </div>
  <div class="general-stats" style="margin-top:12px;">
    <div class="stat-card"><div class="stat-value" style="color:var(--success);">{best_match['rating']}</div><div class="stat-label">Mejor: {_html_escape(str(best_match['match_title'].replace(team_prefix, '')))}</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--danger);">{worst_match['rating']}</div><div class="stat-label">Peor: {_html_escape(str(worst_match['match_title'].replace(team_prefix, '')))}</div></div>
  </div>''',
        )
    }

  {
        _section(
            'Progresión de Rating',
            f'''<div class="stat-card"><div class="card-body"><canvas id="chart-rating" height="250"></canvas></div></div>
  <script>
  (function() {{
    window.registerSeasonChart(new Chart(document.getElementById('chart-rating'), {{
      type: 'line',
      data: {{
        labels: {chart_labels},
        datasets: [
          {{ label: {player_name_json}, data: {chart_ratings}, borderColor: '#6366f1', backgroundColor: 'rgba(99,102,241,0.1)', fill: true, tension: 0.3 }},
          {{ label: 'Equipo', data: {chart_team_ratings}, borderColor: '#9ca3af', borderDash: [5,5], fill: false, tension: 0.3 }}
        ]
      }},
      options: {{
        responsive: true,
        interaction: {{ mode: 'index', intersect: false }},
        scales: {{ y: {{ min: 4, max: 10 }} }},
        plugins: {{
          annotation: {{ annotations: {{ target: {{ type: 'line', yMin: 7, yMax: 7, borderColor: '#22c55e', borderDash: [3,3], borderWidth: 1 }} }} }},
          tooltip: {{ callbacks: {{ label: ctx => ctx.dataset.label + ': ' + ctx.parsed.y }} }}
        }}
      }}
    }}));
  }})();
  </script>''',
        )
    }

  {action_charts_html}

  {
        _section(
            'Estadísticas Acumuladas',
            f'<div class="players-grid">{season_card}{strengths_html}</div>',
        )
    }

  {_section('Eficiencia por Fundamento', _efficiency_block_html(season_efficiency))}

  {
        _section(
            'Detalle por Partido',
            f'''<div style="overflow-x:auto;">
    <table class="summary-table">
      <thead><tr><th>Rival</th><th>Rating</th><th>Acciones</th><th>Perfecto %</th><th>Error %</th></tr></thead>
      <tbody>{match_table_html}</tbody>
    </table>
  </div>''',
        )
    }

  {_ACTION_FOOTNOTE_HTML}
  {_back_nav('players.html', '← Todos los jugadores')}
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Team Season Page
# ---------------------------------------------------------------------------


def _objective_color(fill_pct):
    """Return the completion-tier hex color for an objective ring fill percent.

    Mirrors _rating_color tiers: <50% red, 50-99% amber, 100% green.
    """
    if fill_pct >= 100:
        return '#16a34a'
    if fill_pct >= 50:
        return '#ca8a04'
    return '#dc2626'


def _normalize_objectives(objectives):
    """Normalize raw team.json objective entries into renderable dicts.

    Each valid entry yields a label, ring fill (int 0-100), center text and
    a boolean 'met' based on the actual target, not the rounded ring fill.
    Fill = clamp((current - baseline) / (target - baseline) * 100, 0, 100),
    with baseline defaulting to 0. Malformed entries (missing label, non-numeric
    current/target/baseline, or target == baseline) are skipped.

    Args:
        objectives (list): Raw 'objectives' list from load_team_config().

    Returns:
        list[dict]: One normalized dict per valid objective, in input order.
    """
    normalized = []
    if not isinstance(objectives, list):
        return normalized
    for obj in objectives:
        if not isinstance(obj, dict):
            continue
        label = obj.get('label')
        if not isinstance(label, str) or not label.strip():
            continue
        current = obj.get('current')
        target = obj.get('target')
        baseline = obj.get('baseline', 0)
        if not all(
            (isinstance(v, int) and not isinstance(v, bool))
            or (isinstance(v, float) and math.isfinite(v))
            for v in (current, target, baseline)
        ):
            continue
        if target == baseline:
            continue
        met = current >= target if target > baseline else current <= target
        fill = round((current - baseline) / (target - baseline) * 100)
        fill = max(0, min(100, fill))
        display = obj.get('display')
        center = (
            display if isinstance(display, str) and display.strip() else f'{current} / {target}'
        )
        normalized.append({'label': label, 'fill': fill, 'center': center, 'met': met})
    return normalized


def _objective_ring_html(objective):
    """Build the static SVG progress-ring HTML for one normalized objective."""
    fill = objective['fill']
    color = _objective_color(fill)
    center = _html_escape(objective['center'])
    label = _html_escape(objective['label'])
    # Ring geometry: r=52 in a 120x120 box; dashoffset encodes the fill fraction.
    radius = 52
    circumference = 2 * 3.141592653589793 * radius
    offset = circumference * (1 - fill / 100)
    return (
        '<div class="objective-ring">'
        '<svg class="objective-ring-svg" viewBox="0 0 120 120" role="img" '
        f'aria-label="{label}: {fill}%">'
        '<circle class="objective-ring-track" cx="60" cy="60" r="52"></circle>'
        f'<circle class="objective-ring-fill" cx="60" cy="60" r="52" '
        f'stroke="{color}" stroke-dasharray="{circumference:.2f}" '
        f'stroke-dashoffset="{offset:.2f}"></circle>'
        f'<text class="objective-ring-value" x="60" y="60" fill="{color}">{center}</text>'
        '</svg>'
        f'<div class="objective-ring-label">{label}</div>'
        '</div>'
    )


def _objectives_section_html(objectives):
    """Build the full objectives section, or '' when no valid objective exists.

    Args:
        objectives (list): Raw 'objectives' list from load_team_config().

    Returns:
        str: A _section(...) block of progress rings, or '' to omit the section.
    """
    normalized = _normalize_objectives(objectives)
    if not normalized:
        return ''
    rings = ''.join(_objective_ring_html(o) for o in normalized)
    return _section('Objetivos de Temporada', f'<div class="objectives-grid">{rings}</div>')


def render_team_season_page(
    team_stats, generated_date, team_name, tournament_name, team_type='tournament', objectives=None
):
    """Render a complete season analytics page for the team.

    Args:
        team_stats (list[dict]): Output of get_team_season_stats().
        generated_date (str): Date string for the header.
        team_name (str): Display name of the dataset's team (e.g. 'Vodkas').
        tournament_name (str): Display name of the tournament/competition.
        team_type (str): 'tournament' or 'friendly' (controls aggregate label).
        objectives (list, optional): Raw season-goal entries from team.json;
            rendered as progress rings above the summary. Absent/empty omits
            the section entirely.

    Returns:
        str: Complete HTML document.
    """
    comp_label = 'Amistosos' if team_type == 'friendly' else 'Torneo'
    team_prefix = f'{team_name} vs '
    ratings = [m['rating'] for m in team_stats]
    season_rating = round(sum(ratings) / len(ratings), 1) if ratings else 0.0
    matches_played = len(team_stats)
    wins = sum(1 for m in team_stats if m.get('result') == 'W')
    losses = sum(1 for m in team_stats if m.get('result') == 'L')

    chart_labels = _json_for_script([m['match_title'].replace(team_prefix, '') for m in team_stats])
    chart_ratings = json.dumps(ratings)

    # Positive-touch rate trends
    action_charts_html = _action_efficiency_charts(team_stats, chart_labels, 'chart-team-action')

    # Phase stats trends (BP%, SO%)
    bp_pcts = []
    so_pcts = []
    for m in team_stats:
        bp_total = m.get('bp_total', 0)
        bp_won = m.get('bp_won', 0)
        so_total = m.get('so_total', 0)
        so_won = m.get('so_won', 0)
        bp_pcts.append(round((bp_won / bp_total) * 100) if bp_total > 0 else None)
        so_pcts.append(round((so_won / so_total) * 100) if so_total > 0 else None)

    bp_json = json.dumps(bp_pcts)
    so_json = json.dumps(so_pcts)

    # Season totals
    season_data = aggregate_season_data(team_stats)
    team_efficiency = calculate_efficiency(season_data)
    season_card = build_card_html(
        f'{team_name} - {comp_label}', season_data, season_rating, 'team-summary-card'
    )

    # Earned vs. gifted points across the season (Phase 2). Only matches graded
    # with explicit outcome tokens carry a rival-error breakdown; sum those.
    graded_matches = [m for m in team_stats if m.get('points_won_rival_error') is not None]
    if graded_matches:
        season_earned = {
            'points_won': sum(m.get('points_won') or 0 for m in graded_matches),
            'points_won_kill': sum(m.get('points_won_kill') or 0 for m in graded_matches),
            'points_won_rival_error': sum(
                m.get('points_won_rival_error') or 0 for m in graded_matches
            ),
            'points_won_serve_error': sum(
                m.get('points_won_serve_error') or 0 for m in graded_matches
            ),
            'points_lost': sum(m.get('points_lost') or 0 for m in graded_matches),
        }
    else:
        season_earned = None
    earned_card = build_earned_points_card_html(season_earned)
    # Drop the attack-efficiency caveat only when every match is outcome-graded.
    all_graded = bool(team_stats) and len(graded_matches) == len(team_stats)

    # Match-by-match table
    match_rows = []
    for m in team_stats:
        opponent = m['match_title'].replace(team_prefix, '')
        rating = m['rating']
        r_color = _rating_color(rating)
        result = m.get('result', '')
        result_str = 'W' if result == 'W' else ('L' if result == 'L' else '-')
        result_color = (
            'var(--success)' if result == 'W' else ('var(--danger)' if result == 'L' else '#6b7280')
        )
        sets = m.get('set_scores', [])
        sets_str = ' / '.join(f'{v}-{r}' for v, r in sets) if sets else '-'
        href = f'{m["match_stem"]}.html'
        match_rows.append(
            f'<tr>'
            f'<td><a href="{href}" style="color:var(--primary);text-decoration:none;font-weight:500;">{opponent}</a></td>'
            f'<td style="color:{result_color};font-weight:600;">{result_str}</td>'
            f'<td style="color:{r_color};font-weight:600;">{rating}</td>'
            f'<td>{sets_str}</td>'
            f'</tr>'
        )
    match_table_html = ''.join(match_rows)

    r_color = _rating_color(season_rating)

    date_span = _date_span([m.get('match_date') for m in team_stats])
    span_line = f'<p>Fechas: {date_span}</p>\n    ' if date_span else ''

    objectives_html = _objectives_section_html(objectives)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{team_name} - {tournament_name}</title>
    <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  {_CHART_INTERACTION_JS}
  {_COLLAPSIBLE_JS}
</head>
<body>
{_THEME_TOGGLE}
<div class="container">
  {_back_link()}
  <div class="report-header">
    <h1><span style="-webkit-text-fill-color:initial;">🏐</span> {team_name} - {
        tournament_name
    }</h1>
    {span_line}<p>Generado: {generated_date}</p>
  </div>

  {objectives_html}
  {
        _section(
            'Resumen de ' + comp_label,
            f'''<div class="general-stats">
    <div class="stat-card"><div class="stat-value" style="color:{r_color}">{season_rating}</div><div class="stat-label">Rating {comp_label}</div></div>
    <div class="stat-card"><div class="stat-value">{matches_played}</div><div class="stat-label">Partidos</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--success);">{wins}W</div><div class="stat-label">Victorias</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--danger);">{losses}L</div><div class="stat-label">Derrotas</div></div>
  </div>''',
        )
    }

  {
        _section(
            'Progresión de Rating',
            f'''<div class="stat-card"><div class="card-body"><canvas id="chart-team-rating" height="250"></canvas></div></div>
  <script>
  (function() {{
    window.registerSeasonChart(new Chart(document.getElementById('chart-team-rating'), {{
      type: 'line',
      data: {{
        labels: {chart_labels},
        datasets: [
          {{ label: 'Rating Equipo', data: {chart_ratings}, borderColor: '#6366f1', backgroundColor: 'rgba(99,102,241,0.1)', fill: true, tension: 0.3 }}
        ]
      }},
      options: {{
        responsive: true,
        interaction: {{ mode: 'index', intersect: false }},
        scales: {{ y: {{ min: 4, max: 10 }} }},
        plugins: {{ tooltip: {{ callbacks: {{ label: ctx => ctx.dataset.label + ': ' + ctx.parsed.y }} }} }}
      }}
    }}));
  }})();
  </script>''',
        )
    }

  {
        _section(
            'Rendimiento de Puntos (Tendencia)',
            f'''<div style="font-size:0.82rem;color:#6b7280;margin-bottom:14px;line-height:1.7;">
    <span style="color:#f59e0b;font-weight:600;">Break Point %</span>: {_SCORING_DESCRIPTIONS['bp']}<br>
    <span style="color:#22c55e;font-weight:600;">Side-Out %</span>: {_SCORING_DESCRIPTIONS['so']}
  </div>
  <div class="stat-card"><div class="card-body"><canvas id="chart-points" height="250"></canvas></div></div>
  <script>
  (function() {{
    window.registerSeasonChart(new Chart(document.getElementById('chart-points'), {{
      type: 'line',
      data: {{
        labels: {chart_labels},
        datasets: [
          {{ label: 'Break Point %', data: {bp_json}, borderColor: '#f59e0b', fill: false, tension: 0.3, spanGaps: true }},
          {{ label: 'Side-Out %', data: {so_json}, borderColor: '#22c55e', fill: false, tension: 0.3, spanGaps: true }}
        ]
      }},
      options: {{
        responsive: true,
        interaction: {{ mode: 'index', intersect: false }},
        scales: {{ y: {{ min: 0, max: 100, ticks: {{ callback: v => v + '%' }} }} }},
        plugins: {{ tooltip: {{ callbacks: {{ label: ctx => ctx.dataset.label + ': ' + (ctx.parsed.y !== null ? ctx.parsed.y + '%' : '-') }} }} }}
      }}
    }}));
  }})();
  </script>''',
        )
    }

  {_section('Calidad de acciones por partido', action_charts_html)}

  {_section('Estadísticas Acumuladas', f'<div class="players-grid">{season_card}</div>')}

  {_section('Puntos: Ganados vs Regalados', f'<div class="players-grid">{earned_card}</div>')}

  {_section('Eficiencia por Fundamento', _efficiency_block_html(team_efficiency, all_graded))}

  {
        _section(
            'Detalle por Partido',
            f'''<div style="overflow-x:auto;">
    <table class="summary-table">
      <thead><tr><th>Rival</th><th>Resultado</th><th>Rating</th><th>Sets</th></tr></thead>
      <tbody>{match_table_html}</tbody>
    </table>
  </div>''',
        )
    }

  {_ACTION_FOOTNOTE_HTML}
  {_back_nav()}
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Players Intermediate Page
# ---------------------------------------------------------------------------

# Display order of positions for the players page grouping. Unknown codes are
# appended after these, in encounter order.
_POSITION_ORDER = ['S', 'OH', 'OPP', 'MB', 'L', 'U']

# Honesty caveat (Phase 2): a kill (A#) currently includes points won on rival
# errors, so attack efficiency reads slightly high until grade integrity lands.
_ATTACK_EFF_NOTE = 'La eficiencia de ataque incluye puntos por error rival (pendiente Fase 2).'


def _fmt_pct(value):
    """Format a 0..1 ratio as an integer percentage, or an em dash if None."""
    if value is None:
        return '—'
    return f'{round(value * 100)}%'


def _fmt_signed_pct(value):
    """Format a ratio in [-1, 1] as a signed integer percentage, or em dash if None."""
    if value is None:
        return '—'
    return f'{round(value * 100):+d}%'


def _headline_efficiency(pos_code, eff):
    """Pick the position-appropriate headline efficiency metric for display.

    Args:
        pos_code (str): Position code (e.g. 'OH', 'S', 'L').
        eff (dict): Output of calculate_efficiency().

    Returns:
        tuple[str, str, str]: (label, display_value, tooltip). tooltip may be ''.
    """
    if pos_code == 'L':
        return ('Recepción +', _fmt_pct(eff.get('reception_pos')), '')
    if pos_code == 'S':
        return ('Acomodo +', _fmt_pct(eff.get('set_pos')), '')
    return ('Eficiencia ataque', _fmt_signed_pct(eff.get('attack_eff')), _ATTACK_EFF_NOTE)


def _efficiency_block_html(eff, outcomes_graded=False):
    """Build the per-skill efficiency grid HTML from a calculate_efficiency() dict.

    Args:
        eff (dict): Output of calculate_efficiency().
        outcomes_graded (bool): When True, every contributing match was graded
            with explicit outcome tokens, so a kill (A#) is a true kill and the
            attack-efficiency caveat (Phase 2 / D7) is dropped.
    """
    cards = [
        ('Ataque (Efic.)', _fmt_signed_pct(eff['attack_eff'])),
        ('Recepción +', _fmt_pct(eff['reception_pos'])),
        ('Saque Ace', _fmt_pct(eff['serve_ace_pct'])),
        ('Saque Error', _fmt_pct(eff['serve_err_pct'])),
        ('Acomodo +', _fmt_pct(eff['set_pos'])),
        ('Bloqueos Punto', str(eff['block_kills'])),
    ]
    items = ''.join(
        f'<div class="stat-card"><div class="stat-value">{value}</div>'
        f'<div class="stat-label">{label}</div></div>'
        for label, value in cards
    )
    glossary_items = [
        (
            'Ataque (Efic.)',
            'Eficiencia de ataque = (ataques ganados − ataques error) ÷ total de ataques. '
            'Rango: −100% a +100%',
        ),
        (
            'Recepción +',
            'Porcentaje de recepciones buenas (perfectas o positivas) sobre el total. ',
        ),
        ('Acomodo +', 'Porcentaje de acomodos buenos sobre el total.'),
    ]
    glossary_rows = ''.join(
        f'<div style="margin-bottom:6px;"><strong style="color:#374151;">{label}:</strong> '
        f'<span style="color:#6b7280;">{desc}</span></div>'
        for label, desc in glossary_items
    )
    glossary = (
        f'<div style="margin-top:14px;font-size:0.8rem;line-height:1.5;">{glossary_rows}</div>'
    )
    note = (
        ''
        if outcomes_graded
        else f'<p style="color:#9ca3af;font-size:0.75rem;margin:12px 0 0;">* {_ATTACK_EFF_NOTE}</p>'
    )
    return f'<div class="general-stats">{items}</div>{glossary}{note}'


def render_players_page(player_summaries, generated_date):
    """Render the intermediate players listing page.

    Args:
        player_summaries (list[dict]): Per-player season summary dicts.
        generated_date (str): Date string for the header.

    Returns:
        str: Complete HTML document.
    """
    # Group players by position, then order groups by _POSITION_ORDER (unknown
    # codes last). Within each group, rank by season rating descending.
    groups = {}
    for ps in player_summaries:
        groups.setdefault(ps.get('position', 'U'), []).append(ps)
    ordered_codes = [c for c in _POSITION_ORDER if c in groups]
    ordered_codes += [c for c in groups if c not in _POSITION_ORDER]

    sections = []
    for code in ordered_codes:
        members = sorted(groups[code], key=lambda x: x['rating'], reverse=True)
        pos_label = POSITION_LABELS.get(code, 'Universal')
        p_cards = []
        for rank, ps in enumerate(members, start=1):
            display_name = ps.get('name', f'#{ps["player_num"]}')
            eff = ps.get('efficiency') or {}
            head_label, head_value, head_tip = _headline_efficiency(code, eff)
            tip_attr = f' title="{head_tip}"' if head_tip else ''
            p_cards.append(
                '<div class="match-card">'
                '<div class="card-header">'
                f'<span class="player-number">{display_name}</span>'
                f'{_rating_pill(ps["rating"])}'
                '</div>'
                '<div class="card-body">'
                f'<span class="position-badge">{pos_label} · {rank}.º</span>'
                f'<div class="metric-row"{tip_attr}><span>{head_label}</span><span>{head_value}</span></div>'
                f'<div class="metric-row"><span>Partidos</span><span>{ps["matches_played"]}</span></div>'
                f'<div class="metric-row"><span>Acciones totales</span><span>{ps["total_actions"]}</span></div>'
                f'<a href="player_{ps["player_num"]}.html" style="display:block;margin-top:14px;padding:8px 0;background:var(--primary);'
                f'color:white;text-align:center;border-radius:6px;text-decoration:none;font-weight:600;">Ver Detalle →</a>'
                '</div></div>'
            )
        sections.append(
            f'<h2 style="margin:28px 0 12px;font-size:1.1rem;">{pos_label} '
            f'<span style="color:#9ca3af;font-weight:400;font-size:0.85rem;">({len(members)})</span></h2>'
            f'<div class="players-grid">{"".join(p_cards)}</div>'
        )
    cards_html = ''.join(sections)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Jugadores - Volleyball Analytics</title>
    <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
</head>
<body>
{_THEME_TOGGLE}
<div class="container">
  <div class="page-header">
    <a href="index.html" class="back-link">← Inicio</a>
    <h1><span style="-webkit-text-fill-color:initial;">👥</span> Jugadores</h1>
  </div>
  <p style="color:#6b7280;font-size:0.85rem;margin:0 0 20px;">Generado: {generated_date}</p>
  {cards_html}
  {_back_nav()}
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Matches Intermediate Page
# ---------------------------------------------------------------------------


def render_matches_page(matches, generated_date):
    """Render the intermediate matches listing page.

    Args:
        matches (list[dict]): Ordered list of match metadata dicts.
        generated_date (str): Date string for the header.

    Returns:
        str: Complete HTML document.
    """
    cards = []
    for m in matches:
        title = m['title']
        rating = m['rating']
        tot = m['total_actions']
        pct = m['perfect_pct']
        href = m['file']
        result = m.get('result')
        set_scores = m.get('set_scores', [])

        if result == 'W':
            badge_html = '<span class="result-badge result-win">Victoria</span>'
        elif result == 'L':
            badge_html = '<span class="result-badge result-loss">Derrota</span>'
        else:
            badge_html = ''

        if set_scores:
            sets_str = ' / '.join(f'{v}-{r}' for v, r in set_scores)
            sets_html = f'<div class="metric-row"><span>Sets</span><span>{sets_str}</span></div>'
        else:
            sets_html = ''

        match_date = _format_iso_date(m.get('match_date'))
        date_html = (
            f'<div class="metric-row"><span>Fecha</span><span>{match_date}</span></div>'
            if match_date
            else ''
        )

        cards.append(
            f'<div class="match-card">'
            f'<div class="card-header">'
            f'<span class="player-number">{title}</span>'
            f'{_rating_pill(rating)}'
            f'</div>'
            f'<div class="card-body">'
            f'{badge_html}'
            f'{date_html}'
            f'{sets_html}'
            f'<div class="metric-row"><span>Acciones totales</span><span>{tot}</span></div>'
            f'<div class="metric-row"><span>Eficacia Perfecta</span><span style="color:var(--success);">{pct}%</span></div>'
            f'<a href="{href}" style="display:block;margin-top:14px;padding:8px 0;background:var(--primary);'
            f'color:white;text-align:center;border-radius:6px;text-decoration:none;font-weight:600;">Ver Reporte →</a>'
            f'</div></div>'
        )
    cards_html = ''.join(cards)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Partidos - Volleyball Analytics</title>
    <link rel="icon" href="../../favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
</head>
<body>
{_THEME_TOGGLE}
<div class="container">
  <div class="page-header">
    <a href="index.html" class="back-link">← Inicio</a>
    <h1><span style="-webkit-text-fill-color:initial;">🏐</span> Partidos</h1>
  </div>
  <p style="color:#6b7280;font-size:0.85rem;margin:0 0 20px;">Generado: {generated_date}</p>
  <div class="players-grid">{cards_html}</div>
  {_back_nav()}
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Root Index Page (team / tournament selector)
# ---------------------------------------------------------------------------


def render_root_index_page(datasets, generated_date):
    """Render the root landing page: hero, featured active datasets and other cards.

    Active datasets get a featured "En curso" card (KPI chips, latest-match
    scoreboard and section mini-tiles); every other dataset is a visible smaller
    card. The logger stays a secondary footer chip.

    Args:
        datasets (list[dict]): One dict per generated dataset, each with keys:
            'team' (str), 'tournament' (str), 'type' (str),
            'href', 'season_href', 'players_href', 'matches_href', 'latest_match'
            (None or a dict with 'title', 'href' and optional 'result',
            'set_scores', 'rating'), 'active', optional raw 'objectives', and
            rating/record/count. Missing active is treated as False for older callers.
        generated_date (str): Date string displayed in the page header.

    Returns:
        str: A complete HTML document string.
    """
    active = [dataset for dataset in datasets if dataset.get('active') is True]
    others = [dataset for dataset in datasets if dataset.get('active') is not True]

    def esc(value):
        return _html_escape(str(value))

    def esc_href(value):
        return _html_escape(str(value or '#'), quote=True)

    def emoji(symbol, extra_class='hub-emoji'):
        return f'<span class="{extra_class}" aria-hidden="true">{symbol}</span>'

    def type_parts(ds):
        return ('🤝', 'Amistosos') if ds.get('type') == 'friendly' else ('🏆', 'Torneo')

    def record(ds):
        return f'{esc(ds.get("wins", 0))}W - {esc(ds.get("losses", 0))}L'

    def int_or_zero(value):
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def set_scores_html(pairs):
        if not isinstance(pairs, list | tuple):
            return ''
        sets = []
        for number, pair in enumerate(pairs, start=1):
            if not isinstance(pair, list | tuple) or len(pair) != 2:
                continue
            if any(
                not isinstance(score, int | str)
                or isinstance(score, bool)
                or not str(score).strip()
                for score in pair
            ):
                continue
            sets.append(
                f'<li class="hub-score-set" value="{number}">'
                f'<span class="hub-set-label">Set {number}</span> '
                f'<span class="hub-set-value">{esc(pair[0])}-{esc(pair[1])}</span></li>'
            )
        if not sets:
            return ''
        return (
            '<div class="hub-score-sets"><span class="hub-sets-label">Marcador por set:</span>'
            f'<ol class="hub-set-list">{"".join(sets)}</ol></div>'
        )

    def scoreboard_html(latest):
        if not latest or not latest.get('href'):
            return ''
        result = latest.get('result')
        if result == 'W':
            badge = '<span class="result-badge result-win">Victoria</span>'
        elif result == 'L':
            badge = '<span class="result-badge result-loss">Derrota</span>'
        else:
            badge = ''
        match_rating = latest.get('rating')
        rating_html = (
            f'<span class="hub-score-rating">Rating {_rating_pill(match_rating)}</span>'
            if match_rating is not None and str(match_rating).strip()
            else ''
        )
        meta = badge + rating_html
        if meta:
            meta = f'<span class="hub-score-meta">{meta}</span>'
        return (
            f'<a class="hub-score" href="{esc_href(latest["href"])}">'
            '<div class="hub-score-header">'
            '<span class="hub-score-label">Último partido</span>'
            f'<span class="hub-score-title">{esc(latest.get("title", ""))}</span>'
            f'{meta}</div>{set_scores_html(latest.get("set_scores"))}</a>'
        )

    def featured_card(ds):
        type_emoji, type_label = type_parts(ds)
        rating = ds.get('rating', 0.0)
        identity = f'{esc(ds.get("team", ""))} · {esc(ds.get("tournament", ""))}'
        if ds.get('season_href'):
            first_tile = (ds['season_href'], '📊', 'Temporada')
        else:
            first_tile = (ds.get('href'), '🏠', 'Equipo')
        tiles = [first_tile]
        if ds.get('players_href'):
            tiles.append((ds['players_href'], '👥', 'Jugadores'))
        if ds.get('matches_href'):
            tiles.append((ds['matches_href'], '📅', 'Partidos'))
        tiles_html = ''.join(
            f'<a class="hub-mini-tile" href="{esc_href(href)}">'
            f'{emoji(symbol, "hub-mini-icon")}<span>{label}</span></a>'
            for href, symbol, label in tiles
        )
        goals = _normalize_objectives(ds.get('objectives'))
        objective_kpi = ''
        if goals:
            met = sum(goal['met'] for goal in goals)
            label = 'objetivo cumplido' if len(goals) == 1 else 'objetivos cumplidos'
            objective_kpi = (
                f'<li class="hub-kpi"><span class="hub-kpi-value">{met} de {len(goals)}</span> '
                f'<span class="hub-kpi-label">{label}</span></li>'
            )
        return (
            '<article class="hub-feature">'
            '<div class="hub-feature-top">'
            f'<span class="hub-status">{emoji("●", "hub-status-dot")}En curso</span>'
            f'<span class="hub-feature-type">{emoji(type_emoji)} {type_label}</span>'
            '</div>'
            f'<h2 class="hub-feature-title"><a href="{esc_href(ds.get("href"))}">{identity}</a></h2>'
            '<ul class="hub-kpis">'
            f'<li class="hub-kpi"><span class="hub-kpi-value">{_rating_pill(rating)}</span>'
            '<span class="hub-kpi-label">Rating</span></li>'
            f'<li class="hub-kpi"><span class="hub-kpi-value">{record(ds)}</span>'
            '<span class="hub-kpi-label">Récord</span></li>'
            f'{objective_kpi}</ul>'
            f'{scoreboard_html(ds.get("latest_match"))}'
            f'<nav class="hub-mini-tiles" aria-label="Secciones de {identity}">{tiles_html}</nav>'
            '</article>'
        )

    current_html = ''
    if active:
        grid_class = 'hub-current-grid'
        if len(active) > 1:
            grid_class += ' hub-current-grid--multiple'
        current_html = (
            '<section class="hub-current" aria-label="En curso">'
            f'<div class="{grid_class}">{"".join(featured_card(ds) for ds in active)}</div>'
            '</section>'
        )

    # Group other datasets by team (first-seen order), tournaments before friendlies.
    teams = {}
    for ds in others:
        teams.setdefault(ds.get('team', ''), []).append(ds)
    ordered_others = []
    for team_datasets in teams.values():
        ordered_others.extend(item for item in team_datasets if item.get('type') != 'friendly')
        ordered_others.extend(item for item in team_datasets if item.get('type') == 'friendly')

    other_cards = []
    for ds in ordered_others:
        type_emoji, _ = type_parts(ds)
        rating = ds.get('rating', 0.0)
        other_cards.append(
            f'<a class="hub-other-card" href="{esc_href(ds.get("href"))}">'
            f'{emoji(type_emoji, "hub-other-icon")}'
            '<span class="hub-other-body">'
            f'<span class="hub-other-title">{esc(ds.get("team", ""))} · '
            f'{esc(ds.get("tournament", ""))}</span>'
            f'<span class="hub-other-meta">Rating {_rating_pill(rating)} · {record(ds)}</span>'
            '</span></a>'
        )
    other_html = ''
    if other_cards:
        other_heading = 'Otros equipos y torneos' if active else 'Equipos y torneos'
        other_html = (
            '<section class="hub-other-section" aria-labelledby="hub-other-title">'
            f'<h2 id="hub-other-title" class="hub-section-title">{other_heading}</h2>'
            f'<div class="hub-other-grid">{"".join(other_cards)}</div></section>'
        )

    empty_html = '<p class="hub-empty">Aún no hay datos disponibles.</p>' if not datasets else ''
    total_matches = sum(int_or_zero(ds.get('matches_played', 0)) for ds in datasets)
    matches_label = 'partido analizado' if total_matches == 1 else 'partidos analizados'

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Volleyball Analytics</title>
    <link rel="icon" href="favicon.ico" sizes="any">
  <link rel="stylesheet" href="styles.css">
  {_THEME_BOOT}
</head>
<body class="hub-page hub-root">
{_THEME_TOGGLE}
<div class="container">
  <header class="hub-hero hub-root-hero">
    <h1><span class="hub-hero-emoji" aria-hidden="true">🏐</span> Volleyball Analytics</h1>
    <p class="hub-subtitle">Resultados y estadísticas · {total_matches} {matches_label} · Generado: {_html_escape(str(generated_date))}</p>
  </header>
  {current_html}
  {other_html}
  {empty_html}
  <footer class="hub-tools"><h2>Herramientas</h2>
    <a class="hub-tool-chip" href="logger/index.html"><span aria-hidden="true">✍️</span> Registro de partido</a>
  </footer>
</div>
</body>
</html>"""


def render_not_found_page(generated_date):
    """Render the site-wide 404 page served for any missing URL.

    Uses root-absolute asset and link paths (/styles.css, /favicon.ico, /)
    because the page is served for misses at any URL depth, where the
    depth-relative paths of the other pages would resolve incorrectly.

    Args:
        generated_date (str): Build date 'DD/MM/YYYY' shown in the subtitle.

    Returns:
        str: Full HTML document for docs/404.html.
    """
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Página no encontrada · Volleyball Analytics</title>
  <link rel="icon" href="/favicon.ico" sizes="any">
  <link rel="stylesheet" href="/styles.css">
  {_THEME_BOOT}
</head>
<body>
{_THEME_TOGGLE}
<div class="container">
  <div class="hub-hero">
    <h1><span style="-webkit-text-fill-color:initial;">🏐</span> 404</h1>
    <p class="hub-subtitle">Página no encontrada · Generado: {generated_date}</p>
  </div>
  <div class="stat-card"><div class="card-body" style="text-align:center;">
    <p style="color:var(--text-muted);margin:0 0 18px;">La página que buscas no existe o fue movida.</p>
    <a href="/" class="btn-primary" style="display:inline-flex;align-items:center;gap:8px;padding:12px 22px;border-radius:10px;font-weight:700;text-decoration:none;">🏠 Volver al inicio</a>
  </div></div>
</div>
</body>
</html>"""
