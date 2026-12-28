/* Browser-only DOM checks using a deterministic fake IFrame API, never YouTube. */
(function () {
    'use strict';
    var requestedTheme = new URLSearchParams(location.search).get('theme');
    if (requestedTheme === 'light' || requestedTheme === 'dark') {
        document.documentElement.dataset.theme = requestedTheme;
    }
    try { localStorage.setItem('va-replay-player', '8'); } catch (error) {}
    var clock = 0;
    var state = 2;
    var videoId = 'abcdefghijk';
    var events;
    var deferSeek = false;
    var requestedSeek = null;
    var result = document.createElement('p');
    result.id = 'browser-smoke-result';
    function assert(value, message) { if (!value) throw new Error(message); }
    function score() { return document.getElementById('replay-score').textContent; }
    function values(selector) {
        return Array.from(document.querySelectorAll(selector), function (node) {
            return node.textContent;
        });
    }
    function chips() { return Array.from(document.querySelectorAll('#replay-rallies button')); }
    function neutral(button, number) {
        assert(button.textContent === String(number) &&
            button.getAttribute('aria-label') === 'Jugada ' + number &&
            button.className === 'action-pill' && !button.title,
            'Future/unready chip leaks its outcome: ' + button.outerHTML);
    }
    function action(name) { return document.querySelector('[data-replay="' + name + '"]'); }
    function checkSelectFocus(selector) {
        var select = document.querySelector(selector);
        select.focus();
        var style = getComputedStyle(select);
        var box = select.getBoundingClientRect();
        assert(document.activeElement === select, 'Select cannot retain keyboard focus: ' + selector);
        assert(style.outlineStyle === 'solid' && style.outlineWidth === '3px' &&
            style.outlineOffset === '-3px', 'Select focus frame is not fully inset: ' + selector);
        assert(box.width >= 44 && box.height >= 44, 'Select target is smaller than 44px: ' + selector);
    }
    function update() { events.onStateChange(); }
    // Track live pollers so lifecycle tests can detect leaked or duplicate timers.
    var intervals = {};
    var nativeSetInterval = window.setInterval.bind(window);
    var nativeClearInterval = window.clearInterval.bind(window);
    window.setInterval = function (callback, delay) {
        var id = nativeSetInterval(callback, delay);
        intervals[id] = true;
        return id;
    };
    window.clearInterval = function (id) {
        delete intervals[id];
        nativeClearInterval(id);
    };
    function pollers() { return Object.keys(intervals).length; }
    function lifecycle(name) { window.dispatchEvent(new Event(name)); }
    var courtRequests = [];
    var courtFrames = new Map();
    var releaseCourt;
    if (new URLSearchParams(location.search).get('scenario') === 'court') {
        var fetchCourt = window.fetch.bind(window);
        window.fetch = function (url, options) {
            courtRequests.push(url);
            return fetchCourt(url, options).then(function (response) {
                if (url !== 'court-two.json') return response;
                return new Promise(function (resolve) {
                    releaseCourt = function () { resolve(response); };
                });
            });
        };
        var nextFrame = 0;
        window.requestAnimationFrame = function (callback) {
            courtFrames.set(++nextFrame, callback);
            return nextFrame;
        };
        window.cancelAnimationFrame = function (id) { courtFrames.delete(id); };
    }

    async function checkCourt() {
        async function waitFor(test, message) {
            for (var i = 0; i < 200; i++) {
                if (test()) return;
                await new Promise(function (resolve) { setTimeout(resolve, 10); });
            }
            throw new Error(message);
        }
        function seek(time) { clock = time; update(); }
        function select(index) {
            var chooser = document.getElementById('replay-set');
            chooser.value = String(index);
            chooser.dispatchEvent(new Event('change'));
            update();
        }
        function mark(name) { return document.querySelector('#replay-court-marks .replay-court-' + name); }
        var panel = document.getElementById('replay-court');
        var summary = panel.querySelector('summary');
        var status = document.getElementById('replay-court-status');
        var video = document.querySelector('.replay-video').getBoundingClientRect();
        var reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
        var wantsReduced = new URLSearchParams(location.search).get('motion') === 'reduced';
        assert(reduced === wantsReduced, 'Reduced-motion test did not use the requested preference');
        assert(!panel.open && courtRequests.length === 0, 'Court fetched before opening');
        summary.focus({preventScroll: true});
        assert(document.activeElement === summary && summary.getBoundingClientRect().height >= 44,
            'Court toggle is not focusable or has inadequate target height');
        summary.click();
        await waitFor(function () { return status.textContent.includes('este momento'); }, 'Court did not load');
        assert(courtRequests.join(',') === 'court-one.json', 'Opening did not fetch exactly the current set');
        var opened = document.querySelector('.replay-video').getBoundingClientRect();
        assert(opened.top === video.top && opened.width === video.width, 'Opening court shifted the video');
        assert(document.documentElement.scrollWidth <= innerWidth, 'Court causes horizontal overflow');
        seek(10.1);
        assert(mark('own') && mark('ball') && !mark('contact') && !mark('crossing') && !mark('floor-human'),
            'Court does not draw the current frame or reveals future markers');
        assert(Math.abs(Number(mark('own').getAttribute('cx')) - (reduced ? 1 : 2)) < 0.001,
            'Court player is not sampled at the video clock');
        assert(!mark('trail'), 'Zero-length trail emitted at flight start');
        seek(10.2);
        assert(Math.abs(Number(mark('ball').getAttribute('cx')) - 1.3) < 0.001 &&
            Math.abs(Number(mark('ball').getAttribute('cy')) - 15.5) < 0.001,
            'Ball flight did not interpolate horizontally from p0_m + v0_mps * dt');
        assert(Boolean(mark('trail')) !== reduced, 'Trail disagrees with reduced-motion preference');
        if (!reduced) {
            assert(Math.abs(Number(mark('trail').getAttribute('x1')) - 1) < 0.001 &&
                Math.abs(Number(mark('trail').getAttribute('x2')) - 1.3) < 0.001,
                'Trail endpoints do not span [from_t, time]');
        }
        seek(10.4);
        assert(!mark('own') && mark('contact') && !mark('crossing'), 'Gap filled or touch not revealed');
        assert(mark('contact-label') && mark('contact-label').textContent === '7' &&
            mark('contact').classList.contains('replay-court-contact-src-review'),
            'Touch label did not use the resolved jersey or review source class');
        assert(document.getElementById('replay-court-touch').textContent.includes('#7 · revisado'),
            'Latest touch summary did not show jersey and review source');
        seek(10.84);
        assert(mark('crossing') && mark('floor-human') && !mark('ball'), 'Landing/crossing did not reveal');
        // Live rewind while the panel remains open must clear future markers immediately.
        seek(10.05);
        assert(!mark('floor-human') && !mark('crossing') && !mark('contact'),
            'Live rewind left future markers visible');
        seek(10.84);
        assert(mark('floor-human'), 'Seeking forward again did not restore landing');
        seek(15.5);
        assert(document.getElementById('replay-court-touch').textContent.includes('#7 · revisado'),
            'Latest touch summary blanked during post-rally landing linger');
        seek(20);
        assert(!mark('contact') && status.textContent.includes('reproducción finalizada') &&
            document.getElementById('replay-court-touch').textContent.includes('#7 · revisado'),
            'Latest touch summary did not remain available after the rally ended');
        seek(32);
        assert(mark('contact-src-model') && mark('contact-src-log_aligned') &&
            mark('contact-label') && mark('contact-label').textContent === '7' &&
            status.textContent === 'Jugada 2',
            'Model and log_aligned markers did not render with expected source classes and label');
        seek(40);
        assert(!mark('contact-src-model') &&
            document.getElementById('replay-court-touch').textContent.includes(
                '#7 · alineado al registro'),
            'Post-rally summary did not show latest aligned touch');
        // Pseudo-3D mode toggle and height rendering (#78 M3).
        var mode2d = panel.querySelector('[data-court-mode="2d"]');
        var mode3d = panel.querySelector('[data-court-mode="3d"]');
        var art = document.getElementById('replay-court-art');
        var legend3d = panel.querySelector('.replay-court-legend-3d');
        assert(mode2d.getAttribute('aria-pressed') === 'true' &&
            mode3d.getAttribute('aria-pressed') === 'false' &&
            legend3d.hidden &&
            mode2d.getBoundingClientRect().height >= 44 &&
            mode3d.getBoundingClientRect().height >= 44,
            'Default 2D mode toggle state, legend, or target height invalid');
        mode3d.click();
        assert(localStorage.getItem('va-court-mode') === '3d' &&
            mode3d.getAttribute('aria-pressed') === 'true' &&
            mode2d.getAttribute('aria-pressed') === 'false' &&
            !legend3d.hidden &&
            art.getAttribute('aria-label').includes('3D'),
            'Switching to 3D did not update toggle state, storage, legend, or aria-label');
        seek(10.35);
        assert(mark('net-plane') && mark('shadow') && mark('drop') && mark('ball'),
            '3D mode did not draw net plane, shadow, drop line, and elevated ball');
        assert(Number(mark('ball').getAttribute('cy')) < Number(mark('shadow').getAttribute('cy')),
            'Elevated 3D ball is not visually above its floor shadow');
        assert(Boolean(mark('trail')) !== reduced,
            '3D ball trail disagrees with reduced-motion preference');
        seek(30.4);
        assert(mark('ball-flat') && !mark('shadow') && !mark('drop') &&
            status.textContent.includes('(plano)'),
            'needs_review flight did not render flat without height cues in 3D');
        assert(Boolean(mark('trail-flat')) !== reduced,
            '3D flat ball trail disagrees with reduced-motion preference');
        assert(document.documentElement.scrollWidth <= innerWidth,
            '3D mode causes horizontal overflow');
        mode2d.click();
        assert(localStorage.getItem('va-court-mode') === '2d' &&
            mode2d.getAttribute('aria-pressed') === 'true' &&
            legend3d.hidden &&
            art.getAttribute('aria-label') === 'Cancha vista desde arriba',
            'Switching back to 2D did not restore 2D mode UI');
        summary.click();
        await waitFor(function () { return !panel.open && !mark('floor-human'); }, 'Closing did not clear the court');
        clock = 10.05;
        summary.click();
        await waitFor(function () { return status.textContent === 'Jugada 1'; }, 'Court did not reopen');
        assert(!mark('floor-human'), 'Reopening after a native seek showed the old landing');
        seek(10.05);
        assert(!mark('floor-human') && !mark('crossing') && !mark('contact'), 'Rewind left future markers visible');

        state = 1;
        seek(10.2);
        assert(pollers() === 1 && courtFrames.size === (reduced ? 0 : 1), 'Wrong playback loops');
        if (!reduced) {
            clock = 10.48;
            var callback = courtFrames.values().next().value;
            courtFrames.clear();
            callback();
            assert(mark('crossing') && !mark('floor-human'), 'Animation frame did not use the live clock');
        }
        state = 2;
        update();
        assert(courtFrames.size === 0 && pollers() === 1, 'Court animation did not pause independently');
        select(1);
        await waitFor(function () { return releaseCourt; }, 'Second set request not made');
        assert(!mark('ball') && !mark('floor-human'), 'Old set still painted while loading');
        select(2);
        await waitFor(function () { return status.textContent.startsWith('No se pudo'); }, 'Bad data did not degrade');
        releaseCourt();
        await new Promise(function (resolve) { setTimeout(resolve, 50); });
        assert(!mark('ball') && status.textContent.startsWith('No se pudo') &&
            score() === '3 – 6', 'Stale response or invalid JSON broke another set or its scoreboard');
        select(1);
        seek(10.3);
        await waitFor(function () { return mark('contact'); }, 'Cached second set did not draw after switching back');
        assert(courtRequests.filter(function (url) { return url === 'court-two.json'; }).length === 1,
            'Loaded set was fetched again');
        seek(32);
        assert(status.textContent === 'Sin datos de cancha para Jugada 2.' && !mark('contact'),
            'Missing rally data was not explained or cleared');
        state = 1;
        update();
        lifecycle('pagehide');
        assert(courtFrames.size === 0 && pollers() === 0, 'Page hide leaked playback work');
        lifecycle('pageshow');
        assert(pollers() === 1 && courtFrames.size === (reduced ? 0 : 1), 'Court did not resume on restore');
        summary.click();
        await waitFor(function () { return !panel.open && courtFrames.size === 0; }, 'Closing leaked an animation frame');
        assert(pollers() === 1, 'Closing court stopped normal playback');
        if (innerWidth <= 375) {
            document.body.style.zoom = '2';
            summary.click();
            await waitFor(function () { return panel.open && status.textContent.length > 0; },
                'Court did not reopen for zoom check');
            assert(document.documentElement.scrollWidth <= innerWidth, 'Court overflows at 200% zoom');
        }
    }

    function finish(message) {
        result.textContent = message;
        document.body.dataset.testViewport = String(window.innerWidth);
        document.body.append(result);
        if (window.parent !== window) {
            window.parent.postMessage({
                type: 'replay-smoke', message: message, viewport: window.innerWidth
            }, window.location.origin);
        }
        window.dispatchEvent(new Event('pagehide'));
    }
    window.addEventListener('error', function (event) { finish('FAIL: ' + event.message); });
    // Keep every request local: the real API script is replaced at its insertion point.
    var append = document.head.append.bind(document.head);
    document.head.append = function (node) {
        if (node.src === 'https://www.youtube.com/iframe_api') {
            setTimeout(function () {
                try {
                    assert(score() === '0 – 0', 'Initial score leaks results');
                    assert(action('next').disabled, 'Controls enabled before readiness');
                    assert(document.getElementById('replay-youtube').hidden,
                        'YouTube fallback visible before readiness');
                    checkSelectFocus('#replay-set');
                    checkSelectFocus('#replay-spotlight-select');
                    lifecycle('pagehide');
                    lifecycle('pageshow');
                    lifecycle('pageshow');
                    assert(pollers() === 0 && action('next').disabled,
                        'Lifecycle restore revived an unready controller');
                    window.onYouTubeIframeAPIReady();
                } catch (error) { finish('FAIL: ' + error.message); }
            }, 0);
        } else append(node);
    };
    window.YT = {
        Player: function (id, options) {
            events = options.events;
            var player = {
                getCurrentTime: function () { return clock; },
                getPlayerState: function () { return state; },
                getVideoData: function () { return {video_id: videoId}; },
                seekTo: function (time) {
                    requestedSeek = time;
                    if (!deferSeek) clock = time;
                },
                playVideo: function () { state = 1; },
                pauseVideo: function () { state = 2; },
                cueVideoById: function (video) {
                    videoId = video.videoId;
                    clock = 0;
                    state = 5;
                }
            };
            setTimeout(function () {
                try {
                    events.onReady();
                    var scenario = new URLSearchParams(location.search).get('scenario');
                    if (scenario === 'court') {
                        checkCourt().then(function () { finish('PASS'); }, function (error) {
                            finish('FAIL: ' + error.message);
                        });
                        return;
                    }
                    if (scenario) {
                        var scenarioSet = document.getElementById('replay-set');
                        scenarioSet.value = scenario === 'boundaries' ? '2' :
                            (scenario === 'notes' ? '0' :
                                (scenario === 'touches' ? '5' : '3'));
                        scenarioSet.dispatchEvent(new Event('change'));
                        update();
                        chips().forEach(function (button, index) { neutral(button, index + 1); });
                        if (scenario === 'touches') {
                            var sSelect = document.getElementById('replay-spotlight-select');
                            sSelect.value = '7';
                            sSelect.dispatchEvent(new Event('change'));
                            clock = 11.499;
                            update();
                            assert(score() === '0 – 0' &&
                                !document.querySelector('#replay-players tr'),
                                'Touch revealed before t + 1.0s');
                            clock = 11.5;
                            update();
                            assert(score() === '0 – 0', 'Mid-rally touch changed the score');
                            assert(values('#replay-players tr td').slice(0, 4).join('|')
                                .endsWith('|1|0|0'),
                                'First touch did not update table row');
                            assert(document.querySelector('#replay-players tr')
                                .classList.contains('replay-value-pulse'),
                                'First touch row did not pulse');
                            assert(document.querySelector('#replay-spotlight .rating-pill')
                                .classList.contains('replay-value-pulse'),
                                'First touch spotlight did not pulse');
                            neutral(chips()[0], 1);
                            clock = 13.5;
                            update();
                            assert(score() === '0 – 0', 'Kill touch changed score before rally end');
                            assert(document.querySelector('#replay-cards .stat-card:nth-child(2) .stat-value')
                                .textContent === '1',
                                'Kill touch did not update Kills card');
                            neutral(chips()[0], 1);
                            clock = 11.5;
                            update();
                            assert(document.querySelector('#replay-cards .stat-card:nth-child(2) .stat-value')
                                .textContent === '0',
                                'Rewinding between touches did not restore Kills card');
                            clock = 16;
                            update();
                            assert(score() === '1 – 0' && chips()[0].textContent === '1 +',
                                'Rally end did not reveal score and outcome chip');
                        } else if (scenario === 'notes') {
                            assert(document.getElementById('replay-scope').hidden &&
                                document.getElementById('replay-reconciliation').hidden,
                                'Verified normal set shows routine notes');
                            scenarioSet.value = '4';
                            scenarioSet.dispatchEvent(new Event('change'));
                            update();
                            assert(document.getElementById('replay-reconciliation').textContent ===
                                'Sin marcador final registrado; no hay reconciliación independiente del resultado.' &&
                                !document.getElementById('replay-reconciliation').hidden,
                                'Unverified set did not show its missing-score warning');
                            assert(document.getElementById('replay-scope').hidden,
                                'Normal unverified set shows routine scope');
                            checkSelectFocus('#replay-set');
                            scenarioSet.value = '1';
                            scenarioSet.dispatchEvent(new Event('change'));
                            update();
                            checkSelectFocus('#replay-set');
                            assert(document.getElementById('replay-scope').textContent ===
                                'Estadísticas registradas en la grabación' &&
                                !document.getElementById('replay-scope').hidden &&
                                document.getElementById('replay-reconciliation').hidden,
                                'Offset/verified set did not show only its applicable scope');
                            scenarioSet.value = '0';
                            scenarioSet.dispatchEvent(new Event('change'));
                            update();
                            assert(document.getElementById('replay-scope').hidden &&
                                document.getElementById('replay-reconciliation').hidden,
                                'Switching back did not clear the previous set notes');
                        } else if (scenario === 'invalid-delta') {
                            clock = 38;
                            update();
                            assert(document.getElementById('replay-status').textContent.includes('no válido'),
                                'Inconsistent score delta was not reported');
                            assert(!document.getElementById('replay-youtube').hidden &&
                                Array.from(document.querySelectorAll('[data-replay]')).every(function (button) {
                                    return button.disabled;
                                }), 'Inconsistent score did not disable playback controls');
                            chips().forEach(function (button, index) { neutral(button, index + 1); });
                        } else {
                            clock = 14.999;
                            update();
                            chips().forEach(function (button, index) { neutral(button, index + 1); });
                            deferSeek = true;
                            chips()[2].click();
                            assert(requestedSeek === 20, 'Future chip did not request seek');
                            chips().forEach(function (button, index) { neutral(button, index + 1); });
                            clock = 15;
                            update();
                            assert(score() === '4 – 6' && chips()[0].textContent === '1 +',
                                'Offset win not revealed at shared boundary');
                            neutral(chips()[1], 2);
                            assert(chips()[1].getAttribute('aria-current') === 'true',
                                'Newly active shared-boundary chip not current');
                            clock = 20;
                            update();
                            assert(score() === '5 – 7' && chips()[1].textContent === '2 -' &&
                                chips()[2].textContent === '3 +',
                                'Zero-duration serve fault or loss not revealed at completion');
                            clock = 19.999;
                            update();
                            neutral(chips()[1], 2);
                            neutral(chips()[2], 3);
                        }
                        finish('PASS');
                        return;
                    }
                    assert(pollers() === 1, 'Ready player did not start exactly one poller');
                    var youtube = document.getElementById('replay-youtube');
                    assert(youtube.hidden && youtube.href === 'https://www.youtube.com/watch?v=abcdefghijk',
                        'Normal playback must hide the fallback and keep its target');
                    assert(score() === '0 – 0', 'Ready state leaks results');
                    assert(!action('next').disabled, 'Next unavailable with a ready player');
                    action('next').focus();
                    assert(document.activeElement === action('next'), 'Navigation button cannot receive focus');
                    assert(action('repeat').disabled, 'Repeat available before first rally');
                    var spotlightSelect = document.getElementById('replay-spotlight-select');
                    assert(spotlightSelect.options.length === 3, 'Spotlight options omit eligible players');
                    assert(spotlightSelect.options[1].textContent === '#7 · <img src=x>' &&
                        spotlightSelect.options[2].textContent === '#8', 'Spotlight options are not sorted/named');
                    assert(spotlightSelect.value === '8', 'Stored spotlight selection was not restored');
                    assert(!document.getElementById('replay-spotlight').hidden &&
                        document.querySelector('.replay-spotlight-empty').textContent ===
                        'Sin toques registrados en este set', 'Absent player should show zero spotlight');
                    assert(!document.querySelector('#replay-players [data-player="8"]'),
                        'Absent player was added to the table');
                    assert(getComputedStyle(document.querySelector('.replay-spotlight-values'))
                        .gridTemplateColumns.trim().split(/\s+/).length ===
                        (matchMedia('(max-width: 600px)').matches ? 2 : 4),
                        'Spotlight grid has wrong column count');
                    spotlightSelect.value = '7';
                    spotlightSelect.dispatchEvent(new Event('change'));
                    checkSelectFocus('#replay-spotlight-select');
                    assert(localStorage.getItem('va-replay-player') === '7',
                        'Spotlight selection was not persisted');
                    assert(!document.querySelector('#replay-players img'), 'Player name became HTML');
                    assert(!document.getElementById('replay-rallies').textContent.includes('Completada'),
                        'Future rally rows leak completion');
                    assert(document.getElementById('replay-start-note').hidden,
                        'Zero start should not show note');
                    assert(document.getElementById('replay-scope').hidden &&
                        document.getElementById('replay-scope').textContent === '',
                        'Routine scope note should be empty and hidden');
                    assert(document.getElementById('replay-reconciliation').hidden &&
                        document.getElementById('replay-reconciliation').textContent === '',
                        'Verified-set note should be empty and hidden');
                    assert(document.getElementById('replay-scope').getClientRects().length === 0 &&
                        document.getElementById('replay-reconciliation').getClientRects().length === 0,
                        'Hidden viewer notes leave a blank layout gap');
                    assert(values('.replay-spotlight-value span').join('|') ===
                        'Toques|Puntos|Errores|Rating', 'Spotlight must show exactly four values');
                    assert(values('#replay-cards .stat-label').join('|') ===
                        'Puntos directos|Kills|Aces|Toques con error|Eficiencia de ataque|Rally m\u00e1s largo',
                        'Wrong team cards or order');
                    var rallyContent = document.getElementById('replay-rallies').parentElement;
                    var rallyHeading = rallyContent.previousElementSibling;
                    assert(rallyHeading.getAttribute('role') === 'button' &&
                        rallyHeading.getAttribute('aria-expanded') === 'false',
                        'Collapsed section is not keyboard accessible');
                    rallyHeading.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
                    assert(!rallyContent.classList.contains('collapsed') &&
                        rallyHeading.getAttribute('aria-expanded') === 'true',
                        'Enter did not expand the section with matching ARIA state');
                    var firstChip = chips()[0];
                    chips().forEach(function (button, index) { neutral(button, index + 1); });
                    firstChip.focus();
                    clock = 14.999;
                    update();
                    neutral(firstChip, 1);
                    var initialPayload = JSON.parse(document.getElementById('replay-data').textContent);
                    var boundaryRating = initialPayload.sets[0].snapshots[1].players[0].rating;
                    clock = 15;
                    update();
                    assert(values('#replay-players tr td').slice(1).join('|') === '1|1|0|' + boundaryRating,
                        'Boundary table points/errors incorrect');
                    assert(values('.replay-spotlight-value strong').join('|') === '1|1|0|' + boundaryRating,
                        'Boundary spotlight values incorrect');
                    assert(score() === '1 – 0', 'Exact end boundary did not count');
                    assert(document.querySelector('#replay-cards .stat-card:nth-child(2) .stat-value').textContent === '1',
                        'Completed kills incorrect');
                    assert(document.querySelector('#replay-cards .stat-card:last-child .stat-label').textContent ===
                        'Rally más largo', 'Longest rally is not a stat card');
                    assert(document.querySelectorAll('#replay-rallies button').length === 2,
                        'Rally chips were not rendered');
                    assert(document.querySelector('#replay-rallies button[aria-current="true"]').textContent === '1 +',
                        'Active rally chip is not highlighted');
                    assert(chips()[0] === firstChip && document.activeElement === firstChip,
                        'Snapshot update detached the focused rally chip');
                    assert(firstChip.classList.contains('replay-rally--won') &&
                        firstChip.getAttribute('aria-label') === 'Jugada 1, punto ganado',
                        'Completed win has no visual/accessible outcome');
                    neutral(chips()[1], 2);
                    var pinned = document.querySelector('#replay-players tr[aria-current="true"]');
                    assert(pinned && pinned.dataset.player === '7', 'Selected row was not pinned');
                    assert(pinned.querySelector('[aria-hidden="true"]').textContent === '★ ',
                        'Pinned row has no non-color marker');
                    assert(document.querySelector('.replay-spotlight .replay-spotlight-value strong').textContent === '1',
                        'Spotlight did not update live at the rally boundary');
                    var ratingPill = document.querySelector('#replay-spotlight .rating-pill');
                    assert(ratingPill.classList.contains('replay-value-pulse'),
                        'Changed rating did not trigger a pulse');
                    // Simulate the finished animation, then reconcile the same paused snapshot.
                    ratingPill.classList.remove('replay-value-pulse');
                    var valueItems = document.querySelectorAll('.replay-spotlight-value');
                    valueItems.forEach(function (item) { item.classList.remove('replay-value-pulse'); });
                    var previousRating = ratingPill.textContent;
                    assert(state === 2, 'Unchanged snapshot regression must run while paused');
                    update();
                    assert(ratingPill.textContent === previousRating &&
                        !ratingPill.classList.contains('replay-value-pulse'),
                        'Unchanged rating re-triggered the pulse while paused');
                    assert(!Array.from(valueItems).some(function (item) {
                        return item.classList.contains('replay-value-pulse');
                    }), 'Unchanged spotlight values pulsed');
                    clock = 12;
                    update();
                    assert(valueItems[0].classList.contains('replay-value-pulse') &&
                        valueItems[1].classList.contains('replay-value-pulse') &&
                        !valueItems[2].classList.contains('replay-value-pulse') &&
                        valueItems[3].classList.contains('replay-value-pulse'),
                        'Only changed spotlight values should pulse on rewind');
                    assert(ratingPill.textContent !== previousRating &&
                        ratingPill.classList.contains('replay-value-pulse'),
                        'Rewinding to a changed rating did not trigger a pulse');
                    assert(score() === '0 – 0', 'Rewind did not restore score');
                    neutral(firstChip, 1);
                    assert(document.activeElement === firstChip, 'Rewind stole chip focus');
                    assert(document.querySelector('#replay-cards .stat-card:nth-child(2) .stat-value').textContent === '0',
                        'Rewind did not restore kills');
                    assert(document.querySelector('.replay-spotlight .replay-spotlight-value strong').textContent === '0',
                        'Spotlight did not rewind to zero');
                    assert(!document.querySelector('#replay-players tr[aria-current="true"]'),
                        'Player with no touches was kept in the table');
                    clock = 16;
                    update();
                    assert(document.querySelector('#replay-rallies button[aria-current="true"]').textContent === '1 +',
                        'Completed rally chip is not highlighted during gap');
                    document.querySelector('#replay-rallies button').click();
                    assert(clock === 10, 'Rally chip did not seek to its start');
                    clock = 16;
                    update();
                    action('next').click();
                    assert(clock === 30 && state === 2, 'Next did not preserve paused intent');
                    neutral(chips()[1], 2);
                    clock = 38;
                    update();
                    assert(score() === '1 – 1' && action('next').disabled, 'Final boundary incorrect');
                    assert(chips()[1].textContent === '2 -' &&
                        chips()[1].classList.contains('replay-rally--lost') &&
                        chips()[1].getAttribute('aria-label') === 'Jugada 2, punto perdido',
                        'Completed loss has no visual/accessible outcome');
                    assert(values('#replay-players tr td').slice(1, 4).join('|') === '2|1|1',
                        'Error boundary table points/errors incorrect');
                    clock = 16;
                    update();
                    assert(values('#replay-players tr td').slice(1, 4).join('|') === '1|1|0',
                        'Rewind did not restore table points/errors');
                    assert(values('.replay-spotlight-value strong').slice(0, 3).join('|') === '1|1|0',
                        'Rewind did not restore spotlight points/errors');
                    clock = 38;
                    update();
                    var selector = document.getElementById('replay-set');
                    selector.value = '1';
                    selector.dispatchEvent(new Event('change'));
                    assert(score() === '7 – 4' && action('next').disabled, 'Set switch did not reset');
                    chips().forEach(function (button, index) { neutral(button, index + 1); });
                    assert(document.getElementById('replay-start-note').textContent ===
                        'La grabación inicia con el marcador 7–4.', 'Missing start note');
                    assert(document.getElementById('replay-scope').textContent ===
                        'Estadísticas registradas en la grabación', 'Wrong offset scope');
                    assert(!document.getElementById('replay-scope').hidden,
                        'Nonzero recording-start scope was hidden');
                    assert(document.getElementById('replay-reconciliation').hidden,
                        'Verified-set note reappeared after a set switch');
                    update();
                    assert(videoId === 'ABCDEFGHIJK' && clock === 0, 'Set video clock mapping incorrect');
                    assert(youtube.hidden && youtube.href === 'https://www.youtube.com/watch?v=ABCDEFGHIJK',
                        'Hidden fallback did not follow set switching');
                    assert(score() === '7 – 4', 'Set switch retained old statistics');
                    clock = 15;
                    update();
                    clock = 12;
                    update();
                    assert(score() === '7 – 4', 'Offset rewind did not restore start');
                    assert(document.querySelector('#replay-cards .stat-card:nth-child(2) .stat-value').textContent === '0',
                        'Offset added phantom kills');
                    spotlightSelect.value = '8';
                    spotlightSelect.dispatchEvent(new Event('change'));
                    clock = 15;
                    update();
                    assert(document.querySelector('#replay-players tr[aria-current="true"]').dataset.player === '8',
                        'Player spotlight did not follow set switching');
                    clock = 38;
                    update();
                    var tableRows = document.querySelectorAll('#replay-players tr');
                    assert(tableRows.length === 2 && tableRows[0].dataset.player === '8',
                        'Pinned row was not moved ahead of the sorted table');
                    spotlightSelect.value = '';
                    spotlightSelect.dispatchEvent(new Event('change'));
                    tableRows = document.querySelectorAll('#replay-players tr');
                    assert(document.getElementById('replay-spotlight').hidden &&
                        !document.querySelector('#replay-players tr[aria-current="true"]') &&
                        tableRows[0].dataset.player === '7' && tableRows[1].dataset.player === '8',
                        'Ninguno did not restore normal player ordering');
                    assert(localStorage.getItem('va-replay-player') === null,
                        'Ninguno was not persisted');
                    // Back/forward cache: pagehide stops polling; pageshow must resume it
                    // and reconcile at once, without onReady and without duplicates.
                    lifecycle('pagehide');
                    assert(pollers() === 0, 'pagehide left a poller running');
                    clock = 38;
                    state = 1;
                    lifecycle('pageshow');
                    assert(score() === '8 – 5', 'pageshow did not reconcile immediately');
                    assert(pollers() === 1, 'pageshow did not restore exactly one poller');
                    lifecycle('pageshow');
                    lifecycle('pagehide');
                    lifecycle('pagehide');
                    lifecycle('pageshow');
                    lifecycle('pageshow');
                    assert(pollers() === 1, 'Repeated lifecycle events duplicated pollers');
                    clock = 15;
                    setTimeout(function () {
                        try {
                            assert(score() === '8 – 4', 'Restored poller does not follow playback');
                            var controls = document.querySelector('.replay-controls');
                            var mobileControls = matchMedia('(max-width: 600px)').matches;
                            assert(getComputedStyle(controls).display === 'flex',
                                'Control bar must stay a single flex row');
                            assert(controls.children.length === 3 && !controls.contains(youtube) && youtube.hidden,
                                'Control bar must contain only set/repeat/next, with fallback hidden');
                            var setBox = document.querySelector('.replay-control-set').getBoundingClientRect();
                            var repeatBox = action('repeat').getBoundingClientRect();
                            var nextBox = action('next').getBoundingClientRect();
                            assert(Math.abs(repeatBox.top - nextBox.top) <= 2 && repeatBox.right <= nextBox.left,
                                'Replay buttons must share a row');
                            assert(Math.abs(setBox.top - repeatBox.top) <= 4 && setBox.right <= repeatBox.left,
                                'Set selector must share the row with the buttons');
                            assert(repeatBox.height >= 44 && nextBox.height >= 44, 'Buttons must be at least 44px tall');
                            assert(controls.scrollWidth <= controls.clientWidth, 'Control bar overflows horizontally');
                            assert(action('repeat').getAttribute('aria-label') === '\u25c0 Repetir jugada' &&
                                action('next').getAttribute('aria-label') === 'Siguiente jugada \u25b6',
                                'Buttons must keep their full aria-labels');
                            if (mobileControls) {
                                assert(action('repeat').textContent.trim() !== '' &&
                                    getComputedStyle(action('repeat').querySelector('.replay-label-full')).display === 'none',
                                    'Mobile must show the short labels');
                            }
                            assert(document.documentElement.scrollWidth <= window.innerWidth,
                                'Page overflows horizontally');
                            var tableWrap = document.querySelector('.replay-table-wrap');
                            assert(tableWrap.scrollWidth <= tableWrap.clientWidth,
                                'Player table overflows horizontally');
                            var before = getComputedStyle(document.documentElement).getPropertyValue('--surface-2');
                            document.getElementById('themeToggle').click();
                            assert(before !== getComputedStyle(document.documentElement).getPropertyValue('--surface-2'),
                                'Theme toggle did not change theme colors');
                            events.onError();
                            assert(!youtube.hidden && getComputedStyle(youtube).display !== 'none' &&
                                youtube.href === 'https://www.youtube.com/watch?v=ABCDEFGHIJK',
                                'Failure must reveal the selected set fallback');
                            assert(score() === '7 – 4', 'Failure left stale score visible');
                            chips().forEach(function (button, index) { neutral(button, index + 1); });
                            document.querySelectorAll('[data-replay]').forEach(function (button) {
                                assert(button.disabled, 'Failure left an enabled synchronized control');
                            });
                            assert(document.getElementById('replay-status').textContent.includes('no sincronizadas'),
                                'Failure did not explain unavailable statistics');
                            lifecycle('pagehide');
                            lifecycle('pageshow');
                            assert(pollers() === 0, 'Lifecycle restore revived a failed controller');
                            assert(score() === '7 – 4', 'Lifecycle restore resynchronized after failure');
                            document.querySelectorAll('[data-replay]').forEach(function (button) {
                                assert(button.disabled, 'Lifecycle restore re-enabled a failed control');
                            });
                            selector.value = '0';
                            selector.dispatchEvent(new Event('change'));
                            assert(!youtube.hidden && youtube.href === 'https://www.youtube.com/watch?v=abcdefghijk',
                                'Visible fallback did not follow set change after failure');
                            finish('PASS');
                        } catch (error) { finish('FAIL: ' + error.message); }
                    }, 1000);
                } catch (error) { finish('FAIL: ' + error.message); }
            }, 0);
            return player;
        }
    };
}());
