/* Run with node tests/viewer_test.js; no npm or browser required. */
'use strict';
var assert = require('assert');
var viewer = require('../viewer.js');
var childProcess = require('child_process');
var payload = JSON.parse(childProcess.execFileSync('python', ['-c',
    'import json; from analytics import parse_log; ' +
    's=parse_log("@youtube: https://youtu.be/abcdefghijk\\n7A# @won @t:10-15\\n7A- @lost @t:30-38")["replay"]["sets"]; ' +
    'print(json.dumps({"sets":s,"names":{"7":"Test"}}))'
], {encoding: 'utf8'}));
var set = payload.sets[0];
assert(viewer.validatePayload(payload));
[
    [0, 0], [12, 0], [14.999, 0], [15, 1], [16, 1],
    [30, 1], [37.999, 1], [38, 2], [100, 2], [12, 0]
].forEach(function (pair) {
    assert.strictEqual(viewer.snapshotIndex(set, pair[0]), pair[1]);
});
assert.strictEqual(viewer.nextRally(set, 16).start, 30);
assert.strictEqual(viewer.nextRally(set, 30), null);
assert.strictEqual(viewer.repeatRally(set, 9), null);
assert.strictEqual(viewer.repeatRally(set, 12).start, 10);
assert.strictEqual(viewer.repeatRally(set, 16).start, 10);
assert.strictEqual(viewer.repeatRally(set, 32).start, 30);
assert.strictEqual(viewer.snapshotIndex({rallies: [{start: 0, end: 0}, {start: 0, end: 0}]}, 0), 2);
assert.strictEqual(viewer.validatePayload({sets: [], names: {}}), false);

// Court asset validation requires touch source ('review' | 'log_aligned' | 'model').
var courtSet = {rallies: [{id: 's1-r1', start: 10, end: 15}, {id: 's1-r2', start: 30, end: 38}]};
function validCourtData(source, t0) {
    return {
        kind: 'va-court-set', schema_version: 1, video_id: undefined, hz: 5,
        rallies: [{
            rally_id: 's1-r1', t0: t0 === undefined ? 8.5 : t0, end: 15,
            players: [], ball: [], net_crossings: [], landing: null,
            touches: [{t: 8.7, team: 'own', jersey: '7', court_xy_m: [3, 4], source: source}]
        }]
    };
}
['review', 'log_aligned', 'model'].forEach(function (src) {
    var parsed = viewer.courtAsset(validCourtData(src), courtSet);
    assert.strictEqual(parsed.get('s1-r1').item.touches[0].source, src);
});
assert.throws(function () { viewer.courtAsset(validCourtData('invalid'), courtSet); });
assert.throws(function () { viewer.courtAsset(validCourtData(undefined), courtSet); });
assert.throws(function () { viewer.courtAsset(validCourtData('review', 11), courtSet); });

var invalid = JSON.parse(JSON.stringify(payload));
invalid.sets[0].rallies[0].end = Infinity;
assert.strictEqual(viewer.validatePayload(invalid), false);
invalid = JSON.parse(JSON.stringify(payload));
invalid.sets[0].snapshots[0].team.touches = 100;
assert.strictEqual(viewer.validatePayload(invalid), false);

var clock = 0;
var state = 2;
var videoId = set.video_id;
var events = [];
var player = {
    getCurrentTime: function () { return clock; },
    getVideoData: function () { return {video_id: videoId}; },
    getPlayerState: function () { return state; },
    seekTo: function (time) { clock = time; events.push(['seek', time]); },
    playVideo: function () { state = 1; },
    pauseVideo: function () { state = 2; },
    cueVideoById: function (video) {
        events.push(['cue', video.videoId, video.startSeconds]);
        // Asynchronous player: retain the old clock until the test confirms reset.
    }
};
var updates = [];
var failures = [];
var second = JSON.parse(JSON.stringify(set));
second.id = 's2';
second.number = 2;
second.video_id = 'ABCDEFGHIJK';
payload.sets.push(second);
var controller = new viewer.Controller(payload, function (s, index, time, available, message) {
    updates.push({set: s.id, index: index, time: time, available: available, message: message});
}, function (message) { failures.push(message); });
controller.seek('next');
assert.deepStrictEqual(events, []);
controller.attach(player);
assert.strictEqual(updates.at(-1).index, 0);
clock = 16;
controller.seek('next');
assert.strictEqual(clock, 30);
assert.strictEqual(state, 2); // paused intent
state = 1;
controller.seek('repeat');
assert.strictEqual(clock, 30);
assert.strictEqual(state, 1); // playing intent
clock = 38;
controller.reconcile();
controller.reconcile();
assert.strictEqual(updates.at(-1).index, 2); // no double counting
clock = 12;
state = 3;
controller.reconcile();
assert.strictEqual(updates.at(-1).index, 0);
assert(updates.at(-1).message.includes('Cargando'));
controller.switchSet(1);
assert.strictEqual(updates.at(-1).index, 0);
assert.strictEqual(updates.at(-1).available, false);
controller.reconcile();
assert.strictEqual(updates.at(-1).available, false);
videoId = second.video_id;
controller.reconcile();
assert.strictEqual(updates.at(-1).available, false); // new ID, stale clock
clock = 0;
controller.reconcile();
assert.strictEqual(updates.at(-1).available, true);
assert.strictEqual(updates.at(-1).index, 0);
// Same-video set switches must also wait for their independent zero clock.
clock = 38;
controller.switchSet(1);
controller.reconcile();
assert.strictEqual(updates.at(-1).available, false);
clock = 0;
controller.reconcile();
assert.strictEqual(updates.at(-1).index, 0);
controller.fail('failure');
controller.seek('next');
assert.strictEqual(failures.length, 1);
assert.strictEqual(controller.time(), null);
var early = new viewer.Controller(payload, function () {}, function () {});
early.switchSet(1);
videoId = set.video_id;
clock = 0;
early.attach(player);
assert.deepStrictEqual(events.at(-1), ['cue', second.video_id, 0]);
videoId = second.video_id;
state = 1;
early.reconcile();
state = 3;
clock = 16;
early.reconcile();
early.seek('next');
assert.strictEqual(clock, 30);
assert.strictEqual(state, 1); // buffering keeps previously playing intent
videoId = 'wrongwrong0';
early.reconcile();
assert.strictEqual(early.failed, true); // never show stats for an unrelated video
var broken = new viewer.Controller(payload, function () {}, function () {});
broken.attach({getVideoData: function () { throw new Error('API disconnected'); }});
assert.strictEqual(broken.failed, true);
videoId = set.video_id;
var disconnected = new viewer.Controller(payload, function () {}, function () {});
disconnected.attach(Object.assign({}, player, {
    getCurrentTime: function () { throw new Error('No current time'); }
}));
assert.strictEqual(disconnected.failed, true);
// First-play seeks must not interrupt the first load with pauseVideo().
function navigationCase(initialState, initialClock, action, expectedStart, intent, asynchronous) {
    var calls = [];
    var mockState = initialState;
    var mockClock = initialClock;
    var mockId = set.video_id;
    var navigation = new viewer.Controller(payload, function () {}, function () {});
    navigation.attach({
        getCurrentTime: function () { return mockClock; },
        getVideoData: function () { return {video_id: mockId}; },
        getPlayerState: function () { return mockState; },
        seekTo: function (time, allowSeekAhead) {
            calls.push(['seek', time, allowSeekAhead]);
            if (!asynchronous) mockClock = time;
        },
        playVideo: function () { calls.push(['play']); if (!asynchronous) mockState = 1; },
        pauseVideo: function () { calls.push(['pause']); mockState = 2; },
        cueVideoById: function () {}
    });
    navigation.playingIntent = !!intent;
    navigation.seek(action, set.rallies[1].id);
    var shouldPlay = initialState === -1 || initialState === 5 ||
        initialState === 1 || (initialState === 3 && intent);
    assert.deepStrictEqual(calls, [
        ['seek', expectedStart, true], [shouldPlay ? 'play' : 'pause']
    ]);
    if (initialState === -1 || initialState === 5) {
        assert.strictEqual(navigation.playingIntent, true);
        // Emulate an asynchronous first load whose clock is still unavailable.
        mockState = initialState;
        mockClock = initialClock;
        navigation.seek('rally', set.rallies[0].id);
        assert.deepStrictEqual(calls.slice(2), [['seek', 10, true], ['play']]);
    }
    calls.length = 0;
    navigation.pending = true;
    mockClock = null;
    mockState = -1;
    navigation.seek('next');
    assert.deepStrictEqual(calls, []); // set switches still guard all navigation
    navigation.pending = false;
    mockId = 'wrongwrong0';
    navigation.seek('rally', set.rallies[0].id);
    assert.deepStrictEqual(calls, []); // never seek an unrelated loaded video
    assert.strictEqual(navigation.failed, true);
}
[-1, 5, 2, 1, 0].forEach(function (initialState) {
    navigationCase(initialState, 0, 'rally', 30);
});
navigationCase(3, 0, 'rally', 30, true);
navigationCase(3, 0, 'rally', 30, false);
[-1, 5].forEach(function (initialState) {
    [null, undefined, NaN].forEach(function (initialClock) {
        navigationCase(initialState, initialClock, 'next', 10);
        navigationCase(initialState, initialClock, 'repeat', 10);
        navigationCase(initialState, initialClock, 'rally', 30);
        navigationCase(initialState, initialClock, 'rally', 30, false, true);
    });
});
// An unavailable clock is not enough to bypass readiness for started players.
[1, 2, 3, 0].forEach(function (initialState) {
    var guarded = new viewer.Controller(payload, function () {}, function () {});
    var calls = [];
    guarded.attach({
        getCurrentTime: function () { return null; },
        getVideoData: function () { return {video_id: set.video_id}; },
        getPlayerState: function () { return initialState; },
        seekTo: function () { calls.push('seek'); }
    });
    guarded.seek('next');
    assert.deepStrictEqual(calls, []);
});
// Touch-level live stats (#78 M1). Build from the shared fixture so browser_test.html
// (which stubs execFileSync with one fixture) runs the exact same assertions as Node.
var timedPayload = JSON.parse(JSON.stringify(payload));
timedPayload.sets.pop();
var timedSet = timedPayload.sets[0];
var p0 = timedSet.snapshots[1].players[0];
var midTeam = {touches: 1, aces: 0, kills: 0, blocks: 0, points: 0, errors: 0,
    attack_efficiency: null, rating: 7.0};
var midPlayer = {number: p0.number, touches: 1, aces: 0, kills: 0, blocks: 0, points: 0,
    errors: 0, attack_efficiency: null, rating: 7.0};
var killTeam = {touches: 2, aces: 0, kills: 1, blocks: 0, points: 1, errors: 0,
    attack_efficiency: 1.0, rating: 8.5};
var killPlayer = {number: p0.number, touches: 2, aces: 0, kills: 1, blocks: 0, points: 1,
    errors: 0, attack_efficiency: 1.0, rating: 8.5};
timedSet.touch_events = [
    [
        {t: 11.5, team: midTeam, players: [midPlayer]},
        {t: 13.5, team: killTeam, players: [killPlayer]}
    ],
    []
];
assert(viewer.validatePayload(timedPayload));
assert.strictEqual(viewer.touchEventIndex(timedSet.touch_events[0], 11.499), -1);
assert.strictEqual(viewer.touchEventIndex(timedSet.touch_events[0], 11.5), 0);
assert.strictEqual(viewer.touchEventIndex(timedSet.touch_events[0], 13.499), 0);
assert.strictEqual(viewer.touchEventIndex(timedSet.touch_events[0], 13.5), 1);
assert.strictEqual(viewer.touchEventIndex([], 12), -1);
var beforeTouch = viewer.effectiveSnapshot(timedSet, 0, 11.4, true);
assert.strictEqual(beforeTouch.touchIndex, -1);
assert.strictEqual(beforeTouch.snapshot.team.touches, 0);
var firstTouch = viewer.effectiveSnapshot(timedSet, 0, 11.5, true);
assert.strictEqual(firstTouch.touchIndex, 0);
assert.strictEqual(firstTouch.snapshot.team.touches, 1);
assert.strictEqual(firstTouch.snapshot.score[0], 0);
assert.strictEqual(firstTouch.snapshot.longest, null);
var secondTouch = viewer.effectiveSnapshot(timedSet, 0, 13.5, true);
assert.strictEqual(secondTouch.touchIndex, 1);
assert.strictEqual(secondTouch.snapshot.team.kills, 1);
assert.strictEqual(secondTouch.snapshot.score[0], 0);
// Unavailable player never applies touch overrides.
assert.strictEqual(viewer.effectiveSnapshot(timedSet, 0, 13.5, false).touchIndex, -1);
// Untimed rally 2 stays on base snapshot until end.
assert.strictEqual(viewer.effectiveSnapshot(timedSet, 1, 34, true).touchIndex, -1);
assert.strictEqual(viewer.effectiveSnapshot(timedSet, 1, 34, true).snapshot.team.touches, 1);
// Four-decimal rally end boundary: clamped 10.0004 passes, rounded-below 10.0 fails.
var fourDec = JSON.parse(JSON.stringify(timedPayload));
fourDec.sets[0].rallies[0].end = 10.0004;
fourDec.sets[0].snapshots.forEach(function (snap) {
    if (snap.longest && snap.longest.id === fourDec.sets[0].rallies[0].id) {
        snap.longest.duration = fourDec.sets[0].rallies[0].end - fourDec.sets[0].rallies[0].start;
    }
});
fourDec.sets[0].touch_events = [[], [{t: 10.0004, team: midTeam, players: [midPlayer]}]];
assert.strictEqual(viewer.validTouchEvents(fourDec.sets[0]), true);
assert.strictEqual(viewer.validatePayload(fourDec), true);
fourDec.sets[0].touch_events[1][0].t = 10.0;
assert.strictEqual(viewer.validTouchEvents(fourDec.sets[0]), false);
assert.strictEqual(viewer.validatePayload(fourDec), true);
assert.strictEqual(fourDec.sets[0].touch_events, undefined);
// Invalid touch_events are rejected by validTouchEvents, dropped by validatePayload,
// and fall back cleanly to rally-end snapshots without failing the whole watch page.
function assertDroppedTouchEvents(mutate) {
    var bad = JSON.parse(JSON.stringify(timedPayload));
    mutate(bad);
    assert.strictEqual(viewer.validTouchEvents(bad.sets[0]), false);
    assert.strictEqual(viewer.validatePayload(bad), true);
    assert.strictEqual(bad.sets[0].touch_events, undefined);
    assert.strictEqual(viewer.effectiveSnapshot(bad.sets[0], 0, 13.5, true).touchIndex, -1);
}
assertDroppedTouchEvents(function (bad) { bad.sets[0].touch_events[0][1].t = 11.0; });
assertDroppedTouchEvents(function (bad) { bad.sets[0].touch_events[0][1].t = 15.0; });
assertDroppedTouchEvents(function (bad) {
    bad.sets[0].touch_events[0][0].players[0].number = '99';
});
assertDroppedTouchEvents(function (bad) { bad.sets[0].touch_events[0][0].team.rating = 11; });
// Pseudo-3D projection and height evaluation (#78 M3).
var nearL = viewer.project3d(0, 0, 0);
var nearR = viewer.project3d(9, 0, 0);
var farL = viewer.project3d(0, 18, 0);
var farR = viewer.project3d(9, 18, 0);
assert(Math.abs(viewer.project3d(4.5, 9, 0).u - 4.5) < 1e-6);
assert(nearR.u - nearL.u > farR.u - farL.u); // perspective foreshortening
assert(nearL.v > farL.v); // near baseline below far baseline
var lowMid = viewer.project3d(4.5, 9, 0);
var highMid = viewer.project3d(4.5, 9, 4);
assert(highMid.v < lowMid.v); // higher z projects higher (smaller SVG y)
assert(viewer.project3d(4.5, -100, 0).depth >= 2); // clamped safe depth
var trustedFlight = {
    from_t: 10.0, to_t: 11.0, needs_review: false,
    fit: {t0: 10.0, p0_m: [1, 2, 2], v0_mps: [3, 5, 6], g_mps2: 9.81}
};
var apexPt = viewer.ballPoint3d(trustedFlight, 10.5);
assert.strictEqual(apexPt.flat, false);
assert(Math.abs(apexPt.x - 2.5) < 1e-6 && Math.abs(apexPt.y - 4.5) < 1e-6);
assert(apexPt.z > 3.7 && apexPt.z < 3.8);
var groundClamp = viewer.ballPoint3d(trustedFlight, 12.0);
assert.strictEqual(groundClamp.flat, false);
assert.strictEqual(groundClamp.z, 0);
var reviewFlight = {
    from_t: 10.0, to_t: 11.0, needs_review: true,
    fit: {t0: 10.0, p0_m: [1, 2, 2], v0_mps: [3, 5, 6], g_mps2: 9.81}
};
var flatPt = viewer.ballPoint3d(reviewFlight, 10.5);
assert.strictEqual(flatPt.flat, true);
assert.strictEqual(flatPt.z, 0);
assert(Math.abs(flatPt.x - 2.5) < 1e-6 && Math.abs(flatPt.y - 4.5) < 1e-6);
console.log('Viewer tests passed: boundaries, rewind, zero-duration, navigation, first-play seeks, unavailable clocks, readiness, buffering, set resets, validation, touch events, pseudo-3D and failure.');
