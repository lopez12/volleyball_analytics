/* Real logger UI/import/export/IndexedDB checks; no production test hooks. */
(function () {
    'use strict';
    var expected = '@set: 8-5\n@start: 7-4\n7A# @won @t:10-15\n7A- @lost @t:30-38\n---\n@set: 1-0\n@won:se @t:0-0';
    function assert(value, message) { if (!value) throw new Error(message); }
    function el(id) { return document.getElementById(id); }
    function input(selector, value) {
        var node = document.querySelector(selector);
        node.value = value;
        node.dispatchEvent(new Event('input', {bubbles: true}));
    }
    function waitFor(predicate, label) {
        return new Promise(function (resolve, reject) {
            var attempts = 0;
            function check() {
                try {
                    if (predicate()) { resolve(); return; }
                    if (++attempts > 100) throw new Error('Timed out waiting for logger state: ' + label + '; review=' + (el('review-log') && el('review-log').textContent));
                    // Network-backed turns let real IndexedDB I/O settle under virtual time.
                    fetch('datasets.js', {cache: 'no-store'}).then(function () {
                        setTimeout(check, 20);
                    }, reject);
                } catch (error) { reject(error); }
            }
            check();
        });
    }
    function review() {
        location.hash = '#review';
        window.dispatchEvent(new Event('hashchange'));
        return el('review-log').textContent;
    }
    function analysisScreen() {
        location.hash = '#analysis';
        window.dispatchEvent(new Event('hashchange'));
    }
    function layout() {
        var workspace = document.querySelector('.lg-analysis');
        var side = document.querySelector('.lg-analysis__side');
        var scroll = document.querySelector('.lg-analysis__controls');
        var footer = document.querySelector('.lg-analysis__submit');
        var video = el('analysis-video').getBoundingClientRect();
        var actions = Array.from(document.querySelectorAll('[data-action]'));
        assert(document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
            'Analysis page overflows');
        actions.forEach(function (button) {
            var box = button.getBoundingClientRect();
            assert(box.width >= 44 && box.height >= 44 && button.title.includes(button.dataset.action),
                'Compact action lacks size or full-name tooltip');
        });
        if (innerWidth >= 1024) {
            window.scrollTo(0, window.scrollY + workspace.getBoundingClientRect().top - 16);
            var bounds = footer.getBoundingClientRect();
            assert(bounds.top >= 16 && bounds.bottom <= innerHeight - 15,
                'Submit footer outside viewport: ' + JSON.stringify(bounds.toJSON()));
            assert(actions.every(function (button) {
                return Math.abs(button.getBoundingClientRect().top - actions[0].getBoundingClientRect().top) < 1;
            }), 'Desktop actions do not share one row');
            var pageScroll = window.scrollY;
            scroll.scrollTop = scroll.scrollHeight;
            assert((scroll.scrollHeight <= scroll.clientHeight + 1 || scroll.scrollTop > 0) &&
                window.scrollY === pageScroll, 'Sidebar does not scroll independently');
            scroll.scrollTop = 0;
        } else {
            assert(getComputedStyle(side).display === 'contents' &&
                getComputedStyle(scroll).display === 'contents', 'Mobile sidebar is a nested scroller');
            assert(footer.getBoundingClientRect().bottom <= document.querySelector('.lg-a-rallies')
                .getBoundingClientRect().top, 'Mobile submission follows history');
            assert(actions.every(function (button) {
                return getComputedStyle(button.querySelector('small')).position !== 'absolute';
            }), 'Mobile action names are visually hidden');
        }
        return {width: video.width, height: video.height};
    }
    function importLog(text) {
        var transfer = new DataTransfer();
        transfer.items.add(new File([text], 'test.txt', {type: 'text/plain'}));
        var node = el('lg-import-file');
        node.files = transfer.files;
        node.dispatchEvent(new Event('change'));
        return waitFor(function () { return review() === expected; }, 'import');
    }
    function records() {
        return new Promise(function (resolve, reject) {
            var request = indexedDB.open('registro-partido', 1);
            request.onsuccess = function () {
                var db = request.result;
                var tx = db.transaction('drafts', 'readonly');
                var read = tx.objectStore('drafts').getAll();
                read.onsuccess = function () {
                    resolve(read.result.sort(function (a, b) { return b.updatedAt - a.updatedAt; }));
                };
                tx.oncomplete = function () { db.close(); };
                tx.onerror = function () { reject(tx.error); };
            };
            request.onerror = function () { reject(request.error); };
        });
    }
    function saveLegacyDraft(record) {
        record.sets.forEach(function (set) { delete set.sv; delete set.sr; });
        record.analysis.sets.forEach(function (set) { delete set.start_score; });
        if (record.session) record.session.sets.forEach(function (set) { delete set.start_score; });
        return new Promise(function (resolve, reject) {
            var request = indexedDB.open('registro-partido', 1);
            request.onsuccess = function () {
                var db = request.result;
                var tx = db.transaction('drafts', 'readwrite');
                tx.objectStore('drafts').put(record);
                tx.oncomplete = function () { db.close(); resolve(); };
                tx.onerror = function () { reject(tx.error); };
            };
            request.onerror = function () { reject(request.error); };
        });
    }
    function finish(message) {
        var node = document.createElement('p');
        node.id = 'browser-smoke-result';
        node.textContent = message;
        document.body.append(node);
        document.body.dataset.testViewport = String(innerWidth);
        if (window.parent !== window) window.parent.postMessage({
            type: 'replay-smoke', message: message, viewport: innerWidth
        }, location.origin);
    }
    window.addEventListener('error', function (event) { finish('FAIL: ' + event.message); });
    async function runAssistedTests(query) {
        var seekCalls = [];
        var currentVideoTime = 12.0;
        // Mock YouTube IFrame API over http(s) so videoController is active.
        var origAppend = document.head.appendChild.bind(document.head);
        document.head.appendChild = function (node) {
            if (node && node.src === 'https://www.youtube.com/iframe_api') {
                setTimeout(function () { if (window.onYouTubeIframeAPIReady) window.onYouTubeIframeAPIReady(); }, 0);
                return node;
            }
            return origAppend(node);
        };
        window.YT = {
            Player: function (id, opts) {
                var api = {
                    seekTo: function (s) { seekCalls.push(Math.round(s * 1000) / 1000); },
                    playVideo: function () {},
                    pauseVideo: function () {},
                    getCurrentTime: function () { return currentVideoTime; },
                    destroy: function () {}
                };
                setTimeout(function () { opts.events.onReady(); }, 0);
                return api;
            }
        };
        function importJson(text, name) {
            var transfer = new DataTransfer();
            transfer.items.add(new File([text], name || 'sug.json', {type: 'application/json'}));
            var node = el('lg-import-suggestions');
            node.files = transfer.files;
            node.dispatchEvent(new Event('change'));
        }
        function checkVaTouchTargets() {
            assert(document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
                'Assisted mode overflows viewport (' + document.documentElement.scrollWidth +
                ' > ' + document.documentElement.clientWidth + ')');
            document.querySelectorAll('#analysis-va-toolbar button, #analysis-va-strip button').forEach(function (btn) {
                if (btn.hidden || btn.offsetParent === null) return;
                var box = btn.getBoundingClientRect();
                assert(box.width >= 44 && box.height >= 44,
                    'Assisted button below 44x44: ' + btn.textContent + ' ' + box.width + 'x' + box.height);
            });
        }
        if (sessionStorage.getItem('logger-assisted-phase') === 'reload') {
            sessionStorage.removeItem('logger-assisted-phase');
            await waitFor(function () {
                return review().includes('2S+ 2R! 5E# 12A+ 7D#');
            }, 'assisted reload restore');
            location.hash = '#review';
            window.dispatchEvent(new Event('hashchange'));
            assert(!el('review-export-feedback').hidden, 'feedback export hidden after reload');
            assert(!el('review-export-touches').hidden, 'touches export hidden after reload');
            var logText = el('review-log').textContent;
            assert(!logText.includes('"va"') && !logText.includes('contacts_sha256'),
                '.txt export leaked va metadata');
            var captured = {};
            var origCreate = URL.createObjectURL;
            var origClick = HTMLAnchorElement.prototype.click;
            var lastName = '';
            URL.createObjectURL = function (blob) {
                var r = new FileReader();
                r.onload = function () { captured[lastName] = String(r.result || ''); };
                r.readAsText(blob);
                return 'blob:test';
            };
            HTMLAnchorElement.prototype.click = function () { lastName = this.download || ''; };
            el('review-export-feedback').click();
            await waitFor(function () { return !!captured['01_rival.feedback.json']; }, 'feedback blob');
            el('review-export-touches').click();
            await waitFor(function () { return !!captured['01_rival.touches.json']; }, 'touches blob');
            URL.createObjectURL = origCreate;
            HTMLAnchorElement.prototype.click = origClick;
            var fbPre = document.createElement('pre');
            fbPre.id = 'assisted-export-feedback';
            fbPre.textContent = captured['01_rival.feedback.json'];
            document.body.append(fbPre);
            var tPre = document.createElement('pre');
            tPre.id = 'assisted-export-touches';
            tPre.textContent = captured['01_rival.touches.json'];
            document.body.append(tPre);
            finish('PASS');
            return;
        }
        el('home-new').click();
        location.hash = '#setup';
        input('#setup-dataset', 'test/test');
        input('#setup-opponent', 'Rival');
        input('#setup-order', '01');
        input('.lg-set__score-v', '2');
        input('.lg-set__score-r', '1');
        el('setup-start').click();
        analysisScreen();
        assert(el('analysis-va-strip').hidden, 'VA strip visible before import');
        location.hash = '#review';
        window.dispatchEvent(new Event('hashchange'));
        assert(el('review-export-feedback').hidden, 'feedback btn visible before import');
        assert(el('review-export-touches').hidden, 'touches btn visible before import');

        var pass1 = '@set: 2-1\n@youtube: https://youtu.be/abcdefghijk\n@won @t:10-18\n@lost @t:25-32\n@won @t:40-48\n---\n@set: 1-1\n@youtube: https://youtu.be/abcdefghijk\n@won @t:10-16\n@lost @t:20-26';
        var transfer = new DataTransfer();
        transfer.items.add(new File([pass1], '01_rival.txt', {type: 'text/plain'}));
        el('lg-import-file').files = transfer.files;
        el('lg-import-file').dispatchEvent(new Event('change'));
        await waitFor(function () { return document.querySelectorAll('#analysis-rallies .lg-rally').length === 3; }, 'pass1 import');

        var fixtureText = await (await fetch('assisted_fixture.json', {cache: 'no-store'})).text();
        var fixture = JSON.parse(fixtureText);

        // Hard rejects leave draft untouched and show Spanish error.
        importJson('{not-json', 'bad.json');
        await waitFor(function () { return !el('analysis-va-banner').hidden && el('analysis-va-banner').textContent.includes('JSON válido'); }, 'bad json');
        var wrongDs = JSON.parse(fixtureText); wrongDs.dataset = 'other/team';
        importJson(JSON.stringify(wrongDs), 'ds.json');
        await waitFor(function () { return el('analysis-va-banner').textContent.includes('dataset no coincide'); }, 'bad dataset');
        var wrongMatch = JSON.parse(fixtureText); wrongMatch.match_file = '99_other';
        importJson(JSON.stringify(wrongMatch), 'm.json');
        await waitFor(function () { return el('analysis-va-banner').textContent.includes('partido no coincide'); }, 'bad match');
        var forbidden = JSON.parse(fixtureText); forbidden.sets[0].rallies[0].contacts[0].grade = '#';
        importJson(JSON.stringify(forbidden), 'f.json');
        await waitFor(function () { return el('analysis-va-banner').textContent.includes('campo prohibido'); }, 'forbidden field');
        assert(el('analysis-va-strip').hidden, 'Rejected import mutated state');

        // Valid import with shifted-start warning and unmatched rally 3.
        importJson(JSON.stringify(fixture), '01_rival.suggestions.json');
        await waitFor(function () { return !el('analysis-va-strip').hidden; }, 'valid import');
        assert(!el('analysis-va-banner').hidden && el('analysis-va-banner').textContent.includes('difiere'), 'Missing shifted-start warning');
        assert(el('analysis-va-banner').textContent.includes('sin solapamiento'), 'Missing unmatched warning');
        checkVaTouchTargets();

        // Flagged chip pre-selects top candidate #5 and shows Revisar + Spanish reason.
        var chip2 = document.querySelector('[data-va-select="c:2"]');
        assert(chip2 && chip2.textContent.includes('#5') && chip2.textContent.includes('Revisar') &&
            chip2.textContent.includes('Número oculto'), 'Flagged chip missing pre-selection or reason');

        // Unresolved suggestions block advancing via #replay-next and Enter on body.
        el('replay-next').click();
        assert(document.querySelector('.lg-replay__pos').textContent.includes('Rally 1 / 3'),
            '#replay-next skipped unresolved suggestions');
        assert(el('analysis-va-banner').textContent.includes('sin resolver'),
            'Missing unresolved-suggestions error banner');
        document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
        assert(document.querySelector('.lg-replay__pos').textContent.includes('Rally 1 / 3'),
            'Enter skipped unresolved suggestions');

        // Enter on focused assisted button does NOT get intercepted by sendRally().
        chip2.focus();
        var chipEnter = new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true});
        chip2.dispatchEvent(chipEnter);
        assert(!chipEnter.defaultPrevented, 'Enter was intercepted on focused assisted chip');

        // Clicking chip seeks mocked player to t - 1.0s (12.0 - 1.0 = 11.0).
        seekCalls = [];
        chip2.click();
        await waitFor(function () { return !!document.querySelector('.lg-va-editor'); }, 'editor open');
        assert(seekCalls.some(function (v) { return Math.abs(v - 11.0) < 0.01; }),
            'Chip click did not seek to t - 1.0: ' + JSON.stringify(seekCalls));
        checkVaTouchTargets();

        // Time-only nudge on flagged chip keeps it flagged (does NOT confirm).
        document.querySelector('[data-va-nudge="0.1"]').click();
        assert(document.querySelector('[data-va-select="c:2"]').textContent.includes('Revisar'),
            'Time-only nudge wrongly confirmed flagged touch');
        assert(document.querySelector('.lg-va-editor__hint').textContent.includes('no confirma'),
            'Missing nudge hint');

        // Accept reliable confirms ONLY unflagged id 1 and id 6.
        document.querySelector('[data-va-action="accept-reliable"]').click();
        assert(document.querySelector('[data-va-select="c:1"]').textContent.includes('Confirmado'), 'Reliable 1 not confirmed');
        assert(document.querySelector('[data-va-select="c:6"]').textContent.includes('Confirmado'), 'Reliable 6 not confirmed');
        assert(document.querySelector('[data-va-select="c:2"]').textContent.includes('Revisar'), 'Accept reliable touched flagged 2');
        assert(document.querySelector('[data-va-select="c:3"]').textContent.includes('Revisar'), 'Accept reliable touched flagged 3');
        assert(document.querySelector('[data-va-select="c:4"]').textContent.includes('Revisar'), 'Accept reliable touched flagged 4');

        // Exact 1 ms unflagged edit (10.500 -> 10.501) becomes an edit so touches.json and
        // Python import-feedback agree to the millisecond.
        document.querySelector('[data-va-select="c:1"]').click();
        input('#va-edit-time', '10.501');
        el('va-edit-time').dispatchEvent(new Event('change', {bubbles: true}));
        assert(document.querySelector('[data-va-select="c:1"]').textContent.includes('Editado'),
            '1 ms time edit on unflagged c:1 did not become edit');

        // +0.1 s nudge on unflagged c:6 (11.2 -> 11.3) also becomes an edit.
        document.querySelector('[data-va-select="c:6"]').click();
        document.querySelector('[data-va-nudge="0.1"]').click();
        assert(document.querySelector('[data-va-select="c:6"]').textContent.includes('Editado'),
            'Sub-tolerance +0.1 s edit on unflagged c:6 did not become edit');

        // Confirm flagged id 2 explicitly (time is now 12.1, within 0.15s of 12.0).
        document.querySelector('[data-va-select="c:2"]').click();
        document.querySelector('[data-va-action="confirm-item"]').click();
        assert(document.querySelector('[data-va-select="c:2"]').textContent.includes('Confirmado'), 'Flagged 2 not confirmed');

        // Edit id 3: jersey 8 -> 12 and time 14.2 -> 14.5.
        document.querySelector('[data-va-select="c:3"]').click();
        document.querySelector('[data-va-jersey="12"]').click();
        input('#va-edit-time', '14.5');
        el('va-edit-time').dispatchEvent(new Event('change', {bubbles: true}));
        assert(document.querySelector('[data-va-select="c:3"]').textContent.includes('Editado'), 'id 3 not edited');

        // Delete id 4 with reason pickup.
        document.querySelector('[data-va-select="c:4"]').click();
        el('va-delete-reason').value = 'pickup';
        el('va-delete-reason').dispatchEvent(new Event('change', {bubbles: true}));
        document.querySelector('[data-va-action="delete-item"]').click();
        assert(document.querySelector('[data-va-select="c:4"]').textContent.includes('Eliminado'), 'id 4 not deleted');

        // Add missed touch: reject out-of-window first, then accept 16.0 with #7.
        document.querySelector('[data-va-action="open-add"]').click();
        document.querySelector('[data-va-add-jersey="7"]').click();
        input('#va-add-time', '25.0');
        document.querySelector('[data-va-action="save-add"]').click();
        assert(el('va-add-error').textContent.includes('run_window'), 'Out-of-window add not rejected');
        input('#va-add-time', '16.0');
        document.querySelector('[data-va-action="save-add"]').click();
        assert(document.querySelector('[data-va-select="a:1"]').textContent.includes('Añadido'), 'Added touch missing');
        checkVaTouchTargets();

        // Grade matching tokens for rally 1: 2S+ 2R! 5E# 12A+ 7D#
        [['2', 'S', '+'], ['2', 'R', '!'], ['5', 'E', '#'], ['12', 'A', '+'], ['7', 'D', '#']].forEach(function (t) {
            document.querySelector('[data-player="' + t[0] + '"]').click();
            document.querySelector('[data-action="' + t[1] + '"]').click();
            document.querySelector('[data-grade="' + t[2] + '"]').click();
        });
        // Advance to rally 2 via Enter (allowed once all rally 1 items are resolved).
        document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
        await waitFor(function () { return el('analysis-va-strip').textContent.includes('1 por revisar'); }, 'rally 2');
        document.querySelector('[data-va-action="ignore"]').click();
        assert(el('analysis-va-strip').textContent.includes('ignoradas'), 'Ignore not reflected');

        // Switch to Set 2 (outside replay), open rally 2 in the regular editor, and ignore
        // the entire set — the open entry must be ignored too and save immediately.
        document.querySelector('[data-set="1"]').click();
        await waitFor(function () { return !el('analysis-ignore-set-va').hidden; }, 'set 2 ignore btn');
        document.querySelector('[data-edit="1"]').click();
        await waitFor(function () { return !el('analysis-va-strip').hidden; }, 'set 2 rally 2 open');
        el('analysis-ignore-set-va').click();
        assert(el('analysis-ignore-set-va').textContent.includes('Restaurar'),
            'Set-level ignore did not toggle button label');
        assert(el('analysis-va-strip').textContent.includes('ignoradas'),
            'Set-level ignore left open rally in analysis.entry unresolved');
        el('analysis-send').click();
        assert(document.querySelectorAll('#analysis-rallies .lg-rally').length === 2,
            'Open rally could not be saved immediately after set-level ignore');
        checkVaTouchTargets();

        // Switch back to Set 1 for the mobile/dark layout check.
        document.querySelector('[data-set="0"]').click();

        if (query.get('layout') === '1' || window.parent !== window || query.get('theme') === 'dark') {
            checkVaTouchTargets();
            finish('PASS');
            return;
        }

        // Wait for IndexedDB write before reload.
        var persisted = false;
        await waitFor(function () {
            records().then(function (list) {
                persisted = list.some(function (d) {
                    return d.analysis && d.analysis.vaMeta &&
                        d.analysis.sets[0].rallies[0].tokens.join(' ') === '2S+ 2R! 5E# 12A+ 7D#' &&
                        d.analysis.sets[0].rallies[1].va &&
                        d.analysis.sets[0].rallies[1].va.status === 'ignored' &&
                        d.analysis.sets[1].rallies[0].va &&
                        d.analysis.sets[1].rallies[0].va.status === 'ignored' &&
                        d.analysis.sets[1].rallies[1].va &&
                        d.analysis.sets[1].rallies[1].va.status === 'ignored';
                });
            });
            return persisted;
        }, 'assisted IndexedDB save');
        sessionStorage.setItem('logger-assisted-phase', 'reload');
        location.reload();
    }
    async function runLandingsTests(query) {
        var seekCalls = [];
        var ytPaused = false;
        var ytTime = 28.5;
        var origAppend = document.head.appendChild.bind(document.head);
        document.head.appendChild = function (node) {
            if (node && node.src === 'https://www.youtube.com/iframe_api') {
                setTimeout(function () { if (window.onYouTubeIframeAPIReady) window.onYouTubeIframeAPIReady(); }, 0);
                return node;
            }
            return origAppend(node);
        };
        window.YT = {
            Player: function (id, opts) {
                var api = {
                    seekTo: function (s) { ytTime = s; seekCalls.push(Math.round(s * 1000) / 1000); },
                    playVideo: function () { ytPaused = false; },
                    pauseVideo: function () { ytPaused = true; },
                    getCurrentTime: function () { return ytTime; },
                    getDuration: function () { return 120; },
                    getPlayerState: function () { return ytPaused ? 2 : 1; },
                    setPlaybackRate: function () {},
                    destroy: function () {}
                };
                setTimeout(function () { opts.events.onReady(); }, 0);
                return api;
            }
        };
        function checkLandingTouchTargets() {
            assert(document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
                'Landings mode overflows viewport (' + document.documentElement.scrollWidth +
                ' > ' + document.documentElement.clientWidth + ')');
            document.querySelectorAll('#analysis-video-bar button, #analysis-landing-panel button').forEach(function (btn) {
                if (btn.hidden || btn.offsetParent === null) return;
                var box = btn.getBoundingClientRect();
                assert(box.width >= 44 && box.height >= 44,
                    'Landing button below 44x44: ' + btn.textContent + ' ' + box.width + 'x' + box.height);
            });
        }
        function importJson(text, name) {
            var transfer = new DataTransfer();
            transfer.items.add(new File([text], name || 'sug.json', {type: 'application/json'}));
            var node = el('lg-import-suggestions');
            node.files = transfer.files;
            node.dispatchEvent(new Event('change'));
        }
        function stubAndLoadLocalVideo(name, width, height, duration) {
            var transfer = new DataTransfer();
            transfer.items.add(new File([''], name || 'set1.mp4', {type: 'video/mp4'}));
            var node = el('lg-local-video-input');
            node.files = transfer.files;
            node.dispatchEvent(new Event('change'));
            var vid = el('lg-local-video');
            assert(vid, 'Local <video> element did not mount');
            var simTime = 12.0;
            var simPaused = true;
            Object.defineProperty(vid, 'videoWidth', { configurable: true, get: function () { return width; } });
            Object.defineProperty(vid, 'videoHeight', { configurable: true, get: function () { return height; } });
            Object.defineProperty(vid, 'duration', { configurable: true, get: function () { return duration; } });
            Object.defineProperty(vid, 'paused', { configurable: true, get: function () { return simPaused; } });
            Object.defineProperty(vid, 'currentTime', {
                configurable: true,
                get: function () { return simTime; },
                set: function (v) { simTime = v; }
            });
            vid.play = function () { simPaused = false; vid.dispatchEvent(new Event('play')); return Promise.resolve(); };
            vid.pause = function () { simPaused = true; vid.dispatchEvent(new Event('pause')); };
            vid.addEventListener('error', function (e) { e.stopImmediatePropagation(); }, true);
            vid.dispatchEvent(new Event('loadedmetadata'));
            return {
                el: vid,
                getTime: function () { return simTime; },
                setTime: function (v) { simTime = v; vid.dispatchEvent(new Event('seeked')); },
                isPaused: function () { return simPaused; }
            };
        }

        if (sessionStorage.getItem('logger-landings-phase') === 'reload') {
            sessionStorage.removeItem('logger-landings-phase');
            await waitFor(function () {
                location.hash = '#review';
                window.dispatchEvent(new Event('hashchange'));
                return !el('review-export-landings').hidden;
            }, 'landings reload restore');
            var txtOut = el('review-log').textContent;
            assert(!txtOut.includes('va-landings') && !txtOut.includes('image_px') && !txtOut.includes('court_xy_m'),
                '.txt export leaked landing metadata');
            var captured = {};
            var origCreate = URL.createObjectURL;
            var origClick = HTMLAnchorElement.prototype.click;
            var lastName = '';
            URL.createObjectURL = function (blob) {
                var r = new FileReader();
                r.onload = function () { captured[lastName] = String(r.result || ''); };
                r.readAsText(blob);
                return 'blob:test';
            };
            HTMLAnchorElement.prototype.click = function () { lastName = this.download || ''; };
            el('review-export-landings').click();
            await waitFor(function () { return !!captured['01_rival.landings.json']; }, 'landings blob');
            URL.createObjectURL = origCreate;
            HTMLAnchorElement.prototype.click = origClick;
            var pre = document.createElement('pre');
            pre.id = 'landings-export-json';
            pre.textContent = captured['01_rival.landings.json'];
            document.body.append(pre);
            finish('PASS');
            return;
        }

        el('home-new').click();
        location.hash = '#setup';
        input('#setup-dataset', 'test/test');
        input('#setup-opponent', 'Rival');
        input('#setup-order', '01');
        input('.lg-set__score-v', '2');
        input('.lg-set__score-r', '1');
        el('setup-start').click();
        analysisScreen();

        var pass1 = '@set: 2-1\n@youtube: https://youtu.be/abcdefghijk\n@won @t:10-18\n@lost @t:25-32\n@won @t:40-48\n---\n@set: 1-1\n@youtube: https://youtu.be/abcdefghijk\n@won @t:10-16\n@lost @t:20-26';
        var transfer = new DataTransfer();
        transfer.items.add(new File([pass1], '01_rival.txt', {type: 'text/plain'}));
        el('lg-import-file').files = transfer.files;
        el('lg-import-file').dispatchEvent(new Event('change'));
        await waitFor(function () { return document.querySelectorAll('#analysis-rallies .lg-rally').length === 3; }, 'landings pass1 import');

        var fixtureText = await (await fetch('landings_fixture.json', {cache: 'no-store'})).text();
        importJson(fixtureText, '01_rival.suggestions.json');
        await waitFor(function () { return !el('analysis-va-strip').hidden && !el('analysis-landing-panel').hidden; }, 'landing panel visible');
        // Resolve Set 1 rally 1's VA items? No — ignore suggestions for rally 1 only so advancing works cleanly!
        document.querySelector('[data-va-action="ignore"]').click();

        // Mount local <video> provider and verify 0.25x + frame-centre stepping (buttons + keys).
        var localVid = stubAndLoadLocalVideo('set1.mp4', 1920, 1080, 120);
        assert(el('lg-local-video'), 'Local video did not stay mounted');
        document.querySelector('[data-video-rate="0.25"]').click();
        assert(Math.abs(localVid.el.playbackRate - 0.25) < 0.001, '0.25x playbackRate not applied');
        localVid.setTime(0.0);
        document.querySelector('[data-video-step="1"]').click();
        assert(Math.abs(localVid.getTime() - (1.5 / 30)) < 1e-4, 'Step +1 frame from 0 failed: ' + localVid.getTime());
        document.querySelector('[data-video-step="1"]').click();
        assert(Math.abs(localVid.getTime() - (2.5 / 30)) < 1e-4, 'Step +1 frame (2nd) failed: ' + localVid.getTime());
        document.querySelector('[data-video-step="-1"]').click();
        assert(Math.abs(localVid.getTime() - (1.5 / 30)) < 1e-4, 'Step -1 frame failed: ' + localVid.getTime());
        localVid.setTime(15.0);
        document.body.dispatchEvent(new KeyboardEvent('keydown', {key: '.', bubbles: true, cancelable: true}));
        assert(Math.abs(localVid.getTime() - (451.5 / 30)) < 1e-4, 'Key . step failed: ' + localVid.getTime());
        document.body.dispatchEvent(new KeyboardEvent('keydown', {key: ',', bubbles: true, cancelable: true}));
        assert(Math.abs(localVid.getTime() - (450.5 / 30)) < 1e-4, 'Key , step failed: ' + localVid.getTime());
        checkLandingTouchTargets();

        // Rally 1: accept suggestion (preserves suggestion, marks accepted: true, shows zone).
        assert(el('analysis-landing-panel').textContent.includes('Sugerencia:'), 'Missing suggestion bar');
        assert(el('analysis-landing-panel').textContent.includes('Zona'), 'Missing display-only zone');
        document.querySelector('[data-landing-action="accept-suggestion"]').click();
        assert(el('analysis-landing-panel').textContent.includes('aceptada'), 'Accept suggestion not reflected');
        assert(document.querySelector('#analysis-video-overlay svg circle.lg-pin--human'), 'Accepted themed pin not rendered');

        // Advance to rally 2 (local video active); click overlay at center of content box.
        el('replay-next').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 2 / 3'); }, 'landings rally 2');
        document.querySelector('[data-va-action="ignore"]').click();
        localVid.setTime(29.2);
        document.querySelector('[data-landing-action="toggle-pick"]').click();
        var overlay = el('analysis-video-overlay');
        assert(overlay.classList.contains('is-picking'), 'Overlay did not enter picking mode');
        var oRect = overlay.getBoundingClientRect();
        overlay.dispatchEvent(new MouseEvent('click', {
            bubbles: true,
            clientX: oRect.left + oRect.width / 2,
            clientY: oRect.top + oRect.height / 2
        }));
        assert(!overlay.classList.contains('is-picking'), 'Overlay stayed in picking mode after click');
        assert(el('analysis-landing-panel').textContent.includes('Piso') &&
            el('analysis-landing-panel').textContent.includes('cancha:'), 'Missing projected floor readout');

        // Test YouTube-only fallback: remove local video, remount YT player, pick rally 2 again?
        // Actually check YT fallback cleanly on rally 2 after toggling pick mode, leaving court_xy_m projected.
        document.querySelector('[data-video-action="clear-local"]').click();
        await waitFor(function () {
            return !!el('lg-yt-player') &&
                !document.querySelector('[data-landing-action="toggle-pick"]').disabled &&
                document.querySelector('[data-landing-action="sync-time"]') &&
                !document.querySelector('[data-landing-action="sync-time"]').disabled;
        }, 'YT remount and ready after clearing local video');
        ytTime = 28.5;
        document.querySelector('[data-landing-action="toggle-pick"]').click();
        assert(el('analysis-landing-panel').textContent.includes('Modo YouTube'), 'Missing YouTube overlay hint');
        oRect = el('analysis-video-overlay').getBoundingClientRect();
        el('analysis-video-overlay').dispatchEvent(new MouseEvent('click', {
            bubbles: true,
            clientX: oRect.left + oRect.width * 0.25,
            clientY: oRect.top + oRect.height * 0.5
        }));
        assert(el('analysis-landing-panel').textContent.includes('t: 28.5 s'), 'YouTube overlay click did not capture YT time');

        // Rally 3: mark net.
        el('replay-next').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 3 / 3'); }, 'landings rally 3');
        document.querySelector('[data-va-action="ignore"]').click();
        document.querySelector('[data-landing-kind="net"]').click();
        assert(el('analysis-landing-panel').textContent.includes('Red'), 'Net landing not marked');

        // Set 2 Rally 1: fallback image_size disables picking; check t_offset_s=2.0 on local video.
        document.querySelector('[data-set="1"]').click();
        await waitFor(function () { return document.querySelectorAll('#analysis-rallies .lg-rally').length === 2; }, 'set 2');
        el('replay-start').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 1 / 2'); }, 'set 2 rally 1');
        document.querySelector('[data-va-action="ignore"]').click();
        assert(document.querySelector('[data-landing-action="toggle-pick"]').disabled,
            'Marcar en video should be disabled on fallback image_size');
        assert(el('analysis-landing-panel').textContent.includes('image_size'),
            'Missing fallback image_size warning');
        var set2Vid = stubAndLoadLocalVideo('set2.mp4', 1280, 720, 120);
        // onReady seeks to rally 1 start (10.0) + t_offset_s (2.0) = 12.0 on raw local clock.
        assert(Math.abs(set2Vid.getTime() - 12.0) < 0.01,
            'Local seek did not apply t_offset_s=2.0: ' + set2Vid.getTime());
        assert(el('video-time-readout').textContent.includes('0:10.00'),
            'Local time readout did not subtract t_offset_s=2.0: ' + el('video-time-readout').textContent);
        document.querySelector('[data-video-action="clear-local"]').click();
        document.querySelector('[data-landing-kind="not_visible"]').click();
        var noteEl = el('landing-note');
        noteEl.value = 'detrás de jugadoras';
        noteEl.dispatchEvent(new Event('change', {bubbles: true}));

        // Switch back to Set 1 for mobile/dark layout checks.
        document.querySelector('[data-set="0"]').click();
        await waitFor(function () { return document.querySelectorAll('#analysis-rallies .lg-rally').length === 3; }, 'back to set 1');
        checkLandingTouchTargets();

        if (query.get('layout') === '1' || window.parent !== window || query.get('theme') === 'dark') {
            finish('PASS');
            return;
        }

        // Wait for IndexedDB write before reload.
        var persisted = false;
        await waitFor(function () {
            records().then(function (list) {
                persisted = list.some(function (d) {
                    return d.analysis &&
                        d.analysis.sets[0].rallies[0].landing &&
                        d.analysis.sets[0].rallies[0].landing.accepted === true &&
                        d.analysis.sets[0].rallies[1].landing &&
                        d.analysis.sets[0].rallies[1].landing.kind === 'floor' &&
                        d.analysis.sets[0].rallies[2].landing &&
                        d.analysis.sets[0].rallies[2].landing.kind === 'net' &&
                        d.analysis.sets[1].rallies[0].landing &&
                        d.analysis.sets[1].rallies[0].landing.note === 'detrás de jugadoras';
                });
            });
            return persisted;
        }, 'landings IndexedDB save');
        sessionStorage.setItem('logger-landings-phase', 'reload');
        location.reload();
    }
    async function runTouchReviewTests(query) {
        var origAppend = document.head.appendChild.bind(document.head);
        document.head.appendChild = function (node) {
            if (node && node.src === 'https://www.youtube.com/iframe_api') {
                setTimeout(function () { if (window.onYouTubeIframeAPIReady) window.onYouTubeIframeAPIReady(); }, 0);
                return node;
            }
            return origAppend(node);
        };
        window.YT = {
            Player: function (id, opts) {
                var api = {
                    seekTo: function () {},
                    playVideo: function () {},
                    pauseVideo: function () {},
                    getCurrentTime: function () { return 12.0; },
                    getDuration: function () { return 120; },
                    getPlayerState: function () { return 2; },
                    setPlaybackRate: function () {},
                    destroy: function () {}
                };
                setTimeout(function () { opts.events.onReady(); }, 0);
                return api;
            }
        };
        function checkTrLayout() {
            assert(document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
                'Touch-review mode overflows viewport (' + document.documentElement.scrollWidth +
                ' > ' + document.documentElement.clientWidth + ')');
            document.querySelectorAll('#analysis-video-bar button, #analysis-touch-review-panel button').forEach(function (btn) {
                if (btn.hidden || btn.offsetParent === null) return;
                var box = btn.getBoundingClientRect();
                assert(box.width >= 44 && box.height >= 44,
                    'Touch-review button below 44x44: ' + btn.textContent + ' ' + box.width + 'x' + box.height);
            });
        }
        function pressKey(k) {
            document.body.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true, cancelable: true}));
        }
        function stubLocal(name, width, height, duration) {
            var transfer = new DataTransfer();
            transfer.items.add(new File([''], name || 'set1.mp4', {type: 'video/mp4'}));
            var node = el('lg-local-video-input');
            node.files = transfer.files;
            node.dispatchEvent(new Event('change'));
            var vid = el('lg-local-video');
            var simTime = 0.0;
            var simPaused = true;
            Object.defineProperty(vid, 'videoWidth', { configurable: true, get: function () { return width; } });
            Object.defineProperty(vid, 'videoHeight', { configurable: true, get: function () { return height; } });
            Object.defineProperty(vid, 'duration', { configurable: true, get: function () { return duration; } });
            Object.defineProperty(vid, 'paused', { configurable: true, get: function () { return simPaused; } });
            Object.defineProperty(vid, 'currentTime', {
                configurable: true,
                get: function () { return simTime; },
                set: function (v) { simTime = v; }
            });
            vid.play = function () { simPaused = false; vid.dispatchEvent(new Event('play')); return Promise.resolve(); };
            vid.pause = function () { simPaused = true; vid.dispatchEvent(new Event('pause')); };
            vid.addEventListener('error', function (e) { e.stopImmediatePropagation(); }, true);
            vid.dispatchEvent(new Event('loadedmetadata'));
            return {
                el: vid,
                getTime: function () { return simTime; },
                setTime: function (v) { simTime = v; vid.dispatchEvent(new Event('timeupdate')); },
                isPaused: function () { return simPaused; }
            };
        }

        if (sessionStorage.getItem('logger-tr-phase') === 'reload') {
            sessionStorage.removeItem('logger-tr-phase');
            await waitFor(function () {
                location.hash = '#review';
                window.dispatchEvent(new Event('hashchange'));
                return !el('review-export-touch-review').hidden;
            }, 'touch-review reload restore');
            var captured = {};
            var origCreate = URL.createObjectURL;
            var origClick = HTMLAnchorElement.prototype.click;
            var lastName = '';
            URL.createObjectURL = function (blob) {
                var r = new FileReader();
                r.onload = function () { captured[lastName] = String(r.result || ''); };
                r.readAsText(blob);
                return 'blob:test';
            };
            HTMLAnchorElement.prototype.click = function () { lastName = this.download || ''; };
            function captureExport() {
                captured['01_rival.touch-review.json'] = '';
                el('review-export-touch-review').click();
                return waitFor(function () { return !!captured['01_rival.touch-review.json']; }, 'tr export blob')
                    .then(function () { return captured['01_rival.touch-review.json']; });
            }
            var initialExport = await captureExport();
            var initialDoc = JSON.parse(initialExport);
            assert(initialDoc.sets.length === 2, 'Expected 2 sets in touch-review export');
            assert(initialDoc.sets[1].set_index === 2 && initialDoc.sets[1].t_offset_s === 2 &&
                initialDoc.sets[1].fps === 30 && initialDoc.sets[1].rallies[0].own[0].t === 11,
                'Set 2 offset/fps/time mismatch: ' + JSON.stringify(initialDoc.sets[1]));

            // Dirty import: mismatched tokens, non-monotonic own, complete-with-pending + unsorted rival, out-of-window.
            var impObj = {
                kind: 'va-touch-review',
                schema_version: 1,
                dataset: 'test/test',
                match_file: '01_rival',
                sets: [{
                    set_index: 1,
                    fps: null,
                    t_offset_s: 0,
                    rallies: [
                        {
                            rally_index: 1, tokens: ['7S+', '12E#', '5A#'], status: 'complete',
                            own: [{t: 15.0}, {t: 11.0}, {t: 14.0}], own_extra: [], rival: [], note: null
                        },
                        {
                            rally_index: 2, tokens: ['99S#'], status: 'complete',
                            own: [{t: 20.0}], own_extra: [], rival: [], note: null
                        },
                        {
                            rally_index: 3, tokens: ['7R+', '12E+', '8A-'], status: 'complete',
                            own: [{t: 26.0}, {t: null}, {t: null}], own_extra: [],
                            rival: [{t: 30.0}, {t: 27.0}], note: null
                        },
                        {
                            rally_index: 4, tokens: [], status: 'complete',
                            own: [], own_extra: [], rival: [{t: 99.0}], note: null
                        }
                    ]
                }]
            };
            var trIn = el('lg-import-touch-review');
            var dt = new DataTransfer();
            dt.items.add(new File([JSON.stringify(impObj)], '01_rival.touch-review.json', {type: 'application/json'}));
            trIn.files = dt.files;
            trIn.dispatchEvent(new Event('change'));
            await waitFor(function () {
                var txt = el('analysis-va-banner').textContent;
                return !el('analysis-va-banner').hidden &&
                    txt.includes('tokens no coinciden') &&
                    txt.includes('no monótonos') &&
                    txt.includes('parcial') &&
                    txt.includes('reordenó') &&
                    txt.includes('fuera de la ventana');
            }, 'tr dirty import warnings');
            var sanitizedDoc = JSON.parse(await captureExport());
            var s1r3 = sanitizedDoc.sets[0].rallies.filter(function (x) { return x.rally_index === 3; })[0];
            assert(s1r3 && s1r3.status === 'partial', 'Dirty import kept complete with pending own');
            assert(s1r3.rival.length === 2 && s1r3.rival[0].t === 27 && s1r3.rival[1].t === 30,
                'Dirty import did not sort rival: ' + JSON.stringify(s1r3.rival));
            var s1r4 = sanitizedDoc.sets[0].rallies.filter(function (x) { return x.rally_index === 4; })[0];
            assert(s1r4 && s1r4.rival.length === 1 && s1r4.rival[0].t === 41.2,
                'Out-of-window import overwrote rally 4');
            var s1r1 = sanitizedDoc.sets[0].rallies.filter(function (x) { return x.rally_index === 1; })[0];
            assert(s1r1 && s1r1.own[0].t === 11.5 && s1r1.own[2].t === 14.5,
                'Non-monotonic import overwrote rally 1');
            URL.createObjectURL = origCreate;
            HTMLAnchorElement.prototype.click = origClick;

            // Verify .txt matches baseline byte-for-byte.
            var beforeTxt = sessionStorage.getItem('logger-tr-txt');
            sessionStorage.removeItem('logger-tr-txt');
            location.hash = '#review';
            window.dispatchEvent(new Event('hashchange'));
            assert(el('review-log').textContent === beforeTxt, '.txt changed after touch-review mode');

            var pre = document.createElement('pre');
            pre.id = 'touch-review-export-json';
            pre.textContent = initialExport;
            document.body.append(pre);
            finish('PASS');
            return;
        }

        el('home-new').click();
        location.hash = '#setup';
        input('#setup-dataset', 'test/test');
        input('#setup-opponent', 'Rival');
        input('#setup-order', '01');
        input('.lg-set__score-v', '2');
        input('.lg-set__score-r', '1');
        el('setup-start').click();
        analysisScreen();

        var logTxt = [
            '@set: 2-1',
            '@youtube: https://youtu.be/abcdefghijk',
            '7S+ 12E# @won @t:10-18',
            '7S+ @won',
            '7R+ 12E+ 8A- @lost @t:25-32',
            '@won:se @t:40-44',
            '---',
            '@set: 1-0',
            '@youtube: https://youtu.be/abcdefghijk',
            '7S+ @won @t:10-15',
            '12S+ @won @t:25'
        ].join('\n');
        var transfer = new DataTransfer();
        transfer.items.add(new File([logTxt], '01_rival.txt', {type: 'text/plain'}));
        el('lg-import-file').files = transfer.files;
        el('lg-import-file').dispatchEvent(new Event('change'));
        await waitFor(function () { return document.querySelectorAll('#analysis-rallies .lg-rally').length === 4; }, 'tr log import');

        // YouTube-only: toggle disabled and specific reason shown (visible text + tooltip).
        await waitFor(function () { return !!el('video-touch-mode-toggle'); }, 'tr toggle present');
        assert(el('video-touch-mode-toggle').disabled, 'Marcar toques must be disabled without local video');
        assert(el('analysis-video-bar').textContent.includes('video local'), 'Missing YouTube disabled hint');
        assert(el('video-touch-mode-toggle').title.includes('video local'), 'Missing disabled tooltip');

        // Load local video and test unsaved grading edit flush on entry (Fix 2) + timing prompt (#100).
        var vid = stubLocal('set1.mp4', 1920, 1080, 120);
        assert(!el('video-touch-mode-toggle').disabled, 'Marcar toques should be enabled with local video');
        pressKey('5');
        pressKey('A');
        pressKey('#');
        pressKey('7'); // partial selection must reset on entry
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !!el('tr-timing-confirm'); }, 'tr timing prompt open');
        assert(el('tr-timing-offset').value === '0', 'Timing prompt default offset must be 0');
        assert(el('tr-timing-fps').value === '30', 'Timing prompt default fps must be 30');
        el('tr-timing-confirm').click();
        await waitFor(function () { return !el('analysis-touch-review-panel').hidden && !el('tr-timing-confirm'); }, 'tr panel open');
        assert(el('analysis-touch-review-panel').textContent.includes('Propios: 0/3') &&
            el('analysis-touch-review-panel').textContent.includes('5A#') &&
            !el('analysis-touch-review-panel').textContent.includes('Obsoleta'),
            'Unsaved grading edit not flushed on entering touch-review mode');
        // Confirmed offset/fps readout shown in header (#100).
        assert(el('analysis-touch-review-panel').textContent.includes('Offset: 0 s'),
            'Missing confirmed offset readout');
        assert(Math.abs(vid.el.playbackRate - 0.25) < 0.001, 'Touch mode must set 0.25x');
        assert(Math.abs(vid.getTime() - 6.0) < 0.01 && vid.isPaused(), 'Entry must seek to start-4.0 paused');

        // Capture baseline .txt after the intentional grading edit was flushed on entry.
        location.hash = '#review';
        window.dispatchEvent(new Event('hashchange'));
        var baselineTxt = el('review-log').textContent;
        assert(baselineTxt.includes('7S+ 12E# 5A# @won @t:10-18'), 'Flushed edit missing from .txt');
        sessionStorage.setItem('logger-tr-txt', baselineTxt);
        analysisScreen();
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !el('analysis-touch-review-panel').hidden; }, 'tr panel reopen');
        checkTrLayout();

        // Grading keys are inert in touch mode.
        var chainBefore = el('analysis-chain').textContent;
        pressKey('7');
        pressKey('A');
        pressKey('#');
        assert(el('analysis-chain').textContent === chainBefore, 'Grading keys mutated chain in touch mode');

        // Space plays, auto-pause fires at end + 2.0 (20.0).
        pressKey(' ');
        assert(!vid.isPaused(), 'Space did not play');
        vid.setTime(20.1);
        assert(vid.isPaused(), 'Auto-pause did not trigger at end + 2.0');

        // Enter on untouched rally refuses without persisting a partial review (Fix 7).
        pressKey('Enter');
        assert(el('analysis-touch-review-panel').textContent.includes('Quedan 3 toque(s) propio(s)'),
            'Enter did not refuse untouched rally');
        var untouchedList = await records();
        assert(!untouchedList.some(function (d) {
            return d.analysis && d.analysis.sets[0].rallies[0].touchReview;
        }), 'Enter persisted an all-pending review for untouched rally');

        // Rally 1 (7S+ 12E# 5A#): J mark, earlier refusal, K rival, H extra, N skip, undo, log_mismatch, retime.
        vid.setTime(11.0);
        pressKey('j');
        assert(el('analysis-touch-review-panel').textContent.includes('Propios: 1/3'), 'J did not mark own[0]');
        vid.setTime(10.5);
        pressKey('j');
        assert(el('analysis-touch-review-panel').textContent.includes('No se puede marcar antes'), 'Earlier own mark not refused');
        vid.setTime(12.2);
        pressKey('k');
        vid.setTime(13.0);
        pressKey('h');
        pressKey('n');
        assert(el('analysis-touch-review-panel').textContent.includes('no visible'), 'N did not skip as not_visible');
        pressKey('Backspace');
        assert(el('analysis-touch-review-panel').textContent.includes('Omitidos: 0'), 'Backspace did not undo skip');
        document.querySelector('[data-tr-action="skip-log-mismatch"]').click();
        assert(el('analysis-touch-review-panel').textContent.includes('no coincide'), 'log_mismatch button failed');
        document.querySelector('[data-tr-select="own:0"]').click();
        vid.setTime(11.5);
        document.querySelector('[data-tr-action="retime-selected"]').click();
        assert(el('analysis-touch-review-panel').textContent.includes('0:11.50'), 'Retime failed');
        pressKey('Escape');
        assert(!document.querySelector('.lg-tr-panel__editor'), 'Escape did not deselect');
        vid.setTime(14.5);
        pressKey('j');
        // Clicking step button blurs it so Enter completes rally instead of stepping again (Fix 8).
        var stepBtn = document.querySelector('[data-video-step="1"]');
        stepBtn.focus();
        stepBtn.click();
        assert(document.activeElement !== stepBtn, 'Step button kept focus in touch-review mode');
        // Complete with Enter -> skips untimestamped Rally 2 and lands on Rally 3 (25 - 4 = 21.0 paused) (Fix 3).
        pressKey('Enter');
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 3 / 4'); }, 'tr rally 3 skip');
        assert(Math.abs(vid.getTime() - 21.0) < 0.01 && vid.isPaused(), 'Rally 3 did not pre-roll paused');

        // Rally 3: mark only first token (leave partial), exit mode -> verify read-only (Fix 1).
        vid.setTime(26.0);
        pressKey('j');
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !document.querySelector('.lg-screen.is-touch-review'); }, 'exited touch mode');
        assert(!document.querySelector('#analysis-touch-review-panel [data-tr-select]'), 'Chips editable outside mode');
        assert(!el('tr-note'), 'Note input editable outside mode');
        assert(!!document.querySelector('#analysis-touch-review-panel .lg-tr-chip--readonly'), 'Missing readonly chips');
        // Go to Rally 1 and re-enter -> resumes at first incomplete timestamped Rally 3 (Fix 3).
        el('replay-prev').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 2 / 4'); }, 'back to rally 2');
        el('replay-prev').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 1 / 4'); }, 'back to rally 1');
        assert(!document.querySelector('#analysis-touch-review-panel [data-tr-select]'), 'Rally 1 chips editable outside mode');
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 3 / 4'); }, 're-entry jumped to rally 3');

        // Advance via #replay-next -> skips untimestamped Rally 2 -> Rally 3, then back via #replay-prev -> Rally 1.
        el('replay-prev').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 1 / 4'); }, 'prev skipped rally 2');
        assert(!!document.querySelector('.lg-screen.is-touch-review'), 'prev exited touch mode');
        el('replay-next').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 3 / 4'); }, 'next skipped rally 2');
        assert(!!document.querySelector('.lg-screen.is-touch-review'), 'next exited touch mode');

        // Advance to Rally 4 (@won:se, tokens: []): mark rival K, add note, complete -> end-of-set notice (Fix 3).
        el('replay-next').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 4 / 4'); }, 'tr rally 4');
        vid.setTime(41.2);
        pressKey('k');
        var trNote = el('tr-note');
        trNote.value = 'saque rival a la red';
        trNote.dispatchEvent(new Event('change', {bubbles: true}));
        pressKey('Enter');
        await waitFor(function () {
            return !document.querySelector('.lg-screen.is-touch-review') &&
                !el('analysis-va-banner').hidden &&
                el('analysis-va-banner').textContent.includes('Revisión de toques terminada para este set.');
        }, 'end-of-set notice');

        // Clear local video (back to YouTube): verify Rally 1 panel is read-only (Fix 1).
        document.querySelector('[data-video-action="clear-local"]').click();
        el('replay-start').click();
        await waitFor(function () { return !el('analysis-touch-review-panel').hidden; }, 'tr readonly on youtube');
        assert(!document.querySelector('#analysis-touch-review-panel [data-tr-select]'), 'Chips editable on YouTube');
        assert(!document.querySelector('.lg-tr-panel__editor'), 'Editor shown on YouTube');
        assert(!el('tr-note'), 'Note input shown on YouTube');
        checkTrLayout();

        if (query.get('layout') === '1' || window.parent !== window || query.get('theme') === 'dark') {
            finish('PASS');
            return;
        }

        // Set 2: import va-suggestions with t_offset_s = 2.0, fps = 30 (Fix 10) + open-ended rally (Fix 6).
        document.querySelector('[data-set="1"]').click();
        await waitFor(function () { return document.querySelectorAll('#analysis-rallies .lg-rally').length === 2; }, 'tr set 2');
        var sugDoc = {
            schema_version: 1,
            kind: 'va-suggestions',
            phase: 1,
            dataset: 'test/test',
            match_file: '01_rival',
            source_log_sha256: 'c'.repeat(64),
            sets: [{
                set_index: 2,
                fps: 30,
                t_offset_s: 2.0,
                rallies: [{
                    rally_id: '01_rival:s2-r1',
                    rally_index: 1,
                    window: [10, 15],
                    run_window: [6, 17],
                    contacts: [],
                    contacts_sha256: 'a'.repeat(64),
                    corrections_sha256: null,
                    config_sha: 'b'.repeat(64)
                }]
            }]
        };
        var sugIn = el('lg-import-suggestions');
        var sdt = new DataTransfer();
        sdt.items.add(new File([JSON.stringify(sugDoc)], '01_rival.suggestions.json', {type: 'application/json'}));
        sugIn.files = sdt.files;
        sugIn.dispatchEvent(new Event('change'));
        await waitFor(function () { return !el('analysis-va-strip').hidden; }, 'tr set 2 va-suggestions import');

        var vid2 = stubLocal('set2.mp4', 1920, 1080, 120);
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !el('analysis-touch-review-panel').hidden; }, 'tr set 2 panel open');
        assert(!el('tr-timing-confirm'), 'Timing prompt must not appear when suggestions set t_offset_s');
        assert(el('analysis-touch-review-panel').textContent.includes('(sugerencias)'),
            'Set 2 timing readout missing sugerencias label');
        // Raw local time 13.0 with t_offset_s = 2.0 -> exported mark must be 11.0.
        vid2.setTime(13.0);
        pressKey('j');
        assert(el('analysis-touch-review-panel').textContent.includes('0:11.00'), 'Offset mark did not read 0:11.00');
        pressKey('Enter');
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 2 / 2'); }, 'tr set 2 rally 2');
        assert(el('analysis-touch-review-panel').textContent.includes('sin fin'), 'Open-ended rally missing sin fin label');
        vid2.setTime(90.0); // 88.0 > 25 + 60
        pressKey('j');
        assert(el('analysis-touch-review-panel').textContent.includes('fuera de la ventana'),
            'Open-ended rally did not cap window at start + 60 s');
        el('video-touch-mode-toggle').click();

        // Wait for IndexedDB write before reload.
        var saved = false;
        await waitFor(function () {
            records().then(function (list) {
                saved = list.some(function (d) {
                    return d.analysis &&
                        d.analysis.sets[0].rallies[0].touchReview &&
                        d.analysis.sets[0].rallies[0].touchReview.status === 'complete' &&
                        !d.analysis.sets[0].rallies[1].touchReview &&
                        d.analysis.sets[0].rallies[2].touchReview &&
                        d.analysis.sets[0].rallies[2].touchReview.status === 'partial' &&
                        d.analysis.sets[0].rallies[3].touchReview &&
                        d.analysis.sets[0].rallies[3].touchReview.status === 'complete' &&
                        d.analysis.sets[1].rallies[0].touchReview &&
                        d.analysis.sets[1].rallies[0].touchReview.status === 'complete' &&
                        !d.analysis.sets[1].rallies[1].touchReview;
                });
            });
            return saved;
        }, 'touch-review IndexedDB save');
        sessionStorage.setItem('logger-tr-phase', 'reload');
        location.reload();
    }
    async function runGuidedSetupTests(query) {
        var origAppend = document.head.appendChild.bind(document.head);
        document.head.appendChild = function (node) {
            if (node && node.src === 'https://www.youtube.com/iframe_api') {
                setTimeout(function () { if (window.onYouTubeIframeAPIReady) window.onYouTubeIframeAPIReady(); }, 0);
                return node;
            }
            return origAppend(node);
        };
        window.YT = {
            Player: function (id, opts) {
                var api = {
                    seekTo: function () {},
                    playVideo: function () {},
                    pauseVideo: function () {},
                    getCurrentTime: function () { return 10.0; },
                    getDuration: function () { return 120; },
                    getPlayerState: function () { return 2; },
                    setPlaybackRate: function () {},
                    destroy: function () {}
                };
                setTimeout(function () { opts.events.onReady(); }, 0);
                return api;
            }
        };
        function pressKey(k) {
            document.body.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true, cancelable: true}));
        }
        function checkNoOverflowAndTargets(selector) {
            assert(document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
                'Guided setup overflows viewport (' + document.documentElement.scrollWidth +
                ' > ' + document.documentElement.clientWidth + ')');
            document.querySelectorAll(selector).forEach(function (btn) {
                if (btn.hidden || btn.offsetParent === null) return;
                var box = btn.getBoundingClientRect();
                assert(box.width >= 44 && box.height >= 44,
                    'Button below 44x44: ' + btn.textContent + ' ' + box.width + 'x' + box.height);
            });
        }
        function stubLocal(name, width, height, duration) {
            var transfer = new DataTransfer();
            transfer.items.add(new File([''], name || 'set1.mp4', {type: 'video/mp4'}));
            var node = el('lg-local-video-input');
            node.files = transfer.files;
            node.dispatchEvent(new Event('change'));
            var vid = el('lg-local-video');
            var simTime = 0.0;
            var simPaused = true;
            Object.defineProperty(vid, 'videoWidth', { configurable: true, get: function () { return width; } });
            Object.defineProperty(vid, 'videoHeight', { configurable: true, get: function () { return height; } });
            Object.defineProperty(vid, 'duration', { configurable: true, get: function () { return duration; } });
            Object.defineProperty(vid, 'paused', { configurable: true, get: function () { return simPaused; } });
            Object.defineProperty(vid, 'currentTime', {
                configurable: true,
                get: function () { return simTime; },
                set: function (v) { simTime = v; }
            });
            vid.play = function () { simPaused = false; vid.dispatchEvent(new Event('play')); return Promise.resolve(); };
            vid.pause = function () { simPaused = true; vid.dispatchEvent(new Event('pause')); };
            vid.addEventListener('error', function (e) { e.stopImmediatePropagation(); }, true);
            vid.dispatchEvent(new Event('loadedmetadata'));
            return {
                el: vid,
                getTime: function () { return simTime; },
                setTime: function (v) { simTime = v; vid.dispatchEvent(new Event('timeupdate')); },
                isPaused: function () { return simPaused; }
            };
        }

        if (sessionStorage.getItem('logger-guided-phase') === 'reload') {
            sessionStorage.removeItem('logger-guided-phase');
            await waitFor(function () {
                location.hash = '#review';
                window.dispatchEvent(new Event('hashchange'));
                return !el('review-export-touch-review').hidden;
            }, 'guided reload restore');
            var captured = {};
            var origCreate = URL.createObjectURL;
            var origClick = HTMLAnchorElement.prototype.click;
            var lastName = '';
            URL.createObjectURL = function (blob) {
                var r = new FileReader();
                r.onload = function () { captured[lastName] = String(r.result || ''); };
                r.readAsText(blob);
                return 'blob:test';
            };
            HTMLAnchorElement.prototype.click = function () { lastName = this.download || ''; };
            el('review-export-touch-review').click();
            await waitFor(function () { return !!captured['03_arcano.touch-review.json']; }, 'guided export blob');
            URL.createObjectURL = origCreate;
            HTMLAnchorElement.prototype.click = origClick;

            var beforeTxt = sessionStorage.getItem('logger-guided-txt');
            sessionStorage.removeItem('logger-guided-txt');
            assert(el('review-log').textContent === beforeTxt, '.txt changed during guided touch-review flow');

            var pre = document.createElement('pre');
            pre.id = 'guided-touch-review-export-json';
            pre.textContent = captured['03_arcano.touch-review.json'];
            document.body.append(pre);
            finish('PASS');
            return;
        }

        // Empty logger: test standalone JSON hint and discard button before setup (items #3, #6).
        var sugOnly = {
            schema_version: 1,
            kind: 'va-suggestions',
            phase: 1,
            dataset: 'test/test',
            match_file: '99_otro',
            source_log_sha256: 'c'.repeat(64),
            sets: []
        };
        var sOnlyDt = new DataTransfer();
        sOnlyDt.items.add(new File([JSON.stringify(sugOnly)], '99_otro.suggestions.json', {type: 'application/json'}));
        el('lg-import-suggestions').files = sOnlyDt.files;
        el('lg-import-suggestions').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return location.hash === '#setup' && !el('setup-pending-import').hidden &&
                el('setup-pending-import').textContent.includes('99_otro.suggestions.json');
        }, 'standalone json pending');
        assert(el('setup-pending-import').textContent.includes('necesitas cargar también el registro .txt'),
            'Missing JSON-only hint');
        document.querySelector('[data-pending-action="clear"]').click();
        await waitFor(function () { return el('setup-pending-import').hidden; }, 'pending cleared');

        // Import .txt BEFORE setup with 3 sets (Set 1: @t:, Set 2: @t:, Set 3: no @t:).
        var logTxt = [
            '@date: 2026-12-01',
            '@set: 25-20',
            '@youtube: https://youtu.be/abcdefghijk',
            '7S+ 12E# 5A# @won @t:10-18',
            '7S+ @won',
            '@won:se @t:25-30',
            '---',
            '@set: 20-25',
            '7R+ @lost @t:10-15',
            '---',
            '@set: 15-10',
            '7R+ @lost'
        ].join('\n');
        var dt = new DataTransfer();
        dt.items.add(new File([logTxt], '03_arcano.txt', {type: 'text/plain'}));
        el('lg-import-file').files = dt.files;
        el('lg-import-file').dispatchEvent(new Event('change'));

        await waitFor(function () {
            return location.hash === '#setup' && !el('setup-pending-import').hidden &&
                el('setup-pending-import').textContent.includes('03_arcano.txt');
        }, 'pending import redirect to setup');
        assert(el('setup-dataset').value === 'test/test', 'Dataset not pre-filled');
        assert(el('setup-order').value === '03', 'Order not pre-filled');
        assert(el('setup-opponent').value === 'Arcano', 'Opponent not pre-filled');
        assert(el('setup-date').value === '2026-12-01', 'Date not pre-filled');
        assert(document.querySelectorAll('#setup-sets .lg-set').length === 3, 'Sets not pre-filled');
        assert(!el('setup-start').disabled, 'Pre-filled setup should be valid');
        checkNoOverflowAndTargets('#setup-pending-import button');

        // Queue a second mismatched JSON sidecar: per-kind slots keep the .txt log (item #3).
        var badSugDt = new DataTransfer();
        badSugDt.items.add(new File([JSON.stringify(sugOnly)], '99_otro.suggestions.json', {type: 'application/json'}));
        el('lg-import-suggestions').files = badSugDt.files;
        el('lg-import-suggestions').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('setup-pending-import').textContent.includes('03_arcano.txt') &&
                el('setup-pending-import').textContent.includes('99_otro.suggestions.json');
        }, 'both log and json queued');
        // Restore Arcano/03 and hit Start -> JSON mismatch must NOT offer "Aplicar de todos modos" (item #4).
        input('#setup-order', '03');
        input('#setup-opponent', 'Arcano');
        el('setup-start').click();
        await waitFor(function () {
            return el('setup-pending-import').textContent.includes('no coincide') &&
                el('setup-pending-import').textContent.includes('Corrige Equipo/Partido');
        }, 'json mismatch warning');
        assert(!document.querySelector('[data-pending-action="apply-force"]'),
            'JSON mismatch must not offer Aplicar de todos modos');
        assert(!!document.querySelector('[data-pending-action="discard-continue"]'),
            'JSON mismatch must offer Descartar y continuar');
        document.querySelector('[data-pending-clear-kind="suggestions"]').click();
        await waitFor(function () {
            return !el('setup-pending-import').textContent.includes('99_otro.suggestions.json') &&
                el('setup-pending-import').textContent.includes('03_arcano.txt');
        }, 'cleared only json slot');

        // .txt mismatch offers both Aplicar de todos modos and Descartar y continuar (item #4, #6).
        input('#setup-opponent', 'Otro');
        el('setup-start').click();
        await waitFor(function () {
            return !!document.querySelector('[data-pending-action="apply-force"]') &&
                !!document.querySelector('[data-pending-action="discard-continue"]');
        }, 'log mismatch buttons');
        assert(location.hash === '#setup', 'Mismatch should stay on #setup');
        // Test apply-force actually applies the queued .txt log (item #6).
        document.querySelector('[data-pending-action="apply-force"]').click();
        await waitFor(function () {
            return location.hash === '#analysis' &&
                document.querySelectorAll('#analysis-rallies .lg-rally').length === 3;
        }, 'apply-force applied pending log');
        // Reset and import 03_arcano.txt via clean matching pre-fill for the R15 export test.
        el('home-new').click();
        location.hash = '#home';
        window.dispatchEvent(new Event('hashchange'));
        var arcDt = new DataTransfer();
        arcDt.items.add(new File([logTxt], '03_arcano.txt', {type: 'text/plain'}));
        el('lg-import-file').files = arcDt.files;
        el('lg-import-file').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return location.hash === '#setup' && el('setup-opponent').value === 'Arcano' &&
                !el('setup-start').disabled;
        }, 're-imported 03_arcano.txt');
        el('setup-start').click();

        // Pending log auto-applied without a second import.
        await waitFor(function () {
            return location.hash === '#analysis' &&
                document.querySelectorAll('#analysis-rallies .lg-rally').length === 3;
        }, 'pending log auto-applied');

        location.hash = '#review';
        window.dispatchEvent(new Event('hashchange'));
        sessionStorage.setItem('logger-guided-txt', el('review-log').textContent);

        // Checklist & per-set video picker on #review.
        await waitFor(function () { return !el('review-tr-guide').hidden; }, 'review guide visible');
        assert(el('review-tr-guide').textContent.includes('por set'), 'Missing per-set video note');
        assert(el('review-tr-guide').textContent.includes('Registro cargado'), 'Missing log check');
        checkNoOverflowAndTargets('#review-tr-guide button');
        // Pick local video for Set 2 directly from the review guide without affecting Set 1.
        var set2PickBtn = document.querySelector('[data-guide-pick-video="1"]');
        set2PickBtn.click();
        var s2dt = new DataTransfer();
        s2dt.items.add(new File([''], 'set2_only.mp4', {type: 'video/mp4'}));
        el('lg-local-video-input').files = s2dt.files;
        el('lg-local-video-input').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('review-tr-guide').textContent.includes('set2_only.mp4');
        }, 'set 2 video picked from guide');
        assert(el('review-tr-guide').textContent.includes('sin verificar'),
            'Pending unprobed video should show sin verificar');
        assert(el('review-tr-guide').textContent.includes('Set 1 (2 @t:): ○ Sin video local'),
            'Picking Set 2 video mutated Set 1');

        // "Marcar Set 2" switches to Set 2 and auto-enters timing prompt once loadedmetadata fires (item #1).
        var set2StartBtn = document.querySelector('[data-guide-start-tr="1"]');
        assert(!set2StartBtn.disabled, 'Marcar Set 2 should be enabled with pending video');
        set2StartBtn.click();
        await waitFor(function () { return !!el('lg-local-video'); }, 'set 2 video mounted');
        // Verify "Cargando video local…" reason while metadata has not loaded (item #6).
        assert(el('video-touch-mode-reason') &&
            el('video-touch-mode-reason').textContent.includes('Cargando video local'),
            'Missing loading disabled reason');
        var s2VidEl = el('lg-local-video');
        Object.defineProperty(s2VidEl, 'videoWidth', { configurable: true, get: function () { return 1920; } });
        Object.defineProperty(s2VidEl, 'videoHeight', { configurable: true, get: function () { return 1080; } });
        s2VidEl.addEventListener('error', function (e) { e.stopImmediatePropagation(); }, true);
        s2VidEl.dispatchEvent(new Event('loadedmetadata'));
        await waitFor(function () { return !!el('tr-timing-confirm'); }, 'set 2 auto-entered timing prompt');
        el('tr-timing-cancel').click();
        await waitFor(function () { return !el('tr-timing-confirm'); }, 'set 2 timing cancelled');
        assert(!el('video-touch-mode-toggle').disabled, 'Set 2 video stayed ready after cancel (item #2)');

        // Disabled reason 3: Set 3 has no @t: timestamps.
        document.querySelector('[data-set="2"]').click();
        await waitFor(function () {
            return el('video-touch-mode-reason') &&
                el('video-touch-mode-reason').textContent.includes('no tiene marcas @t:');
        }, 'no timestamps reason');

        // Switch back to Set 1: verify disabled reason 1 (missing local video).
        document.querySelector('[data-set="0"]').click();
        await waitFor(function () { return !!el('video-touch-mode-toggle'); }, 'guided toggle present');
        assert(el('video-touch-mode-toggle').disabled, 'Toggle must be disabled without local video');
        assert(el('video-touch-mode-reason').textContent.includes('Carga el video local de este set'),
            'Wrong reason for missing local video');
        assert(el('video-touch-mode-toggle').title.includes('Carga el video local de este set'),
            'Wrong tooltip for missing local video');

        // Disabled reason 2: local video decode error (e.g., HEVC/unsupported codec).
        var errTransfer = new DataTransfer();
        errTransfer.items.add(new File(['bad'], 'hevc_set1.mov', {type: 'video/quicktime'}));
        el('lg-local-video-input').files = errTransfer.files;
        el('lg-local-video-input').dispatchEvent(new Event('change'));
        await waitFor(function () { return !!el('lg-local-video'); }, 'local video el mounted');
        el('lg-local-video').dispatchEvent(new Event('error'));
        await waitFor(function () {
            return el('video-touch-mode-reason') &&
                el('video-touch-mode-reason').textContent.includes('H.264 MP4');
        }, 'unsupported codec reason');
        assert(el('video-touch-mode-toggle').disabled, 'Toggle must stay disabled on video error');

        // Load working local video on Set 1 and confirm inline offset/fps prompt once.
        var vid = stubLocal('set1_h264.mp4', 1920, 1080, 120);
        assert(!el('video-touch-mode-toggle').disabled, 'Toggle should enable once video ready');
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !!el('tr-timing-confirm'); }, 'guided timing prompt');
        assert(document.activeElement === el('tr-timing-offset'), 'Offset input should be focused (item #9)');
        assert(el('tr-timing-offset').value === '0', 'Default offset must be 0');
        assert(el('tr-timing-fps').value === '30', 'Default fps must be 30');
        checkNoOverflowAndTargets('#analysis-touch-review-panel button');
        // Reject fps < 1 after rounding (item #8).
        el('tr-timing-fps').value = '0.0001';
        el('tr-timing-confirm').click();
        await waitFor(function () {
            return el('analysis-touch-review-panel').textContent.includes('mayor o igual a 1');
        }, 'invalid tiny fps inline error');
        el('tr-timing-offset').value = '1.5';
        el('tr-timing-fps').value = '29.97';
        // Confirm with Enter inside timing input (item #9).
        el('tr-timing-fps').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
        await waitFor(function () {
            return !!document.querySelector('.lg-screen.is-touch-review');
        }, 'entered touch mode after timing confirm');
        checkNoOverflowAndTargets('#analysis-video-bar button, #analysis-touch-review-panel button');

        // Mark Rally 1 using confirmed offset 1.5 (raw 12.5 -> 11.0).
        vid.setTime(12.5);
        pressKey('j');
        assert(el('analysis-touch-review-panel').textContent.includes('0:11.00'),
            'Offset 1.5 did not map 12.5 -> 11.0');
        // Adjusting offset after marking shifts existing marks (item #5): 1.5 -> 2.0 shifts 11.0 -> 10.5.
        document.querySelector('[data-tr-action="edit-timing"]').click();
        await waitFor(function () { return !!el('tr-timing-confirm'); }, 'reopen timing for shift');
        el('tr-timing-offset').value = '2.0';
        el('tr-timing-confirm').click();
        await waitFor(function () { return !!document.querySelector('.lg-screen.is-touch-review'); }, 'shifted re-enter');
        assert(el('analysis-touch-review-panel').textContent.includes('0:10.50'),
            'Changing offset 1.5 -> 2.0 did not shift mark to 0:10.50');
        // Shift back 2.0 -> 1.5 (10.5 -> 11.0) for the R15 round-trip check.
        document.querySelector('[data-tr-action="edit-timing"]').click();
        await waitFor(function () { return !!el('tr-timing-confirm'); }, 'reopen timing to restore');
        el('tr-timing-offset').value = '1.5';
        el('tr-timing-confirm').click();
        await waitFor(function () { return !!document.querySelector('.lg-screen.is-touch-review'); }, 'restored re-enter');
        assert(el('analysis-touch-review-panel').textContent.includes('0:11.00'),
            'Restoring offset 2.0 -> 1.5 did not shift mark back to 0:11.00');
        // #replay-next / #replay-prev skip untimestamped Rally 2 without exiting touch mode.
        el('replay-next').click();
        await waitFor(function () {
            return document.querySelector('.lg-replay__pos').textContent.includes('Rally 3 / 3');
        }, 'guided next skipped rally 2');
        assert(!!document.querySelector('.lg-screen.is-touch-review'), 'guided next exited touch mode');
        el('replay-prev').click();
        await waitFor(function () {
            return document.querySelector('.lg-replay__pos').textContent.includes('Rally 1 / 3');
        }, 'guided prev skipped rally 2');
        assert(!!document.querySelector('.lg-screen.is-touch-review'), 'guided prev exited touch mode');

        // Finish Rally 1, exit and re-enter -> prompt must NOT reappear for Set 1.
        vid.setTime(13.5);
        pressKey('j');
        vid.setTime(14.5);
        pressKey('j');
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !document.querySelector('.lg-screen.is-touch-review'); }, 'guided exit');
        el('video-touch-mode-toggle').click();
        await waitFor(function () { return !!document.querySelector('.lg-screen.is-touch-review'); }, 'guided re-enter');
        assert(!el('tr-timing-confirm'), 'Timing prompt reappeared after confirmation');

        if (query.get('layout') === '1' || window.parent !== window || query.get('theme') === 'dark') {
            finish('PASS');
            return;
        }

        // Wait for IndexedDB save of trTiming and marks before reload.
        var saved = false;
        await waitFor(function () {
            records().then(function (list) {
                saved = list.some(function (d) {
                    return d.analysis &&
                        d.analysis.sets[0].trTiming &&
                        d.analysis.sets[0].trTiming.t_offset_s === 1.5 &&
                        d.analysis.sets[0].trTiming.fps === 29.97 &&
                        d.analysis.sets[0].rallies[0].touchReview &&
                        d.analysis.sets[0].rallies[0].touchReview.own[0].t === 11;
                });
            });
            return saved;
        }, 'guided IndexedDB save');
        sessionStorage.setItem('logger-guided-phase', 'reload');
        location.reload();
    }
    async function runPrefillTests(query) {
        var logTxt = '@date: 2026-12-01\n' +
            '@set: 25-20\n@youtube: https://youtu.be/abcdefghijk\n' +
            '7S+ 12E# 5A# @won @t:10-20\n' +
            '7R+ 12E+ 5A- @lost @t:25-35\n' +
            '7S+ @won @t:40-48\n' +
            '7R+ 12E+ @lost @t:50-58\n' +
            '---\n' +
            '@set: 20-25\n' +
            '7R+ @lost @t:10-15\n';
        var baseTrV1 = {
            kind: 'va-touch-review',
            schema_version: 1,
            dataset: 'test/test',
            match_file: '04_cuervas',
            sets: [{
                set_index: 1,
                fps: 29.97,
                t_offset_s: 1.5,
                rallies: [{
                    rally_index: 3,
                    tokens: ['7S+'],
                    status: 'complete',
                    own: [{ t: 41.5 }],
                    own_extra: [],
                    rival: [],
                    note: null
                }]
            }]
        };
        var prefillDoc = {
            kind: 'va-touch-prefill',
            schema_version: 1,
            dataset: 'test/test',
            match_file: '04_cuervas',
            generator: { aligner: 'log_align', aligner_version: '0.2.0', config_sha: null },
            sets: [
                {
                    set_index: 1,
                    t_offset_s: 1.5,
                    rallies: [
                        {
                            rally_index: 1,
                            tokens: ['7S+', '12E#', '5A#'],
                            own: [
                                { t: 11.0, contact_id: 1, confidence: 0.85 },
                                null,
                                { t: 14.0, contact_id: -7, confidence: 0.40 }
                            ],
                            rival: [
                                { t: 12.0, contact_id: 2, confidence: 0.75 },
                                { t: 15.2, contact_id: 5, confidence: 0.35 }
                            ],
                            unassigned: [{ t: 16.5, contact_id: 9 }]
                        },
                        {
                            rally_index: 2,
                            tokens: ['7R+', '99A-'],
                            own: [
                                { t: 26.0, contact_id: 10, confidence: 0.9 },
                                { t: 28.0, contact_id: 11, confidence: 0.9 }
                            ],
                            rival: [],
                            unassigned: []
                        },
                        {
                            rally_index: 3,
                            tokens: ['7S+'],
                            own: [{ t: 43.0, contact_id: 12, confidence: 0.95 }],
                            rival: [],
                            unassigned: []
                        },
                        {
                            rally_index: 4,
                            tokens: ['7R+', '12E+'],
                            own: [
                                { t: 51.0, contact_id: 40, confidence: 0.7 },
                                { t: 52.5, contact_id: 41, confidence: 0.8 }
                            ],
                            rival: [{ t: 54.0, contact_id: 42, confidence: 0.75 }],
                            unassigned: []
                        }
                    ]
                },
                {
                    set_index: 2,
                    t_offset_s: 5.0,
                    rallies: [{
                        rally_index: 1,
                        tokens: ['7R+'],
                        own: [{ t: 11.0, contact_id: 20, confidence: 0.9 }],
                        rival: [],
                        unassigned: []
                    }]
                }
            ]
        };
        function checkNoOverflowAndTargets(selector) {
            assert(document.documentElement.scrollWidth <= window.innerWidth + 1,
                'Prefill view overflows viewport: ' + document.documentElement.scrollWidth + ' > ' + window.innerWidth);
            document.querySelectorAll(selector).forEach(function (b) {
                if (b.hidden || b.offsetParent === null) return;
                var rect = b.getBoundingClientRect();
                assert(rect.width >= 43.5 && rect.height >= 43.5,
                    'Button below 44x44: ' + b.textContent.trim() + ' ' + rect.width + 'x' + rect.height);
            });
        }
        function stubLocal(name, w, h, dur) {
            var dt = new DataTransfer();
            dt.items.add(new File([''], name, {type: 'video/mp4'}));
            el('lg-local-video-input').files = dt.files;
            el('lg-local-video-input').dispatchEvent(new Event('change'));
            return waitFor(function () { return !!el('lg-local-video'); }, 'local video ' + name).then(function () {
                var v = el('lg-local-video');
                var cur = 0, paused = true;
                Object.defineProperty(v, 'videoWidth', {configurable: true, get: function () { return w; }});
                Object.defineProperty(v, 'videoHeight', {configurable: true, get: function () { return h; }});
                Object.defineProperty(v, 'duration', {configurable: true, get: function () { return dur; }});
                Object.defineProperty(v, 'paused', {configurable: true, get: function () { return paused; }});
                Object.defineProperty(v, 'currentTime', {
                    configurable: true,
                    get: function () { return cur; },
                    set: function (val) { cur = val; }
                });
                v.play = function () { paused = false; v.dispatchEvent(new Event('play')); return Promise.resolve(); };
                v.pause = function () { paused = true; v.dispatchEvent(new Event('pause')); };
                v.addEventListener('error', function (ev) {
                    ev.stopImmediatePropagation();
                }, true);
                v.dispatchEvent(new Event('loadedmetadata'));
                return {
                    setTime: function (val) { cur = val; v.dispatchEvent(new Event('timeupdate')); },
                    isPaused: function () { return paused; },
                    rawTime: function () { return cur; }
                };
            });
        }
        function captureDownload(btnId) {
            var captured = '';
            var origCreate = URL.createObjectURL;
            var origClick = HTMLAnchorElement.prototype.click;
            URL.createObjectURL = function (blob) {
                blob.text().then(function (txt) { captured = txt; });
                return 'blob:prefill-test';
            };
            HTMLAnchorElement.prototype.click = function () {};
            el(btnId).click();
            return waitFor(function () { return !!captured; }, 'export ' + btnId).then(function () {
                URL.createObjectURL = origCreate;
                HTMLAnchorElement.prototype.click = origClick;
                return captured;
            });
        }

        if (sessionStorage.getItem('logger-prefill-phase') === 'reload') {
            sessionStorage.removeItem('logger-prefill-phase');
            await waitFor(function () {
                return !!document.querySelector('#lg-drafts .lg-draft__open');
            }, 'prefill draft listed');
            document.querySelector('#lg-drafts .lg-draft__open').click();
            await waitFor(function () { return location.hash === '#setup' && !el('setup-start').disabled; }, 'prefill draft loaded');
            el('setup-start').click();
            await waitFor(function () { return location.hash === '#analysis'; }, 'prefill analysis loaded');
            location.hash = '#review';
            window.dispatchEvent(new Event('hashchange'));
            await waitFor(function () { return !el('review-export-touch-review').hidden; }, 'prefill review export visible');
            var exportedV2 = await captureDownload('review-export-touch-review');
            var v2Doc = JSON.parse(exportedV2);
            assert(v2Doc.schema_version === 2, 'Expected schema_version 2, got ' + v2Doc.schema_version);
            assert(v2Doc.match_file === '04_cuervas', 'Expected 04_cuervas, got ' + v2Doc.match_file);
            var r1 = v2Doc.sets[0].rallies.filter(function (x) { return x.rally_index === 1; })[0];
            var r3 = v2Doc.sets[0].rallies.filter(function (x) { return x.rally_index === 3; })[0];
            var r4 = v2Doc.sets[0].rallies.filter(function (x) { return x.rally_index === 4; })[0];
            assert(r1 && r1.status === 'complete', 'Rally 1 should be complete');
            assert(JSON.stringify(r1.own[0]) === JSON.stringify({ t: 11, source: 'prefill', contact_id: 1 }),
                'own[0] mismatch: ' + JSON.stringify(r1.own[0]));
            assert(JSON.stringify(r1.own[1]) === JSON.stringify({ t: 13 }),
                'own[1] should be plain human: ' + JSON.stringify(r1.own[1]));
            assert(JSON.stringify(r1.own[2]) === JSON.stringify({ t: 14.18, source: 'prefill_adjusted', contact_id: -7 }),
                'own[2] mismatch: ' + JSON.stringify(r1.own[2]));
            assert(JSON.stringify(r1.rival) === JSON.stringify([{ t: 12.15, source: 'prefill_adjusted', contact_id: 2 }]),
                'rival mismatch (rejected proposal must be absent): ' + JSON.stringify(r1.rival));
            assert(r3 && JSON.stringify(r3.own[0]) === JSON.stringify({ t: 41.5 }),
                'Human mark on Rally 3 must remain untouched: ' + JSON.stringify(r3));
            assert(r4 && r4.status === 'complete', 'Rally 4 should be complete');
            assert(JSON.stringify(r4.own[0]) === JSON.stringify({ t: 52.5, source: 'prefill_adjusted', contact_id: 41 }),
                'r4 own[0] retarget mismatch: ' + JSON.stringify(r4.own[0]));
            assert(JSON.stringify(r4.own[1]) === JSON.stringify({ t: 54, source: 'prefill_adjusted', contact_id: 42 }),
                'r4 own[1] retarget mismatch: ' + JSON.stringify(r4.own[1]));
            assert(JSON.stringify(r4.rival) === JSON.stringify([{ t: 51, source: 'prefill_adjusted', contact_id: 40 }]),
                'r4 rival retarget mismatch: ' + JSON.stringify(r4.rival));
            assert(el('review-log').textContent === sessionStorage.getItem('logger-prefill-txt'),
                'Prefill flow mutated exported .txt log');

            // Re-import the v2 export and confirm round-trip preserves source/contact_id byte-identically.
            var reDt = new DataTransfer();
            reDt.items.add(new File([exportedV2], '04_cuervas.touch-review.json', {type: 'application/json'}));
            el('lg-import-touch-review').files = reDt.files;
            el('lg-import-touch-review').dispatchEvent(new Event('change'));
            await waitFor(function () {
                return el('analysis-va-banner').textContent.includes('Se importaron 4 rally(s)');
            }, 'v2 touch-review re-imported');
            location.hash = '#review';
            window.dispatchEvent(new Event('hashchange'));
            var exportedV2Again = await captureDownload('review-export-touch-review');
            assert(exportedV2Again === exportedV2, 'v2 round-trip export differed');

            // Fix #2: reimporting prefill after v2 review must not resurface already-reviewed contact_ids.
            var postV2PfDt = new DataTransfer();
            postV2PfDt.items.add(new File([JSON.stringify(prefillDoc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
            el('lg-import-touch-prefill').files = postV2PfDt.files;
            el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
            await waitFor(function () {
                return el('analysis-va-banner').textContent.includes('Pre-llenado cargado:');
            }, 'post-v2 prefill import');
            var exportedAfterPostV2Pf = await captureDownload('review-export-touch-review');
            assert(exportedAfterPostV2Pf === exportedV2, 'post-v2 prefill altered export');

            var preV1 = document.createElement('pre');
            preV1.id = 'prefill-v1-baseline-json';
            preV1.textContent = sessionStorage.getItem('logger-prefill-v1') || '';
            document.body.appendChild(preV1);
            var preV2 = document.createElement('pre');
            preV2.id = 'prefill-touch-review-export-json';
            preV2.textContent = exportedV2;
            document.body.appendChild(preV2);
            finish('PASS');
            return;
        }

        // Phase 1: pre-setup 4th pending slot (touch-prefill) + mismatch guard.
        el('home-new').click();
        var logDt = new DataTransfer();
        logDt.items.add(new File([logTxt], '04_cuervas.txt', {type: 'text/plain'}));
        el('lg-import-file').files = logDt.files;
        el('lg-import-file').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return location.hash === '#setup' && el('setup-opponent').value === 'Cuervas' &&
                !el('setup-start').disabled;
        }, 'pending 04_cuervas.txt');
        var badPf = JSON.parse(JSON.stringify(prefillDoc));
        badPf.match_file = '99_otro';
        var badPfDt = new DataTransfer();
        badPfDt.items.add(new File([JSON.stringify(badPf)], '99_otro.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = badPfDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('setup-pending-import').textContent.includes('99_otro.touch-prefill.json');
        }, 'pending mismatched touch-prefill queued');
        input('#setup-order', '04');
        input('#setup-opponent', 'Cuervas');
        el('setup-start').click();
        await waitFor(function () {
            return el('setup-pending-import').className.includes('lg-pending-import--warn');
        }, 'touch-prefill mismatch banner');
        assert(!document.querySelector('[data-pending-action="apply-force"]'),
            'touch-prefill mismatch must not offer apply-force');
        document.querySelector('[data-pending-clear-kind="touch-prefill"]').click();
        await waitFor(function () {
            return !el('setup-pending-import').textContent.includes('99_otro.touch-prefill.json') &&
                el('setup-pending-import').textContent.includes('04_cuervas.txt');
        }, 'cleared mismatched touch-prefill slot');
        // Queue matching touch-review + touch-prefill so completeSetup applies log -> touch-review -> touch-prefill.
        var v1PendDt = new DataTransfer();
        v1PendDt.items.add(new File([JSON.stringify(baseTrV1)], '04_cuervas.touch-review.json', {type: 'application/json'}));
        el('lg-import-touch-review').files = v1PendDt.files;
        el('lg-import-touch-review').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('setup-pending-import').textContent.includes('04_cuervas.touch-review.json');
        }, 'pending matching touch-review queued');
        var pfPendDt = new DataTransfer();
        pfPendDt.items.add(new File([JSON.stringify(prefillDoc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = pfPendDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('setup-pending-import').textContent.includes('04_cuervas.touch-prefill.json');
        }, 'pending matching touch-prefill queued');
        el('setup-start').click();
        await waitFor(function () {
            return location.hash === '#analysis' &&
                document.querySelectorAll('#analysis-rallies .lg-rally').length === 4 &&
                el('analysis-va-banner').textContent.includes('omitido(s) por tokens obsoletos');
        }, '04_cuervas log + review + prefill auto-applied');

        location.hash = '#review';
        window.dispatchEvent(new Event('hashchange'));
        sessionStorage.setItem('logger-prefill-txt', el('review-log').textContent);

        // Without accepting any proposal, export MUST be v1 and stay byte-identical across re-import.
        await waitFor(function () { return !el('review-export-touch-review').hidden; }, 'baseline v1 ready');
        var v1Json = await captureDownload('review-export-touch-review');
        assert(JSON.parse(v1Json).schema_version === 1, 'Baseline must be v1');
        sessionStorage.setItem('logger-prefill-v1', v1Json);
        var pfDt = new DataTransfer();
        pfDt.items.add(new File([JSON.stringify(prefillDoc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = pfDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('analysis-va-banner').textContent.includes('omitido(s) por tokens obsoletos');
        }, 'stale rally skipped notice');
        location.hash = '#review';
        window.dispatchEvent(new Event('hashchange'));
        var v1AfterPrefill = await captureDownload('review-export-touch-review');
        assert(v1AfterPrefill === v1Json, 'Importing prefill without accepting changed v1 export');

        // Fix #3: sparse reimport with a different offset (3.0 vs 1.5) drops old Set 1 proposals
        // without touching human review marks.
        var sparsePfB = {
            kind: 'va-touch-prefill',
            schema_version: 1,
            dataset: 'test/test',
            match_file: '04_cuervas',
            generator: { aligner: 'log_align', aligner_version: '0.2.0', config_sha: 'sha256:sparse-b' },
            sets: [{
                set_index: 1,
                t_offset_s: 3.0,
                rallies: [{
                    rally_index: 3,
                    tokens: ['7S+'],
                    own: [{ t: 43.0, contact_id: 99, confidence: 0.9 }],
                    rival: [],
                    unassigned: []
                }]
            }]
        };
        var sparseDt = new DataTransfer();
        sparseDt.items.add(new File([JSON.stringify(sparsePfB)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = sparseDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('analysis-va-banner').textContent.includes('el offset del pre-llenado cambió (1.5 → 3 s)');
        }, 'sparse offset change warning');
        // Restore main prefillDoc (1.5 s) before entering touch mode.
        var pfRestoreDt = new DataTransfer();
        pfRestoreDt.items.add(new File([JSON.stringify(prefillDoc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = pfRestoreDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('analysis-va-banner').textContent.includes('el offset del pre-llenado cambió (3 → 1.5 s)');
        }, 'restored 1.5 s prefill');

        // Confirm Set 2 offset = 2.0, test Fix #1 (in-mode suggestions offset change clears undo)
        // and confirmed offset mismatch skipping Set 2 prefill (5.0 !== 3.0).
        location.hash = '#analysis';
        window.dispatchEvent(new Event('hashchange'));
        document.querySelector('[data-set="1"]').click();
        var vid2 = await stubLocal('s2.mp4', 1280, 720, 120);
        assert(!!vid2, 'set2 stub');
        document.querySelector('[data-tr-action="toggle-mode"]').click();
        await waitFor(function () { return !!el('tr-timing-offset'); }, 'set2 timing prompt');
        el('tr-timing-offset').value = '2.0';
        el('tr-timing-confirm').click();
        await waitFor(function () {
            return el('screen-analysis').classList.contains('is-touch-review');
        }, 'set2 touch mode');
        var s2Pf = {
            kind: 'va-touch-prefill',
            schema_version: 1,
            dataset: 'test/test',
            match_file: '04_cuervas',
            generator: { aligner: 'log_align', aligner_version: '0.2.0', config_sha: 'sha256:s2' },
            sets: [{
                set_index: 2,
                t_offset_s: 1.999,
                rallies: [{
                    rally_index: 1,
                    tokens: ['7R+'],
                    own: [{ t: 11.5, contact_id: 30, confidence: 0.9 }],
                    rival: [{ t: 13.0, contact_id: 31, confidence: 0.8 }],
                    unassigned: []
                }]
            }]
        };
        var s2PfDt = new DataTransfer();
        s2PfDt.items.add(new File([JSON.stringify(s2Pf)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = s2PfDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('analysis-touch-review-panel').textContent.includes('Propuestas 1/1');
        }, 'set2 prefill loaded in mode');
        async function importSet2Prefill(offset, rallies) {
            var doc = JSON.parse(JSON.stringify(s2Pf));
            doc.sets[0].t_offset_s = offset;
            doc.sets[0].rallies = rallies;
            var dt = new DataTransfer();
            dt.items.add(new File([JSON.stringify(doc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
            el('lg-import-touch-prefill').files = dt.files;
            el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
            await waitFor(function () {
                return el('analysis-va-banner').textContent.includes('Pre-llenado cargado: ' + rallies.length);
            }, 'set2 prefill imported at ' + offset);
        }
        document.querySelector('[data-tr-select-proposal="rival:0"]').click();
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'u', bubbles: true }));
        await importSet2Prefill(2.001, []);
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        assert(!el('analysis-touch-review-panel').textContent.includes('Propuestas'),
            'Undo restored proposals dropped by a sparse offset change');
        await importSet2Prefill(2.0, s2Pf.sets[0].rallies);
        // Selecting rival:0 above seeked past the own proposal; ']' navigates from the playhead.
        vid2.setTime(0);
        // Accept own proposal and reject rival proposal (pushes undo snapshots on old 2.0 base).
        document.dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true }));
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'y', bubbles: true }));
        document.dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true }));
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'u', bubbles: true }));
        await waitFor(function () {
            var undoBtn = document.querySelector('[data-tr-action="undo"]');
            return undoBtn && !undoBtn.disabled &&
                el('analysis-touch-review-panel').textContent.includes('0:11.50');
        }, 'set2 undo populated before offset change');
        // While still in touch mode, import matching suggestions with t_offset_s = 3.0.
        var s2Sug = {
            schema_version: 1,
            kind: 'va-suggestions',
            phase: 1,
            dataset: 'test/test',
            match_file: '04_cuervas',
            source_log_sha256: 'c'.repeat(64),
            sets: [{
                set_index: 2,
                fps: 30,
                t_offset_s: 3.0,
                rallies: [{
                    rally_id: '04_cuervas:s2-r1',
                    rally_index: 1,
                    window: [10, 15],
                    run_window: [6, 17],
                    contacts: [],
                    contacts_sha256: 'a'.repeat(64),
                    corrections_sha256: null,
                    config_sha: 'b'.repeat(64)
                }]
            }]
        };
        var s2SugDt = new DataTransfer();
        s2SugDt.items.add(new File([JSON.stringify(s2Sug)], '04_cuervas.suggestions.json', {type: 'application/json'}));
        el('lg-import-suggestions').files = s2SugDt.files;
        el('lg-import-suggestions').dispatchEvent(new Event('change'));
        await waitFor(function () {
            var undoBtn = document.querySelector('[data-tr-action="undo"]');
            return undoBtn && undoBtn.disabled &&
                el('analysis-touch-review-panel').textContent.includes('0:10.50');
        }, 'in-mode offset change shifted mark and cleared undo');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        assert(el('analysis-touch-review-panel').textContent.includes('0:10.50') &&
            !el('analysis-touch-review-panel').textContent.includes('Propuestas'),
            'Backspace after offset change must not restore old timebase or dropped proposals');
        document.querySelector('[data-tr-action="toggle-mode"]').click();
        var pfDt2 = new DataTransfer();
        pfDt2.items.add(new File([JSON.stringify(prefillDoc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = pfDt2.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('analysis-va-banner').textContent.includes('Set 2: offset del pre-llenado (5 s) difiere');
        }, 'set2 offset mismatch warning');

        // Switch back to Set 1: unconfirmed timing prompt pre-fills offset 1.5 from prefill.
        document.querySelector('[data-set="0"]').click();
        var vid1 = await stubLocal('s1.mp4', 1280, 720, 120);
        document.querySelector('[data-tr-action="toggle-mode"]').click();
        await waitFor(function () { return !!el('tr-timing-offset'); }, 'set1 timing prompt');
        assert(el('tr-timing-offset').value === '1.5',
            'Timing prompt should pre-fill 1.5 from prefill, got: ' + el('tr-timing-offset').value);
        el('tr-timing-fps').value = '29.97';
        el('tr-timing-confirm').click();
        await waitFor(function () {
            return el('screen-analysis').classList.contains('is-touch-review') &&
                !!document.querySelector('.lg-tr-timeline');
        }, 'set1 touch mode with mini-timeline');

        // Verify proposal visuals: counter bar, missing badge, low-conf, unassigned tick.
        var panel = el('analysis-touch-review-panel');
        assert(panel.textContent.includes('Propuestas 2/3 · faltan 1 · rivales 2 · pistas 1'),
            'Unexpected prefill counter: ' + panel.textContent);
        assert(!!panel.querySelector('.lg-tr-chip--missing') && panel.textContent.includes('falta marcar'),
            'Missing own token must show falta marcar');
        assert(panel.querySelectorAll('.lg-tr-chip--low-conf').length === 2,
            'Expected 2 low-confidence chips');
        assert(panel.querySelectorAll('.lg-tr-tl__tick--unassigned').length === 1,
            'Expected 1 unassigned hint tick');

        // #107: verify target label is visible in panel and timeline before Y (checked in light/dark/375px).
        document.querySelector('[data-tr-select-proposal="own:0"]').click();
        await waitFor(function () {
            var tgt = panel.querySelector('.lg-tr-proposal-target');
            var tlTgt = panel.querySelector('.lg-tr-tl__target');
            var warn = panel.querySelector('#tr-proposal-retarget-warn');
            return !!tgt && !!tlTgt && !!warn && warn.hidden &&
                tgt.textContent.includes('→ 7S+ (propio 1/3)') &&
                tgt.textContent.includes('en 0:11.00') &&
                tlTgt.textContent.includes('→ 7S+ (propio 1/3)');
        }, 'own proposal target visible in panel and timeline');
        var ownMarker = panel.querySelector('.lg-tr-tl__marker--proposal[data-tr-select-proposal="own:0"]');
        assert(ownMarker && ownMarker.getAttribute('title').includes('→ 7S+ (propio 1/3)'),
            'Own marker tooltip missing target');
        checkNoOverflowAndTargets('#analysis-touch-review-panel button, #analysis-touch-review-panel .lg-tr-chip');
        // Disclose fallback timestamp when playhead drifts > 0.30 s from the selected proposal (Set 1 offset = 1.5 s).
        vid1.setTime(11.65 + 1.5);
        await waitFor(function () {
            var warn = panel.querySelector('#tr-proposal-retarget-warn');
            return !!warn && !warn.hidden &&
                warn.textContent.includes('0:11.65') &&
                warn.textContent.includes('0:11.00');
        }, 'outside-tolerance retarget warning visible');
        checkNoOverflowAndTargets('#analysis-touch-review-panel button, #analysis-touch-review-panel .lg-tr-chip');
        document.querySelector('[data-tr-select-proposal="rival:0"]').click();
        await waitFor(function () {
            var tgt = panel.querySelector('.lg-tr-proposal-target');
            var tlTgt = panel.querySelector('.lg-tr-tl__target');
            return !!tgt && !!tlTgt && tgt.textContent.includes('→ Rival') &&
                tlTgt.textContent.includes('→ Rival');
        }, 'rival proposal target visible in panel and timeline');
        checkNoOverflowAndTargets('#analysis-touch-review-panel button, #analysis-touch-review-panel .lg-tr-chip');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));

        // Early exit on mobile iframe / dark layout smoke passes with full proposal UI rendered.
        if (query.has('layout') || window.parent !== window || query.get('theme') === 'dark') {
            finish('PASS');
            return;
        }

        // #107: own -> rival retarget (K) + Backspace undo (optional shift deferred).
        document.querySelector('[data-tr-select-proposal="own:0"]').click();
        await waitFor(function () {
            return !!panel.querySelector('#tr-proposal-retarget-warn') &&
                panel.querySelector('#tr-proposal-retarget-warn').hidden;
        }, 'warning hidden at proposal timestamp');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Rival: 1') &&
                !panel.querySelector('.lg-tr-shift-offer') &&
                !panel.querySelector('.lg-tr-notice') &&
                !!panel.querySelector('.lg-tr-chip--missing');
        }, 'K retargeted own:0 to rival cleanly');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return !!panel.querySelector('[data-tr-select-proposal="own:0"]') &&
                panel.textContent.includes('Rival: 0');
        }, 'Backspace undid K retarget');

        // #107: outside-tolerance (> 0.30 s) retarget warns, records fallback + notice, and deselect allows manual mark.
        document.querySelector('[data-tr-select-proposal="own:0"]').click();
        vid1.setTime(11.65 + 1.5);
        await waitFor(function () {
            var warn = panel.querySelector('#tr-proposal-retarget-warn');
            return !!warn && !warn.hidden &&
                warn.textContent.includes('0:11.65') &&
                warn.textContent.includes('0:11.00');
        }, 'outside-tolerance warning shown before K');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () {
            var notice = panel.querySelector('.lg-tr-notice');
            return panel.textContent.includes('Rival: 1') &&
                panel.textContent.includes('0:11.00 · IA*') &&
                !!notice && notice.textContent.includes('0:11.00') &&
                notice.textContent.includes('0:11.65');
        }, 'outside-tolerance K recorded fallback time with notice');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return !!panel.querySelector('[data-tr-select-proposal="own:0"]') &&
                panel.textContent.includes('Rival: 0') &&
                !panel.querySelector('.lg-tr-notice');
        }, 'Backspace undid outside-tolerance K retarget');

        // Deselect from warning lets K mark a manual rival touch at the playhead time (11.65 s).
        document.querySelector('[data-tr-select-proposal="own:0"]').click();
        vid1.setTime(11.65 + 1.5);
        await waitFor(function () {
            var warn = panel.querySelector('#tr-proposal-retarget-warn');
            return !!warn && !warn.hidden;
        }, 'warning visible before Deseleccionar');
        panel.querySelector('#tr-proposal-retarget-warn [data-tr-action="deselect"]').click();
        await waitFor(function () {
            return !panel.querySelector('.lg-tr-proposal-target');
        }, 'Deseleccionar cleared proposal selection');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Rival: 1') &&
                panel.textContent.includes('0:11.65') &&
                !panel.textContent.includes('0:11.65 · IA') &&
                !!panel.querySelector('[data-tr-select-proposal="own:0"]');
        }, 'K after Deseleccionar marked manual rival at playhead');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Rival: 0');
        }, 'Backspace undid manual rival mark');

        // #107: inside-tolerance (<= 0.30 s) retarget uses playhead with no warning or notice.
        document.querySelector('[data-tr-select-proposal="own:0"]').click();
        vid1.setTime(11.20 + 1.5);
        await waitFor(function () {
            var warn = panel.querySelector('#tr-proposal-retarget-warn');
            var hint = panel.querySelector('#tr-proposal-target-hint');
            return !!warn && warn.hidden && !!hint && hint.textContent.includes('en 0:11.20');
        }, 'inside-tolerance hint updated to playhead time');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Rival: 1') &&
                panel.textContent.includes('0:11.20 · IA*') &&
                !panel.querySelector('.lg-tr-notice');
        }, 'inside-tolerance K used playhead time without notice');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return !!panel.querySelector('[data-tr-select-proposal="own:0"]') &&
                panel.textContent.includes('Rival: 0');
        }, 'Backspace undid inside-tolerance K retarget');

        // #107: rival -> own retarget (J) + Backspace undo.
        document.querySelector('[data-tr-select-proposal="rival:0"]').click();
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Propios: 1/3') &&
                panel.textContent.includes('0:12.00 · IA*');
        }, 'J retargeted rival:0 onto pending own:0');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Propios: 0/3') &&
                !!panel.querySelector('[data-tr-select-proposal="rival:0"]');
        }, 'Backspace undid rival -> own retarget');

        // Rally with only proposals must NOT complete on Enter.
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Quedan 3 toque(s) propio(s) pendiente(s)');
        }, 'Enter refused on proposals-only rally');

        // Bulk accept high-confidence (>= 0.5) accepts own:0 + rival:0, then Backspace undoes both.
        document.querySelector('[data-tr-action="accept-high-conf"]').click();
        await waitFor(function () {
            return panel.textContent.includes('Propuestas 1/3 · faltan 1 · rivales 1') &&
                panel.textContent.includes('Propios: 1/3');
        }, 'bulk accept high conf');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('Propuestas 2/3 · faltan 1 · rivales 2') &&
                panel.textContent.includes('Propios: 0/3');
        }, 'undo bulk accept');

        // Fix #5: skip targets selected later own proposal (own:2) instead of first pending (own:0).
        document.querySelector('[data-tr-select-proposal="own:2"]').click();
        await waitFor(function () {
            var c = document.querySelector('[data-tr-select-proposal="own:2"]');
            return c && c.classList.contains('is-selected');
        }, 'selected own:2 proposal for skip');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'n', bubbles: true }));
        await waitFor(function () {
            var c0 = document.querySelector('[data-tr-select-proposal="own:0"]');
            var c2 = document.querySelector('[data-tr-select="own:2"]');
            return !!c0 && !!c2 && c2.textContent.includes('no visible');
        }, 'N skipped own:2 while keeping own:0 pending');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        await waitFor(function () {
            return !!document.querySelector('[data-tr-select-proposal="own:2"]');
        }, 'undo skip own:2');

        // ']' from start seeks directly to first proposal (11.0, paused, no pre-roll rewind).
        vid1.setTime(0);
        document.dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true }));
        await waitFor(function () {
            return Math.abs(vid1.rawTime() - 12.5) < 0.05 && vid1.isPaused();
        }, '] seeks directly to 11.0 + offset 1.5');
        // Y accepts own:0 as prefill.
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'y', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Propios: 1/3'); }, 'Y accepted own:0');
        // K at 12.15 (local 13.65, within 0.30 s of rival 12.0) adjusts rival:0.
        vid1.setTime(13.65);
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Rival: 1'); }, 'K adjusted rival:0');
        // J at 13.0 (local 14.5) marks missing own:1 as plain human mark.
        vid1.setTime(14.5);
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Propios: 2/3'); }, 'J marked missing own:1');
        // J at 14.18 (local 15.68, within 0.30 s of own:2 14.0) adjusts own:2 keeping signed contact_id -7.
        vid1.setTime(15.68);
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Propios: 3/3'); }, 'J adjusted own:2');

        // Enter with unreviewed rival:1 remaining shows inline confirm (no window.confirm).
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        await waitFor(function () { return !!panel.querySelector('.lg-tr-confirm'); }, 'inline confirm shown');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        await waitFor(function () { return !panel.querySelector('.lg-tr-confirm'); }, 'inline confirm cancelled');
        // Select rival:1 via ']' and reject via 'U' (leaves no trace in export).
        document.dispatchEvent(new KeyboardEvent('keydown', { key: ']', bubbles: true }));
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'u', bubbles: true }));
        await waitFor(function () {
            return panel.textContent.includes('rivales 0');
        }, 'U rejected rival:1');
        // Fix #2: reimport same prefillDoc -> already-accepted rival:0 (cid 2) and rejected rival:1 (cid 5)
        // must NOT reappear.
        var rePfDt = new DataTransfer();
        rePfDt.items.add(new File([JSON.stringify(prefillDoc)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = rePfDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return el('analysis-va-banner').textContent.includes('Pre-llenado cargado:');
        }, 'same-artifact prefill reimported');
        assert(panel.textContent.includes('rivales 0') && panel.textContent.includes('Rival: 1'),
            'Reimport resurfaced accepted/rejected rival contact: ' + panel.textContent);
        var newRun = JSON.parse(JSON.stringify(prefillDoc));
        newRun.generator.config_sha = 'new-run';
        var newRunDt = new DataTransfer();
        newRunDt.items.add(new File([JSON.stringify(newRun)], '04_cuervas.touch-prefill.json', {type: 'application/json'}));
        el('lg-import-touch-prefill').files = newRunDt.files;
        el('lg-import-touch-prefill').dispatchEvent(new Event('change'));
        await waitFor(function () {
            return !!panel.querySelector('[data-tr-select-proposal="rival:1"]');
        }, 'new-run rival proposal available, reviewed ID hidden');
        vid1.setTime(13.6);
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Rival: 2'); },
            'K records a manual mark near an already reviewed contact');
        var duplicateCheck = JSON.parse(await captureDownload('review-export-touch-review'));
        var rivalMarks = duplicateCheck.sets[0].rallies[0].rival;
        assert(rivalMarks.filter(function (m) { return m.contact_id === 2; }).length === 1,
            'K reused a reviewed contact ID: ' + JSON.stringify(rivalMarks));
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }));
        document.querySelector('[data-tr-select-proposal="rival:1"]').click();
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'u', bubbles: true }));
        // Now Enter completes Rally 1 and advances cleanly.
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        await waitFor(function () {
            return el('analysis-rallies').querySelectorAll('.lg-rally__tr').length === 2;
        }, 'Rally 1 completed');

        // #107: navigate to Rally 4 and persist own->rival (K), later own->own (J), and rival->own (J).
        el('replay-next').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 3 / 4'); }, 'r4 step r3');
        el('replay-next').click();
        await waitFor(function () { return document.querySelector('.lg-replay__pos').textContent.includes('Rally 4 / 4'); }, 'r4 step r4');
        document.querySelector('[data-tr-select-proposal="own:0"]').click();
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Rival: 1'); }, 'r4 K own->rival');
        document.querySelector('[data-tr-select-proposal="own:1"]').click();
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Propios: 1/2'); }, 'r4 J own:1->own:0');
        document.querySelector('[data-tr-select-proposal="rival:0"]').click();
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true }));
        await waitFor(function () { return panel.textContent.includes('Propios: 2/2'); }, 'r4 J rival->own:1');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        await waitFor(function () {
            return el('analysis-rallies').querySelectorAll('.lg-rally__tr').length === 3;
        }, 'Rally 4 completed');

        // Persist to IndexedDB and reload to verify durability + v2 export.
        var savedPf = false;
        await waitFor(function () {
            records().then(function (list) {
                savedPf = list.some(function (d) {
                    var r1 = d.analysis && d.analysis.sets[0] && d.analysis.sets[0].rallies[0];
                    return r1 && r1.touchReview && r1.touchReview.status === 'complete' &&
                        r1.touchReview.own[0] && r1.touchReview.own[0].source === 'prefill';
                });
            });
            return savedPf;
        }, 'prefill IndexedDB save');
        sessionStorage.setItem('logger-prefill-phase', 'reload');
        location.reload();
    }

    window.addEventListener('DOMContentLoaded', function () {
        var query = new URLSearchParams(location.search);
        if (query.has('theme')) document.documentElement.dataset.theme = query.get('theme');
        waitFor(function () { return document.querySelector('.lg-set__start-v'); }, 'initial render').then(async function () {
            if (query.has('prefill')) {
                await runPrefillTests(query);
                return;
            }
            if (query.has('guided')) {
                await runGuidedSetupTests(query);
                return;
            }
            if (query.has('touchreview')) {
                await runTouchReviewTests(query);
                return;
            }
            if (query.has('landings')) {
                await runLandingsTests(query);
                return;
            }
            if (query.has('assisted')) {
                await runAssistedTests(query);
                return;
            }
            if (sessionStorage.getItem('logger-start-phase') === 'legacy') {
                assert(document.querySelector('.lg-set__start-v').value === '', 'Old draft has team offset');
                assert(document.querySelector('.lg-set__start-r').value === '', 'Old draft has rival offset');
                assert(review() === expected.replace('@start: 7-4\n', ''), 'Old draft export changed');
                sessionStorage.removeItem('logger-start-phase');
                finish('PASS');
                return;
            }
            if (sessionStorage.getItem('logger-start-phase') === 'reload') {
                assert(document.querySelector('.lg-set__start-v').value === '7', 'Draft lost team start');
                assert(document.querySelector('.lg-set__start-r').value === '4', 'Draft lost rival start');
                assert(review() === expected, 'Draft lost imported/exported start score');
                var stored = await records();
                assert(stored[0].analysis.sets[0].start_score === '7-4', 'Analysis start not persisted');
                assert(stored[0].sets[0].sv === '7', 'Setup start not persisted');
                // Old logs without the token still import and export unchanged.
                expected = expected.replace('@start: 7-4\n', '');
                await importLog(expected);
                assert(document.querySelector('.lg-set__start-v').value === '', 'Legacy import retained start');
                assert(document.querySelector('.lg-set__start-r').value === '', 'Legacy import retained rival start');
                stored = await records();
                await saveLegacyDraft(stored[0]);
                sessionStorage.setItem('logger-start-phase', 'legacy');
                location.reload();
                return;
            }
            el('home-new').click();
            location.hash = '#setup';
            input('#setup-dataset', 'test/test');
            input('#setup-opponent', 'Rival');
            input('#setup-order', '01');
            input('.lg-set__score-v', '8');
            input('.lg-set__score-r', '5');
            input('.lg-set__start-v', '7');
            assert(el('setup-start').disabled, 'Incomplete start accepted');
            assert(document.querySelector('.lg-set__start-error').textContent.includes('incompleto'), 'No inline error');
            input('.lg-set__start-r', '-1');
            assert(el('setup-start').disabled, 'Negative start accepted');
            input('.lg-set__start-r', '4.5');
            assert(el('setup-start').disabled, 'Fractional start accepted');
            input('.lg-set__start-r', '4');
            assert(!el('setup-start').disabled, 'Valid start rejected');
            assert(!document.querySelector('.lg-set__start-error').textContent, 'Inline error not cleared');
            el('setup-start').click();
            assert(review() === '@set: 8-5\n@start: 7-4', 'Setup start not exported');
            if (query.has('layout')) {
                analysisScreen();
                var shortSize = layout();
                var addTouch = function () {
                    document.querySelector('[data-player="7"]').click();
                    document.querySelector('[data-action="A"]').click();
                    document.querySelector('[data-grade="+"]').click();
                };
                for (var touch = 0; touch < 100; touch++) addTouch();
                assert(el('analysis-chain').textContent.split(' ').length === 100,
                    'Long active chain did not retain all touches');
                el('analysis-undo').click();
                addTouch();
                assert(!el('analysis-send').disabled, 'Send remains disabled after touches');
                var longSize = layout();
                assert(Math.abs(longSize.width - shortSize.width) <= 1 &&
                    Math.abs(longSize.height - shortSize.height) <= 1, 'Long active chain resized video');
                el('analysis-send').click();
                for (var rally = 0; rally < 101; rally++) {
                    addTouch();
                    el('analysis-send').click();
                }
                document.querySelector('[data-rally-toggle]').click();
                var expanded = layout();
                assert(Math.abs(expanded.width - shortSize.width) <= 1 &&
                    Math.abs(expanded.height - shortSize.height) <= 1, 'Expanded history resized video');
                var exported = review();
                assert(exported.includes(Array(100).fill('7A+').join(' ')),
                    'Visual wrapping changed exported token line');
                analysisScreen();
                document.querySelector('[data-edit="0"]').click();
                layout();
                el('analysis-send').click();
                document.querySelector('[data-del="1"]').click();
                layout();
                finish('PASS');
                return;
            }
            // Import explicit zero in set 2; export must omit it without losing rallies/timestamps.
            await importLog(expected.replace('@set: 1-0\n', '@set: 1-0\n@start: 0-0\n'));
            assert(review() === expected, 'Import/export canonical round-trip failed');
            await importLog(review());
            assert(review() === expected, 'Export/import round-trip failed');
            // Per-set @role: lines survive import/export in their own set and never become rallies.
            var plain = expected;
            expected = '@set: 8-5\n@start: 7-4\n@role: 7=S\n@role: 7=XX\n7A# @won @t:10-15\n7A- @lost @t:30-38\n---\n@set: 1-0\n@role: 7=OPP, 8=mb\n@won:se @t:0-0';
            await importLog('@role: 7=S\n@role: 7=XX\n@set: 8-5\n@start: 7-4\n7A# @won @t:10-15\n7A- @lost @t:30-38\n---\n@set: 1-0\n@role: 7=OPP, 8=mb\n@won:se @t:0-0');
            assert(review() === expected, 'Role lines not preserved per set');
            var roleRecords = [];
            await waitFor(function () {
                records().then(function (list) { roleRecords = list; });
                var sets = roleRecords.length && roleRecords[0].analysis && roleRecords[0].analysis.sets;
                return sets && sets.length === 2 && sets[0].roles.join('|') === '@role: 7=S|@role: 7=XX' &&
                    sets[1].roles.join('|') === '@role: 7=OPP, 8=mb' &&
                    sets[0].rallies.length === 2 && sets[1].rallies.length === 1;
            }, 'role persistence');
            expected = plain;
            await importLog(expected);
            location.hash = '#setup';
            window.dispatchEvent(new Event('hashchange'));
            assert(document.documentElement.scrollWidth <= innerWidth, 'Logger overflows viewport');
            // Wait for the actual persisted transaction, not merely the in-memory draft.
            var saved = false;
            await waitFor(function () {
                records().then(function (list) {
                    saved = list.some(function (d) {
                        return d.analysis && d.analysis.sets[0].start_score === '7-4' && d.sets[0].sv === '7';
                    });
                });
                return saved;
            }, 'IndexedDB save');
            sessionStorage.setItem('logger-start-phase', 'reload');
            location.reload();
        }).catch(function (error) { finish('FAIL: ' + (error.stack || error.message)); });
    });
}());
