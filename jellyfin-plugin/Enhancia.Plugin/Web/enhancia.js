(function () {
    'use strict';

    if (window.__enhanciaPluginUiLoaded) {
        return;
    }
    window.__enhanciaPluginUiLoaded = true;

    var script = document.currentScript;
    var pluginBaseUrl = script && script.src
        ? new URL('../', script.src).href
        : new URL('../Enhancia/', window.location.href).href;

    var supportedTypes = {
        Movie: true,
        Episode: true,
        Series: true,
        Season: true,
        Video: true,
        MusicVideo: true,
        HomeVideo: true
    };

    var brandMarkSvg = '<svg class="enhancia-brand-svg" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
        + '<path d="M3.8 20.2 14 10" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>'
        + '<path d="M17.5 2.4Q17.5 5.8 20.9 5.8Q17.5 5.8 17.5 9.2Q17.5 5.8 14.1 5.8Q17.5 5.8 17.5 2.4Z" fill="currentColor"/>'
        + '<path d="M10.8 2.5Q10.8 4.3 12.6 4.3Q10.8 4.3 10.8 6.1Q10.8 4.3 9 4.3Q10.8 4.3 10.8 2.5Z" fill="currentColor" opacity="0.85"/>'
        + '<path d="M20.6 10.9Q20.6 12.6 22.3 12.6Q20.6 12.6 20.6 14.3Q20.6 12.6 18.9 12.6Q20.6 12.6 20.6 10.9Z" fill="currentColor" opacity="0.85"/>'
        + '</svg>';

    var routeItemId = null;
    var context = null;
    var panel = null;
    var detailButton = null;
    var panelOpen = false;
    var loadSequence = 0;
    var submitting = false;
    var addToken = null;
    var jobAction = null;
    var confirmingCancelJobId = null;
    var pollInFlight = false;
    var lastPollAt = 0;
    var retryRequest = null;
    var selectedSourceId = '';
    var selectedPipelineId = '';
    var selectedPriority = 'normal';
    var message = '';
    var messageKind = '';
    var refreshError = '';
    var styleInjected = false;

    function getRouteItemId() {
        var hash = window.location.hash || '';
        if (!/^#!?\/details(?:[\/?]|$)/i.test(hash)) {
            return null;
        }
        var queryIndex = hash.indexOf('?');
        if (queryIndex < 0) {
            return null;
        }
        return new URLSearchParams(hash.slice(queryIndex + 1)).get('id');
    }

    function ensureStyle() {
        if (styleInjected || document.getElementById('enhancia-plugin-style')) {
            styleInjected = true;
            return;
        }
        styleInjected = true;
        var style = document.createElement('style');
        style.id = 'enhancia-plugin-style';
        style.textContent = [
            '.enhancia-panel { --enh-text: #1f2733; --enh-title: #111923; --enh-muted: #5c6878;',
            '  --enh-surface: rgba(20, 30, 45, 0.045); --enh-surface-2: rgba(20, 30, 45, 0.075);',
            '  --enh-border: rgba(20, 30, 45, 0.14); --enh-field-bg: rgba(255, 255, 255, 0.72);',
            '  --enh-field-border: rgba(20, 30, 45, 0.2); --enh-option-bg: #ffffff; --enh-option-text: #1f2733;',
            '  --enh-accent: #3f86f5; --enh-accent-soft: rgba(63, 134, 245, 0.14); --enh-accent-text: #1f63d6;',
            '  --enh-success: #2c8a5f; --enh-success-soft: rgba(44, 138, 95, 0.13);',
            '  --enh-danger: #c64b4b; --enh-danger-soft: rgba(198, 75, 75, 0.12);',
            '  --enh-warning: #a86f12; --enh-warning-soft: rgba(168, 111, 18, 0.14);',
            '  --enh-button-bg: #3f86f5; --enh-button-hover: #2f74e3; --enh-button-text: #ffffff;',
            '  --enh-shadow: 0 4px 16px rgba(20, 30, 45, 0.1);',
            '  color-scheme: light; margin: 0 0 1.5em; padding: 0; border-radius: 0.75em;',
            '  background: var(--enh-surface); border: 1px solid var(--enh-border); color: var(--enh-text);',
            '  box-shadow: var(--enh-shadow); font-family: inherit; max-width: 860px; overflow: hidden; }',
            '.enhancia-panel:focus { outline: none; }',
            '.enhancia-panel.enhancia-theme-dark { --enh-text: #e8edf4; --enh-title: #f6f8fb; --enh-muted: #98a5b6;',
            '  --enh-surface: rgba(255, 255, 255, 0.05); --enh-surface-2: rgba(255, 255, 255, 0.08);',
            '  --enh-border: rgba(255, 255, 255, 0.12); --enh-field-bg: rgba(255, 255, 255, 0.06);',
            '  --enh-field-border: rgba(255, 255, 255, 0.2); --enh-option-bg: #1c2430; --enh-option-text: #e8edf4;',
            '  --enh-accent: #69a7ff; --enh-accent-soft: rgba(105, 167, 255, 0.18); --enh-accent-text: #a8c8ff;',
            '  --enh-success: #55c796; --enh-success-soft: rgba(85, 199, 150, 0.16);',
            '  --enh-danger: #e26464; --enh-danger-soft: rgba(226, 100, 100, 0.16);',
            '  --enh-warning: #e5ad58; --enh-warning-soft: rgba(229, 173, 88, 0.16);',
            '  --enh-shadow: 0 6px 18px rgba(0, 0, 0, 0.28); color-scheme: dark; }',
            '.enhancia-panel-header { display: flex; align-items: center; justify-content: space-between;',
            '  gap: 0.75em; padding: 0.85em 1.15em; background: var(--enh-surface-2);',
            '  border-bottom: 1px solid var(--enh-border); flex-wrap: wrap; }',
            '.enhancia-panel-title-group { display: flex; align-items: center; gap: 0.5em; min-width: 0; flex-wrap: wrap; }',
            '.enhancia-panel-logo { display: inline-flex; align-items: center; justify-content: center;',
            '  font-size: 1.15em; color: var(--enh-accent); }',
            '.enhancia-brand-svg { width: 1em; height: 1em; display: block; }',
            '.enhancia-detail-icon { display: inline-flex; align-items: center; justify-content: center; }',
            '.enhancia-panel-title { margin: 0; font-size: 1.06em; font-weight: 700; letter-spacing: 0.01em; color: var(--enh-title); }',
            '.enhancia-panel-item { font-size: 0.86em; font-weight: 500; color: var(--enh-muted);',
            '  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 320px; }',
            '.enhancia-panel-item:empty { display: none; }',
            '.enhancia-header-actions { display: flex; align-items: center; gap: 0.5em; }',
            '.enhancia-close { display: inline-flex; align-items: center; justify-content: center; width: 2em;',
            '  height: 2em; border: none; border-radius: 0.4em; background: transparent; color: var(--enh-muted);',
            '  cursor: pointer; padding: 0; }',
            '.enhancia-close:hover { background: var(--enh-surface); color: var(--enh-title); }',
            '.enhancia-close .material-icons { font-size: 1.15em; }',
            '.enhancia-badge { display: inline-flex; align-items: center; gap: 0.45em; border-radius: 999px;',
            '  padding: 0.24em 0.8em; font-size: 0.78em; font-weight: 700; letter-spacing: 0.01em;',
            '  white-space: nowrap; background: var(--enh-surface-2); color: var(--enh-muted); }',
            '.enhancia-badge::before { content: ""; width: 0.5em; height: 0.5em; border-radius: 50%;',
            '  background: currentColor; opacity: 0.9; }',
            '.enhancia-badge-active { background: var(--enh-accent-soft); color: var(--enh-accent-text); }',
            '.enhancia-badge-success { background: var(--enh-success-soft); color: var(--enh-success); }',
            '.enhancia-badge-error { background: var(--enh-danger-soft); color: var(--enh-danger); }',
            '.enhancia-badge-warning { background: var(--enh-warning-soft); color: var(--enh-warning); }',
            '.enhancia-badge-idle { background: var(--enh-surface-2); color: var(--enh-muted); }',
            '.enhancia-section { padding: 0.95em 1.15em; }',
            '.enhancia-section + .enhancia-section { border-top: 1px solid var(--enh-border); }',
            '.enhancia-section-title { margin: 0 0 0.55em; font-size: 0.88em; font-weight: 700;',
            '  color: var(--enh-title); }',
            '.enhancia-controls { display: flex; align-items: flex-end; gap: 0.7em; flex-wrap: wrap; }',
            '.enhancia-field { display: flex; flex-direction: column; gap: 0.32em; min-width: 170px;',
            '  flex: 1 1 170px; max-width: 260px; font-size: 0.8em; font-weight: 600;',
            '  color: var(--enh-muted); }',
            '.enhancia-field select { background: var(--enh-field-bg); color: var(--enh-text);',
            '  border: 1px solid var(--enh-field-border); border-radius: 0.45em; padding: 0.55em 0.65em;',
            '  font: inherit; font-size: 0.92rem; font-weight: 500; letter-spacing: normal;',
            '  min-height: 2.5em; }',
            '.enhancia-field select:hover:not(:disabled) { border-color: var(--enh-accent); }',
            '.enhancia-field select:disabled { opacity: 0.55; }',
            '.enhancia-field select option { background-color: var(--enh-option-bg); color: var(--enh-option-text); }',
            '.enhancia-priority-field { flex: 0 0 auto; min-width: 0; max-width: none; flex-direction: row;',
            '  align-items: center; gap: 0.45em; min-height: 2.5em; color: var(--enh-text);',
            '  font-size: 0.9rem; font-weight: 600; letter-spacing: normal; cursor: pointer; }',
            '.enhancia-priority-field input[type="checkbox"] { width: 1.05em; height: 1.05em; margin: 0;',
            '  accent-color: var(--enh-accent); cursor: pointer; }',
            '.enhancia-priority-field input[type="checkbox"]:disabled { cursor: not-allowed; opacity: 0.55; }',
            '.enhancia-add { background: var(--enh-button-bg); color: var(--enh-button-text); border: none;',
            '  border-radius: 0.45em; padding: 0.62em 1.05em; font: inherit; font-weight: 700;',
            '  cursor: pointer; min-height: 2.5em; white-space: nowrap; }',
            '.enhancia-add:hover:not(:disabled) { background: var(--enh-button-hover); }',
            '.enhancia-add:disabled { background: var(--enh-surface-2); color: var(--enh-muted);',
            '  cursor: not-allowed; }',
            '.enhancia-retry { margin-top: 0.65em; background: transparent; color: var(--enh-text);',
            '  border: 1px solid var(--enh-field-border); border-radius: 0.45em; padding: 0.5em 0.9em;',
            '  font: inherit; font-weight: 600; cursor: pointer; min-height: 2.5em; }',
            '.enhancia-retry:hover { background: var(--enh-surface-2); }',
            '.enhancia-meta { margin-top: 0.55em; font-size: 0.82em; line-height: 1.45;',
            '  color: var(--enh-muted); }',
            '.enhancia-meta:empty { display: none; }',
            '.enhancia-jobs { display: flex; flex-direction: column; gap: 0.55em; font-size: 0.86em;',
            '  color: var(--enh-text); max-height: 20em; overflow-y: auto; }',
            '.enhancia-jobs:empty { display: none; }',
            '.enhancia-job-row { display: flex; flex-direction: column; gap: 0.55em; padding: 0.7em 0.8em;',
            '  border-radius: 0.55em; background: var(--enh-surface-2);',
            '  border: 1px solid var(--enh-border); }',
            '.enhancia-job-row[data-status="failed"] { border-color: var(--enh-danger); }',
            '.enhancia-job-main { display: flex; align-items: center; gap: 0.75em; }',
            '.enhancia-job-copy { display: flex; flex-direction: column; gap: 0.2em; flex: 1; min-width: 0; }',
            '.enhancia-job-title-row { display: flex; align-items: center; gap: 0.5em; flex-wrap: wrap; }',
            '.enhancia-job-title { font-size: 1.02em; font-weight: 700; color: var(--enh-title);',
            '  overflow-wrap: anywhere; }',
            '.enhancia-priority-badge { display: inline-flex; align-items: center; gap: 0.25em;',
            '  padding: 0.1em 0.55em; border-radius: 999px; font-size: 0.78em; font-weight: 700;',
            '  line-height: 1.55; white-space: nowrap; background: var(--enh-warning-soft);',
            '  color: var(--enh-warning); }',
            '.enhancia-priority-badge svg { width: 0.9em; height: 0.9em; display: block; }',
            '.enhancia-job-subtitle { font-size: 0.92em; color: var(--enh-muted);',
            '  overflow-wrap: anywhere; }',
            '.enhancia-job-subtitle:empty { display: none; }',
            '.enhancia-job-actions { display: flex; align-items: center; gap: 0.4em; flex: 0 0 auto; }',
            '.enhancia-progress { height: 5px; border-radius: 999px; overflow: hidden;',
            '  background: var(--enh-surface); }',
            '.enhancia-progress-bar { height: 100%; border-radius: 999px;',
            '  background: var(--enh-accent); transition: width 0.25s ease; }',
            '.enhancia-job-eta { display: flex; align-items: baseline; justify-content: flex-end;',
            '  gap: 0.75em; flex-wrap: wrap; font-size: 0.8em; color: var(--enh-muted); }',
            '.enhancia-eta-value { text-align: right; }',
            '.enhancia-job-cancel { background: var(--enh-danger-soft); color: var(--enh-danger);',
            '  border: 1px solid var(--enh-danger); border-radius: 0.4em; padding: 0.45em 0.7em;',
            '  font: inherit; font-size: 0.88em; font-weight: 600; cursor: pointer; white-space: nowrap;',
            '  min-height: 2.2em; }',
            '.enhancia-job-cancel:hover:not(:disabled) { background: var(--enh-danger-soft); filter: brightness(1.08); }',
            '.enhancia-job-cancel[data-confirm="true"] { background: var(--enh-danger); color: #fff; }',
            '.enhancia-job-cancel[data-confirm="true"]:hover:not(:disabled) { background: var(--enh-danger); }',
            '.enhancia-job-cancel:disabled { opacity: 0.55; cursor: not-allowed; }',
            '.enhancia-job-keep, .enhancia-job-pause { background: transparent; color: var(--enh-text);',
            '  border: 1px solid var(--enh-field-border); border-radius: 0.4em; padding: 0.45em 0.7em;',
            '  font: inherit; font-size: 0.88em; font-weight: 600; cursor: pointer; white-space: nowrap;',
            '  min-height: 2.2em; }',
            '.enhancia-job-keep:hover:not(:disabled), .enhancia-job-pause:hover:not(:disabled) {',
            '  background: var(--enh-surface); }',
            '.enhancia-job-keep:disabled, .enhancia-job-pause:disabled { opacity: 0.55; cursor: not-allowed; }',
            '.enhancia-stages { display: flex; align-items: stretch; gap: 1.35em; padding-top: 0.55em;',
            '  border-top: 1px solid var(--enh-border); overflow-x: auto; }',
            '.enhancia-stage-row { position: relative; display: flex; flex-direction: column; gap: 0.35em;',
            '  flex: 1 1 0; min-width: 135px; padding: 0.5em 0.65em; border-radius: 0.5em;',
            '  background: var(--enh-surface); border: 1px solid var(--enh-border); }',
            '.enhancia-stage-row[data-status="running"] { border-color: var(--enh-accent); }',
            '.enhancia-stage-row[data-status="completed"] { border-color: var(--enh-success); }',
            '.enhancia-stage-row[data-status="failed"] { border-color: var(--enh-danger); }',
            '.enhancia-stage-arrow { position: absolute; left: -1.15em; top: 50%;',
            '  transform: translateY(-50%); width: 1em; height: 1em; color: var(--enh-muted);',
            '  display: inline-flex; align-items: center; justify-content: center; }',
            '.enhancia-stage-arrow svg { width: 100%; height: 100%; display: block; }',
            '.enhancia-stage-top { display: flex; align-items: baseline; justify-content: space-between;',
            '  gap: 0.5em; font-size: 0.92em; flex-wrap: wrap; }',
            '.enhancia-stage-name { color: var(--enh-text); font-weight: 600;',
            '  display: flex; align-items: center; gap: 0.45em; }',
            '.enhancia-stage-name::before { content: ""; width: 0.55em; height: 0.55em; border-radius: 50%;',
            '  background: var(--enh-muted); opacity: 0.5; flex: none; }',
            '.enhancia-stage-row[data-status="running"] .enhancia-stage-name::before {',
            '  background: var(--enh-accent); opacity: 1; box-shadow: 0 0 0 2px var(--enh-accent-soft); }',
            '.enhancia-stage-row[data-status="completed"] .enhancia-stage-name::before {',
            '  background: var(--enh-success); opacity: 1; }',
            '.enhancia-stage-row[data-status="failed"] .enhancia-stage-name::before {',
            '  background: var(--enh-danger); opacity: 1; }',
            '.enhancia-stage-info { color: var(--enh-muted); white-space: nowrap; font-size: 0.94em; }',
            '.enhancia-stage-row[data-status="running"] .enhancia-stage-info { color: var(--enh-accent-text); }',
            '.enhancia-stage-row[data-status="completed"] .enhancia-stage-info { color: var(--enh-success); }',
            '.enhancia-stage-row[data-status="failed"] .enhancia-stage-info { color: var(--enh-danger); }',
            '.enhancia-stage-progress { height: 4px; border-radius: 999px; overflow: hidden;',
            '  background: var(--enh-surface); }',
            '.enhancia-stage-progress-bar { height: 100%; border-radius: 999px;',
            '  background: var(--enh-accent); transition: width 0.25s ease; }',
            '.enhancia-stage-row[data-status="completed"] .enhancia-stage-progress-bar { background: var(--enh-success); }',
            '.enhancia-stage-row[data-status="failed"] .enhancia-stage-progress-bar { background: var(--enh-danger); }',
            '.enhancia-job-error { padding: 0.5em 0.65em; border-radius: 0.4em;',
            '  background: var(--enh-danger-soft); border: 1px solid var(--enh-danger);',
            '  color: var(--enh-danger); font-size: 0.86em; line-height: 1.4; overflow-wrap: anywhere; }',
            '.enhancia-message { padding: 0.55em 1.15em; font-size: 0.85em; line-height: 1.4;',
            '  border-bottom: 1px solid var(--enh-border); }',
            '.enhancia-message:empty { display: none; }',
            '.enhancia-message-success { background: var(--enh-success-soft); color: var(--enh-success); }',
            '.enhancia-message-error { background: var(--enh-danger-soft); color: var(--enh-danger); }',
            '.enhancia-detail-button { position: relative; }',
            '.enhancia-detail-button .detailButton-content { position: relative; }',
            '.enhancia-detail-button.enhancia-has-active { color: #69a7ff; }',
            '.enhancia-detail-button.enhancia-panel-open { color: #69a7ff; }',
            '.enhancia-icon-badge { position: absolute; top: -0.25em; right: -0.4em; min-width: 1.5em;',
            '  height: 1.5em; padding: 0 0.25em; border-radius: 999px; background: #3f86f5; color: #fff;',
            '  font-size: 0.62em; font-weight: 700; line-height: 1.5em; display: inline-flex;',
            '  align-items: center; justify-content: center; box-shadow: 0 0 0 2px rgba(128, 128, 128, 0.55);',
            '  pointer-events: none; }',
            '.enhancia-panel button:focus-visible, .enhancia-panel select:focus-visible,',
            '.enhancia-detail-button:focus-visible { outline: 2px solid var(--enh-accent, #69a7ff); outline-offset: 2px; }',
            '@media (pointer: coarse) { .enhancia-job-cancel, .enhancia-job-keep, .enhancia-job-pause { min-height: 2.75em; } }',
            '@media (prefers-reduced-motion: reduce) {',
            '  .enhancia-progress-bar, .enhancia-stage-progress-bar { transition: none; } }'
        ].join('\n');
        (document.head || document.documentElement).appendChild(style);
    }

    function clearElement(element) {
        while (element && element.firstChild) {
            element.removeChild(element.firstChild);
        }
    }

    function createBrandMark(className) {
        var mark = document.createElement('span');
        mark.className = className;
        mark.setAttribute('aria-hidden', 'true');
        mark.innerHTML = brandMarkSvg;
        return mark;
    }

    function getApiClient() {
        return window.ApiClient && typeof window.ApiClient.accessToken === 'function'
            ? window.ApiClient
            : null;
    }

    function waitForToken() {
        return new Promise(function (resolve, reject) {
            var attempts = 0;
            function check() {
                var api = getApiClient();
                var token = api ? api.accessToken() : '';
                if (token) {
                    resolve(token);
                    return;
                }
                attempts += 1;
                if (attempts >= 40) {
                    reject(new Error('Jellyfin session is not available.'));
                    return;
                }
                window.setTimeout(check, 250);
            }
            check();
        });
    }

    function errorText(data) {
        if (!data) {
            return '';
        }
        var detail = data.detail || data.error || data.message;
        if (typeof detail === 'string') {
            return detail;
        }
        if (detail) {
            try {
                return JSON.stringify(detail);
            } catch (err) {
                return '';
            }
        }
        return '';
    }

    function request(path, options) {
        return waitForToken().then(function (token) {
            var headers = Object.assign({ Accept: 'application/json' }, (options && options.headers) || {});
            headers.Authorization = 'MediaBrowser Token="' + token + '"';
            var fetchOptions = Object.assign({}, options || {}, { headers: headers });
            return fetch(new URL(path, pluginBaseUrl).href, fetchOptions);
        }).then(function (response) {
            return response.text().then(function (text) {
                var data = null;
                if (text) {
                    try {
                        data = JSON.parse(text);
                    } catch (err) {
                        data = null;
                    }
                }
                if (!response.ok) {
                    var detail = errorText(data) || ('Request failed (' + response.status + ')');
                    var error = new Error(detail);
                    error.status = response.status;
                    throw error;
                }
                return data;
            });
        });
    }

    function findActiveDetailPage() {
        var pages = Array.prototype.slice.call(document.querySelectorAll('#itemDetailPage'));
        var active = null;
        for (var i = pages.length - 1; i >= 0; i -= 1) {
            var page = pages[i];
            if (page.classList.contains('hide')) {
                continue;
            }
            if (page.closest && page.closest('.hide')) {
                continue;
            }
            active = page;
            break;
        }
        if (!active && pages.length) {
            active = pages[pages.length - 1];
        }
        return active;
    }

    function findMountHost() {
        var active = findActiveDetailPage();
        if (!active) {
            return null;
        }
        return active.querySelector('.detailPagePrimaryContent .detailSection')
            || active.querySelector('.detailSection')
            || active.querySelector('.detailPagePrimaryContent')
            || active.querySelector('.detailPagePrimaryContainer')
            || active;
    }

    function removePanel() {
        if (panel && panel.parentNode) {
            panel.parentNode.removeChild(panel);
        }
        panel = null;
    }

    function removeDetailButton() {
        var existing = document.querySelectorAll('.enhancia-detail-button');
        for (var i = 0; i < existing.length; i += 1) {
            if (existing[i].parentNode) {
                existing[i].parentNode.removeChild(existing[i]);
            }
        }
        detailButton = null;
    }

    function isDarkUi() {
        var probe = findMountHost() || document.body;
        if (!probe) {
            return true;
        }
        var color = window.getComputedStyle(probe).color || '';
        var match = color.match(/rgba?\(([^)]+)\)/);
        if (!match) {
            return true;
        }
        var parts = match[1].split(',').map(function (part) { return parseFloat(part); });
        if (parts.length < 3 || isNaN(parts[0]) || isNaN(parts[1]) || isNaN(parts[2])) {
            return true;
        }
        var luminance = 0.299 * parts[0] + 0.587 * parts[1] + 0.114 * parts[2];
        return luminance > 127;
    }

    function prefersReducedMotion() {
        return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    }

    function updateDetailButton() {
        if (!context || !context.item) {
            return;
        }
        if (!context.error && !supportedTypes[context.item.type]) {
            removeDetailButton();
            return;
        }
        ensureDetailButton();
        if (!detailButton) {
            return;
        }
        var activeJobs = context.active_jobs || [];
        var activeCount = activeJobs.length;
        detailButton.classList.toggle('enhancia-has-active', activeCount > 0);
        detailButton.classList.toggle('enhancia-panel-open', panelOpen);
        var title = activeCount > 0
            ? 'Enhancia queue — ' + activeCount + ' active job' + (activeCount === 1 ? '' : 's')
            : 'Enhancia queue';
        detailButton.title = title;
        detailButton.setAttribute('aria-label', title);
        detailButton.setAttribute('aria-expanded', panelOpen ? 'true' : 'false');
        detailButton.setAttribute('aria-controls', 'enhancia-panel');
        var badge = detailButton.querySelector('.enhancia-icon-badge');
        if (badge) {
            badge.style.display = activeCount > 0 ? '' : 'none';
            badge.textContent = activeCount > 0 ? String(activeCount) : '';
        }
    }

    function ensureDetailButton() {
        ensureStyle();
        var page = findActiveDetailPage();
        if (!page) {
            return;
        }
        var row = page.querySelector('.mainDetailButtons');
        if (!row) {
            return;
        }
        var existing = row.querySelector('.enhancia-detail-button');
        if (existing) {
            detailButton = existing;
            return;
        }
        var button = document.createElement('button');
        button.setAttribute('is', 'emby-button');
        button.type = 'button';
        button.className = 'button-flat detailButton enhancia-detail-button';
        button.title = 'Enhancia queue';
        button.setAttribute('aria-label', 'Enhancia queue');
        button.setAttribute('aria-controls', 'enhancia-panel');
        var content = document.createElement('div');
        content.className = 'detailButton-content';
        var icon = createBrandMark('detailButton-icon enhancia-detail-icon');
        var badge = document.createElement('span');
        badge.className = 'enhancia-icon-badge';
        badge.style.display = 'none';
        content.appendChild(icon);
        content.appendChild(badge);
        button.appendChild(content);
        button.addEventListener('click', function (event) {
            event.preventDefault();
            event.stopPropagation();
            togglePanel();
        });
        var more = row.querySelector('.btnMoreCommands');
        if (more) {
            row.insertBefore(button, more);
        } else {
            var rating = row.querySelector('.btnUserRating');
            if (rating && rating.nextSibling) {
                row.insertBefore(button, rating.nextSibling);
            } else {
                row.appendChild(button);
            }
        }
        detailButton = button;
    }

    function openPanel() {
        panelOpen = true;
        if (context && context.item && (context.error || supportedTypes[context.item.type])) {
            ensurePanel();
            if (panel) {
                if (panel.scrollIntoView) {
                    panel.scrollIntoView({
                        behavior: prefersReducedMotion() ? 'auto' : 'smooth',
                        block: 'nearest'
                    });
                }
                if (panel.focus) {
                    panel.focus({ preventScroll: true });
                }
            }
        }
        updateDetailButton();
    }

    function closePanel(returnFocus) {
        panelOpen = false;
        confirmingCancelJobId = null;
        removePanel();
        updateDetailButton();
        if (returnFocus && detailButton && detailButton.focus) {
            detailButton.focus();
        }
    }

    function togglePanel() {
        if (panelOpen) {
            closePanel(false);
        } else {
            openPanel();
        }
    }

    function buildPanel() {
        ensureStyle();
        var root = document.createElement('div');
        root.id = 'enhancia-panel';
        root.className = 'enhancia-panel';
        root.setAttribute('role', 'region');
        root.setAttribute('aria-label', 'Enhancia processing queue');
        root.tabIndex = -1;

        var header = document.createElement('div');
        header.className = 'enhancia-panel-header';
        var titleGroup = document.createElement('span');
        titleGroup.className = 'enhancia-panel-title-group';
        var logo = createBrandMark('enhancia-panel-logo');
        var title = document.createElement('h2');
        title.className = 'enhancia-panel-title';
        title.textContent = 'Enhancia';
        titleGroup.appendChild(logo);
        titleGroup.appendChild(title);

        var headerActions = document.createElement('span');
        headerActions.className = 'enhancia-header-actions';
        var badge = document.createElement('span');
        badge.className = 'enhancia-badge';
        badge.dataset.role = 'status';
        badge.setAttribute('aria-live', 'polite');
        badge.textContent = 'Loading…';
        var closeButton = document.createElement('button');
        closeButton.type = 'button';
        closeButton.className = 'enhancia-close';
        closeButton.dataset.role = 'close';
        closeButton.setAttribute('aria-label', 'Close Enhancia panel');
        closeButton.title = 'Close';
        var closeIcon = document.createElement('span');
        closeIcon.className = 'material-icons';
        closeIcon.setAttribute('aria-hidden', 'true');
        closeIcon.textContent = 'close';
        closeButton.appendChild(closeIcon);
        closeButton.addEventListener('click', function () {
            closePanel(true);
        });
        headerActions.appendChild(badge);
        headerActions.appendChild(closeButton);
        header.appendChild(titleGroup);
        header.appendChild(headerActions);

        var messageElement = document.createElement('div');
        messageElement.className = 'enhancia-message';
        messageElement.dataset.role = 'message';
        messageElement.setAttribute('role', 'status');
        messageElement.setAttribute('aria-live', 'polite');

        var currentSection = document.createElement('section');
        currentSection.className = 'enhancia-section enhancia-current-section';
        currentSection.dataset.role = 'current-section';
        currentSection.setAttribute('aria-labelledby', 'enhancia-current-title');
        currentSection.style.display = 'none';
        var currentTitle = document.createElement('h3');
        currentTitle.className = 'enhancia-section-title';
        currentTitle.id = 'enhancia-current-title';
        currentTitle.dataset.role = 'current-title';
        var jobs = document.createElement('div');
        jobs.className = 'enhancia-jobs';
        jobs.dataset.role = 'jobs';
        currentSection.appendChild(currentTitle);
        currentSection.appendChild(jobs);

        var addSection = document.createElement('section');
        addSection.className = 'enhancia-section enhancia-add-section';
        addSection.dataset.role = 'add-section';
        addSection.setAttribute('aria-labelledby', 'enhancia-add-title');
        var addTitle = document.createElement('h3');
        addTitle.className = 'enhancia-section-title';
        addTitle.id = 'enhancia-add-title';
        addTitle.dataset.role = 'add-title';
        addTitle.textContent = 'Add to queue';

        var controls = document.createElement('div');
        controls.className = 'enhancia-controls';

        var sourceField = document.createElement('label');
        sourceField.className = 'enhancia-field';
        sourceField.dataset.role = 'source-field';
        sourceField.style.display = 'none';
        var sourceLabel = document.createElement('span');
        sourceLabel.textContent = 'Source file';
        var sourceSelect = document.createElement('select');
        sourceSelect.dataset.role = 'source';
        sourceSelect.setAttribute('aria-label', 'Source file');
        sourceSelect.addEventListener('change', function () {
            selectedSourceId = sourceSelect.value;
        });
        sourceField.appendChild(sourceLabel);
        sourceField.appendChild(sourceSelect);

        var pipelineField = document.createElement('label');
        pipelineField.className = 'enhancia-field';
        var pipelineLabel = document.createElement('span');
        pipelineLabel.textContent = 'Pipeline';
        var pipelineSelect = document.createElement('select');
        pipelineSelect.dataset.role = 'pipeline';
        pipelineSelect.setAttribute('aria-label', 'Pipeline');
        pipelineSelect.addEventListener('change', function () {
            selectedPipelineId = pipelineSelect.value;
            updatePanel();
        });
        pipelineField.appendChild(pipelineLabel);
        pipelineField.appendChild(pipelineSelect);

        var queueField = document.createElement('label');
        queueField.className = 'enhancia-field enhancia-priority-field';
        var priorityCheckbox = document.createElement('input');
        priorityCheckbox.type = 'checkbox';
        priorityCheckbox.dataset.role = 'priority';
        priorityCheckbox.setAttribute('aria-label', 'Priority queue');
        priorityCheckbox.addEventListener('change', function () {
            selectedPriority = priorityCheckbox.checked ? 'priority' : 'normal';
        });
        var queueLabel = document.createElement('span');
        queueLabel.textContent = 'Priority';
        queueField.appendChild(priorityCheckbox);
        queueField.appendChild(queueLabel);

        var addButton = document.createElement('button');
        addButton.type = 'button';
        addButton.className = 'enhancia-add';
        addButton.dataset.role = 'add';
        addButton.textContent = 'Add to queue';
        addButton.addEventListener('click', handleAdd);

        controls.appendChild(sourceField);
        controls.appendChild(pipelineField);
        controls.appendChild(queueField);
        controls.appendChild(addButton);

        var meta = document.createElement('div');
        meta.className = 'enhancia-meta';
        meta.dataset.role = 'meta';

        var retryButton = document.createElement('button');
        retryButton.type = 'button';
        retryButton.className = 'enhancia-retry';
        retryButton.dataset.role = 'retry';
        retryButton.textContent = 'Retry';
        retryButton.style.display = 'none';
        retryButton.addEventListener('click', function () {
            if (!routeItemId || retryRequest) {
                return;
            }
            var itemId = routeItemId;
            var requestToken = { itemId: itemId };
            retryRequest = requestToken;
            retryButton.disabled = true;
            retryButton.textContent = 'Retrying…';
            context = null;
            message = '';
            messageKind = '';
            refreshError = '';
            fetchContext(itemId, false).then(function () {
                if (retryRequest !== requestToken) {
                    return;
                }
                retryRequest = null;
                if (routeItemId === itemId && panel) {
                    updatePanel();
                }
            });
        });

        addSection.appendChild(addTitle);
        addSection.appendChild(controls);
        addSection.appendChild(meta);
        addSection.appendChild(retryButton);

        root.appendChild(header);
        root.appendChild(messageElement);
        root.appendChild(currentSection);
        root.appendChild(addSection);
        root._enhancia = {
            badge: badge,
            message: messageElement,
            currentSection: currentSection,
            currentTitle: currentTitle,
            jobs: jobs,
            addSection: addSection,
            addTitle: addTitle,
            controls: controls,
            sourceField: sourceField,
            sourceSelect: sourceSelect,
            pipelineSelect: pipelineSelect,
            priorityCheckbox: priorityCheckbox,
            addButton: addButton,
            meta: meta,
            retryButton: retryButton
        };
        return root;
    }

    function deliveryStateFor(job) {
        return job.jellyfin_delivery_state || 'none';
    }

    function jobStatusLabel(job) {
        var labels = {
            queued: 'Queued',
            downloading: 'Downloading',
            waiting_schedule: 'Waiting schedule',
            running: 'Running',
            preempted: 'Preempted',
            paused: 'Paused',
            completed: 'Completed',
            failed: 'Failed',
            cancelled: 'Cancelled'
        };
        var deliveryState = deliveryStateFor(job);
        if (job.status === 'completed') {
            if (deliveryState === 'failed') {
                return 'Jellyfin delivery failed';
            }
            if (['scheduled', 'pending', 'uploading'].indexOf(deliveryState) !== -1) {
                return 'Delivering to Jellyfin';
            }
        }
        return labels[job.status] || job.status || 'Queued';
    }

    function humanizeWaitReason(reason) {
        if (!reason) {
            return '';
        }
        var key = String(reason).trim().toLowerCase();
        var labels = {
            queued: '',
            downloading: '',
            'download paused': 'Download paused',
            'pausing for time window': 'Pausing for time window',
            'outside time window': 'Outside time window',
            paused: '',
            preempting: 'Pausing for higher-priority job',
            'waiting for higher-priority jobs': 'Waiting for higher-priority jobs',
            'worker offline, retrying': 'Worker offline — retrying',
            'reconciling worker job': 'Checking worker status',
            resuming: 'Resuming',
            'inter-stage delay': 'Waiting between stages'
        };
        if (Object.prototype.hasOwnProperty.call(labels, key)) {
            return labels[key];
        }
        return key.charAt(0).toUpperCase() + key.slice(1);
    }

    function jobTitle(job, targetCount) {
        if (targetCount > 1 && job.label) {
            return job.label;
        }
        return job.pipeline_name || jobStatusLabel(job);
    }

    function jobSubtitle(job, targetCount) {
        var parts = [];
        var deliveryState = deliveryStateFor(job);
        if (job.status === 'completed' && deliveryState === 'failed') {
            parts.push('Completed · Jellyfin delivery failed');
        } else {
            parts.push(jobStatusLabel(job));
        }
        if (targetCount > 1 && job.pipeline_name) {
            parts.push(job.pipeline_name);
        }
        var waitReason = humanizeWaitReason(job.wait_reason);
        if (waitReason && waitReason.toLowerCase() !== jobStatusLabel(job).toLowerCase()) {
            parts.push(waitReason);
        }
        if (job.status === 'completed' && ['scheduled', 'pending', 'uploading'].indexOf(deliveryState) !== -1) {
            if (job.jellyfin_delivery_progress > 0) {
                parts.push(Math.round(job.jellyfin_delivery_progress) + '%');
            }
        }
        return parts.join(' · ');
    }

    function badgeClassForJob(job) {
        if (!job) {
            return 'enhancia-badge-idle';
        }
        if (job.status === 'failed' || job.status === 'cancelled') {
            return 'enhancia-badge-error';
        }
        if (job.status === 'completed') {
            var deliveryState = deliveryStateFor(job);
            if (deliveryState === 'failed') {
                return 'enhancia-badge-error';
            }
            if (['scheduled', 'pending', 'uploading'].indexOf(deliveryState) !== -1) {
                return 'enhancia-badge-active';
            }
            return 'enhancia-badge-success';
        }
        return 'enhancia-badge-active';
    }

    function formatDuration(seconds) {
        var total = Math.max(0, Math.round(Number(seconds) || 0));
        if (!isFinite(total)) {
            return '';
        }
        if (total < 60) {
            return total + 's';
        }
        var minutes = Math.floor(total / 60);
        var secs = total % 60;
        if (minutes < 60) {
            return secs === 0 ? minutes + 'm' : minutes + 'm ' + secs + 's';
        }
        var hours = Math.floor(minutes / 60);
        return hours + 'h ' + (minutes % 60) + 'm';
    }

    function formatClockTime(iso) {
        if (!iso) {
            return '';
        }
        var date = new Date(iso);
        if (isNaN(date.getTime())) {
            return '';
        }
        var options = { hour: '2-digit', minute: '2-digit' };
        if (date.toDateString() !== new Date().toDateString()) {
            options.month = 'short';
            options.day = 'numeric';
        }
        return date.toLocaleString([], options);
    }

    function stageStatusLabel(status) {
        var labels = {
            pending: 'Pending',
            submitting: 'Starting',
            running: 'Running',
            suspending: 'Pausing',
            resuming: 'Resuming',
            reconciling: 'Reconciling',
            completed: 'Done',
            failed: 'Failed',
            cancelled: 'Cancelled',
            suspended: 'Suspended'
        };
        return labels[status] || status || 'Pending';
    }

    function createStageRow() {
        var row = document.createElement('div');
        row.className = 'enhancia-stage-row';
        row.dataset.role = 'stage';
        var arrow = document.createElement('span');
        arrow.className = 'enhancia-stage-arrow';
        arrow.dataset.role = 'stage-arrow';
        arrow.setAttribute('aria-hidden', 'true');
        arrow.innerHTML = '<svg viewBox="0 0 16 16" fill="none">'
            + '<path d="M2.5 8h10M8.8 4.2 12.6 8 8.8 11.8" stroke="currentColor" stroke-width="1.6" '
            + 'stroke-linecap="round" stroke-linejoin="round"/></svg>';
        var top = document.createElement('div');
        top.className = 'enhancia-stage-top';
        var name = document.createElement('span');
        name.className = 'enhancia-stage-name';
        var info = document.createElement('span');
        info.className = 'enhancia-stage-info';
        top.appendChild(name);
        top.appendChild(info);
        var track = document.createElement('div');
        track.className = 'enhancia-stage-progress';
        track.setAttribute('role', 'progressbar');
        track.setAttribute('aria-valuemin', '0');
        track.setAttribute('aria-valuemax', '100');
        var bar = document.createElement('div');
        bar.className = 'enhancia-stage-progress-bar';
        track.appendChild(bar);
        var error = document.createElement('div');
        error.className = 'enhancia-job-error';
        error.setAttribute('role', 'alert');
        error.style.display = 'none';
        row.appendChild(arrow);
        row.appendChild(top);
        row.appendChild(track);
        row.appendChild(error);
        row._enhancia = {
            arrow: arrow,
            name: name,
            info: info,
            track: track,
            bar: bar,
            error: error
        };
        return row;
    }

    function updateStageRow(row, stage, listIndex) {
        var refs = row._enhancia;
        row.dataset.status = stage.status || '';
        refs.arrow.style.display = listIndex === 0 ? 'none' : '';
        var stageNumber = (typeof stage.index === 'number' ? stage.index : listIndex) + 1;
        var nameText = stageNumber + '. ' + (stage.label || stage.worker || 'Stage');
        refs.name.textContent = nameText;
        var percent = Math.max(0, Math.min(100, Number(stage.percent) || 0));
        var parts = [stageStatusLabel(stage.status)];
        if (stage.status === 'running' && stage.eta_seconds !== null && stage.eta_seconds !== undefined) {
            parts.push(formatDuration(stage.eta_seconds) + ' left');
        }
        refs.info.textContent = parts.join(' · ');
        refs.track.setAttribute('aria-label', nameText + ' progress');
        refs.track.setAttribute('aria-valuenow', String(Math.round(percent)));
        refs.bar.style.width = percent + '%';
        refs.error.style.display = stage.error ? '' : 'none';
        refs.error.textContent = stage.error || '';
    }

    function updateStageRows(container, job, isLast) {
        var stages = job.stages || [];
        var show = stages.length > 0
            && job.status !== 'queued'
            && job.status !== 'downloading'
            && !(isLast && job.status === 'completed');
        container.style.display = show ? '' : 'none';
        if (!show) {
            return;
        }
        while (container.children.length > stages.length) {
            container.removeChild(container.lastChild);
        }
        while (container.children.length < stages.length) {
            container.appendChild(createStageRow());
        }
        stages.forEach(function (stage, index) {
            updateStageRow(container.children[index], stage, index);
        });
    }

    function createJobRow(jobId) {
        var row = document.createElement('div');
        row.className = 'enhancia-job-row';
        row.dataset.jobId = jobId;

        var main = document.createElement('div');
        main.className = 'enhancia-job-main';
        var copy = document.createElement('div');
        copy.className = 'enhancia-job-copy';
        var titleRow = document.createElement('div');
        titleRow.className = 'enhancia-job-title-row';
        var title = document.createElement('span');
        title.className = 'enhancia-job-title';
        title.dataset.role = 'job-title';
        var priorityBadge = document.createElement('span');
        priorityBadge.className = 'enhancia-priority-badge';
        priorityBadge.dataset.role = 'priority-badge';
        priorityBadge.title = 'Priority queue';
        priorityBadge.innerHTML = '<svg viewBox="0 0 12 12" fill="none" aria-hidden="true">'
            + '<path d="M2.5 6.2 5 8.7 9.5 3.7" stroke="currentColor" stroke-width="1.8" '
            + 'stroke-linecap="round" stroke-linejoin="round"/></svg><span>Priority</span>';
        titleRow.appendChild(title);
        titleRow.appendChild(priorityBadge);
        var subtitle = document.createElement('span');
        subtitle.className = 'enhancia-job-subtitle';
        subtitle.dataset.role = 'job-subtitle';
        copy.appendChild(titleRow);
        copy.appendChild(subtitle);
        main.appendChild(copy);

        var actions = document.createElement('div');
        actions.className = 'enhancia-job-actions';
        var cancelButton = document.createElement('button');
        cancelButton.type = 'button';
        cancelButton.className = 'enhancia-job-cancel';
        cancelButton.dataset.role = 'cancel';
        cancelButton.dataset.jobId = jobId;
        var pauseButton = document.createElement('button');
        pauseButton.type = 'button';
        pauseButton.className = 'enhancia-job-pause';
        pauseButton.dataset.role = 'pause';
        pauseButton.dataset.jobId = jobId;
        pauseButton.addEventListener('click', function () {
            if (jobAction) {
                return;
            }
            confirmingCancelJobId = null;
            pauseJob(jobId);
        });
        var resumeButton = document.createElement('button');
        resumeButton.type = 'button';
        resumeButton.className = 'enhancia-job-pause';
        resumeButton.dataset.role = 'resume';
        resumeButton.dataset.jobId = jobId;
        resumeButton.addEventListener('click', function () {
            if (jobAction) {
                return;
            }
            confirmingCancelJobId = null;
            resumeJob(jobId);
        });
        cancelButton.addEventListener('click', function () {
            if (jobAction) {
                return;
            }
            if (confirmingCancelJobId === jobId) {
                confirmingCancelJobId = null;
                cancelJob(jobId);
            } else {
                confirmingCancelJobId = jobId;
                updatePanel();
            }
        });
        var keepButton = document.createElement('button');
        keepButton.type = 'button';
        keepButton.className = 'enhancia-job-keep';
        keepButton.dataset.role = 'keep-job';
        keepButton.textContent = 'Keep running';
        keepButton.addEventListener('click', function () {
            if (confirmingCancelJobId === jobId) {
                confirmingCancelJobId = null;
                updatePanel();
                var cancel = row.querySelector('[data-role="cancel"]');
                if (cancel && cancel.focus) {
                    cancel.focus();
                }
            }
        });
        actions.appendChild(pauseButton);
        actions.appendChild(resumeButton);
        actions.appendChild(cancelButton);
        actions.appendChild(keepButton);
        main.appendChild(actions);
        row.appendChild(main);

        var overall = document.createElement('div');
        overall.className = 'enhancia-progress enhancia-overall-progress';
        overall.setAttribute('role', 'progressbar');
        overall.setAttribute('aria-label', 'Overall progress');
        overall.setAttribute('aria-valuemin', '0');
        overall.setAttribute('aria-valuemax', '100');
        var overallBar = document.createElement('div');
        overallBar.className = 'enhancia-progress-bar';
        overall.appendChild(overallBar);
        row.appendChild(overall);

        var etaLine = document.createElement('div');
        etaLine.className = 'enhancia-job-eta';
        etaLine.dataset.role = 'eta';
        var etaValue = document.createElement('span');
        etaValue.className = 'enhancia-eta-value';
        etaLine.appendChild(etaValue);
        row.appendChild(etaLine);

        var jobError = document.createElement('div');
        jobError.className = 'enhancia-job-error';
        jobError.setAttribute('role', 'alert');
        jobError.style.display = 'none';
        row.appendChild(jobError);

        var deliveryError = document.createElement('div');
        deliveryError.className = 'enhancia-job-error enhancia-delivery-error';
        deliveryError.dataset.role = 'delivery-error';
        deliveryError.setAttribute('role', 'alert');
        deliveryError.style.display = 'none';
        row.appendChild(deliveryError);

        var stages = document.createElement('div');
        stages.className = 'enhancia-stages';
        stages.dataset.role = 'stages';
        stages.style.display = 'none';
        row.appendChild(stages);

        row._enhancia = {
            title: title,
            priorityBadge: priorityBadge,
            subtitle: subtitle,
            actions: actions,
            pauseButton: pauseButton,
            resumeButton: resumeButton,
            cancelButton: cancelButton,
            keepButton: keepButton,
            overall: overall,
            overallBar: overallBar,
            etaLine: etaLine,
            etaValue: etaValue,
            jobError: jobError,
            deliveryError: deliveryError,
            stages: stages
        };
        return row;
    }

    function updateJobRow(row, job, targetCount, isLast) {
        var refs = row._enhancia;
        row.dataset.status = job.status || '';
        row.dataset.last = isLast ? 'true' : 'false';
        refs.title.textContent = jobTitle(job, targetCount);
        refs.title.title = job.error || '';
        refs.priorityBadge.style.display = job.queue === 'priority' ? '' : 'none';
        refs.subtitle.textContent = jobSubtitle(job, targetCount);

        var showActions = !isLast && Boolean(job.can_cancel || job.can_pause || job.can_resume);
        refs.actions.style.display = showActions ? '' : 'none';
        if (showActions) {
            var busy = jobAction !== null;
            var confirming = confirmingCancelJobId === job.id;
            var pausing = jobAction !== null && jobAction.jobId === job.id && jobAction.type === 'pause';
            var resuming = jobAction !== null && jobAction.jobId === job.id && jobAction.type === 'resume';
            var cancelling = jobAction !== null && jobAction.jobId === job.id && jobAction.type === 'cancel';
            var jobIdentity = job.label || job.pipeline_name || 'job';
            refs.pauseButton.style.display = job.can_pause ? '' : 'none';
            if (job.can_pause) {
                refs.pauseButton.textContent = pausing ? 'Pausing…' : 'Pause';
                refs.pauseButton.disabled = busy;
                refs.pauseButton.setAttribute('aria-label', 'Pause job for ' + jobIdentity);
            }
            refs.resumeButton.style.display = job.can_resume ? '' : 'none';
            if (job.can_resume) {
                refs.resumeButton.textContent = resuming ? 'Resuming…' : 'Resume';
                refs.resumeButton.disabled = busy;
                refs.resumeButton.setAttribute('aria-label', 'Resume job for ' + jobIdentity);
            }
            refs.cancelButton.style.display = job.can_cancel ? '' : 'none';
            refs.cancelButton.dataset.confirm = confirming ? 'true' : 'false';
            refs.cancelButton.textContent = cancelling ? 'Cancelling…' : (confirming ? 'Confirm cancel' : 'Cancel job');
            refs.cancelButton.disabled = busy;
            refs.cancelButton.setAttribute(
                'aria-label',
                (confirming ? 'Confirm cancel job for ' : 'Cancel job for ') + jobIdentity
            );
            refs.keepButton.style.display = confirming && !cancelling ? '' : 'none';
            refs.keepButton.disabled = busy;
            refs.keepButton.setAttribute('aria-label', 'Keep job running for ' + jobIdentity);
        } else {
            refs.cancelButton.dataset.confirm = 'false';
        }

        var showProgress = !isLast && job.status !== 'queued';
        refs.overall.style.display = showProgress ? '' : 'none';
        refs.etaLine.style.display = showProgress ? '' : 'none';
        if (showProgress) {
            var overallPercent = Math.max(0, Math.min(100, Number(job.percent) || 0));
            refs.overall.setAttribute('aria-valuenow', String(Math.round(overallPercent)));
            refs.overallBar.style.width = overallPercent + '%';
            if (job.status === 'running') {
                if (job.eta_seconds !== null && job.eta_seconds !== undefined) {
                    var valueParts = ['Remaining ~' + formatDuration(job.eta_seconds)];
                    var finishTime = formatClockTime(job.eta_at);
                    if (finishTime) {
                        valueParts.push('Finishes ~' + finishTime);
                    }
                    refs.etaValue.textContent = valueParts.join(' · ');
                } else {
                    refs.etaValue.textContent = 'Estimating ETA…';
                }
            } else if (job.status === 'downloading') {
                refs.etaValue.textContent = 'Downloading source…';
            } else {
                refs.etaValue.textContent = jobStatusLabel(job);
            }
        }

        var hasStageError = (job.stages || []).some(function (stage) {
            return Boolean(stage.error);
        });
        var showJobError = Boolean(job.error && !hasStageError);
        refs.jobError.style.display = showJobError ? '' : 'none';
        refs.jobError.textContent = showJobError ? job.error : '';
        var deliveryError = job.status === 'completed' && deliveryStateFor(job) === 'failed'
            ? (job.jellyfin_delivery_error || '')
            : '';
        refs.deliveryError.style.display = deliveryError ? '' : 'none';
        refs.deliveryError.textContent = deliveryError;

        updateStageRows(refs.stages, job, isLast);
    }

    function renderJobs(container, activeJobs, lastJob, targetCount) {
        var desired = [];
        if (activeJobs.length > 0) {
            activeJobs.forEach(function (job) {
                desired.push({ job: job, isLast: false });
            });
        } else if (lastJob) {
            desired.push({ job: lastJob, isLast: true });
        }
        var existing = {};
        for (var i = 0; i < container.children.length; i += 1) {
            var child = container.children[i];
            if (child.dataset && child.dataset.jobId) {
                existing[child.dataset.jobId] = child;
            }
        }
        var rows = [];
        var keepIds = {};
        desired.forEach(function (entry) {
            var jobId = entry.job.id || '';
            var row = existing[jobId];
            if (!row) {
                row = createJobRow(jobId);
            }
            updateJobRow(row, entry.job, targetCount, entry.isLast);
            keepIds[jobId] = true;
            rows.push(row);
        });
        for (var j = container.children.length - 1; j >= 0; j -= 1) {
            var existingChild = container.children[j];
            var existingId = existingChild.dataset ? existingChild.dataset.jobId : '';
            if (!existingId || !keepIds[existingId]) {
                container.removeChild(existingChild);
            }
        }
        rows.forEach(function (row, index) {
            var currentAtIndex = container.children[index];
            if (currentAtIndex !== row) {
                container.insertBefore(row, currentAtIndex || null);
            }
        });
    }

    function updatePanel() {
        if (!panel || !context) {
            return;
        }
        ensureStyle();
        panel.classList.toggle('enhancia-theme-dark', isDarkUi());
        var refs = panel._enhancia;
        var currentSection = refs.currentSection;
        var currentTitle = refs.currentTitle;
        var addSection = refs.addSection;
        var addTitle = refs.addTitle;
        var controls = refs.controls;
        var badge = refs.badge;
        var sourceField = refs.sourceField;
        var sourceSelect = refs.sourceSelect;
        var pipelineSelect = refs.pipelineSelect;
        var priorityCheckbox = refs.priorityCheckbox;
        var button = refs.addButton;
        var meta = refs.meta;
        var jobs = refs.jobs;
        var retryButton = refs.retryButton;
        var messageElement = refs.message;

        var item = context.item || {};
        if (context.error) {
            currentSection.style.display = 'none';
            clearElement(jobs);
            addSection.style.display = '';
            controls.style.display = 'none';
            addTitle.textContent = 'Enhancia queue unavailable';
            badge.textContent = 'Unavailable';
            badge.className = 'enhancia-badge enhancia-badge-error';
            meta.textContent = '';
            retryButton.style.display = '';
            retryButton.disabled = retryRequest !== null;
            retryButton.textContent = retryRequest !== null ? 'Retrying…' : 'Retry';
            messageElement.className = 'enhancia-message enhancia-message-error';
            messageElement.setAttribute('role', 'alert');
            messageElement.setAttribute('aria-live', 'assertive');
            messageElement.textContent = context.error;
            updateDetailButton();
            return;
        }
        retryButton.style.display = 'none';
        retryButton.disabled = retryRequest !== null;
        retryButton.textContent = retryRequest !== null ? 'Retrying…' : 'Retry';

        var pipelines = context.pipelines || [];
        var activeJobs = context.active_jobs || [];
        var lastJob = context.last_job || null;
        var targetCount = item.target_count || 0;
        var availableCount = typeof item.available_count === 'number' ? item.available_count : targetCount;

        if (confirmingCancelJobId && !activeJobs.some(function (job) { return job.id === confirmingCancelJobId; })) {
            confirmingCancelJobId = null;
        }

        var sources = Array.isArray(item.sources) ? item.sources : [];
        var sourceKey = sources.map(function (source) {
            return [source.id, source.filename || '', source.name || '', source.mkv ? '1' : '0'].join(':');
        }).join('|');
        if (sourceSelect.dataset.optionKey !== sourceKey) {
            clearElement(sourceSelect);
            sources.forEach(function (source) {
                var option = document.createElement('option');
                option.value = source.id;
                var sourceText = source.name || source.filename || source.id;
                if (!source.mkv) {
                    sourceText += ' (not MKV)';
                }
                option.textContent = sourceText;
                option.disabled = !source.mkv;
                if (source.filename) {
                    option.title = source.filename;
                }
                sourceSelect.appendChild(option);
            });
            sourceSelect.dataset.optionKey = sourceKey;
        }
        var selectedSourceExists = sources.some(function (source) {
            return source.id === selectedSourceId && source.mkv;
        });
        if (!selectedSourceExists) {
            var preferredSource = sources.filter(function (source) {
                return source.mkv && source.default;
            })[0] || sources.filter(function (source) {
                return source.mkv;
            })[0];
            selectedSourceId = preferredSource ? preferredSource.id : '';
        }
        if (selectedSourceId) {
            sourceSelect.value = selectedSourceId;
        }
        sourceField.style.display = sources.length > 1 ? '' : 'none';

        var optionKey = pipelines.map(function (pipeline) { return pipeline.id; }).join('|');
        if (pipelineSelect.dataset.optionKey !== optionKey) {
            clearElement(pipelineSelect);
            pipelines.forEach(function (pipeline) {
                var option = document.createElement('option');
                option.value = pipeline.id;
                option.textContent = pipeline.display_name || pipeline.technical_name || pipeline.slug || pipeline.id;
                if (pipeline.display_name && pipeline.technical_name && pipeline.display_name !== pipeline.technical_name) {
                    option.title = pipeline.technical_name;
                }
                pipelineSelect.appendChild(option);
            });
            pipelineSelect.dataset.optionKey = optionKey;
        }
        var pipelineExists = pipelines.some(function (pipeline) { return pipeline.id === selectedPipelineId; });
        if (pipelineExists) {
            pipelineSelect.value = selectedPipelineId;
        } else if (pipelines.length && !pipelines.some(function (pipeline) { return pipeline.id === pipelineSelect.value; })) {
            pipelineSelect.value = pipelines[0].id;
        }
        selectedPipelineId = pipelineSelect.value || '';
        priorityCheckbox.checked = selectedPriority === 'priority';

        var activeTargets = {};
        activeJobs.forEach(function (job) {
            if (job.jellyfin_item_id) {
                activeTargets[job.jellyfin_item_id] = true;
            }
        });
        var activeTargetCount = Object.keys(activeTargets).length;

        var statusText = 'Not queued';
        var statusClass = 'enhancia-badge-idle';
        if (!item.queueable) {
            statusText = item.mkv === false ? 'MKV only' : 'Not supported';
            statusClass = 'enhancia-badge-warning';
        } else if (activeJobs.length > 0) {
            statusText = targetCount > 1
                ? 'Processing ' + activeTargetCount + ' of ' + targetCount
                : 'Processing';
            statusClass = 'enhancia-badge-active';
        } else if (lastJob) {
            statusText = jobStatusLabel(lastJob);
            statusClass = badgeClassForJob(lastJob);
        }
        badge.textContent = statusText;
        badge.className = 'enhancia-badge ' + statusClass;

        if (activeJobs.length > 0) {
            currentTitle.textContent = 'Processing now';
            currentSection.style.display = '';
            renderJobs(jobs, activeJobs, lastJob, targetCount);
        } else if (lastJob) {
            currentTitle.textContent = 'Last job';
            currentSection.style.display = '';
            renderJobs(jobs, [], lastJob, targetCount);
        } else {
            currentSection.style.display = 'none';
            clearElement(jobs);
        }

        var noPipelines = pipelines.length === 0;
        if (!item.queueable) {
            addSection.style.display = '';
            controls.style.display = 'none';
            addTitle.textContent = 'Cannot queue this item';
            meta.textContent = item.reason || '';
        } else {
            var allQueued = availableCount === 0 && (activeJobs.length > 0 || targetCount > 0);
            if (allQueued) {
                addSection.style.display = 'none';
                controls.style.display = 'none';
                meta.textContent = '';
            } else {
                addSection.style.display = '';
                controls.style.display = '';
                addTitle.textContent = activeJobs.length > 0 ? 'Add another job' : 'Add to queue';
                if (noPipelines) {
                    meta.textContent = 'No pipelines configured in Enhancia. Add one in Enhancia Setup → Pipelines.';
                } else if (targetCount > 1) {
                    var metaParts = [targetCount + ' MKV episode' + (targetCount === 1 ? '' : 's')];
                    if (item.skipped_count > 0) {
                        metaParts.push(
                            item.skipped_count + ' non-MKV episode'
                            + (item.skipped_count === 1 ? '' : 's') + ' skipped'
                        );
                    }
                    if (activeJobs.length > 0 && availableCount < targetCount) {
                        metaParts.push(
                            (targetCount - availableCount) + ' of ' + targetCount
                            + ' episodes already queued'
                        );
                    }
                    meta.textContent = metaParts.join(' · ');
                } else {
                    meta.textContent = '';
                }
            }
        }

        var canAdd = !submitting
            && !context.error
            && item.queueable
            && availableCount > 0
            && !noPipelines;
        button.disabled = !canAdd;
        if (submitting) {
            button.textContent = 'Adding…';
        } else if (targetCount > 1) {
            if (availableCount === 0) {
                button.textContent = 'All episodes queued';
            } else if (availableCount < targetCount) {
                button.textContent = 'Add ' + availableCount + ' remaining episode'
                    + (availableCount === 1 ? '' : 's') + ' to the queue';
            } else {
                button.textContent = 'Add ' + availableCount + ' episode'
                    + (availableCount === 1 ? '' : 's') + ' to the queue';
            }
        } else if (availableCount === 0) {
            button.textContent = activeJobs.length > 0 ? 'Already in queue' : 'Unavailable';
        } else {
            button.textContent = 'Add to queue';
        }
        sourceSelect.disabled = !canAdd;
        pipelineSelect.disabled = !canAdd;
        priorityCheckbox.disabled = !canAdd;

        var shownMessage = message;
        var shownKind = messageKind;
        if (!shownMessage && refreshError) {
            shownMessage = refreshError;
            shownKind = 'error';
        }
        var shownError = Boolean(shownMessage) && shownKind === 'error';
        messageElement.className = 'enhancia-message' + (shownMessage ? ' enhancia-message-' + shownKind : '');
        messageElement.setAttribute('role', shownError ? 'alert' : 'status');
        messageElement.setAttribute('aria-live', shownError ? 'assertive' : 'polite');
        messageElement.textContent = shownMessage;
        updateDetailButton();
    }

    function ensurePanel() {
        if (!panelOpen || !context || !context.item) {
            if (!panelOpen) {
                removePanel();
            }
            return;
        }
        if (!context.error && !supportedTypes[context.item.type]) {
            removePanel();
            return;
        }
        var host = findMountHost();
        if (!host) {
            return;
        }
        if (panel && panel.isConnected && panel.parentNode === host) {
            return;
        }
        if (!panel) {
            panel = buildPanel();
        }
        panel.dataset.itemId = context.item.id || '';
        host.insertBefore(panel, host.firstChild);
        updatePanel();
    }

    function fetchContext(itemId, isPoll, preserveActionError) {
        var sequence = isPoll ? loadSequence : ++loadSequence;
        lastPollAt = Date.now();
        return request('Queue/' + encodeURIComponent(itemId)).then(function (data) {
            if (routeItemId !== itemId || sequence !== loadSequence) {
                return false;
            }
            var hadRefreshError = Boolean(refreshError);
            refreshError = '';
            if (!preserveActionError) {
                message = '';
                messageKind = '';
            }
            context = data;
            if (!data || !data.item || !supportedTypes[data.item.type]) {
                removePanel();
                removeDetailButton();
                return true;
            }
            updateDetailButton();
            if (panelOpen) {
                ensurePanel();
                updatePanel();
            } else if (hadRefreshError) {
                removePanel();
            }
            return true;
        }).catch(function (error) {
            if (routeItemId !== itemId || sequence !== loadSequence) {
                return false;
            }
            if (!context || !context.item || context.item.id !== itemId) {
                context = {
                    error: (error && error.message) || 'Could not load Enhancia status.',
                    item: { id: itemId, type: 'Unknown' },
                    pipelines: [],
                    active_jobs: [],
                    last_job: null
                };
                updateDetailButton();
                if (panelOpen) {
                    ensurePanel();
                    updatePanel();
                } else {
                    removePanel();
                }
            } else {
                var errorMessage = (error && error.message) || 'Could not refresh Enhancia status.';
                if (refreshError !== errorMessage) {
                    refreshError = errorMessage;
                    if (panelOpen) {
                        ensurePanel();
                        updatePanel();
                    } else {
                        updateDetailButton();
                    }
                }
            }
            return false;
        });
    }

    function startItem(itemId) {
        routeItemId = itemId;
        context = null;
        loadSequence += 1;
        panelOpen = false;
        submitting = false;
        addToken = null;
        jobAction = null;
        confirmingCancelJobId = null;
        retryRequest = null;
        pollInFlight = false;
        lastPollAt = 0;
        selectedSourceId = '';
        selectedPipelineId = '';
        selectedPriority = 'normal';
        message = '';
        messageKind = '';
        refreshError = '';
        removePanel();
        removeDetailButton();
        if (!itemId) {
            return;
        }
        fetchContext(itemId, false);
    }

    function syncRoute() {
        var itemId = getRouteItemId();
        if (itemId !== routeItemId) {
            startItem(itemId);
            return;
        }
        if (!itemId) {
            if (panel || document.querySelector('.enhancia-detail-button')) {
                removePanel();
                removeDetailButton();
            }
            return;
        }
        if (context && (context.error || (context.item && supportedTypes[context.item.type]))) {
            updateDetailButton();
            if (panelOpen) {
                if (!panel || !panel.isConnected) {
                    ensurePanel();
                }
            } else if (panel) {
                removePanel();
            }
        }
    }

    function handleAdd() {
        if (!context || !context.item || submitting || !panel) {
            return;
        }
        var refs = panel._enhancia;
        var sourceSelect = refs.sourceSelect;
        var pipelineSelect = refs.pipelineSelect;
        var priorityCheckbox = refs.priorityCheckbox;
        if (!pipelineSelect || !priorityCheckbox || !pipelineSelect.value) {
            return;
        }
        var itemId = context.item.id;
        var pipelineId = pipelineSelect.value;
        var queue = priorityCheckbox.checked ? 'priority' : 'normal';
        var payload = { pipeline_id: pipelineId, queue: queue };
        if (sourceSelect && sourceSelect.value) {
            payload.source_id = sourceSelect.value;
        }
        var token = { itemId: itemId };
        addToken = token;
        submitting = true;
        message = '';
        messageKind = '';
        refreshError = '';
        updatePanel();
        request('Queue/' + encodeURIComponent(itemId), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        }).then(function (result) {
            if (addToken !== token || routeItemId !== itemId) {
                return undefined;
            }
            message = '';
            messageKind = '';
            return fetchContext(itemId, true);
        }).catch(function (error) {
            if (addToken !== token || routeItemId !== itemId) {
                return undefined;
            }
            message = (error && error.message) || 'Could not add to the queue.';
            messageKind = 'error';
            return fetchContext(itemId, true, true);
        }).then(function () {
            if (addToken !== token) {
                return;
            }
            addToken = null;
            submitting = false;
            if (routeItemId === itemId && context && context.item && supportedTypes[context.item.type]) {
                updateDetailButton();
                if (panelOpen) {
                    ensurePanel();
                    updatePanel();
                }
            } else if (routeItemId === itemId && panelOpen && panel) {
                updatePanel();
            }
        });
    }

    function runJobAction(jobId, action) {
        if (!context || !context.item || !jobId || jobAction) {
            return;
        }
        var itemId = context.item.id;
        var token = { itemId: itemId, jobId: jobId, type: action };
        jobAction = token;
        confirmingCancelJobId = null;
        message = '';
        messageKind = '';
        refreshError = '';
        if (panelOpen) {
            updatePanel();
        } else {
            updateDetailButton();
        }
        request('Queue/Jobs/' + encodeURIComponent(jobId) + '/' + action, {
            method: 'POST'
        }).then(function () {
            if (jobAction !== token || routeItemId !== itemId) {
                return undefined;
            }
            message = '';
            messageKind = '';
            return fetchContext(itemId, true);
        }).catch(function (error) {
            if (jobAction !== token || routeItemId !== itemId) {
                return undefined;
            }
            var fallback = action === 'cancel'
                ? 'Could not cancel job.'
                : (action === 'pause' ? 'Could not pause job.' : 'Could not resume job.');
            message = (error && error.message) || fallback;
            messageKind = 'error';
            return fetchContext(itemId, true, true);
        }).then(function () {
            if (jobAction !== token) {
                return;
            }
            jobAction = null;
            if (routeItemId === itemId && context && context.item && (context.error || supportedTypes[context.item.type])) {
                updateDetailButton();
                if (panelOpen) {
                    ensurePanel();
                    updatePanel();
                }
            }
        });
    }

    function cancelJob(jobId) {
        runJobAction(jobId, 'cancel');
    }

    function pauseJob(jobId) {
        runJobAction(jobId, 'pause');
    }

    function resumeJob(jobId) {
        runJobAction(jobId, 'resume');
    }

    var scheduledSync = false;
    function scheduleSync() {
        if (scheduledSync) {
            return;
        }
        scheduledSync = true;
        window.requestAnimationFrame(function () {
            scheduledSync = false;
            syncRoute();
        });
    }

    function mutationRelevant(mutations) {
        for (var i = 0; i < mutations.length; i += 1) {
            var mutation = mutations[i];
            var target = mutation.target && mutation.target.nodeType === 1
                ? mutation.target
                : (mutation.target ? mutation.target.parentElement : null);
            if (target && target.closest && (
                target.closest('.mainDetailButtons')
                || target.closest('#itemDetailPage')
                || target.closest('.detailPagePrimaryContent')
            )) {
                return true;
            }
            var lists = [mutation.addedNodes, mutation.removedNodes];
            for (var listIndex = 0; listIndex < lists.length; listIndex += 1) {
                var nodes = lists[listIndex];
                if (!nodes) {
                    continue;
                }
                for (var j = 0; j < nodes.length; j += 1) {
                    var node = nodes[j];
                    if (node.nodeType !== 1) {
                        continue;
                    }
                    if (node.matches && node.matches('#itemDetailPage, .mainDetailButtons, .enhancia-detail-button')) {
                        return true;
                    }
                    if (node.querySelector && node.querySelector('#itemDetailPage, .mainDetailButtons')) {
                        return true;
                    }
                }
            }
        }
        return false;
    }

    function startObserver() {
        if (!document.body) {
            return;
        }
        var observer = new MutationObserver(function (mutations) {
            if (mutationRelevant(mutations)) {
                scheduleSync();
            }
        });
        observer.observe(document.body, { childList: true, subtree: true });
    }

    function hasActiveWork() {
        if (!context) {
            return false;
        }
        if (context.error) {
            return true;
        }
        if (context.active_jobs && context.active_jobs.length > 0) {
            return true;
        }
        var lastJob = context.last_job;
        if (lastJob && lastJob.status === 'completed') {
            var deliveryState = deliveryStateFor(lastJob);
            return ['scheduled', 'pending', 'uploading'].indexOf(deliveryState) !== -1;
        }
        return false;
    }

    function pollTick() {
        syncRoute();
        if (pollInFlight || submitting || jobAction !== null || document.hidden || !routeItemId) {
            return;
        }
        if (!context || (!context.error && !(context.item && supportedTypes[context.item.type]))) {
            return;
        }
        var interval = hasActiveWork() || refreshError || messageKind === 'error' ? 3000 : 12000;
        if (Date.now() - lastPollAt < interval) {
            return;
        }
        var itemId = routeItemId;
        pollInFlight = true;
        fetchContext(itemId, true).then(function () {
            pollInFlight = false;
        }, function () {
            pollInFlight = false;
        });
    }

    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && panelOpen) {
            event.preventDefault();
            closePanel(true);
        }
    });
    window.addEventListener('hashchange', syncRoute);
    window.addEventListener('popstate', syncRoute);
    window.addEventListener('load', syncRoute);
    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) {
            lastPollAt = 0;
            pollTick();
        }
    });
    if (document.body) {
        startObserver();
        syncRoute();
    } else {
        window.addEventListener('DOMContentLoaded', function () {
            startObserver();
            syncRoute();
        });
    }

    window.setInterval(pollTick, 1000);
})();
