/* Read-only spectator playback. Statistics are computed exclusively in Python. */
(function () {
    'use strict';

    function finite(value) {
        return typeof value === 'number' && Number.isFinite(value);
    }

    function snapshotIndex(set, time) {
        var low = 0;
        var high = set.rallies.length;
        while (low < high) {
            var middle = Math.floor((low + high) / 2);
            if (set.rallies[middle].end <= time) low = middle + 1;
            else high = middle;
        }
        return low;
    }

    function nextRally(set, time) {
        return set.rallies.find(function (rally) { return rally.start > time; }) || null;
    }

    function repeatRally(set, time) {
        // At shared boundaries choose the new active interval, not the old one.
        var active = set.rallies.find(function (rally) {
            return rally.start <= time && time < rally.end;
        });
        var index = snapshotIndex(set, time);
        return active || (index ? set.rallies[index - 1] : null);
    }

    function touchEventIndex(events, time) {
        if (!Array.isArray(events) || !events.length || time < events[0].t) return -1;
        var low = 0;
        var high = events.length;
        while (low < high) {
            var middle = Math.floor((low + high) / 2);
            if (events[middle].t <= time) low = middle + 1;
            else high = middle;
        }
        return low - 1;
    }

    function effectiveSnapshot(set, index, time, available) {
        var base = set.snapshots[index];
        if (!available || !Array.isArray(set.touch_events) || index >= set.rallies.length) {
            return {snapshot: base, touchIndex: -1};
        }
        var events = set.touch_events[index];
        var touchIndex = touchEventIndex(events, time);
        if (touchIndex < 0) return {snapshot: base, touchIndex: -1};
        var event = events[touchIndex];
        var overrides = {};
        event.players.forEach(function (row) { overrides[row.number] = row; });
        var players = base.players.map(function (row) {
            return Object.prototype.hasOwnProperty.call(overrides, row.number) ?
                overrides[row.number] : row;
        });
        return {
            snapshot: {
                score: base.score,
                longest: base.longest,
                team: event.team,
                players: players
            },
            touchIndex: touchIndex
        };
    }

    function validCounts(row) {
        return row && typeof row === 'object' &&
            ['touches', 'points', 'aces', 'kills', 'blocks', 'errors'].every(function (key) {
                return Number.isInteger(row[key]) && row[key] >= 0;
            }) && (row.rating === null || (finite(row.rating) &&
                row.rating >= 1 && row.rating <= 10)) &&
            (row.attack_efficiency === null || (finite(row.attack_efficiency) &&
                Math.abs(row.attack_efficiency) <= 1));
    }

    function validTouchEvents(set) {
        if (!Array.isArray(set.touch_events) ||
                set.touch_events.length !== set.rallies.length) return false;
        var knownPlayers = {};
        set.snapshots[0].players.forEach(function (row) { knownPlayers[row.number] = true; });
        return set.touch_events.every(function (events, index) {
            if (!Array.isArray(events)) return false;
            var minT = index > 0 ? set.rallies[index - 1].end - 1e-6 : 0;
            var maxT = set.rallies[index].end;
            var prevT = null;
            return events.every(function (ev) {
                if (!ev || typeof ev !== 'object' || !finite(ev.t) ||
                        ev.t < minT || ev.t >= maxT ||
                        (prevT !== null && ev.t <= prevT) ||
                        !validCounts(ev.team) || !Array.isArray(ev.players)) return false;
                prevT = ev.t;
                return ev.players.every(function (row) {
                    return row && typeof row.number === 'string' &&
                        Object.prototype.hasOwnProperty.call(knownPlayers, row.number) &&
                        validCounts(row);
                });
            });
        });
    }

    function validatePayload(payload) {
        if (!payload || !Array.isArray(payload.sets) || !payload.sets.length ||
                !payload.names || typeof payload.names !== 'object') return false;
        return payload.sets.every(function (set) {
            if (!set || typeof set.id !== 'string' ||
                    !/^[A-Za-z0-9_-]{11}$/.test(set.video_id) ||
                    !Number.isInteger(set.number) || set.number < 1 ||
                    !Array.isArray(set.start_score) || set.start_score.length !== 2 ||
                    !set.start_score.every(function (value) {
                        return Number.isInteger(value) && value >= 0;
                    }) ||
                    !Array.isArray(set.rallies) || !set.rallies.length ||
                    !Array.isArray(set.snapshots) ||
                    set.snapshots.length !== set.rallies.length + 1) return false;
            var previous = 0;
            var ids = {};
            var valid = set.rallies.every(function (rally) {
                if (!rally || typeof rally.id !== 'string' || ids[rally.id] ||
                        !Number.isInteger(rally.number) || rally.number < 1 ||
                        !finite(rally.start) || !finite(rally.end) ||
                        rally.start < previous || rally.end < rally.start) return false;
                previous = rally.end;
                ids[rally.id] = true;
                return true;
            });
            var validSnapshots = valid && set.snapshots.every(function (snapshot, index) {
                if (!snapshot || !Array.isArray(snapshot.score) || snapshot.score.length !== 2 ||
                        !snapshot.score.every(function (value) {
                            return Number.isInteger(value) && value >= 0;
                        }) || snapshot.score[0] + snapshot.score[1] !==
                            index + set.start_score[0] + set.start_score[1] ||
                        snapshot.score.some(function (value, side) {
                            return value < set.start_score[side] ||
                                (index === 0 && value !== set.start_score[side]);
                        }) ||
                        !snapshot.team || !Array.isArray(snapshot.players)) return false;
                return (index !== 0 || (snapshot.team.touches === 0 &&
                    snapshot.longest === null && snapshot.players.every(function (row) {
                        return row && row.touches === 0 && row.rating === null;
                    }))) && validCounts(snapshot.team) && snapshot.players.every(function (row) {
                    return row && /^\d+$/.test(row.number) && validCounts(row);
                }) && (snapshot.longest === null || (
                    typeof snapshot.longest === 'object' &&
                    set.rallies.slice(0, index).some(function (rally) {
                        return rally.id === snapshot.longest.id &&
                            rally.start === snapshot.longest.start &&
                            rally.end - rally.start === snapshot.longest.duration;
                    })));
            });
            if (!validSnapshots) return false;
            if (set.touch_events !== undefined && !validTouchEvents(set)) {
                // Fall back to rally-end updates rather than failing the whole watch page.
                delete set.touch_events;
            }
            return true;
        });
    }

    function Controller(payload, update, failure) {
        this.payload = payload;
        this.update = update;
        this.failure = failure;
        this.index = 0;
        this.player = null;
        this.ready = false;
        this.failed = false;
        this.pending = false;
        this.playingIntent = false;
    }

    Controller.prototype.set = function () { return this.payload.sets[this.index]; };
    Controller.prototype.fail = function (message) {
        this.failed = true;
        this.ready = false;
        this.failure(message);
    };
    Controller.prototype.time = function () {
        if (!this.ready || this.failed || !this.player) return null;
        try {
            var data = this.player.getVideoData();
            if (!data || data.video_id !== this.set().video_id) {
                if (!this.pending) {
                    this.fail('El video activo no corresponde al set seleccionado.');
                }
                return null;
            }
            var time = this.player.getCurrentTime();
            if (this.pending && time !== 0) return null;
            return finite(time) && time >= 0 ? time : null;
        } catch (error) {
            this.fail('Se perdió la conexión con el reproductor. Abre el video en YouTube.');
            return null;
        }
    };
    Controller.prototype.reconcile = function () {
        var time = this.time();
        if (this.failed) return;
        if (time === null) {
            this.update(this.set(), 0, 0, false, 'Esperando al video seleccionado; sin sincronización.');
            return;
        }
        this.pending = false;
        var state;
        try { state = this.player.getPlayerState(); } catch (error) {
            this.fail('Se perdió la conexión con el reproductor. Abre el video en YouTube.');
            return;
        }
        if (state === 1) this.playingIntent = true;
        if (state === 2 || state === 5 || state === 0) this.playingIntent = false;
        var message = state === 3 ? 'Cargando video; sincronización en espera.' :
            (state === 1 ? 'Reproduciendo; estadísticas sincronizadas.' :
                'Video en pausa; estadísticas sincronizadas.');
        this.update(this.set(), snapshotIndex(this.set(), time), time, true, message, state === 1);
    };
    Controller.prototype.attach = function (player) {
        this.player = player;
        this.ready = true;
        // A selector change may have happened while the IFrame was loading.
        try {
            var data = player.getVideoData();
            if (!data || data.video_id !== this.set().video_id) {
                this.pending = true;
                player.cueVideoById({videoId: this.set().video_id, startSeconds: 0});
            }
        } catch (error) {
            this.fail('No se pudo preparar el video seleccionado. Abre el video en YouTube.');
            return;
        }
        this.reconcile();
    };
    Controller.prototype.switchSet = function (index) {
        if (!Number.isInteger(index) || index < 0 || index >= this.payload.sets.length) return;
        this.index = index;
        this.pending = true;
        this.playingIntent = false;
        this.update(this.set(), 0, 0, false, 'Cargando set; estadísticas en cero.');
        if (this.ready && !this.failed) {
            try {
                this.player.cueVideoById({videoId: this.set().video_id, startSeconds: 0});
            } catch (error) {
                this.fail('No se pudo cargar el set. Abre el video en YouTube.');
            }
        }
    };
    Controller.prototype.seek = function (action, id) {
        var time = this.time();
        if (!this.ready || this.failed || this.pending) return;
        try {
            var state = this.player.getPlayerState();
            var neverStarted = state === -1 || state === 5;
            var missingTime = time === null;
            if (missingTime) {
                if (!neverStarted) return;
                var data = this.player.getVideoData();
                if (!data || data.video_id !== this.set().video_id) return;
                time = 0;
            }
            var set = this.set();
            var rally = null;
            if (missingTime && (action === 'next' || action === 'repeat')) {
                // First-load clocks may be unavailable, even for a rally at zero.
                rally = set.rallies[0];
            } else {
                if (action === 'next') rally = nextRally(set, time);
                if (action === 'repeat') rally = repeatRally(set, time);
            }
            if (action === 'rally') {
                rally = set.rallies.find(function (item) { return item.id === id; });
            }
            if (!rally) return;
            var playing = neverStarted || state === 1 || (state === 3 && this.playingIntent);
            this.player.seekTo(rally.start, true);
            if (playing) this.player.playVideo();
            else this.player.pauseVideo();
            // seekTo is asynchronous: display only what the actual clock confirms.
            this.reconcile();
            // The first play request can still report cued until the API responds.
            if (neverStarted && !this.failed) this.playingIntent = true;
        } catch (error) {
            this.fail('No se pudo navegar por el video. Abre el video en YouTube.');
        }
    };

    function courtAsset(data, set) {
        if (!data || data.kind !== 'va-court-set' || data.schema_version !== 1 ||
                data.set !== set.number || data.video_id !== set.video_id || data.hz !== 5 ||
                !Array.isArray(data.rallies)) throw new Error('Invalid court set');
        var points = function (values, size) {
            return Array.isArray(values) && values.length === size && values.every(finite);
        };
        var result = new Map();
        var prevEnds = new Map();
        var runningEnd = 0;
        set.rallies.forEach(function (rally) {
            prevEnds.set(rally.id, runningEnd);
            runningEnd = rally.end;
        });
        data.rallies.forEach(function (item) {
            var source = item && set.rallies.find(function (rally) { return rally.id === item.rally_id; });
            var prevEnd = source ? prevEnds.get(source.id) : 0;
            var minT0 = source ? Math.max(0, prevEnd, source.start - 10) : 0;
            var validT0 = source && finite(item.t0) &&
                item.t0 >= minT0 - 1e-8 && item.t0 <= source.start + 1e-8;
            function inWindow(t) { return finite(t) && item.t0 - 1e-8 <= t && t <= source.end + 1e-8; }
            if (!source || result.has(source.id) || !validT0 || item.end !== source.end ||
                    !Array.isArray(item.players) || !Array.isArray(item.ball) ||
                    !Array.isArray(item.touches) || !Array.isArray(item.net_crossings) ||
                    !item.players.every(function (player) {
                        return player && (player.team === 'own' || player.team === 'opponent') &&
                            (player.jersey === null || typeof player.jersey === 'string') &&
                            Array.isArray(player.xy_dm) && player.xy_dm.every(function (p) {
                                return p === null || points(p, 2);
                            });
                    }) || !item.ball.every(function (piece) {
                        return piece && inWindow(piece.from_t) && inWindow(piece.to_t) &&
                            piece.from_t < piece.to_t && piece.fit && finite(piece.fit.t0) &&
                            points(piece.fit.p0_m, 3) && points(piece.fit.v0_mps, 3);
                    }) || !item.touches.every(function (mark, index) {
                        return mark && inWindow(mark.t) &&
                            (index === 0 || mark.t >= item.touches[index - 1].t) &&
                            (mark.team === 'own' || mark.team === 'opponent' || mark.team === 'unknown') &&
                            (mark.jersey === null || typeof mark.jersey === 'string') &&
                            (mark.court_xy_m === null || points(mark.court_xy_m, 2)) &&
                            (mark.source === 'review' || mark.source === 'log_aligned' ||
                                mark.source === 'model');
                    }) || !item.net_crossings.every(function (mark) {
                        return mark && inWindow(mark.t) && finite(mark.x_m);
                    }) || (item.landing !== null && (!item.landing || !inWindow(item.landing.t) ||
                        !points(item.landing.court_xy_m, 2) ||
                        (item.landing.source !== 'human' && item.landing.source !== 'model')))) throw new Error('Invalid court rally');
            result.set(source.id, {item: item, rally: source});
        });
        result.netHeight = (data.court && finite(data.court.net_height_m) &&
            data.court.net_height_m > 0) ? data.court.net_height_m : 2.24;
        return result;
    }

    function project3d(x, y, z) {
        var dx = x - 4.5;
        var dy = y + 20.0;
        var dz = (z || 0) - 14.0;
        var fy = 0.910151392;
        var fz = -0.414275806;
        var depth = Math.max(2, dy * fy + dz * fz);
        var yc = dy * (-fz) + dz * fy;
        var scale = 24.0 / depth;
        return {u: 4.5 + scale * dx, v: 12.0 - scale * yc, scale: scale, depth: depth};
    }

    function ballPoint3d(piece, time) {
        var dt = time - piece.fit.t0;
        var x = piece.fit.p0_m[0] + piece.fit.v0_mps[0] * dt;
        var y = piece.fit.p0_m[1] + piece.fit.v0_mps[1] * dt;
        var g = (finite(piece.fit.g_mps2) && piece.fit.g_mps2 > 0) ? piece.fit.g_mps2 : 9.81;
        var rawZ = piece.fit.p0_m[2] + piece.fit.v0_mps[2] * dt - 0.5 * g * dt * dt;
        var hasHeight = !piece.needs_review && finite(piece.fit.p0_m[2]) &&
            finite(piece.fit.v0_mps[2]) && finite(rawZ);
        return {x: x, y: y, z: hasHeight ? Math.max(0, rawZ) : 0, flat: !hasHeight};
    }

    function playerPoint(samples, offset, stepped) {
        var index = Math.floor(offset + 1e-8);
        var a = samples[index];
        if (!a) return null;
        var fraction = Math.max(0, offset - index);
        var b = samples[index + 1];
        if (stepped || !b) return [a[0] / 10, a[1] / 10, stepped ? 1 : 1 - fraction];
        return [(a[0] + (b[0] - a[0]) * fraction) / 10,
            (a[1] + (b[1] - a[1]) * fraction) / 10, 1];
    }

    function ballPoint(piece, time) {
        var dt = time - piece.fit.t0;
        return piece.fit.p0_m.slice(0, 2).map(function (position, axis) {
            return position + piece.fit.v0_mps[axis] * dt;
        });
    }

    function createCourtView(panel, readTime) {
        var art = document.getElementById('replay-court-art');
        var bg = document.getElementById('replay-court-bg');
        var marks = document.getElementById('replay-court-marks');
        var status = document.getElementById('replay-court-status');
        var latestTouch = document.getElementById('replay-court-touch');
        var modeButtons = Array.prototype.slice.call(panel.querySelectorAll('.replay-court-mode'));
        var legend3d = Array.prototype.slice.call(panel.querySelectorAll('.replay-court-legend-3d'));
        var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
        var mode = '2d';
        try {
            var savedMode = window.localStorage.getItem('va-court-mode');
            if (savedMode === '2d' || savedMode === '3d') mode = savedMode;
        } catch (error) {}
        var cache = new Map();
        var current = null;
        var frame = null;
        var suspended = false;
        var lastTime = null;
        var lastBgMode = null;

        function setText(node, value) {
            if (node.textContent !== value) node.textContent = value;
        }
        function clear(message) {
            if (marks.firstChild) marks.replaceChildren();
            setText(status, message);
            setText(latestTouch, '');
            lastTime = null;
        }
        function svg(group, tag, klass, attrs, value) {
            var node = document.createElementNS('http://www.w3.org/2000/svg', tag);
            node.setAttribute('class', klass);
            Object.keys(attrs).forEach(function (key) { node.setAttribute(key, attrs[key]); });
            if (value !== undefined) node.textContent = value;
            group.append(node);
        }
        function circle(group, klass, point, radius, opacity) {
            if (point.every(finite)) {
                svg(group, 'circle', klass, {cx: point[0], cy: 18 - point[1], r: radius, opacity: opacity});
            }
        }
        function ptsAttr(coords) {
            return coords.map(function (pt) {
                return pt.u.toFixed(2) + ',' + pt.v.toFixed(2);
            }).join(' ');
        }
        function paintBackground() {
            if (!bg || lastBgMode === mode) return;
            lastBgMode = mode;
            var group = document.createDocumentFragment();
            if (mode === '3d') {
                var floorPts = [
                    project3d(0, 0, 0), project3d(9, 0, 0),
                    project3d(9, 18, 0), project3d(0, 18, 0)
                ];
                svg(group, 'polygon', 'replay-court-floor', {points: ptsAttr(floorPts)});
                var lineSegs = [
                    [0, 6, 9, 6], [0, 9, 9, 9], [0, 12, 9, 12]
                ].map(function (seg) {
                    var a = project3d(seg[0], seg[1], 0);
                    var b = project3d(seg[2], seg[3], 0);
                    return 'M' + a.u.toFixed(2) + ' ' + a.v.toFixed(2) +
                        'L' + b.u.toFixed(2) + ' ' + b.v.toFixed(2);
                }).join(' ');
                svg(group, 'path', 'replay-court-lines', {d: lineSegs});
            } else {
                svg(group, 'rect', 'replay-court-floor', {x: 0, y: 0, width: 9, height: 18});
                svg(group, 'path', 'replay-court-lines', {d: 'M0 6H9 M0 12H9'});
                svg(group, 'path', 'replay-court-net', {d: 'M-0.4 9H9.4'});
            }
            bg.replaceChildren(group);
        }
        function applyModeUI() {
            modeButtons.forEach(function (button) {
                button.setAttribute('aria-pressed', String(button.dataset.courtMode === mode));
            });
            legend3d.forEach(function (node) { node.hidden = mode !== '3d'; });
            if (art) {
                art.setAttribute('aria-label', mode === '3d' ?
                    'Cancha en perspectiva 3D aproximada' : 'Cancha vista desde arriba');
            }
            paintBackground();
        }
        function touchSourceLabel(source) {
            if (source === 'review') return 'revisado';
            if (source === 'log_aligned') return 'alineado al registro';
            return 'estimado';
        }
        function touchMessage(mark) {
            if (!mark) return '';
            var who;
            if (mark.team === 'own') {
                who = typeof mark.jersey === 'string' ? '#' + mark.jersey : 'equipo';
            } else if (mark.team === 'opponent') {
                who = 'rival';
            } else {
                who = 'sin identificar';
            }
            return 'Último toque: ' + who + ' · ' + touchSourceLabel(mark.source) + '.';
        }
        function courtEntryAt(asset, set, time) {
            var active = repeatRally(set, time);
            var entry = active && asset.get(active.id);
            if (entry && entry.item.t0 <= time && time <= active.end + 1) {
                return {rally: active, item: entry.item};
            }
            var found = null;
            asset.forEach(function (val) {
                if (val.item.t0 <= time && time < val.rally.start) {
                    if (!found || val.item.t0 > found.item.t0) found = val;
                }
            });
            if (found) return found;
            return active ? {rally: active, item: entry ? entry.item : null} : null;
        }
        function drawPlayer3d(group, item) {
            var foot = project3d(item.x, item.y, 0);
            var head = project3d(item.x, item.y, 1.35);
            var r = Math.max(0.24, 0.42 * head.scale);
            svg(group, 'ellipse', 'replay-court-player-foot', {
                cx: foot.u, cy: foot.v, rx: r * 0.8, ry: r * 0.35, opacity: item.opacity
            });
            svg(group, 'circle', 'replay-court-' + item.team, {
                cx: head.u, cy: head.v, r: r, opacity: item.opacity
            });
            if (item.team === 'own' && typeof item.jersey === 'string') {
                svg(group, 'text', 'replay-court-jersey', {
                    x: head.u, y: head.v, opacity: item.opacity,
                    'font-size': Math.max(0.36, 0.56 * head.scale).toFixed(2)
                }, item.jersey);
            }
        }
        function drawTouch3d(group, mark) {
            var p = project3d(mark.court_xy_m[0], mark.court_xy_m[1], 0);
            var klass = 'replay-court-contact replay-court-contact-' + mark.team +
                ' replay-court-contact-src-' + mark.source;
            var r = Math.max(0.14, 0.22 * p.scale);
            svg(group, 'ellipse', klass, {cx: p.u, cy: p.v, rx: r * 1.15, ry: r * 0.65});
            if (mark.team === 'own' && typeof mark.jersey === 'string') {
                svg(group, 'text', 'replay-court-contact-label', {
                    x: p.u + r * 1.4, y: p.v - r * 1.1,
                    'font-size': Math.max(0.36, 0.52 * p.scale).toFixed(2)
                }, mark.jersey);
            }
        }
        function drawLanding3d(group, landing) {
            var p = project3d(landing.court_xy_m[0], landing.court_xy_m[1], 0);
            var klass = landing.source === 'human' ? 'replay-court-floor-human' :
                'replay-court-floor-model';
            svg(group, 'text', klass, {
                x: p.u, y: p.v, 'font-size': Math.max(0.7, 1.05 * p.scale).toFixed(2)
            }, '×');
        }
        function drawNet3d(group, netH, crossings, time) {
            var bl = project3d(-0.3, 9, 0);
            var br = project3d(9.3, 9, 0);
            var tr = project3d(9.3, 9, netH);
            var tl = project3d(-0.3, 9, netH);
            var midL = project3d(-0.3, 9, netH * 0.55);
            var midR = project3d(9.3, 9, netH * 0.55);
            svg(group, 'polygon', 'replay-court-net-plane', {points: ptsAttr([bl, br, tr, tl])});
            svg(group, 'line', 'replay-court-net-mesh', {
                x1: midL.u, y1: midL.v, x2: midR.u, y2: midR.v
            });
            svg(group, 'line', 'replay-court-net-post', {x1: bl.u, y1: bl.v, x2: tl.u, y2: tl.v});
            svg(group, 'line', 'replay-court-net-post', {x1: br.u, y1: br.v, x2: tr.u, y2: tr.v});
            svg(group, 'line', 'replay-court-net', {x1: tl.u, y1: tl.v, x2: tr.u, y2: tr.v});
            [0, 9].forEach(function (ax) {
                var a0 = project3d(ax, 9, netH);
                var a1 = project3d(ax, 9, netH + 0.8);
                svg(group, 'line', 'replay-court-net-antenna', {
                    x1: a0.u, y1: a0.v, x2: a1.u, y2: a1.v
                });
            });
            crossings.forEach(function (mark) {
                if (mark.t > time) return;
                var zCross = finite(mark.height_above_tape_m) ?
                    netH + mark.height_above_tape_m : netH;
                var p = project3d(mark.x_m, 9, Math.max(0, zCross));
                var size = Math.max(0.24, 0.34 * p.scale);
                svg(group, 'rect', 'replay-court-crossing', {
                    x: p.u - size / 2, y: p.v - size / 2, width: size, height: size,
                    transform: 'rotate(45 ' + p.u.toFixed(2) + ' ' + p.v.toFixed(2) + ')'
                });
            });
        }
        function paint3d(group, item, active, time, stepped, netH) {
            var farPlayers = [];
            var nearPlayers = [];
            item.players.forEach(function (player) {
                var point = playerPoint(player.xy_dm, (time - item.t0) * 5, stepped);
                if (!point || !point.every(finite)) return;
                var rec = {
                    team: player.team, jersey: player.jersey,
                    x: point[0], y: point[1], opacity: point[2]
                };
                if (rec.y >= 9) farPlayers.push(rec);
                else nearPlayers.push(rec);
            });
            farPlayers.sort(function (a, b) { return b.y - a.y; });
            nearPlayers.sort(function (a, b) { return b.y - a.y; });

            var landingVisible = item.landing && item.landing.t <= time;
            if (landingVisible && item.landing.court_xy_m[1] >= 9) {
                drawLanding3d(group, item.landing);
            }
            item.touches.forEach(function (mark) {
                if (mark.t <= time && mark.court_xy_m && mark.court_xy_m[1] >= 9) {
                    drawTouch3d(group, mark);
                }
            });
            farPlayers.forEach(function (p) { drawPlayer3d(group, p); });

            drawNet3d(group, netH, item.net_crossings, time);

            if (landingVisible && item.landing.court_xy_m[1] < 9) {
                drawLanding3d(group, item.landing);
            }
            item.touches.forEach(function (mark) {
                if (mark.t <= time && mark.court_xy_m && mark.court_xy_m[1] < 9) {
                    drawTouch3d(group, mark);
                }
            });
            nearPlayers.forEach(function (p) { drawPlayer3d(group, p); });

            var piece = item.ball.find(function (flight) {
                return flight.from_t <= time && time < flight.to_t;
            });
            var flatBall = false;
            if (piece) {
                var b = ballPoint3d(piece, time);
                flatBall = b.flat;
                if (!b.flat) {
                    var sh = project3d(b.x, b.y, 0);
                    var bp = project3d(b.x, b.y, b.z);
                    var sr = Math.max(0.14, 0.24 * sh.scale * Math.max(0.55, 1 - b.z / 12));
                    svg(group, 'ellipse', 'replay-court-shadow', {
                        cx: sh.u, cy: sh.v, rx: sr * 1.2, ry: sr * 0.65
                    });
                    if (b.z > 0.15) {
                        svg(group, 'line', 'replay-court-drop', {
                            x1: sh.u, y1: sh.v, x2: bp.u, y2: bp.v
                        });
                    }
                    if (!stepped) {
                        var tStart = Math.max(piece.from_t, time - 0.45);
                        if (time > tStart) {
                            var trail = [];
                            for (var step = 0; step <= 8; step++) {
                                var ts = tStart + (time - tStart) * (step / 8);
                                var ps = ballPoint3d(piece, ts);
                                trail.push(project3d(ps.x, ps.y, ps.z));
                            }
                            svg(group, 'polyline', 'replay-court-trail', {
                                fill: 'none', points: ptsAttr(trail)
                            });
                        }
                    }
                    svg(group, 'circle', 'replay-court-ball', {
                        cx: bp.u, cy: bp.v, r: Math.max(0.15, 0.26 * bp.scale)
                    });
                } else {
                    var fp = project3d(b.x, b.y, 0);
                    if (!stepped) {
                        var ftStart = Math.max(piece.from_t, time - 0.45);
                        if (time > ftStart) {
                            var fTrail = [];
                            for (var fStep = 0; fStep <= 8; fStep++) {
                                var fts = ftStart + (time - ftStart) * (fStep / 8);
                                var fps = ballPoint3d(piece, fts);
                                fTrail.push(project3d(fps.x, fps.y, 0));
                            }
                            svg(group, 'polyline', 'replay-court-trail replay-court-trail-flat', {
                                fill: 'none', points: ptsAttr(fTrail), opacity: 0.7
                            });
                        }
                    }
                    svg(group, 'circle', 'replay-court-ball replay-court-ball-flat', {
                        cx: fp.u, cy: fp.v, r: Math.max(0.15, 0.24 * fp.scale), opacity: 0.75
                    });
                }
            }
            return flatBall;
        }
        function paint(asset, time) {
            if (time === lastTime) return;
            paintBackground();
            var hit = courtEntryAt(asset, current.set, time);
            var active = hit && hit.rally;
            var item = hit && hit.item;
            if (!item) {
                clear(active ? 'Sin datos de cancha para Jugada ' + active.number + '.' :
                    'Sin reconstrucción para este momento.');
                return;
            }
            lastTime = time;
            if (time > active.end + 1) {
                clear('Jugada ' + active.number + ' · reproducción finalizada.');
                var finalMark = item.touches.length ? item.touches[item.touches.length - 1] : null;
                setText(latestTouch, touchMessage(finalMark));
                lastTime = time;
                return;
            }
            var statusMsg = 'Jugada ' + active.number;
            var group = document.createDocumentFragment();
            var latestMark = null;
            item.touches.forEach(function (mark) {
                if (mark.t <= time) latestMark = mark;
            });
            var flatBall = false;
            if (time <= active.end) {
                var stepped = reduced.matches;
                if (mode === '3d') {
                    flatBall = paint3d(group, item, active, time, stepped, asset.netHeight || 2.24);
                    setText(latestTouch, touchMessage(latestMark));
                } else {
                    item.players.forEach(function (player) {
                        var point = playerPoint(player.xy_dm, (time - item.t0) * 5, stepped);
                        if (!point) return;
                        circle(group, 'replay-court-' + player.team, point.slice(0, 2), 0.38, point[2]);
                        if (player.team === 'own' && typeof player.jersey === 'string') {
                            svg(group, 'text', 'replay-court-jersey',
                                {x: point[0], y: 18 - point[1], opacity: point[2]}, player.jersey);
                        }
                    });
                    item.net_crossings.forEach(function (mark) {
                        if (mark.t > time) return;
                        svg(group, 'rect', 'replay-court-crossing', {
                            x: mark.x_m - 0.16, y: 8.84, width: 0.32, height: 0.32,
                            transform: 'rotate(45 ' + mark.x_m + ' 9)'
                        });
                    });
                    item.touches.forEach(function (mark) {
                        if (mark.t > time || !mark.court_xy_m) return;
                        var klass = 'replay-court-contact replay-court-contact-' + mark.team +
                            ' replay-court-contact-src-' + mark.source;
                        circle(group, klass, mark.court_xy_m, 0.18, 1);
                        if (mark.team === 'own' && typeof mark.jersey === 'string') {
                            svg(group, 'text', 'replay-court-contact-label', {
                                x: mark.court_xy_m[0] + 0.24, y: 18 - mark.court_xy_m[1] - 0.24
                            }, mark.jersey);
                        }
                    });
                    setText(latestTouch, touchMessage(latestMark));
                    var piece = item.ball.find(function (flight) {
                        return flight.from_t <= time && time < flight.to_t;
                    });
                    if (piece) {
                        var point = ballPoint(piece, time);
                        var faded = piece.needs_review ? 0.55 : 1;
                        if (!stepped) {
                            var tail = ballPoint(piece, Math.max(piece.from_t, time - 0.45));
                            if (tail.every(finite) && point.every(finite) &&
                                    (tail[0] !== point[0] || tail[1] !== point[1])) {
                                svg(group, 'line', 'replay-court-trail', {
                                    x1: tail[0], y1: 18 - tail[1], x2: point[0], y2: 18 - point[1],
                                    opacity: faded
                                });
                            }
                        }
                        circle(group, 'replay-court-ball', point, 0.22, faded);
                    }
                }
            } else {
                setText(latestTouch, touchMessage(latestMark));
                if (mode === '3d' && item.landing && item.landing.t <= time) {
                    drawLanding3d(group, item.landing);
                }
            }
            if (item.landing && item.landing.t <= time) {
                if (mode !== '3d') {
                    var floor = item.landing.court_xy_m;
                    var klass = item.landing.source === 'human' ? 'replay-court-floor-human' :
                        'replay-court-floor-model';
                    svg(group, 'text', klass, {x: floor[0], y: 18 - floor[1]}, '×');
                }
                statusMsg += ' · ' + (item.landing.source === 'human' ?
                    'Caída marcada' : 'Caída estimada');
            } else if (flatBall) {
                statusMsg += ' · altura no disponible (plano)';
            }
            setText(status, statusMsg);
            marks.replaceChildren(group);
        }
        function stopFrame() {
            if (frame !== null) window.cancelAnimationFrame(frame);
            frame = null;
        }
        function schedule(asset) {
            if (frame !== null || !current.playing || reduced.matches) return;
            frame = window.requestAnimationFrame(function () {
                frame = null;
                if (!panel.open || suspended || !current.available || !current.playing) return;
                // Use the video clock itself (including rate changes and native seeks).
                var time = readTime();
                if (time === null) { clear('En espera del video seleccionado.'); return; }
                paint(asset, time);
                schedule(asset);
            });
        }
        function refresh() {
            stopFrame();
            if (!panel.open || suspended || !current) return;
            var set = current.set;
            var url = set.court_url;
            if (!url) { clear('No hay vista de cancha para este set.'); return; }
            var entry = cache.get(url);
            if (!entry) {
                entry = {state: 'loading'};
                cache.set(url, entry);
                window.fetch(url, {mode: 'same-origin'}).then(function (response) {
                    if (!response.ok) throw new Error('HTTP ' + response.status);
                    return response.json();
                }).then(function (data) {
                    entry.rallies = courtAsset(data, set);
                    entry.state = 'ready';
                }).catch(function () {
                    entry.state = 'error';
                }).then(function () {
                    if (current.set === set) refresh();
                });
            }
            if (entry.state === 'loading') { clear('Cargando vista de cancha…'); return; }
            if (entry.state === 'error') {
                clear('No se pudo cargar la vista de cancha. Ciérrala y vuelve a abrirla.');
                return;
            }
            // Opening or completing a request can fall between polls, including just after a seek.
            var time = current.available ? readTime() : null;
            if (time === null) { clear('En espera del video seleccionado.'); return; }
            paint(entry.rallies, time);
            schedule(entry.rallies);
        }
        modeButtons.forEach(function (button) {
            button.addEventListener('click', function () {
                var next = button.dataset.courtMode;
                if ((next !== '2d' && next !== '3d') || next === mode) return;
                mode = next;
                try { window.localStorage.setItem('va-court-mode', mode); } catch (error) {}
                applyModeUI();
                lastTime = null;
                refresh();
            });
        });
        applyModeUI();
        panel.addEventListener('toggle', function () {
            if (!panel.open && current) {
                var url = current.set.court_url;
                if (cache.has(url) && cache.get(url).state === 'error') cache.delete(url);
                clear('');
            }
            refresh();
        });
        reduced.addEventListener('change', function () { lastTime = null; refresh(); });
        return {
            sync: function (set, available, playing) {
                if (!current || current.set !== set) clear('');
                current = {set: set, available: available, playing: playing};
                refresh();
            },
            suspend: function () { suspended = true; stopFrame(); },
            resume: function () { suspended = false; }
        };
    }

    var exported = {
        snapshotIndex: snapshotIndex, nextRally: nextRally, repeatRally: repeatRally,
        touchEventIndex: touchEventIndex, courtAsset: courtAsset,
        project3d: project3d, ballPoint3d: ballPoint3d,
        effectiveSnapshot: effectiveSnapshot,
        validTouchEvents: validTouchEvents, validatePayload: validatePayload,
        Controller: Controller
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = exported;
    if (typeof document === 'undefined') return;
    var root = document.getElementById('replay-viewer');
    if (!root) return;
    root.querySelectorAll('.section-title').forEach(function (heading) {
        heading.tabIndex = 0;
        heading.setAttribute('role', 'button');
        heading.setAttribute('aria-expanded', String(!heading.classList.contains('collapsed')));
    });

    function el(id) { return document.getElementById('replay-' + id); }
    function text(id, value) {
        var node = el(id);
        if (node.textContent !== value) node.textContent = value;
    }
    function element(tag, value) {
        var node = document.createElement(tag);
        if (value !== undefined) node.textContent = value;
        return node;
    }
    function disable() {
        root.querySelectorAll('[data-replay]').forEach(function (button) { button.disabled = true; });
    }
    var payload;
    try { payload = JSON.parse(el('data').textContent); } catch (error) { payload = null; }
    if (!validatePayload(payload)) {
        text('status', 'Datos de sincronización no válidos. Usa el enlace a YouTube o el reporte.');
        disable();
        el('youtube').hidden = false;
        el('set').disabled = true;
        return;
    }
    var renderedKey = '';
    var previousTableSetId = null;
    var previousTableValues = null;
    var rallySetId = null;
    var timer = null;
    var loadTimeout = null;
    var failed = false;
    var controller;
    var spotlightSelect = el('spotlight-select');
    var playerNumbers = {};
    payload.sets.forEach(function (set) {
        set.snapshots.forEach(function (snapshot) {
            snapshot.players.forEach(function (player) { playerNumbers[player.number] = true; });
        });
    });
    var sortedPlayerNumbers = Object.keys(playerNumbers).sort(function (left, right) {
        return Number(left) - Number(right);
    });
    sortedPlayerNumbers.forEach(function (number) {
        var option = element('option');
        option.value = number;
        var name = Object.prototype.hasOwnProperty.call(payload.names, number) ?
            payload.names[number] : '';
        option.textContent = name ? '#' + number + ' · ' + name : '#' + number;
        spotlightSelect.append(option);
    });
    var selectedPlayer = '';
    try {
        var storedPlayer = window.localStorage.getItem('va-replay-player');
        if (storedPlayer && Object.prototype.hasOwnProperty.call(playerNumbers, storedPlayer)) {
            selectedPlayer = storedPlayer;
        }
    } catch (error) {}
    spotlightSelect.value = selectedPlayer;

    var spotlightCard = el('spotlight');
    var spotlightHeader = element('div');
    spotlightHeader.className = 'card-header';
    var spotlightName = element('span');
    spotlightName.className = 'player-number';
    var spotlightRatingPill = element('span');
    spotlightRatingPill.className = 'rating-pill';
    spotlightHeader.append(spotlightName, spotlightRatingPill);
    var spotlightBody = element('div');
    spotlightBody.className = 'card-body';
    var spotlightValues = element('div');
    spotlightValues.className = 'replay-spotlight-values';
    var spotlightValueNodes = {};
    [
        ['touches', 'Toques'], ['points', 'Puntos'],
        ['errors', 'Errores'], ['rating', 'Rating']
    ].forEach(function (pair) {
        var item = element('div');
        item.className = 'replay-spotlight-value';
        var value = element('strong', '0');
        var label = element('span', pair[1]);
        item.append(value, label);
        spotlightValues.append(item);
        spotlightValueNodes[pair[0]] = item;
    });
    var spotlightEmpty = element('p', 'Sin toques registrados en este set');
    spotlightEmpty.className = 'replay-spotlight-empty';
    spotlightEmpty.hidden = true;
    spotlightBody.append(spotlightValues, spotlightEmpty);
    spotlightCard.append(spotlightHeader, spotlightBody);
    var previousSpotlightPlayer = '';
    var previousSpotlightValues = null;

    function updateSpotlight(snapshot) {
        if (!selectedPlayer) {
            spotlightCard.hidden = true;
            previousSpotlightPlayer = '';
            previousSpotlightValues = null;
            return;
        }
        var player = snapshot.players.find(function (row) {
            return row.number === selectedPlayer;
        });
        var hasTouches = Boolean(player && player.touches > 0);
        var values = hasTouches ? player : {
            touches: 0, points: 0, errors: 0, rating: null
        };
        var name = Object.prototype.hasOwnProperty.call(payload.names, selectedPlayer) ?
            payload.names[selectedPlayer] : '';
        spotlightName.textContent = name ? '#' + selectedPlayer + ' · ' + name :
            '#' + selectedPlayer;
        var displayValues = {
            touches: values.touches,
            points: values.points,
            errors: values.errors,
            rating: values.rating === null ? '—' : values.rating
        };
        if (previousSpotlightPlayer !== selectedPlayer) previousSpotlightValues = null;
        Object.keys(displayValues).forEach(function (key) {
            var node = spotlightValueNodes[key];
            var value = String(displayValues[key]);
            if (previousSpotlightValues && String(previousSpotlightValues[key]) !== value) {
                node.classList.remove('replay-value-pulse');
                void node.offsetWidth;
                node.classList.add('replay-value-pulse');
            }
            node.firstElementChild.textContent = value;
        });
        var rating = String(displayValues.rating);
        if (values.rating === null) {
            delete spotlightRatingPill.dataset.tier;
        } else {
            spotlightRatingPill.dataset.tier = values.rating >= 8 ? 'high' :
                (values.rating >= 6 ? 'mid' : 'low');
        }
        if (previousSpotlightValues && String(previousSpotlightValues.rating) !== rating) {
            spotlightRatingPill.classList.remove('replay-value-pulse');
            void spotlightRatingPill.offsetWidth;
            spotlightRatingPill.classList.add('replay-value-pulse');
        }
        spotlightRatingPill.textContent = rating;
        spotlightEmpty.hidden = hasTouches;
        spotlightCard.hidden = false;
        previousSpotlightPlayer = selectedPlayer;
        previousSpotlightValues = displayValues;
    }

    function draw(set, index, time, available, message, playing) {
        var outcomes = [];
        for (var i = 0; available && i < index; i++) {
            var before = set.snapshots[i].score;
            var after = set.snapshots[i + 1].score;
            var won = after[0] - before[0] === 1 && after[1] === before[1];
            var lost = after[1] - before[1] === 1 && after[0] === before[0];
            if (!won && !lost) {
                controller.fail('El marcador contiene un resultado de jugada no válido.');
                return;
            }
            outcomes.push(won ? 'won' : 'lost');
        }
        if (available) clearTimeout(loadTimeout);
        text('status', message);
        var baseSnapshot = set.snapshots[index];
        var effective = effectiveSnapshot(set, index, time, available);
        var snapshot = effective.snapshot;
        text('score', baseSnapshot.score.join(' \u2013 '));
        var offset = set.start_score.some(function (value) { return value !== 0; });
        var scope = el('scope');
        scope.textContent = offset ? 'Estad\u00edsticas registradas en la grabaci\u00f3n' : '';
        scope.hidden = !offset;
        text('start-note', offset ? 'La grabaci\u00f3n inicia con el marcador ' +
            set.start_score.join('\u2013') + '.' : '');
        el('start-note').hidden = !offset;
        el('stats').setAttribute('aria-label', available ?
            'Estad\u00edsticas sincronizadas' : 'Estad\u00edsticas no sincronizadas; valores iniciales');
        el('youtube').href = 'https://www.youtube.com/watch?v=' + set.video_id;
        var reconciliation = el('reconciliation');
        reconciliation.textContent = set.reconciled ? '' :
            'Sin marcador final registrado; no hay reconciliaci\u00f3n independiente del resultado.';
        reconciliation.hidden = set.reconciled;
        var active = repeatRally(set, time);
        text('current', active ? 'Set ' + set.number + ' \u00b7 Jugada ' + active.number +
            (time < active.end ? ' en curso' : ' completada') : 'Antes de la primera jugada');
        var key = set.id + ':' + index + ':' + effective.touchIndex;
        if (!available) {
            previousTableSetId = null;
            previousTableValues = null;
        }
        if (renderedKey !== key) {
            renderedKey = key;
            var cards = el('cards');
            cards.replaceChildren();
            [
                ['Puntos directos', snapshot.team.points],
                ['Kills', snapshot.team.kills],
                ['Aces', snapshot.team.aces],
                ['Toques con error', snapshot.team.errors],
                ['Eficiencia de ataque', snapshot.team.attack_efficiency === null ? '—' :
                    (snapshot.team.attack_efficiency * 100).toFixed(1) + '%'],
                ['Rally m\u00e1s largo', baseSnapshot.longest ? Math.round(baseSnapshot.longest.duration * 10) / 10 + ' s' : '—']
            ].forEach(function (pair) {
                var card = element('div');
                card.className = 'stat-card';
                card.append(element('div', String(pair[1])), element('div', pair[0]));
                card.firstElementChild.className = 'stat-value';
                card.lastElementChild.className = 'stat-label';
                cards.append(card);
            });
            var rows = el('players');
            rows.replaceChildren();
            var tablePlayers = snapshot.players.filter(function (player) {
                return player.touches > 0;
            });
            tablePlayers.sort(function (left, right) {
                if (left.number === selectedPlayer) return -1;
                if (right.number === selectedPlayer) return 1;
                return Number(left.number) - Number(right.number);
            });
            var canPulseRows = available && previousTableSetId === set.id &&
                previousTableValues !== null;
            var nextTableValues = {};
            tablePlayers.forEach(function (player) {
                var row = element('tr');
                var name = Object.prototype.hasOwnProperty.call(payload.names, player.number) ?
                    payload.names[player.number] : '#' + player.number;
                var nameCell = element('td');
                if (player.number === selectedPlayer) {
                    row.setAttribute('aria-current', 'true');
                    var marker = element('span', '★ ');
                    marker.setAttribute('aria-hidden', 'true');
                    nameCell.append(marker);
                }
                nameCell.append(element('span', String(name) + ' (#' + player.number + ')'));
                row.append(nameCell);
                var ratingText = player.rating === null ? '—' : player.rating;
                [player.touches, player.points, player.errors, ratingText
                ].forEach(function (value) { row.append(element('td', String(value))); });
                var sig = [player.touches, player.points, player.errors, ratingText].join('|');
                nextTableValues[player.number] = sig;
                if (canPulseRows && previousTableValues[player.number] !== sig) {
                    row.classList.add('replay-value-pulse');
                }
                row.dataset.player = player.number;
                rows.append(row);
            });
            if (available) {
                previousTableSetId = set.id;
                previousTableValues = nextTableValues;
            }
        }
        if (rallySetId !== set.id) {
            rallySetId = set.id;
            var list = el('rallies');
            list.replaceChildren();
            set.rallies.forEach(function (rally) {
                var button = element('button', String(rally.number));
                button.type = 'button';
                button.className = 'action-pill';
                button.setAttribute('aria-label', 'Jugada ' + rally.number);
                button.dataset.replay = 'rally';
                button.dataset.rally = rally.id;
                list.append(button);
            });
        }
        updateSpotlight(snapshot);
        el('rallies').querySelectorAll('[data-replay="rally"]').forEach(function (button, position) {
            var outcome = outcomes[position];
            var number = String(set.rallies[position].number);
            button.classList.toggle('replay-rally--won', outcome === 'won');
            button.classList.toggle('replay-rally--lost', outcome === 'lost');
            var label = 'Jugada ' + number;
            if (outcome) {
                number += outcome === 'won' ? ' +' : ' -';
                label += outcome === 'won' ? ', punto ganado' : ', punto perdido';
            }
            if (button.textContent !== number) button.textContent = number;
            button.setAttribute('aria-label', label);
            var current = active && button.dataset.rally === active.id;
            if (current) button.setAttribute('aria-current', 'true');
            else button.removeAttribute('aria-current');
        });
        root.querySelectorAll('[data-replay]').forEach(function (button) {
            var action = button.dataset.replay;
            button.disabled = !available ||
                (action === 'next' && !nextRally(set, time)) ||
                (action === 'repeat' && !active);
        });
        if (courtView) courtView.sync(set, available, playing);
    }

    function failure(message) {
        failed = true;
        el('youtube').hidden = false;
        stopSync();
        clearTimeout(loadTimeout);
        draw(controller.set(), 0, 0, false, message + ' Estadísticas no sincronizadas.');
        disable();
    }
    function stopSync() {
        clearInterval(timer);
        timer = null;
    }
    function startSync() {
        // Never more than one poller, and never for a failed or unready controller.
        stopSync();
        if (failed || !controller.ready) return;
        // Also poll while paused: the native scrubber need not emit a new state.
        timer = setInterval(function () { controller.reconcile(); }, 250);
    }
    controller = new Controller(payload, draw, failure);
    var courtPanel = el('court');
    var courtView = courtPanel && createCourtView(courtPanel, function () { return controller.time(); });
    draw(controller.set(), 0, 0, false, 'Esperando al reproductor; estadísticas en cero.');
    spotlightSelect.addEventListener('change', function () {
        selectedPlayer = spotlightSelect.value;
        try {
            if (selectedPlayer) window.localStorage.setItem('va-replay-player', selectedPlayer);
            else window.localStorage.removeItem('va-replay-player');
        } catch (error) {}
        renderedKey = '';
        if (controller.failed) draw(controller.set(), 0, 0, false, el('status').textContent);
        else controller.reconcile();
    });

    function waitForVideo() {
        clearTimeout(loadTimeout);
        loadTimeout = setTimeout(function () {
            controller.fail('YouTube no respondió. El acceso o la inserción pueden estar bloqueados.');
        }, 20000);
    }
    root.addEventListener('click', function (event) {
        var heading = event.target.closest('.section-title');
        if (heading) {
            heading.setAttribute('aria-expanded', String(!heading.classList.contains('collapsed')));
        }
        var button = event.target.closest('[data-replay]');
        if (button && !button.disabled) controller.seek(button.dataset.replay, button.dataset.rally);
    });
    root.addEventListener('keydown', function (event) {
        var heading = event.target.closest('.section-title');
        if (heading && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            heading.click();
        }
    });
    el('set').addEventListener('change', function () {
        if (!failed) waitForVideo();
        controller.switchSet(Number(el('set').value));
        if (failed) failure('El reproductor no está disponible. Abre el video en YouTube.');
    });
    if (window.location.protocol === 'file:') {
        controller.fail('YouTube no permite sincronizar desde file://. Sirve el sitio por HTTP(S).');
        return;
    }
    waitForVideo();
    window.onYouTubeIframeAPIReady = function () {
        if (failed) return;
        try {
            var player = new window.YT.Player('replay-player', {
                width: '100%', height: '100%', videoId: controller.set().video_id,
                playerVars: {playsinline: 1, origin: window.location.origin},
                events: {
                    onReady: function () {
                        if (failed) return;
                        controller.attach(player);
                        startSync();
                    },
                    onStateChange: function () { if (controller.ready) controller.reconcile(); },
                    onError: function () {
                        controller.fail('No se puede reproducir este video o su inserción está bloqueada.');
                    }
                }
            });
        } catch (error) {
            controller.fail('No se pudo iniciar el reproductor de YouTube.');
        }
    };
    var script = document.createElement('script');
    script.src = 'https://www.youtube.com/iframe_api';
    script.onerror = function () { controller.fail('No se pudo cargar la API de YouTube.'); };
    document.head.append(script);
    var suspended = false;
    window.addEventListener('pagehide', function () {
        suspended = true;
        if (courtView) courtView.suspend();
        stopSync();
        clearTimeout(loadTimeout);
    });
    // A back/forward cache restore keeps this page and the player alive but
    // fires no new onReady, so polling and the load watchdog are resumed here.
    window.addEventListener('pageshow', function () {
        if (!suspended) return;
        suspended = false;
        if (courtView) courtView.resume();
        if (failed) return;
        if (!controller.ready) {
            waitForVideo();
            return;
        }
        controller.reconcile();
        startSync();
    });
}());
