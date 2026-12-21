"""Top-down SVG of a rally's trajectories (standard library only; a review aid, not site output).

Without air drag a flight's floor projection is a straight line, so each segment is drawn
from its origin (the toucher's feet, or the fitted ball position) to its destination, with
the landing's 1-sigma ellipse and the net crossing marked. Colors: own team blue, opponent
red, unknown grey; dashed segments need review.
"""

from html import escape

from video_ai.court import (
    ATTACK_LINE_FROM_NET_M,
    CENTER_Y_M,
    COURT_LENGTH_M,
    COURT_WIDTH_M,
)

SCALE = 28.0
PAD_M = 3.5
TEAM_COLORS = {'own': '#1f6fb4', 'opponent': '#c62828', 'unknown': '#757575'}


def _x(x):
    return round((x + PAD_M) * SCALE, 1)


def _y(y):
    # Court y = 0 (near endline, the camera's side) is at the bottom of the drawing.
    return round((COURT_LENGTH_M + PAD_M - y) * SCALE, 1)


def _court():
    width = COURT_WIDTH_M * SCALE
    height = COURT_LENGTH_M * SCALE
    parts = [
        f'<rect x="{_x(0)}" y="{_y(COURT_LENGTH_M)}" width="{width}" height="{height}" '
        'fill="#f3e3c3" stroke="#333" stroke-width="2"/>',
        f'<line x1="{_x(-1)}" y1="{_y(CENTER_Y_M)}" x2="{_x(COURT_WIDTH_M + 1)}" '
        f'y2="{_y(CENTER_Y_M)}" stroke="#111" stroke-width="4"/>',
    ]
    for y in (CENTER_Y_M - ATTACK_LINE_FROM_NET_M, CENTER_Y_M + ATTACK_LINE_FROM_NET_M):
        parts.append(
            f'<line x1="{_x(0)}" y1="{_y(y)}" x2="{_x(COURT_WIDTH_M)}" y2="{_y(y)}" '
            'stroke="#333" stroke-width="1.5"/>'
        )
    for label, y in (('cerca', -1.2), ('lejos', COURT_LENGTH_M + 1.2)):
        parts.append(
            f'<text x="{_x(COURT_WIDTH_M / 2)}" y="{_y(y)}" text-anchor="middle" '
            f'font-size="13" fill="#555">{label}</text>'
        )
    return parts


def _point(segment, end):
    if end == 'origin':
        xy = segment['origin']['court_xy_m']
        if xy is None and segment['fit']:
            xy = segment['fit']['p0_m'][:2]
        return xy
    return segment['destination']['court_xy_m']


def render_rally(doc, contacts_doc=None):
    """Return the SVG text for one trajectories document.

    Args:
        doc (dict): A valid trajectories document.
        contacts_doc (dict | None): Its contacts document, for team colors and jersey labels.
    """
    contacts = {c['id']: c for c in (contacts_doc or {}).get('contacts', [])}
    width = round((COURT_WIDTH_M + 2 * PAD_M) * SCALE)
    height = round((COURT_LENGTH_M + 2 * PAD_M) * SCALE)
    rally = (doc.get('rally') or {}).get('rally_id') or ''
    title = f'{doc["match_file"]} set {doc["set_index"]} {rally.split(":")[-1]}'
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="sans-serif">',
        f'<title>{escape(title)}</title>',
        f'<rect width="{width}" height="{height}" fill="#fff"/>',
        *_court(),
        f'<text x="8" y="18" font-size="13" fill="#222">{escape(title)}</text>',
    ]
    for segment in doc['segments']:
        contact = contacts.get(segment['contact_id'], {})
        color = TEAM_COLORS.get(contact.get('team'), TEAM_COLORS['unknown'])
        start = _point(segment, 'origin')
        end = _point(segment, 'destination')
        dash = ' stroke-dasharray="6 4"' if segment['needs_review'] else ''
        if start and end:
            parts.append(
                f'<line x1="{_x(start[0])}" y1="{_y(start[1])}" x2="{_x(end[0])}" '
                f'y2="{_y(end[1])}" stroke="{color}" stroke-width="2.5"{dash}>'
                f'<title>{escape(_describe(segment))}</title></line>'
            )
        if start:
            who = contact.get('jersey') or contact.get('team', '?')[:3]
            label = f'{segment["contact_id"]}:{who}'
            parts.append(
                f'<circle cx="{_x(start[0])}" cy="{_y(start[1])}" r="5" fill="{color}"/>'
                f'<text x="{_x(start[0]) + 7}" y="{_y(start[1]) - 6}" font-size="12" '
                f'fill="{color}">{escape(label)}</text>'
            )
        crossing = segment['net_crossing']
        if crossing:
            parts.append(
                f'<circle cx="{_x(crossing["x_m"])}" cy="{_y(CENTER_Y_M)}" r="4" fill="#fff" '
                f'stroke="{color}" stroke-width="2"/>'
            )
        dest = segment['destination']
        if dest['kind'] in ('floor', 'out_of_view') and end:
            sigma = dest['sigma_xy_m'] or [0.0, 0.0]
            parts.append(
                f'<ellipse cx="{_x(end[0])}" cy="{_y(end[1])}" '
                f'rx="{max(3.0, sigma[0] * SCALE):.1f}" ry="{max(3.0, sigma[1] * SCALE):.1f}" '
                f'fill="none" stroke="{color}" stroke-width="1.5"{dash}/>'
            )
            size = 6
            parts.append(
                f'<path d="M{_x(end[0]) - size} {_y(end[1]) - size}l{2 * size} {2 * size}'
                f'M{_x(end[0]) - size} {_y(end[1]) + size}l{2 * size} {-2 * size}" '
                f'stroke="{color}" stroke-width="2.5"/>'
            )
    parts.append('</svg>')
    return '\n'.join(parts) + '\n'


def _describe(segment):
    dest = segment['destination']
    zone = dest['zone']
    text = f'#{segment["contact_id"]} -> {dest["kind"]}'
    if zone['region'] == 'court':
        text += f' zone {zone["number"]} ({zone["side"]})'
    elif zone['region'] == 'out':
        text += f' out {zone["out_kind"]} ({zone["side"]})'
    if segment['fit']:
        text += f', apex {segment["fit"]["apex_height_m"]} m'
    if segment['review_reasons']:
        text += ', ' + ', '.join(segment['review_reasons'])
    return text
