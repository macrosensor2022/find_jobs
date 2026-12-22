const API_BASE = '/api';

const state = {
    currentView: 'today',
    jobs: [],
    stats: {},
    briefing: null,
    refresh: null,
    sourceConfig: [],
    currentPage: 1,
    totalPages: 1,
    filters: {
        source: '',
        location: '',
        status: '',
        dateFilter: '',
        search: '',
        // Fresh-first by default (§13): the Jobs page must not open on the
        // same weeks-old listings every time.
        sortBy: 'fresh_first',
        targetStatesOnly: false,
        realisticOnly: true,
        sponsorshipStatus: '',
        roleTier: '',
        minMatch: '',
        applyVerified: false,
    }
};

document.addEventListener('DOMContentLoaded', () => {
    initNavigation();
    initModals();
    initFilters();
    initScraper();
    initProfile();
    initToday();
    initApplications();
    initCompanies();
    loadSourceConfig();
    loadSidebarProfile();
    loadToday();
});

// The sidebar identity comes from /api/profile — the same record the Profile
// page edits — so there is one authoritative profile rather than a copy baked
// into index.html.
async function loadSidebarProfile() {
    try {
        renderSidebarProfile(await fetchAPI('/profile'));
    } catch (err) {
        console.warn('Could not load profile for the sidebar', err);
    }
}

function renderSidebarProfile(profile) {
    if (!profile) return;
    const name = (profile.name || '').trim();
    const nameEl = document.getElementById('sidebarProfileName');
    const roleEl = document.getElementById('sidebarProfileRole');
    const avatarEl = document.getElementById('sidebarProfileAvatar');

    if (nameEl) nameEl.textContent = name || 'Set up your profile';

    // Prefer the current education line; fall back to the target role.
    const current = (profile.education || []).find(e => e.is_current)
        || (profile.education || [])[0];
    const role = current && current.degree
        ? `${current.degree}${current.school ? ` @ ${current.school}` : ''}`
        : (profile.target_role || '');
    if (roleEl) roleEl.textContent = role;

    // Initials are drawn locally. This used to be an <img> pointing at
    // github.com, which fetched a third-party image on every page load purely
    // to render an avatar.
    if (avatarEl) {
        const initials = name
            .split(/\s+/).filter(Boolean).slice(0, 2)
            .map(part => part[0].toUpperCase()).join('');
        avatarEl.textContent = initials || '?';
    }

    const ghLink = document.getElementById('profileGithubLink');
    if (ghLink) {
        if (profile.github_url) {
            ghLink.href = profile.github_url;
            ghLink.hidden = false;
        } else {
            ghLink.hidden = true;
        }
    }
}

// Which sources can run, and why the others cannot. Used by empty states and
// the Scraper page so a missing API key is never silently reported as "0 jobs".
async function loadSourceConfig() {
    try {
        const metrics = await fetchAPI('/sources/metrics');
        state.sourceConfig = metrics.configuration || [];
        renderSourceConfigNotice();
    } catch (err) {
        // Non-fatal: the rest of the dashboard still works without it.
        console.warn('Could not load source configuration', err);
    }
}

function renderSourceConfigNotice() {
    // Un-check and lock the sources that cannot run, so the Scraper form never
    // offers a choice the pipeline will silently skip.
    (state.sourceConfig || []).forEach(s => {
        const box = document.querySelector(`input[name="source"][value="${s.source}"]`);
        if (!box) return;
        box.disabled = !s.enabled;
        if (!s.enabled) {
            box.checked = false;
            const label = box.closest('.checkbox-label');
            if (label) {
                label.classList.add('is-disabled');
                label.title = s.reason || 'This source is switched off';
            }
        }
    });

    const host = document.getElementById('sourceConfigNotice');
    if (!host) return;
    const disabled = (state.sourceConfig || []).filter(s => !s.enabled);
    if (!disabled.length) {
        host.innerHTML = '';
        return;
    }
    host.innerHTML = `
        <div class="notice notice-info">
            <i class="fas fa-circle-info"></i>
            <div>
                <strong>${disabled.length} source${disabled.length > 1 ? 's are' : ' is'} not running.</strong>
                <ul class="notice-list">
                    ${disabled.map(s => `<li><strong>${escapeHtml(s.label || s.source)}</strong> —
                        ${escapeHtml(s.reason || 'disabled')}${
                            s.signup_url
                                ? ` (<a href="${escapeAttr(s.signup_url)}" target="_blank" rel="noopener">free key</a>)`
                                : ''}</li>`).join('')}
                </ul>
                <span class="muted-note">Add the missing keys to your <code>.env</code> and restart.</span>
            </div>
        </div>`;
}

function initNavigation() {
    const navItems = document.querySelectorAll('.nav-item');
    const menuToggle = document.getElementById('menuToggle');
    const sidebar = document.querySelector('.sidebar');
    
    navItems.forEach(item => {
        item.addEventListener('click', (e) => {
            e.preventDefault();
            const view = item.dataset.view;
            switchView(view);
            
            navItems.forEach(i => i.classList.remove('active'));
            item.classList.add('active');
            
            if (window.innerWidth < 992) {
                sidebar.classList.remove('open');
            }
        });
    });
    
    menuToggle.addEventListener('click', () => {
        sidebar.classList.toggle('open');
    });
    
    document.querySelectorAll('.view-all').forEach(link => {
        link.addEventListener('click', (e) => {
            e.preventDefault();
            const view = link.dataset.view;
            switchView(view);
            document.querySelector(`.nav-item[data-view="${view}"]`).click();
        });
    });
    
    document.getElementById('refreshJobs').addEventListener('click', () => {
        loadCurrentView();
    });
    
    document.getElementById('globalSearch').addEventListener('input', debounce((e) => {
        state.filters.search = (e.target.value || '').trim();
        if (state.currentView === 'jobs') {
            loadJobs();
        }
    }, 300));
}

// Links inside empty states / notices can jump to another view.
document.addEventListener('click', (event) => {
    const target = event.target.closest('[data-goto-view]');
    if (!target) return;
    event.preventDefault();
    const view = target.dataset.gotoView;
    const navItem = document.querySelector(`.nav-item[data-view="${view}"]`);
    if (navItem) navItem.click(); else switchView(view);
});

function switchView(view) {
    state.currentView = view;
    
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    document.getElementById(`${view}View`).classList.add('active');
    
    document.getElementById('pageTitle').textContent = getViewTitle(view);
    
    loadCurrentView();
}

function getViewTitle(view) {
    const titles = {
        today: 'Today',
        dashboard: 'Overview',
        jobs: 'All Jobs',
        favorites: 'Favorites',
        applications: 'Applications',
        companies: 'Companies',
        insights: 'Insights',
        applied: 'Application Tracker',
        scraper: 'Job Search',
        profile: 'Profile'
    };
    return titles[view] || 'Today';
}

function loadCurrentView() {
    switch (state.currentView) {
        case 'today':
            loadToday();
            break;
        case 'dashboard':
            loadDashboard();
            break;
        case 'jobs':
            loadJobs();
            break;
        case 'favorites':
            loadFavorites();
            break;
        case 'applications':
            loadApplications();
            break;
        case 'companies':
            loadCompanies();
            break;
        case 'insights':
            loadInsights();
            break;
        case 'applied':
            loadApplied();
            break;
        case 'profile':
            loadProfile();
            break;
        case 'scraper':
            loadScraperStatus();
            break;
    }
}

// The Scraper page is an operations view: it must say what the last run did,
// whether one is running now, and when the scheduler fires next.
async function loadScraperStatus() {
    const panel = document.getElementById('lastScrapePanel');
    if (!panel) return;
    try {
        const [status, schedule, runs] = await Promise.all([
            fetchAPI('/scrape/status'),
            fetchAPI('/schedule'),
            fetchAPI('/search-runs?limit=1'),
        ]);
        loadSourceConfig();
        renderScraperStatus(panel, status, schedule, (runs.runs || [])[0]);
    } catch (err) {
        panel.innerHTML = `<div class="muted-note">Could not load scraper status: ${
            escapeHtml(err.message || 'unknown error')}</div>`;
    }
}

function renderScraperStatus(panel, status, schedule, lastRun) {
    const sch = schedule.status || {};
    const running = status.status === 'running';

    const scheduleLine = !sch.running
        ? '<span class="pill pill-muted">Scheduler off</span>'
        : `<span class="pill pill-ok">Scheduler on</span>
           ${sch.next_run_at ? `next run ${formatDate(sch.next_run_at)}` : ''}`;

    const lastLine = lastRun
        ? `${formatDate(lastRun.completed_at || lastRun.started_at)} (${escapeHtml(lastRun.trigger || 'manual')})
           — ${lastRun.jobs_discovered ?? 0} discovered,
           <strong>${lastRun.jobs_accepted ?? 0} new</strong>,
           ${lastRun.duplicates ?? 0} duplicates,
           ${lastRun.jobs_rejected ?? 0} rejected,
           ${lastRun.jobs_stale ?? 0} too old${
             lastRun.duration_seconds != null
               ? `, took ${Math.round(lastRun.duration_seconds)}s` : ''}${
             lastRun.error_count
               ? ` — <span class="pill pill-risk">${lastRun.error_count} error(s)</span>` : ''}`
        : 'No search has been recorded yet.';

    panel.innerHTML = `
        <div class="scrape-status-row">
            <div>
                <span class="scrape-status-label">Last scrape</span>
                <div>${lastLine}</div>
            </div>
            <div class="scrape-status-side">
                ${running
                    ? `<span class="pill pill-info">
                         <i class="fas fa-spinner fa-spin"></i>
                         Scrape running (${escapeHtml(status.trigger || 'manual')})</span>
                       <div class="muted-note">${escapeHtml(status.message || '')}</div>`
                    : scheduleLine}
                ${sch.last_run_error
                    ? `<div class="muted-note">Last failure: ${escapeHtml(sch.last_run_error)}</div>`
                    : ''}
            </div>
        </div>`;
}

// =============================================================================
// Today — the morning briefing
// =============================================================================

function initToday() {
    const limitSelect = document.getElementById('todayLimit');
    const realisticToggle = document.getElementById('todayRealisticOnly');
    const runNow = document.getElementById('runSearchNowBtn');
    const verifyTop = document.getElementById('verifyTopBtn');

    if (limitSelect) limitSelect.addEventListener('change', loadToday);
    if (realisticToggle) realisticToggle.addEventListener('change', loadToday);

    if (runNow) {
        runNow.addEventListener('click', async () => {
            runNow.disabled = true;
            runNow.innerHTML = '<i class="fas fa-spinner fa-spin"></i><span>Searching…</span>';
            try {
                await startScrapeRun();
                pollScrapeUntilDone(() => {
                    runNow.disabled = false;
                    runNow.innerHTML = '<i class="fas fa-bolt"></i><span>Run search now</span>';
                    // loadToday() reloads the banner too, so the "last
                    // refresh" line can never disagree with the run that just
                    // finished.
                    loadToday();
                });
            } catch (err) {
                showToast(err.message || 'Could not start the search', 'error');
                runNow.disabled = false;
                runNow.innerHTML = '<i class="fas fa-bolt"></i><span>Run search now</span>';
            }
        });
    }

    if (verifyTop) {
        verifyTop.addEventListener('click', async () => {
            verifyTop.disabled = true;
            verifyTop.innerHTML = '<i class="fas fa-spinner fa-spin"></i><span>Checking…</span>';
            try {
                const res = await fetchAPI('/jobs/verify-top', {
                    method: 'POST',
                    body: JSON.stringify({ limit: 15 }),
                });
                const dead = res.dead || 0;
                const verified = res.verified || 0;
                showToast(
                    dead
                        ? `${dead} link(s) dead; ${verified} verified`
                        : `${verified} apply link(s) verified`,
                    dead ? 'error' : 'success',
                );
                loadToday();
            } catch (err) {
                showToast(err.message || 'Verification failed', 'error');
            }
            verifyTop.disabled = false;
            verifyTop.innerHTML = '<i class="fas fa-link"></i><span>Verify links</span>';
        });
    }
}

// ---------------------------------------------------------------------------
// Actionable shortlist — up to ten screened matches (/api/shortlist)
// ---------------------------------------------------------------------------
// Served from the stored pool, so it renders at once with the time of the
// last completed refresh. While a refresh runs, batches are stored as each
// source / employer board finishes, and the panel is re-read when the
// running count of new jobs moves.

const SHORTLIST_ACTION_TONE = {
    'Apply now': 'pill-ok',
    'Confirm with recruiter': 'pill-warn',
    'Review experience': 'pill-warn',
    'Stretch': 'pill-info',
};
const EXPERIENCE_TONE = {
    eligible: 'sl-ok', exception: 'sl-unknown', review: 'sl-unknown',
    excluded: 'sl-bad', unverified: 'sl-unknown',
};
// A destination in one of these states must never get an employer button.
const LINK_BAD_STATES = new Set(['closed', 'mismatch', 'generic_redirect', 'job_board']);
const SHORTLIST_AUTH_LABEL = {
    initial_opt: 'Initial OPT',
    stem_opt: 'STEM OPT',
    future_sponsorship: 'Sponsorship after OPT',
};

async function loadShortlist() {
    const panel = document.getElementById('shortlistPanel');
    if (!panel) return;
    try {
        const data = await fetchAPI('/shortlist');
        state.shortlist = data;
        renderShortlist(panel, data);
        watchLinkChecks(data);
    } catch (err) {
        panel.innerHTML = `<p class="muted-note">Could not load the shortlist: ${escapeHtml(err.message || 'unknown error')}</p>`;
    }
}

// The shortlist renders from stored results at once; the server checks the
// employer links its cards need in the background (services/apply_link).
// While that runs, poll its progress and re-read the shortlist when it ends.
let shortlistLinkPoll = null;
function watchLinkChecks(data) {
    const checks = (data && data.link_checks) || {};
    if (!checks.running || shortlistLinkPoll) return;
    shortlistLinkPoll = setInterval(async () => {
        try {
            const status = await fetchAPI('/shortlist/link-checks');
            if (status.running) return;
            clearInterval(shortlistLinkPoll);
            shortlistLinkPoll = null;
            await loadShortlist();
        } catch (err) {
            clearInterval(shortlistLinkPoll);
            shortlistLinkPoll = null;
        }
    }, 3000);
}

function shortlistAuth(auth) {
    return Object.keys(SHORTLIST_AUTH_LABEL).map((key) => {
        const item = auth[key] || {};
        const quote = item.evidence
            ? ` <q>${escapeHtml(item.evidence)}</q>${item.source ? ` <a href="${escapeAttr(item.source)}" target="_blank" rel="noopener">source</a>` : ''}`
            : '';
        return `<li><strong>${SHORTLIST_AUTH_LABEL[key]}:</strong> ${escapeHtml(item.label || 'Unknown — ask recruiter')}${quote}</li>`;
    }).join('') + (auth.secondary_signals || []).map(
        (s) => `<li class="muted-note">Secondary signal: ${escapeHtml(s)}</li>`).join('');
}

const SHORTLIST_CATEGORY_TONE = {
    confirmed: 'pill-ok',
    likely: 'pill-info',
    early_career: '',
    conflict: 'pill-warn',
};

function quoted(text) {
    return text ? ` <q>${escapeHtml(text)}</q>` : '';
}

/** Graduation, start and June compatibility — each with the posting's words. */
function shortlistTiming(timing) {
    if (!timing) return '';
    const grad = timing.graduation || {};
    const start = timing.start || {};
    const tone = timing.june === 'supported' ? 'sl-ok' : timing.june === 'conflict' ? 'sl-bad' : 'sl-unknown';
    return `
        <li><strong>Cohort:</strong> ${escapeHtml(timing.cohort || 'not named')}${quoted(timing.cohort_evidence && timing.cohort_evidence !== timing.cohort ? timing.cohort_evidence : '')}</li>
        <li><strong>Graduation window:</strong> ${escapeHtml(grad.reason || 'not stated')}${quoted(grad.evidence)}</li>
        <li class="${tone}"><strong>Start:</strong> ${escapeHtml(timing.start_label || 'Start date unknown')}${quoted(start.evidence)}</li>`;
}

function shortlistArrangement(arr) {
    if (!arr) return '';
    const kind = arr.type ? arr.type.charAt(0).toUpperCase() + arr.type.slice(1) : 'Arrangement not stated';
    const notes = (arr.restrictions || []).join(' · ');
    return `<p class="sl-meta"><i class="fas fa-location-dot"></i> ${escapeHtml(kind)}${notes ? ` — ${escapeHtml(notes)}` : ''}${arr.maine_label ? ` · <span class="${arr.maine === 'eligible' ? 'sl-ok' : arr.maine === 'not_eligible' ? 'sl-bad' : 'sl-unknown'}">${escapeHtml(arr.maine_label)}</span>` : ''}</p>
        ${arr.evidence || arr.commute_evidence ? `<p class="sl-quote">${quoted(arr.evidence || arr.commute_evidence)}</p>` : ''}`;
}

function shortlistChanges(changes) {
    if (!changes || !changes.length) return '';
    return `<details class="sl-details sl-changes" open><summary><i class="fas fa-code-compare"></i> Posting changed (${changes.length})</summary><ul>${changes.map((c) => `
        <li>${escapeHtml(formatDate(c.detected_at))}: <strong>${escapeHtml(c.field.replace(/_/g, ' '))}</strong>
        ${c.old_value ? `<q>${escapeHtml(c.old_value)}</q> → ` : ''}<q>${escapeHtml(c.new_value || '(removed)')}</q>
        ${c.conflict ? `<span class="sl-bad"> — conflict: ${escapeHtml(c.conflict)}</span>` : ''}</li>`).join('')}</ul></details>`;
}

/** The employer button, only for a destination verified on the employer's
 *  own record or page (services/apply_link). Opening it never records an
 *  application — "I submitted this" is always the user's own action. */
function applyButton(apply, primary) {
    const a = apply || {};
    if (!a.verified || !a.url) return '';
    const label = a.button_label || 'Open employer posting';
    return `<a class="btn ${primary ? 'btn-primary sl-apply' : 'btn-ghost btn-sm'}" href="${escapeAttr(a.url)}"
               target="_blank" rel="noopener noreferrer" data-apply-link="1"
               title="Opens the employer's ${a.kind === 'application_form' ? 'application form' : 'posting'} in a new tab. It does not mark the job applied.">
            <i class="fas fa-arrow-up-right-from-square"></i> ${escapeHtml(label)}${primary ? '' : ' (review first)'}</a>`;
}

/** Link status and last check, with each check the destination passed. */
function applyStatus(apply) {
    const a = apply || {};
    const when = a.verified && a.verified_at ? `verified ${formatDate(a.verified_at)}`
        : a.checked_at ? `last checked ${formatDate(a.checked_at)}` : 'not checked yet';
    const tone = a.verified ? 'sl-ok' : LINK_BAD_STATES.has(a.status) ? 'sl-bad' : 'sl-unknown';
    const retry = a.retry_pending ? ' · temporary failure — last known status kept, retry queued' : '';
    const checks = Object.entries(a.checks || {}).map(([name, c]) =>
        `<li class="${c.ok ? 'sl-ok' : 'sl-bad'}">${escapeHtml(name.replace(/_/g, ' '))}: ${escapeHtml(c.detail || (c.ok ? 'confirmed' : 'not confirmed'))}</li>`).join('');
    return `<p class="sl-meta sl-link-status"><i class="fas fa-link"></i> <span class="${tone}">${escapeHtml(a.status_label || 'Not checked yet')}</span> · ${escapeHtml(when)}${escapeHtml(retry)}${a.detail && !a.verified ? ` — ${escapeHtml(a.detail)}` : ''}</p>
        ${checks ? `<details class="sl-details"><summary>Link checks</summary><ul>${checks}</ul></details>` : ''}`;
}

function shortlistLink(item, withButton = true) {
    const a = item.apply || {};
    // Only a card on the primary list is "eligible" for the prominent button;
    // a restricted lead, a conflict or an applied job gets the plain link.
    const primary = item.placement === 'primary' && !item.is_applied;
    const parts = [withButton ? applyButton(a, primary) : ''];
    if (!a.verified) {
        parts.push(`<span class="sl-unverified"><i class="fas fa-unlink"></i> ${escapeHtml(
            !a.status || a.status === 'unchecked' ? 'Employer application link unverified — check queued' : a.status_label)}</span>`);
        // An unconfirmed employer URL may still be opened, labelled as such —
        // but never one we found closed, redirected or pointing elsewhere.
        if (a.url && !a.source_listing && !LINK_BAD_STATES.has(a.status)) {
            parts.push(`<a class="btn btn-ghost btn-sm" href="${escapeAttr(a.url)}" target="_blank" rel="noopener noreferrer">Open link (unverified)</a>`);
        }
    }
    const listing = a.source_listing;
    if (listing) {
        parts.push(listing.url
            ? `<a class="btn btn-ghost btn-sm" href="${escapeAttr(listing.url)}" target="_blank" rel="noopener noreferrer">Source listing on ${escapeHtml(listing.host)} — not the employer</a>`
            : `<span class="muted-note">Source listing on ${escapeHtml(listing.host)} is not linked: opening it records an application there.</span>`);
    }
    if (!a.url && !listing) parts.push('<span class="muted-note">No link stored</span>');
    return parts.filter(Boolean).join(' ');
}

/** Required / preferred / alternative / exception, each in the posting's words. */
function shortlistExperience(exp) {
    if (!exp || !exp.status) return '';
    const rows = [];
    const req = exp.required || {};
    if (req.quote) {
        rows.push(`<li><strong>Required:</strong>${quoted(req.quote)}${req.conflicting_quote ? ` <span class="sl-bad">— elsewhere:</span>${quoted(req.conflicting_quote)}` : ''}</li>`);
    }
    if (exp.alternative && exp.alternative !== req.quote) rows.push(`<li><strong>Degree alternative:</strong>${quoted(exp.alternative)}</li>`);
    if (exp.exception) rows.push(`<li><strong>Exception:</strong>${quoted(exp.exception)}</li>`);
    if (exp.preferred && exp.preferred.quote) rows.push(`<li><strong>Preferred (ranking only):</strong>${quoted(exp.preferred.quote)}</li>`);
    (exp.qualifies || []).forEach((q) => rows.push(
        `<li><strong>Counts: ${escapeHtml(q.kind)}</strong>${quoted(q.quote)}${(q.yours || []).length ? ` <span class="muted-note">— yours: ${escapeHtml(q.yours.join('; '))}</span>` : ''}</li>`));
    if (exp.new_grad && !rows.length) rows.push(`<li><strong>New-grad path:</strong>${quoted(exp.new_grad)}</li>`);
    return `<div class="sl-exp"><p class="${EXPERIENCE_TONE[exp.status] || ''}"><strong>${escapeHtml(exp.label)}:</strong> ${escapeHtml(exp.reason || '')}</p>
        ${rows.length ? `<ul>${rows.join('')}</ul>` : ''}</div>`;
}

function shortlistCard(item) {
    const dates = item.dates || {};
    const checked = dates.last_checked ? formatDate(dates.last_checked) : 'never';
    const verified = dates.last_verified ? formatDate(dates.last_verified) : null;
    const badges = [
        item.is_new_find ? '<span class="pill pill-info">New find</span>' : '',
        item.is_saved ? '<span class="pill">Saved</span>' : '',
        item.is_applied ? `<span class="pill">${escapeHtml(item.application_status || 'Applied')}</span>` : '',
        `<span class="pill sl-conf-${escapeAttr(item.confidence)}">${escapeHtml(item.confidence)} confidence</span>`,
    ].join('');
    const reasons = (item.category_reasons || []).filter(Boolean);
    const degree = item.degree_fit || {};
    return `
        <article class="sl-card sl-cat-${escapeAttr(item.category || 'none')}">
            <div class="sl-head">
                ${item.category_label ? `<span class="pill ${SHORTLIST_CATEGORY_TONE[item.category] || ''}">${escapeHtml(item.category_label)}</span>` : ''}
                <span class="pill ${SHORTLIST_ACTION_TONE[item.action] || ''}">${escapeHtml(item.action)}</span>
                <span class="sl-score" title="Shortlist score within its class (duties 40 / timing 25 / authorization 20 / freshness 10 / preference 5)">${item.score}</span>
                ${badges}
            </div>
            <h4 class="sl-title">${escapeHtml(item.title)} <span class="sl-company">— ${escapeHtml(item.company)}</span></h4>
            <p class="sl-meta">${escapeHtml(item.location || 'Location not stated')}${item.requisition_id ? ` · Req ${escapeHtml(item.requisition_id)}` : ''}${item.employment_type ? ` · ${escapeHtml(item.employment_type)}` : ''}</p>
            ${shortlistArrangement(item.arrangement)}
            <p class="sl-meta">${escapeHtml(dates.posted_label || '')} · first seen ${escapeHtml(dates.first_seen ? formatDate(dates.first_seen) : 'unknown')}${dates.application_deadline ? ` · closes ${escapeHtml(dates.application_deadline.slice(0, 10))}` : ''}</p>
            ${item.timing && item.timing.match_label ? `<p class="sl-meta"><i class="fas fa-graduation-cap"></i> ${escapeHtml(item.timing.match_label)} · <span class="${item.timing.june === 'supported' ? 'sl-ok' : item.timing.june === 'conflict' ? 'sl-bad' : 'sl-unknown'}">${escapeHtml((item.timing.start_label || '').split(' — ')[0])}</span></p>` : ''}
            <div class="sl-why"><strong>Why it matched:</strong>
                <ul>${reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join('')}<li>${escapeHtml(item.why)}</li></ul>
            </div>
            ${item.main_issue ? `<p class="sl-issue"><i class="fas fa-triangle-exclamation"></i> ${escapeHtml(item.main_issue)}</p>` : ''}
            ${shortlistExperience(item.experience)}
            <ul class="sl-auth-summary">${shortlistAuth(item.work_authorization || {})}</ul>
            ${shortlistChanges(item.changes)}
            <details class="sl-details" ${item.category === 'confirmed' || item.category === 'conflict' ? 'open' : ''}><summary>Timing and degree evidence</summary>
                <ul>${shortlistTiming(item.timing)}
                    <li><strong>Degree:</strong> ${escapeHtml(degree.reason || 'not stated')}${quoted(degree.evidence)}</li></ul>
                ${(item.issues || []).length > 1 ? `<ul>${item.issues.slice(1).map((i) => `<li>${escapeHtml(i)}</li>`).join('')}</ul>` : ''}
            </details>
            ${applyStatus(item.apply)}
            <div class="sl-actions">${shortlistLink(item)}</div>
        </article>`;
}

function shortlistSection(title, items, note, open = true) {
    if (!items || !items.length) return '';
    const body = `<div class="sl-grid">${items.map(shortlistCard).join('')}</div>`;
    if (!open) {
        return `<details class="sl-section"><summary><strong>${escapeHtml(title)}</strong> <span class="muted-note">(${items.length}) ${note ? `— ${escapeHtml(note)}` : ''}</span></summary>${body}</details>`;
    }
    return `<div class="sl-section"><h3>${escapeHtml(title)} <span class="muted-note">(${items.length})</span></h3>
        ${note ? `<p class="muted-note">${escapeHtml(note)}</p>` : ''}${body}</div>`;
}

/** Alerts for changes to postings you applied to; dismissing keeps history. */
function shortlistAlerts(alerts) {
    if (!alerts || !alerts.length) return '';
    return `<div class="sl-alerts" role="alert">${alerts.map((a) => `
        <div class="sl-alert ${a.conflict ? 'sl-alert-conflict' : ''}">
            <i class="fas fa-bell"></i>
            <div><strong>${escapeHtml(a.title)} — ${escapeHtml(a.company)}</strong>
                <span class="muted-note">(you applied · ${escapeHtml(a.application_status || 'applied')})</span><br>
                ${escapeHtml(a.field.replace(/_/g, ' '))} changed${a.old_value ? ` from <q>${escapeHtml(a.old_value)}</q>` : ''} to <q>${escapeHtml(a.new_value || '(removed)')}</q>
                ${a.conflict ? `<br><span class="sl-bad"><strong>New conflict:</strong> ${escapeHtml(a.conflict)}</span>` : ''}
                <br><span class="muted-note">Detected ${escapeHtml(formatDate(a.detected_at))}. Your application status, notes and history are unchanged.</span>
            </div>
            <div class="sl-alert-actions">
                ${a.apply_url ? `<a class="btn btn-ghost btn-sm" href="${escapeAttr(a.apply_url)}" target="_blank" rel="noopener">Open posting</a>` : ''}
                <button class="btn btn-ghost btn-sm" data-ack-change="${a.id}">Dismiss</button>
            </div>
        </div>`).join('')}</div>`;
}

function shortlistStatusLine(data) {
    const last = data.last_refresh || {};
    const cov = last.coverage || null;
    const asOf = data.as_of ? formatDate(data.as_of) : 'no completed refresh yet';
    const parts = [`Refreshed ${escapeHtml(asOf)}`];
    if (last.duration_seconds != null) parts.push(`took ${Math.round(last.duration_seconds)} s`);
    if (last.first_shortlist_seconds != null) parts.push(`first verified match after ${last.first_shortlist_seconds} s`);
    if (cov) parts.push(`${cov.sources_ok}/${cov.sources_ran} sources OK`);
    const links = data.link_checks || {};
    if (links.running) parts.push(`checking ${links.total || ''} employer links in the background (${links.done || 0} done)`);
    let coverage = '';
    if (cov && !cov.complete) {
        const bits = [];
        if ((cov.failed || []).length) bits.push(`failed: ${cov.failed.join(', ')}`);
        if ((cov.timed_out || []).length) bits.push(`timed out: ${cov.timed_out.join(', ')}`);
        coverage = `<p class="sl-issue"><i class="fas fa-triangle-exclamation"></i> Partial coverage in the last refresh — ${escapeHtml(bits.join('; '))}. Matches from those sources may be missing.</p>`;
    }
    let running = '';
    if (data.refresh_in_progress) {
        const p = data.refresh_progress || {};
        const failed = (p.failed_sources || []).length ? ` · failed so far: ${p.failed_sources.join(', ')}` : '';
        running = `<p class="sl-running"><span class="pill pill-info"><i class="fas fa-spinner fa-spin"></i> Refresh running</span>
            ${(p.sources_done || []).length}/${p.sources_total || '?'} sources · ${p.total_new_jobs || 0} new stored · ${p.links_verified_in_run || 0} links verified · <strong>${p.shortlist_matches_in_run || 0} verified shortlist match(es)</strong>${escapeHtml(failed)}
            <span class="muted-note">${escapeHtml(p.message || '')}</span></p>`;
    }
    return `<span class="muted-note">${parts.join(' · ')}</span>${running}${coverage}`;
}

function renderShortlist(panel, data) {
    const counts = data.counts || {};
    const groups = data.groups || {};
    const excluded = Object.entries(counts.excluded || {})
        .map(([k, v]) => `${escapeHtml((data.excluded_labels || {})[k] || k)}: ${v}`).join(' · ');
    const primary = (groups.confirmed || []).length + (groups.likely || []).length + (groups.early_career || []).length;
    panel.innerHTML = `
        <div class="sl-top">
            <h2>Your shortlist</h2>
            ${shortlistStatusLine(data)}
        </div>
        ${shortlistAlerts(data.change_alerts)}
        ${primary ? '' : '<p class="muted-note">No posting passes the eligibility screen yet.</p>'}
        ${shortlistSection('Confirmed cohort match', groups.confirmed, 'The stated graduation window includes May 2027 and the degree criteria fit. Stays listed after it ages out of the 7-day window.')}
        ${shortlistSection('Likely cohort match', groups.likely, 'Explicitly a 2027 cohort (or a later 2027 cohort), but the degree level, graduation window or start date is not fully stated.')}
        ${shortlistSection('Early-career leads', groups.early_career, 'Junior / associate / Engineer I or ≤2 years required, with a strong skills match. Timing unknown.')}
        ${shortlistSection('Restricted leads', data.restricted_leads, 'Says it does not sponsor, without saying how OPT is treated. Ask before applying.')}
        ${shortlistSection('Timing or eligibility conflicts', groups.conflict, 'An explicit requirement you do not meet, quoted from the posting.', false)}
        ${shortlistSection('Already applied', data.already_applied, 'Kept visible; any new conflict is flagged.')}
        ${shortlistSection('Other recent target roles', data.other_roles, 'No cohort, early-career signal or junior requirement stated — not counted as matches.', false)}
        ${excluded ? `<details class="sl-details"><summary>Screened out: ${counts.excluded_total || 0}</summary><p class="muted-note">${excluded}</p></details>` : ''}`;
    panel.querySelectorAll('[data-ack-change]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            btn.disabled = true;
            try {
                await fetchAPI(`/changes/${btn.dataset.ackChange}/ack`, { method: 'POST' });
                loadShortlist();
            } catch (err) {
                btn.disabled = false;
                showToast(`Could not dismiss: ${err.message || 'unknown error'}`, 'error');
            }
        });
    });
}

async function loadToday() {
    loadShortlist();
    const limit = document.getElementById('todayLimit')?.value || 10;
    const realistic = document.getElementById('todayRealisticOnly')?.checked !== false;
    showLoading('todayJobsList', 'Ranking today’s opportunities…');
    try {
        const data = await fetchAPI(`/briefing?limit=${limit}&realistic=${realistic}`);
        state.briefing = data;
        renderBriefing(data);
        renderSmartJobList('todayJobsList', data.top_jobs);
        loadDashboardSections();
        loadAttention();
        loadRefreshBanner();
        updateNavBadges(data.counts);
    } catch (err) {
        showLoadError(
            'todayJobsList',
            `Could not load your briefing: ${err.message || 'unknown error'}`,
            loadToday,
        );
    }
}

// ---------------------------------------------------------------------------
// Refresh banner — "is what I am looking at current?"
// ---------------------------------------------------------------------------
// Every number here comes from /api/refresh/status, which reads the persisted
// run history. Nothing is derived from "the page just loaded", so the answer
// is the same after a restart as it was before one.

const refreshState = { polling: false, lastResult: null };

async function loadRefreshBanner() {
    const el = document.getElementById('refreshBanner');
    if (!el) return null;
    try {
        const data = await fetchAPI('/refresh/status');
        state.refresh = data;
        renderRefreshBanner(data);
        return data;
    } catch (err) {
        el.innerHTML = `<div class="refresh-line refresh-error">
            Could not read refresh status: ${escapeHtml(err.message || 'unknown error')}
        </div>`;
        return null;
    }
}

function renderRefreshBanner(data) {
    const el = document.getElementById('refreshBanner');
    if (!el) return;

    const last = data.last_run;
    const lastOk = data.last_successful_run;
    const failed = data.last_failed_run;
    const sched = data.schedule || {};
    const pool = data.pool || {};
    const fresh = pool.freshness || {};
    const newSince = data.new_since || {};

    // --- line 1: when did it last update, when does it update next ---
    const lastText = lastOk
        ? `Last refresh: <strong>${escapeHtml(lastOk.age_text)} ago</strong>`
        : `Last refresh: <strong>never</strong>`;
    const nextText = data.in_progress
        ? `<span class="pill pill-info"><i class="fas fa-spinner fa-spin"></i> Refreshing now</span>`
        : sched.next_run_in_text
            ? `Next refresh: <strong>in ${escapeHtml(sched.next_run_in_text)}</strong>`
            : sched.enabled
                ? `Next refresh: <strong>scheduled</strong>`
                : `<span class="pill pill-warn">Automatic refresh is off</span>`;
    const cadence = sched.interval_hours
        ? `<span class="refresh-cadence">every ${sched.interval_hours}h</span>`
        : '';

    // --- line 2: what the last refresh actually did ---
    let resultLine = '<span class="muted-note">No refresh has been recorded yet.</span>';
    if (last) {
        const statusPill = {
            completed: '<span class="pill pill-ok">Completed</span>',
            failed: '<span class="pill pill-risk">Failed</span>',
            interrupted: '<span class="pill pill-warn">Interrupted</span>',
            running: '<span class="pill pill-info">Running</span>',
        }[last.status] || `<span class="pill pill-muted">${escapeHtml(last.status || '—')}</span>`;
        resultLine = `
            ${statusPill}
            <span class="refresh-trigger">${escapeHtml(last.trigger || 'manual')}</span>
            <span class="refresh-counts">
                Sources ${last.sources_successful}/${last.sources_attempted} ok${
                    last.sources_empty ? ` · ${last.sources_empty} empty` : ''}${
                    last.sources_failed ? ` · ${last.sources_failed} failed` : ''}${
                    last.sources_disabled ? ` · ${last.sources_disabled} disabled` : ''}
                &nbsp;|&nbsp;
                <strong>${last.new_jobs} new</strong> ·
                ${last.existing_refreshed} existing refreshed ·
                ${last.rejected} rejected ·
                ${last.too_old} too old
            </span>
            ${last.completed_at
                ? `<span class="refresh-when">${formatDate(last.completed_at)}</span>` : ''}`;
    }

    // --- line 3: the pool as it stands, plus anything new since last visit ---
    const closedStale = pool.hidden_by_default || 0;
    const poolLine = `
        <span class="refresh-pool">
            Pool: ${pool.visible ?? pool.total ?? 0} shown of ${pool.total || 0} kept ·
            ${fresh.NEW || 0} new · ${fresh.RECENT || 0} recent ·
            ${fresh.AGING || 0} aging · ${fresh.STALE || 0} stale ·
            ${fresh.UNKNOWN || 0} undated
            ${closedStale ? ` · ${closedStale} closed/stale (kept, not shown by default)` : ''}
        </span>`;

    const newChip = newSince.count
        ? `<button class="pill pill-new" id="refreshNewChip"
                   title="Discovered since ${escapeAttr(newSince.since || '')} — based on first_seen, not on a score change">
             ${newSince.count} new since your last visit</button>`
        : '';

    const failNote = (failed && (!lastOk || failed.id !== lastOk.id))
        ? `<div class="refresh-line refresh-failnote">
             Last failure: ${escapeHtml(failed.age_text || '')} ago (${escapeHtml(failed.trigger || '')})${
               failed.error_summary
                 ? ` — ${escapeHtml(String(failed.error_summary).slice(0, 160))}` : ''}
           </div>`
        : '';

    el.innerHTML = `
        <div class="refresh-line refresh-headline">
            <span class="refresh-clock"><i class="fas fa-rotate"></i> ${lastText}</span>
            <span class="refresh-sep">·</span>
            <span class="refresh-next">${nextText} ${cadence}</span>
            <span class="refresh-actions">
                ${newChip}
                <button class="btn btn-sm btn-primary" id="refreshNowBtn"
                        ${data.in_progress ? 'disabled' : ''}>
                    <i class="fas ${data.in_progress ? 'fa-spinner fa-spin' : 'fa-sync-alt'}"></i>
                    <span>${data.in_progress ? 'Refreshing…' : 'Refresh jobs now'}</span>
                </button>
            </span>
        </div>
        <div class="refresh-line refresh-result">${resultLine}</div>
        <div class="refresh-line refresh-poolline">${poolLine}</div>
        ${failNote}
        ${refreshState.lastResult ? renderRefreshReceipt(refreshState.lastResult) : ''}`;

    const btn = document.getElementById('refreshNowBtn');
    if (btn) btn.addEventListener('click', triggerRefreshNow);
    const chip = document.getElementById('refreshNewChip');
    if (chip) {
        chip.addEventListener('click', async () => {
            await fetchAPI('/refresh/seen', { method: 'POST' });
            loadRefreshBanner();
        });
    }

    // A refresh that started elsewhere (the scheduler, another tab) still ends
    // with this page up to date.
    if (data.in_progress && !refreshState.polling) pollRefreshUntilDone();
}

/** The per-source receipt for the refresh this page just triggered. */
function renderRefreshReceipt(run) {
    const rows = (run.sources || []).map(s => `
        <tr class="src-${escapeAttr(s.status)}">
            <td>${escapeHtml(s.label || s.source)}</td>
            <td><span class="pill pill-${{
                success: 'ok', empty: 'muted', failed: 'risk', disabled: 'warn',
            }[s.status] || 'muted'}">${escapeHtml(s.status)}</span></td>
            <td>${s.discovered}</td>
            <td><strong>${s.new}</strong></td>
            <td>${s.duplicates}</td>
            <td class="src-msg">${escapeHtml(s.error || s.message || '')}</td>
        </tr>`).join('');
    return `
        <details class="refresh-receipt" open>
            <summary>Refresh completed — ${run.new_jobs} new,
                ${run.existing_refreshed} existing refreshed,
                ${run.sources_successful}/${run.sources_attempted} sources ok</summary>
            <table class="refresh-table">
                <thead><tr><th>Source</th><th>Status</th><th>Discovered</th>
                    <th>New</th><th>Dupes</th><th>Note</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
        </details>`;
}

/** Start a real discovery run. Not a rescore — this hits every enabled source. */
async function triggerRefreshNow() {
    const btn = document.getElementById('refreshNowBtn');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i><span>Refreshing…</span>';
    }
    try {
        await fetchAPI('/refresh/now', { method: 'POST', body: JSON.stringify({}) });
        showToast('Refresh started — fetching every enabled source', 'success');
        pollRefreshUntilDone();
    } catch (err) {
        // 409 means the scheduler already has the slot. That is not an error
        // worth alarming about; it is the overlap guard doing its job.
        const message = err.message || 'Could not start the refresh';
        showToast(message, /already running/i.test(message) ? 'info' : 'error');
        loadRefreshBanner();
    }
}

/** Poll until the run finishes, then reload every view that reads the pool. */
function pollRefreshUntilDone() {
    if (refreshState.polling) return;
    refreshState.polling = true;
    // 3s is frequent enough to feel live and slow enough not to hammer a
    // server that is already busy scraping.
    const tick = async () => {
        try {
            const data = await fetchAPI('/refresh/status');
            renderRefreshBannerQuiet(data);
            if (data.in_progress) {
                // Results are stored batch by batch; re-read the shortlist
                // when the run has stored something new.
                // Re-read the shortlist whenever the run stores a job or
                // verifies a link: an eligible, verified match then appears
                // without waiting for the slow sources.
                const p = (data.current || {}).progress || {};
                const stamp = `${p.total_new_jobs || 0}/${p.links_verified_in_run || 0}/${p.shortlist_matches_in_run || 0}`;
                if (stamp !== refreshState.lastStored) {
                    refreshState.lastStored = stamp;
                    loadShortlist();
                }
                setTimeout(tick, 3000);
                return;
            }
            refreshState.lastStored = null;
            refreshState.polling = false;
            refreshState.lastResult = data.last_run;
            showToast(
                data.last_run && data.last_run.status === 'completed'
                    ? `Refresh complete — ${data.last_run.new_jobs} new job(s)`
                    : 'Refresh finished with errors — see the banner',
                data.last_run && data.last_run.status === 'completed' ? 'success' : 'error',
            );
            // The database changed underneath every open view, so reload them
            // rather than leaving the page showing the pre-refresh state.
            await reloadAfterRefresh();
        } catch (err) {
            setTimeout(tick, 5000);
        }
    };
    setTimeout(tick, 2000);
}

/** Update the banner mid-run without rebinding buttons on every tick. */
function renderRefreshBannerQuiet(data) {
    state.refresh = data;
    const progress = (data.current || {}).progress || {};
    const el = document.getElementById('refreshBanner');
    const line = el && el.querySelector('.refresh-result');
    if (!line) return;
    const done = (progress.sources_done || []).length;
    line.innerHTML = `
        <span class="pill pill-info"><i class="fas fa-spinner fa-spin"></i> Running</span>
        <span class="refresh-counts">
            ${done}/${progress.sources_total || '?'} sources ·
            <strong>${progress.total_new_jobs || 0} new</strong> so far ·
            ${progress.links_verified_in_run || 0} links verified ·
            ${progress.shortlist_matches_in_run || 0} shortlist match(es)
            ${(progress.failed_sources || []).length ? `· <span class="refresh-error">failed: ${escapeHtml(progress.failed_sources.join(', '))}</span>` : ''}
        </span>
        <span class="refresh-when">${escapeHtml((data.current || {}).message || '')}</span>`;
}

/** Everything that reads the job pool, re-read from the database. */
async function reloadAfterRefresh() {
    await loadRefreshBanner();
    // loadToday() also refreshes the dashboard sections and nav badges, so
    // the whole Today view reflects the post-refresh database.
    const reloads = [loadToday()];
    if (state.currentView === 'jobs') reloads.push(loadJobs());
    if (state.currentView === 'dashboard') reloads.push(loadDashboard());
    await Promise.allSettled(reloads);
}

// ---------------------------------------------------------------------------
// Phase 5 dashboard: freshness scope, career-family nav, priority sections
// ---------------------------------------------------------------------------
// Scope state lives here so the family nav and the scope bar stay in sync
// without a round trip through the URL.
const dashState = { families: [], categories: ['NEW', 'RECENT'] };

async function loadDashboardSections() {
    const container = document.getElementById('dashSections');
    if (!container) return;
    const params = new URLSearchParams();
    if (dashState.categories.length) {
        params.set('freshness_category', dashState.categories.join(','));
    }
    if (dashState.families.length) {
        params.set('career_family', dashState.families.join(','));
    }
    showLoading('dashSections', 'Building your dashboard…');
    try {
        const data = await fetchAPI(`/dashboard?${params.toString()}`);
        state.dashboard = data;
        renderScopeBar(data);
        renderFamilyNav(data);
        renderDashSections(data);
    } catch (err) {
        showLoadError('dashSections',
            `Could not load the dashboard: ${err.message || 'unknown error'}`,
            loadDashboardSections);
    }
}

// §8 — say what the default view is scoped to, and how much sits outside it,
// rather than silently hiding the rest of the pool.
function renderScopeBar(data) {
    const bar = document.getElementById('dashScopeBar');
    if (!bar) return;
    const scope = data.scope || {};
    const chips = (data.freshness || []).map(f => {
        const on = dashState.categories.includes(f.category);
        return `<button class="scope-chip${on ? ' on' : ''}"
                        data-scope-category="${escapeAttr(f.category)}"
                        title="${escapeAttr(f.detail)}">
            ${escapeHtml(f.label)} <span class="scope-n">${f.count}</span></button>`;
    }).join('');
    const life = (data.lifecycle || [])
        .filter(l => l.hidden_by_default && l.count)
        .map(l => `${l.count} ${l.label.toLowerCase()}`)
        .join(' · ');
    bar.innerHTML = `
        <div class="scope-line">
            <span class="scope-label"><i class="fas fa-filter"></i> Showing</span>
            ${chips}
            <span class="scope-note">${escapeHtml(scope.note || '')}</span>
        </div>
        <div class="scope-sub">
            ${data.summary
                ? `<span title="Assessed: the full posting was read">${data.summary.assessed} assessed</span>
                   · <span title="Provisional: the posting text was not available, so fit could not be checked">${data.summary.provisional} provisional</span>`
                : ''}
            ${life ? ` · <span class="scope-history" title="${escapeAttr(
                'Kept out of the active dashboard. Reachable from the Jobs page '
                + 'lifecycle filter.')}">excluded from active: ${escapeHtml(life)}</span>` : ''}
        </div>`;
    bar.querySelectorAll('[data-scope-category]').forEach(btn => {
        btn.addEventListener('click', () => {
            const cat = btn.dataset.scopeCategory;
            const at = dashState.categories.indexOf(cat);
            if (at >= 0) dashState.categories.splice(at, 1);
            else dashState.categories.push(cat);
            loadDashboardSections();
        });
    });
}

// §1 — all seven families are always listed, even at zero, so the nav does
// not silently shrink when a lane has nothing today.
function renderFamilyNav(data) {
    const nav = document.getElementById('familyNav');
    if (!nav) return;
    const all = !dashState.families.length;
    const buttons = (data.families || []).map(f => {
        const on = dashState.families.includes(f.key);
        return `<button class="fam-btn${on ? ' on' : ''}${f.count ? '' : ' empty'}"
                        data-family="${escapeAttr(f.key)}"
                        title="${escapeAttr(`${f.label} — ${f.count} in scope, ${f.new_count} new`)}">
            ${escapeHtml(f.label)}
            <span class="fam-n">${f.count}</span>
            ${f.new_count ? `<span class="fam-new">+${f.new_count} new</span>` : ''}
        </button>`;
    }).join('');
    nav.innerHTML = `
        <button class="fam-btn${all ? ' on' : ''}" data-family="">
            All families <span class="fam-n">${(data.scope || {}).total_in_scope ?? 0}</span>
        </button>${buttons}`;
    nav.querySelectorAll('[data-family]').forEach(btn => {
        btn.addEventListener('click', () => {
            const key = btn.dataset.family;
            if (!key) dashState.families = [];
            else {
                const at = dashState.families.indexOf(key);
                if (at >= 0) dashState.families.splice(at, 1);
                else dashState.families.push(key);
            }
            loadDashboardSections();
        });
    });
}

// §2 — priority-first sections, strongest first. An empty section states why
// it is empty instead of vanishing.
function renderDashSections(data) {
    const container = document.getElementById('dashSections');
    if (!container) return;
    container.innerHTML = (data.sections || []).map(section => `
        <section class="dash-section" data-section="${escapeAttr(section.key)}">
            <div class="section-header">
                <h3><i class="fas fa-${escapeAttr(section.icon)}"></i>
                    ${escapeHtml(section.title)}
                    <span class="section-count">${section.count}</span></h3>
                <p class="section-detail">${escapeHtml(section.detail)}</p>
            </div>
            <div class="smart-job-list" id="dashList-${escapeAttr(section.key)}">
                ${section.count ? '' : `<p class="empty-state">${escapeHtml(section.empty_message)}</p>`}
            </div>
        </section>`).join('');
    (data.sections || []).forEach(section => {
        if (!section.count) return;
        renderSmartJobList(`dashList-${section.key}`, section.jobs);
    });
}

function renderBriefing(data) {
    const hour = new Date().getHours();
    const partOfDay = hour < 12 ? 'morning' : hour < 18 ? 'afternoon' : 'evening';
    const name = data.greeting_name ? `, ${data.greeting_name}` : '';
    document.getElementById('briefingGreeting').textContent =
        `Good ${partOfDay}${name}`;

    const c = data.counts;
    const recs = data.recommendation_counts || {};
    const shown = (data.top_jobs || []).length;
    const maxAge = data.thresholds?.today_max_age_days ?? 14;

    // Lead with the action split, then say plainly what the list is scoped to.
    const recLine = shown
        ? [
            recs['APPLY NOW'] ? `${recs['APPLY NOW']} apply now` : null,
            recs['HIGH PRIORITY'] ? `${recs['HIGH PRIORITY']} high priority` : null,
            recs['REVIEW'] ? `${recs['REVIEW']} to review` : null,
            recs['LOW PRIORITY'] ? `${recs['LOW PRIORITY']} low priority` : null,
            recs['SKIP'] ? `${recs['SKIP']} skip` : null,
          ].filter(Boolean).join(' · ')
        : '';
    document.getElementById('briefingSub').textContent =
        c.applyable_total === 0
            ? 'No open jobs match your profile yet — run a search to populate your queue.'
            : shown === 0
                ? `Nothing posted in the last ${maxAge} days matches your target roles. `
                  + `${c.applyable_total} older jobs are still on the Jobs page.`
                : `${shown} to look at first${recLine ? ` — ${recLine}` : ''}. `
                  + `${c.today_eligible ?? c.applyable_total} posted within `
                  + `${maxAge} days match your target roles.`;

    // Why Low priority / Skip can be empty: a posting whose text we could not
    // read is floored to Review rather than rated a poor fit. Saying so beats
    // leaving the user to wonder where two of the five bands went.
    const conf = data.scoring_confidence || {};
    const confNote = document.getElementById('briefingConfidence');
    if (confNote) {
        if (conf.provisional) {
            confNote.textContent =
                `${conf.provisional} of ${conf.provisional + (conf.assessable || 0)} `
                + `scored provisionally — the posting text was not available, so they `
                + `stay in Review rather than being rated a poor fit.`;
            confNote.hidden = false;
        } else {
            confNote.hidden = true;
        }
    }

    const tiles = [
        { label: 'New since yesterday', value: c.new_today, icon: 'fa-clock', tone: 'blue' },
        { label: `Strong (${data.thresholds.strong}%+)`, value: c.strong_matches, icon: 'fa-bullseye', tone: 'green' },
        { label: `Excellent (${data.thresholds.excellent}%+)`, value: c.excellent_matches, icon: 'fa-star', tone: 'gold' },
        { label: 'Target companies', value: c.target_company_matches, icon: 'fa-building', tone: 'purple' },
        { label: 'Sponsorship-positive', value: c.sponsorship_positive, icon: 'fa-passport', tone: 'teal' },
        { label: 'Posted < 24h', value: c.posted_last_24h, icon: 'fa-fire', tone: 'red' },
        { label: 'Follow-ups due', value: c.followups_due, icon: 'fa-bell', tone: c.followups_due ? 'warn' : 'grey' },
    ];

    document.getElementById('briefingStrip').innerHTML = tiles.map(t => `
        <div class="briefing-tile ${t.tone}">
            <i class="fas ${t.icon}"></i>
            <span class="tile-value">${t.value}</span>
            <span class="tile-label">${t.label}</span>
        </div>
    `).join('');

    const run = data.last_run;
    const bar = document.getElementById('briefingRunBar');
    if (!run) {
        bar.innerHTML = `<span class="muted-note">No search has been recorded yet.</span>`;
    } else {
        const when = run.completed_at || run.started_at;
        const errors = run.error_count
            ? `<span class="pill pill-warn">${run.error_count} source error(s)</span>` : '';
        bar.innerHTML = `
            <span class="muted-note">Last search ${formatDate(when)} (${run.trigger}) —
                ${run.jobs_discovered} discovered, ${run.jobs_accepted} kept,
                ${run.duplicates} duplicates${run.avg_match !== null ? `, avg match ${run.avg_match}%` : ''}</span>
            ${errors}`;
    }

    renderTodayV3(data);
}

// =============================================================================
// V3 — Industry Radar + Under-the-radar + Contact These People
// =============================================================================

function renderTodayV3(data) {
    const el = document.getElementById('v3TodayGrid');
    if (!el) return;
    const parts = [];

    // --- Industry radar ---
    const ind = data.industry_radar || [];
    if (ind.length) {
        const oppLevel = { HIGH: 'high', MEDIUM: 'medium', LOW: 'low', UNKNOWN: 'unknown' };
        parts.push(`
            <div class="v3-card v3-industry">
                <h4><i class="fas fa-industry"></i> Industry radar</h4>
                <p class="v3-note">Opportunity from your live scored job pool. Competition shows UNKNOWN unless real evidence exists.</p>
                <ul class="v3-chips">
                    ${ind.slice(0, 8).map(i => `
                        <li class="chip ${oppLevel[i.opportunity] || 'unknown'}"
                            title="${escapeHtml(i.label || i.industry)} — ${i.count} open, ${i.fresh_jobs} fresh, competition ${escapeHtml(i.competition)}">
                            <strong>${escapeHtml(i.label || i.industry)}</strong>
                            <span>${i.count} job${i.count === 1 ? '' : 's'} · ${i.opportunity}</span>
                        </li>`).join('')}
                </ul>
            </div>`);
    }

    // --- Under-the-radar jobs ---
    const utr = data.under_the_radar_jobs || [];
    if (utr.length) {
        parts.push(`
            <div class="v3-card v3-utr">
                <h4><i class="fas fa-radar"></i> Hidden-fit / under-the-radar</h4>
                <ul class="v3-list">
                    ${utr.slice(0, 5).map(j => `
                        <li class="v3-job" data-job-id="${j.id}">
                            <span class="v3-role">${escapeHtml(j.title)}</span>
                            <span class="v3-company">@ ${escapeHtml(j.company)}</span>
                            <span class="v3-meta">${j.industry_label ? escapeHtml(j.industry_label) : 'Industry unknown'}
                              ${typeof j.golden_opportunity_score === 'number' ? `· golden ${Math.round(j.golden_opportunity_score)}` : ''}</span>
                        </li>`).join('')}
                </ul>
            </div>`);
    }

    // --- Companies actively hiring ---
    const comps = data.companies_hiring || [];
    if (comps.length) {
        parts.push(`
            <div class="v3-card v3-companies">
                <h4><i class="fas fa-building"></i> Companies actively hiring</h4>
                <ul class="v3-list">
                    ${comps.slice(0, 6).map(c => `
                        <li class="v3-company">
                            <span class="v3-name">${escapeHtml(c.company)}</span>
                            <span class="v3-meta">${c.open_roles} open · ${c.strong_matches} strong${c.direct_hire ? ' · direct hire' : ''}</span>
                        </li>`).join('')}
                </ul>
            </div>`);
    }

    // --- Contact these people ---
    const contacts = data.contact_these_people || [];
    if (contacts.length) {
        parts.push(`
            <div class="v3-card v3-contacts">
                <h4><i class="fas fa-user-tie"></i> Contact these people</h4>
                <ul class="v3-list">
                    ${contacts.slice(0, 5).map(r => {
                        const c = r.contact || {};
                        const emailOk = c.email_state === 'VERIFIED_PUBLIC';
                        const badge = emailOk
                            ? '<span class="pill pill-good">email verified</span>'
                            : (c.email_state === 'PATTERN_INFERRED'
                                ? '<span class="pill pill-warn">pattern email</span>'
                                : '<span class="pill pill-violet">no verified email</span>');
                        return `
                        <li class="v3-contact" data-job-id="${r.job_id}" data-contact="${encodeURIComponent(JSON.stringify(c))}">
                            <span class="v3-name">${escapeHtml(c.contact_name || 'Contact')} ${badge}</span>
                            <span class="v3-role">${escapeHtml(c.contact_role || '')}</span>
                            <span class="v3-meta">${escapeHtml(r.company)} · ${escapeHtml(r.title)}</span>
                        </li>`;
                    }).join('')}
                </ul>
            </div>`);
    }

    el.innerHTML = parts.join('');

    el.querySelectorAll('.v3-contact[data-contact]').forEach(el2 => {
        el2.addEventListener('click', () => {
            let c;
            try { c = JSON.parse(decodeURIComponent(el2.dataset.contact)); } catch (e) { c = {}; }
            openOutreachFor(c, el2.dataset.jobId);
        });
    });
    el.querySelectorAll('[data-job-id]').forEach(el2 => {
        if (el2.dataset.contact) return;
        el2.addEventListener('click', () => openJobModal(parseInt(el2.dataset.jobId, 10)));
    });
}

async function loadAttention() {
    try {
        const data = await fetchAPI('/notifications?unread=true');
        const items = data.notifications.slice(0, 8);
        const list = document.getElementById('attentionList');
        if (!items.length) {
            list.innerHTML = `<div class="empty-state small"><i class="fas fa-check-circle"></i>
                <p>Nothing needs your attention right now.</p></div>`;
            return;
        }
        list.innerHTML = items.map(n => `
            <div class="attention-item ${n.severity}" ${n.job_id ? `data-job-id="${n.job_id}"` : ''}>
                <i class="fas ${notificationIcon(n.kind)}"></i>
                <div class="attention-text">
                    <strong>${escapeHtml(n.title)}</strong>
                    <span>${escapeHtml(n.body || '')}</span>
                </div>
                <span class="attention-time">${formatDate(n.created_at)}</span>
            </div>
        `).join('');
        list.querySelectorAll('.attention-item[data-job-id]').forEach(el => {
            el.addEventListener('click', () => openJobModal(parseInt(el.dataset.jobId, 10)));
        });
    } catch (err) {
        document.getElementById('attentionList').innerHTML = '';
    }
}

function notificationIcon(kind) {
    return {
        high_match: 'fa-bullseye',
        target_company: 'fa-building',
        sponsorship_positive: 'fa-passport',
        followup_due: 'fa-bell',
        saved_job_expiring: 'fa-hourglass-half',
        fresh_job: 'fa-fire',
    }[kind] || 'fa-info-circle';
}

function updateNavBadges(counts) {
    const todayBadge = document.getElementById('todayBadge');
    if (todayBadge) {
        todayBadge.textContent = counts.strong_matches || '';
        todayBadge.style.display = counts.strong_matches ? 'inline-flex' : 'none';
    }
    const followupBadge = document.getElementById('followupBadge');
    if (followupBadge) {
        followupBadge.textContent = counts.followups_due || '';
        followupBadge.style.display = counts.followups_due ? 'inline-flex' : 'none';
    }
}

// =============================================================================
// Smart job card
// =============================================================================

const SPONSORSHIP_UI = {
    green: { icon: '🟢', label: 'Sponsorship looks possible' },
    yellow: { icon: '🟡', label: 'Sponsorship unclear' },
    red: { icon: '🔴', label: 'Likely blocked' },
    unknown: { icon: '⚪', label: 'Sponsorship unknown' },
};

const FRESHNESS_UI = {
    hot: { icon: '🔥', label: 'Posted < 6h' },
    fresh: { icon: '🟢', label: 'Posted 6-24h' },
    recent: { icon: '🟡', label: 'Posted 1-3d' },
    aging: { icon: '⚪', label: 'Posted 3-7d' },
    old: { icon: '🟠', label: 'Posted 7-14d' },
    stale: { icon: '🔴', label: 'Posted 14+ days' },
    unknown: { icon: '❔', label: 'Posting date unknown' },
};

// The backend computes freshness against *now* and sends the exact age as
// `posted_age_text`. Show that rather than only the bucket, so "aging" reads
// as "posted 5d 22h ago" instead of an unfalsifiable label.
function freshnessChip(job) {
    const ui = FRESHNESS_UI[job.freshness_bucket] || FRESHNESS_UI.unknown;
    const age = job.posted_date_known ? job.posted_age_text : null;
    const text = age ? `Posted ${escapeHtml(age)}` : ui.label;
    const title = job.posted_date_known
        ? `${ui.label} · source posting date`
        : 'The source did not publish a posting date';
    return `<span title="${escapeAttr(title)}">${ui.icon} ${text}</span>`;
}

// Discovery is reported separately from posting date and always labelled as
// discovery — rediscovering an old posting never makes it look new.
function discoveryChip(job) {
    if (!job.first_seen_age_text) return '';
    const seen = `First seen ${escapeHtml(job.first_seen_age_text)}`;
    const again = job.rediscovered && job.last_seen_age_text
        ? ` · still listed ${escapeHtml(job.last_seen_age_text)}`
        : '';
    return `<span class="muted-note" title="When this tracker first discovered the posting">
        <i class="fas fa-binoculars"></i> ${seen}${again}</span>`;
}

// Recommendation badge for the Phase 2 priority engine.
// Five bands as of V2 §17. 'APPLY' and 'WATCH' are the pre-V2 names, kept
// here because a job scored before the rename still has them stored; the API
// resolves them via priority.canonical_action, and these entries are the
// belt-and-braces so the badge can never render "Unknown" for a scored job.
const RECOMMENDATION_UI = {
    'APPLY NOW': { icon: '🚀', tone: 'apply-now', label: 'Apply now' },
    'HIGH PRIORITY': { icon: '✅', tone: 'apply', label: 'High priority' },
    'REVIEW': { icon: '👀', tone: 'watch', label: 'Review' },
    'LOW PRIORITY': { icon: '🔽', tone: 'low', label: 'Low priority' },
    'SKIP': { icon: '⛔', tone: 'skip', label: 'Skip' },
    // Legacy stored values
    'APPLY': { icon: '✅', tone: 'apply', label: 'High priority' },
    'WATCH': { icon: '👀', tone: 'watch', label: 'Review' },
    default: { icon: '❔', tone: 'muted', label: 'Unknown' },
};

// Every list has three honest states: loading, empty-with-a-reason, and error
// -with-a-retry. A blank panel that might be any of the three is the one thing
// none of them should look like.
function showLoading(containerId, message = 'Loading…') {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML = `<div class="loading-state">
        <i class="fas fa-spinner fa-spin"></i>
        <span>${escapeHtml(message)}</span>
    </div>`;
}

function showLoadError(containerId, message, retryFn) {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML = `<div class="empty-state error-state">
        <i class="fas fa-triangle-exclamation"></i>
        <p>${escapeHtml(message)}</p>
        <button class="btn btn-sm" data-retry-load>
            <i class="fas fa-rotate-right"></i> Try again</button>
    </div>`;
    const retry = container.querySelector('[data-retry-load]');
    if (retry && typeof retryFn === 'function') {
        retry.addEventListener('click', retryFn);
    }
}

// An empty queue is a real answer, not a bug — but it should tell the user
// what would change it. Suggestions are derived from the live source
// configuration, so we never suggest enabling something already on.
function emptyQueueState() {
    const disabled = (state.sourceConfig || []).filter(s => !s.enabled);
    const maxAge = state.briefing?.thresholds?.today_max_age_days ?? 14;
    const suggestions = [
        `<li>Run a fresh scrape from the <a href="#" data-goto-view="scraper">Scraper</a> page</li>`,
        ...disabled.slice(0, 3).map(s =>
            `<li>Enable <strong>${escapeHtml(s.label || s.source)}</strong> — ${escapeHtml(s.reason || 'currently off')}</li>`),
        `<li>Widen your location preferences in <a href="#" data-goto-view="profile">Profile</a></li>`,
        `<li>Raise <code>TODAY_MAX_AGE_DAYS</code> (currently ${maxAge}) to include older postings</li>`,
    ];
    return `<div class="empty-state">
        <i class="fas fa-inbox"></i>
        <p>No fresh opportunities match your target roles right now.</p>
        <ul class="empty-suggestions">${suggestions.join('')}</ul>
    </div>`;
}

function renderSmartJobList(containerId, jobs) {
    const container = document.getElementById(containerId);
    if (!container) return;
    if (!jobs || !jobs.length) {
        container.innerHTML = emptyQueueState();
        return;
    }
    container.innerHTML = jobs.map((job, index) => smartJobCard(job, index + 1)).join('');
    wireSmartJobCards(container);
}

function recommendationBadge(job) {
    const rec = RECOMMENDATION_UI[canonicalRecommendation(job)] || RECOMMENDATION_UI.default;
    const priority = job.application_priority_score;
    return `<span class="rec-badge ${rec.tone}" title="Application priority ${priority ?? '—'}">
        ${rec.icon} ${rec.label}${priority != null ? ` · ${priority}` : ''}</span>`;
}

function skillMatrixBlock(matrix) {
    const tone = {
        MATCHED: 'ok', PARTIAL: 'warn', MISSING: 'risk',
    };
    return `<div class="skill-matrix">
        <h4>Skill matrix</h4>
        <ul class="matrix-list">
            ${matrix.map(m => `<li class="matrix-${tone[m.status] || 'muted'}">
                <span class="matrix-skill">${escapeHtml(m.skill)}</span>
                <span class="matrix-state">${escapeHtml(m.status)}
                    ${m.required ? ' · required' : ' · nice-to-have'}</span>
            </li>`).join('')}
        </ul>
    </div>`;
}

// §11 freshness display categories. Coarser than FRESHNESS_UI above, which
// mirrors the finer scoring buckets — both come from the same posting date and
// neither is ever invented.
const FRESHNESS_CATEGORY_UI = {
    NEW: { icon: '🟢', label: 'New', tone: 'new', detail: 'Posted in the last 7 days' },
    RECENT: { icon: '🟡', label: 'Recent', tone: 'recent', detail: 'Posted 8-14 days ago' },
    AGING: { icon: '🟠', label: 'Aging', tone: 'aging', detail: 'Posted 15-30 days ago' },
    STALE: { icon: '🔴', label: 'Stale', tone: 'stale', detail: 'Posted more than 30 days ago' },
    UNKNOWN: { icon: '❔', label: 'Date unknown', tone: 'unknown',
               detail: 'The source did not publish a posting date' },
};

const LIFECYCLE_UI = {
    ACTIVE: { icon: 'fa-circle-check', tone: 'ok', label: 'Active' },
    NEEDS_VERIFICATION: { icon: 'fa-circle-question', tone: 'warn', label: 'Needs verification' },
    CLOSED: { icon: 'fa-circle-xmark', tone: 'bad', label: 'Closed' },
    STALE: { icon: 'fa-hourglass-end', tone: 'muted', label: 'Stale' },
};

// §3 — the coarse posting-age band, always alongside the exact age so the
// label is falsifiable.
function freshnessCategoryChip(job) {
    const key = job.freshness_category || 'UNKNOWN';
    const ui = FRESHNESS_CATEGORY_UI[key] || FRESHNESS_CATEGORY_UI.UNKNOWN;
    const age = job.posted_date_known ? job.posted_age_text : null;
    const title = job.posted_date_known
        ? `${ui.detail} · from the source posting date`
        : ui.detail;
    return `<span class="fresh-chip fresh-${ui.tone}" title="${escapeAttr(title)}">
        ${ui.icon} ${ui.label}${age ? ` · ${escapeHtml(age)}` : ''}</span>`;
}

// §4 — a provisional job must never look like an assessed one. `match_is_provisional`
// comes from `match_measured_weight`: the share of the match weight that rested
// on something we could actually read.
function provisionalChip(job) {
    if (job.match_is_provisional === true) {
        const pct = job.match_measured_weight != null
            ? ` (${Math.round(job.match_measured_weight * 100)}% of criteria checked)` : '';
        return `<span class="prov-chip prov-yes" title="${escapeAttr(
            'The posting text was not available, so requirements, skills and '
            + 'seniority could not be checked' + pct
            + '. Held at Review rather than rated a fit.')}">
            <i class="fas fa-triangle-exclamation"></i> Provisional — awaiting evidence</span>`;
    }
    if (job.match_is_provisional === false) {
        return `<span class="prov-chip prov-no" title="${escapeAttr(
            'The full posting was read, so the match score reflects its actual '
            + 'requirements')}"><i class="fas fa-circle-check"></i> Assessed</span>`;
    }
    return `<span class="prov-chip prov-unknown" title="${escapeAttr(
        'This job has not been re-scored since match confidence was introduced')}"
        ><i class="fas fa-circle-question"></i> Confidence unknown</span>`;
}

function lifecycleChip(job) {
    const key = job.lifecycle_status;
    if (!key) return '';
    const ui = LIFECYCLE_UI[key] || { icon: 'fa-circle', tone: 'muted', label: key };
    return `<span class="life-chip life-${ui.tone}" title="${escapeAttr(
        job.lifecycle_reason || ui.label)}"><i class="fas ${ui.icon}"></i> ${escapeHtml(ui.label)}</span>`;
}

// Work authorization as the posting states it (eligibility.work_authorization_state).
// "Not stated" is shown as such — silence is never rendered as an answer.
const WORK_AUTH_UI = {
    blocked: { icon: 'fa-ban', tone: 'bad' },
    verify: { icon: 'fa-circle-question', tone: 'warn' },
    supported: { icon: 'fa-passport', tone: 'ok' },
    unknown: { icon: 'fa-circle-minus', tone: 'muted' },
};
function workAuthChip(job) {
    const wa = job.eligibility && job.eligibility.work_authorization;
    if (!wa || !wa.state) return '';
    const ui = WORK_AUTH_UI[wa.state] || WORK_AUTH_UI.unknown;
    const tip = [wa.reason, wa.evidence ? `“${wa.evidence}”` : ''].filter(Boolean).join(' — ');
    return `<span class="life-chip life-${ui.tone}" title="${escapeAttr(tip || wa.label)}"
        ><i class="fas ${ui.icon}"></i> ${escapeHtml(wa.label)}</span>`;
}

const START_FIT_UI = {
    fits: { icon: 'fa-calendar-check', tone: 'ok' },
    unknown: { icon: 'fa-calendar', tone: 'muted' },
    conflict: { icon: 'fa-calendar-xmark', tone: 'bad' },
};
function startFitChip(job) {
    const sf = job.eligibility && job.eligibility.start_fit;
    if (!sf || !sf.state) return '';
    const ui = START_FIT_UI[sf.state] || START_FIT_UI.unknown;
    return `<span class="life-chip life-${ui.tone}" title="${escapeAttr(sf.reason || sf.label)}"
        ><i class="fas ${ui.icon}"></i> ${escapeHtml(sf.label)}</span>`;
}

// The employer's own record: requisition, deadline, last check. Each item is
// shown only when the employer published it — never filled in.
function postingFactsChips(job) {
    const out = [];
    if (job.requisition_id) {
        out.push(`<span class="disc-chip" title="Employer requisition number">Req ${escapeHtml(job.requisition_id)}</span>`);
    }
    if (job.closing_date) {
        const closes = parseApiDate(job.closing_date);
        if (closes && !isNaN(closes)) {
            out.push(`<span class="disc-chip" title="Employer's application deadline">Closes ${escapeHtml(
                closes.toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' }))}</span>`);
        }
    }
    if (job.last_verified_at) {
        const checked = parseApiDate(job.last_verified_at);
        if (checked && !isNaN(checked)) {
            out.push(`<span class="disc-chip" title="Last time the employer link was checked">Checked ${escapeHtml(
                checked.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }))}</span>`);
        }
    }
    return out.join('');
}

// The original employer link, always openable. It is not the Apply button:
// Apply stays gated on a verified link and a ready verdict (AGENTS.md #5, #39).
function employerLink(job) {
    const url = job.application_url || job.job_url;
    if (!url || job.can_apply) return '';
    return `<a class="btn btn-sm btn-ghost" href="${escapeAttr(url)}" target="_blank" rel="noopener"
               title="${escapeAttr('Open the original posting (' + (job.application_url_status || 'unverified') + ' link)')}">
             <i class="fas fa-up-right-from-square"></i> Employer posting</a>`;
}

// §5 — Hidden Role and Discovery, shown only where they carry a signal.
function hiddenRoleChip(job) {
    if (!job.hidden_role_score) return '';
    return `<span class="gem-chip" title="${escapeAttr(
        job.hidden_role_reason
        || 'A role an obvious-title search would likely have missed')}"
        >💎 Hidden role ${job.hidden_role_score}</span>`;
}

function discoveryChipScore(job) {
    if (job.discovery_score == null) return '';
    const reasons = (job.discovery_breakdown && job.discovery_breakdown.reasons) || [];
    return `<span class="disc-chip" title="${escapeAttr(
        reasons.length ? reasons.join(' · ')
            : 'How hard this posting is to find. Not a measure of fit.')}"
        ><i class="fas fa-binoculars"></i> Discovery ${job.discovery_score}</span>`;
}

function familyChip(job) {
    const label = job.role_family_label;
    if (!label) return '';
    const secondary = job.role_family_secondary_label
        ? ` + ${escapeHtml(job.role_family_secondary_label)}` : '';
    return `<span class="fam-chip" title="Career family">
        <i class="fas fa-layer-group"></i> ${escapeHtml(label)}${secondary}</span>`;
}

function industryChip(job) {
    if (!job.industry_label || job.industry === 'UNKNOWN') return '';
    const radar = job.under_the_radar
        ? ` <em title="${escapeAttr(
            'Outside the high-volume tech sectors most searches cover. '
            + 'This is about search habits, not competition.')}">· underrated</em>`
        : '';
    return `<span class="ind-chip"><i class="fas fa-industry"></i> ${escapeHtml(job.industry_label)}${radar}</span>`;
}

// §5 — "why it is recommended", taken from the stored priority breakdown so
// the sentence is always derived from the actual score components.
function whyRecommended(job) {
    const rec = canonicalRecommendation(job);
    const parts = [];
    const fresh = FRESHNESS_CATEGORY_UI[job.freshness_category || 'UNKNOWN'];
    if (job.candidate_match_score != null) {
        parts.push(`${job.candidate_match_score}% candidate match`);
    }
    if (job.opportunity_score != null) parts.push(`opportunity ${job.opportunity_score}`);
    if (job.freshness_category && job.freshness_category !== 'UNKNOWN') {
        parts.push(fresh.label.toLowerCase());
    }
    if (job.hidden_role_score) parts.push('hidden role');
    if (job.match_is_provisional === true) parts.push('not yet verifiable');
    if (!parts.length) return '';
    const label = (RECOMMENDATION_UI[rec] || RECOMMENDATION_UI.default).label;
    return `<div class="why-rec" title="${escapeAttr(
        'Derived from the stored score components, not a separate claim')}">
        <strong>${escapeHtml(label)}</strong> — ${escapeHtml(parts.join(' · '))}</div>`;
}

// Eligibility gate (AGENTS.md #39): a hard failure with the exact words that
// triggered it, or the open questions to put to the employer. Empty when the
// job has no verdict, rather than implying it passed.
function eligibilityNotes(job) {
    const elig = job.eligibility || {};
    if (elig.status === 'failed') {
        const f = (elig.failures || [])[0] || {};
        const quote = f.matched_text ? ` — “${f.matched_text}”` : '';
        return `<div class="elig-notes elig-failed" title="${escapeAttr(f.evidence || '')}">
            <strong>Not eligible</strong>${escapeHtml(quote)}</div>`;
    }
    if (elig.status !== 'needs_review') return '';
    const asks = [...new Set((elig.open_items || []).flatMap(i => i.questions || []))];
    if (!asks.length) return '';
    return `<details class="elig-notes"><summary>Ask the employer (${asks.length})</summary>
        <ul>${asks.map(q => `<li>${escapeHtml(q)}</li>`).join('')}</ul></details>`;
}

// Resolve pre-V2 stored band names for display. The API already sends the
// canonical value; this is the belt-and-braces.
function canonicalRecommendation(job) {
    const raw = job.application_recommendation;
    const legacy = { APPLY: 'HIGH PRIORITY', WATCH: 'REVIEW' };
    return legacy[raw] || raw;
}

function smartJobCard(job, rank) {
    const sponsorship = SPONSORSHIP_UI[job.sponsorship_status] || SPONSORSHIP_UI.unknown;
    const freshness = FRESHNESS_UI[job.freshness_bucket] || FRESHNESS_UI.unknown;
    const reasons = (job.match_reasons || []).slice(0, 6);
    const gaps = (job.match_gaps || []).slice(0, 4);
    const risks = (job.match_risks || []).slice(0, 3);
    const tier = job.role_tier ? `Tier ${job.role_tier}` : 'Unclassified role';
    // Career family as its human label, not the raw storage key — a card used
    // to read "DATA_ENGINEERING".
    const family = familyChip(job);
    const readiness = job.application_readiness_score;
    const effort = job.application_effort_estimate;
    const competition = job.competition_signal
        ? `<span class="badge-comp" title="${escapeAttr(job.competition_signal)}">👥 ${escapeHtml(job.competition_signal)}${job.applicant_count ? ` · ${job.applicant_count} apps` : ''}</span>`
        : '';

    const applyButton = job.can_apply
        ? `<a class="btn btn-primary btn-sm" href="${escapeAttr(job.application_url)}"
              target="_blank" rel="noopener" data-apply-job="${job.id}">
             <i class="fas fa-external-link-alt"></i> Apply now</a>`
        : `<button class="btn btn-sm" disabled
                   title="${escapeAttr(job.apply_status_detail || job.can_apply_label || 'Unable to verify')}">
             <i class="fas fa-unlink"></i> ${escapeHtml(job.can_apply_label || (job.application_url ? 'Unable to verify' : 'No apply link'))}</button>`;

    // Offer a re-check whenever the link is not confirmed, so "Unable to
    // verify" is a state the user can act on rather than a dead end.
    // Only when the link itself is unconfirmed: a verified link held back by
    // the eligibility gate gains nothing from being re-checked.
    const verifyButton = (!job.can_apply && job.application_url
                          && job.application_url_status !== 'verified')
        ? `<button class="btn btn-sm btn-ghost" data-verify-job="${job.id}"
                   title="Check this apply link now">
             <i class="fas fa-link"></i> Verify</button>`
        : '';

    return `
    <article class="smart-card${job.match_is_provisional === true ? ' smart-card-provisional' : ''}"
             data-job-id="${job.id}">
        <div class="smart-rank">#${rank}</div>
        <div class="smart-main">
            <div class="smart-head">
                <h4 class="smart-title" data-open-job="${job.id}">${escapeHtml(job.title)}</h4>
                <div class="smart-scores">
                    <span class="score-chip ${matchClass(job.candidate_match_score)}"
                          title="${escapeAttr('Candidate match — how well the posting fits your profile'
                            + (job.match_confidence ? ` (confidence: ${job.match_confidence})` : ''))}"
                          >${job.candidate_match_score ?? '—'}%</span>
                    <span class="score-chip subtle" title="Opportunity — freshness, authorization, accessibility, level">Opp ${job.opportunity_score ?? '—'}</span>
                    <span class="score-chip subtle" title="Application priority — where to spend time today">Pri ${job.application_priority_score ?? '—'}</span>
                    <span class="score-chip subtle" title="Listing quality">Q ${job.job_quality_score ?? '—'}</span>
                </div>
            </div>
            <div class="smart-recs">
                ${recommendationBadge(job)}
                ${provisionalChip(job)}
                ${freshnessCategoryChip(job)}
                ${lifecycleChip(job)}
                ${workAuthChip(job)}
                ${startFitChip(job)}
                ${readiness != null ? `<span class="readiness-chip" title="Application readiness">📋 ${readiness}%</span>` : ''}
                ${effort ? `<span class="muted-chip" title="Estimated application effort">⏱ ${escapeHtml(effort)}</span>` : ''}
            </div>
            ${whyRecommended(job)}
            ${eligibilityNotes(job)}
            <div class="smart-meta">
                <span><i class="fas fa-building"></i> ${escapeHtml(job.company)}</span>
                <span><i class="fas fa-map-marker-alt"></i> ${escapeHtml(job.location || 'Location unknown')}</span>
                <span><i class="fas fa-laptop-house"></i> ${escapeHtml(job.remote_type || 'unknown')}</span>
                <span title="${escapeAttr(job.sponsorship_reason || sponsorship.label)}">${sponsorship.icon} ${sponsorship.label}</span>
                ${freshnessChip(job)}
                <span class="badge-source">${escapeHtml(job.source || 'unknown')}</span>
                <span class="badge-tier">${tier}</span>
                ${family}
                ${industryChip(job)}
                ${hiddenRoleChip(job)}
                ${discoveryChipScore(job)}
                ${competition}
                <span><i class="fas fa-dollar-sign"></i> ${escapeHtml(job.salary_display || 'Unknown')}</span>
                ${discoveryChip(job)}
                ${postingFactsChips(job)}
            </div>
            <div class="smart-explain">
                ${reasons.length ? `<div class="explain-block ok">
                    <span class="explain-label">Why apply</span>
                    <ul>${reasons.map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul></div>` : ''}
                ${gaps.length ? `<div class="explain-block warn">
                    <span class="explain-label">Gaps</span>
                    <ul>${gaps.map(g => `<li>${escapeHtml(g)}</li>`).join('')}</ul></div>` : ''}
                ${risks.length ? `<div class="explain-block risk">
                    <span class="explain-label">Risks</span>
                    <ul>${risks.map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul></div>` : ''}
            </div>
            <div class="smart-actions">
                <button class="btn btn-sm btn-ghost" data-open-job="${job.id}">
                    <i class="fas fa-eye"></i> View</button>
                <button class="btn btn-sm btn-ghost" data-prepare-job="${job.id}">
                    <i class="fas fa-wand-magic-sparkles"></i> Prepare</button>
                ${verifyButton}
                ${employerLink(job)}
                ${applyButton}
                <button class="btn btn-sm btn-ghost" data-mark-applied="${job.id}">
                    <i class="fas fa-check"></i> Mark applied</button>
                <button class="btn btn-sm btn-ghost" data-favorite-job="${job.id}">
                    <i class="${job.is_favorite ? 'fas' : 'far'} fa-star"></i></button>
                <button class="btn btn-sm btn-ghost" data-not-interested="${job.id}"
                        title="Not interested">
                    <i class="fas fa-ban"></i></button>
            </div>
        </div>
    </article>`;
}

function wireSmartJobCards(container) {
    container.querySelectorAll('[data-open-job]').forEach(el => {
        el.addEventListener('click', (e) => {
            e.stopPropagation();
            openJobModal(parseInt(el.dataset.openJob, 10));
        });
    });
    container.querySelectorAll('[data-prepare-job]').forEach(el => {
        el.addEventListener('click', (e) => {
            e.stopPropagation();
            openPrepModal(parseInt(el.dataset.prepareJob, 10));
        });
    });
    container.querySelectorAll('[data-mark-applied]').forEach(el => {
        el.addEventListener('click', async (e) => {
            e.stopPropagation();
            await markApplied(parseInt(el.dataset.markApplied, 10));
        });
    });
    container.querySelectorAll('[data-verify-job]').forEach(el => {
        el.addEventListener('click', async (e) => {
            e.stopPropagation();
            const id = parseInt(el.dataset.verifyJob, 10);
            const original = el.innerHTML;
            el.disabled = true;
            el.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Checking…';
            try {
                const res = await fetchAPI(`/jobs/${id}/verify`, { method: 'POST' });
                const status = res.verification.url_status;
                showToast(res.verification.detail,
                          status === 'dead' ? 'error'
                          : status === 'verified' ? 'success' : 'warning');
                // Re-render so the Apply button reflects the new status.
                loadCurrentView();
            } catch (err) {
                showToast(err.message || 'Could not check this link', 'error');
                el.disabled = false;
                el.innerHTML = original;
            }
        });
    });
    container.querySelectorAll('[data-favorite-job]').forEach(el => {
        el.addEventListener('click', async (e) => {
            e.stopPropagation();
            const id = parseInt(el.dataset.favoriteJob, 10);
            const icon = el.querySelector('i');
            const nowFavorite = icon.classList.contains('far');
            await fetchAPI(`/jobs/${id}`, {
                method: 'PUT',
                body: JSON.stringify({ is_favorite: nowFavorite }),
            });
            icon.classList.toggle('far');
            icon.classList.toggle('fas');
        });
    });
    container.querySelectorAll('[data-not-interested]').forEach(el => {
        el.addEventListener('click', async (e) => {
            e.stopPropagation();
            const id = parseInt(el.dataset.notInterested, 10);
            await fetchAPI(`/jobs/${id}`, {
                method: 'PUT',
                body: JSON.stringify({ is_not_interested: true }),
            });
            const card = el.closest('.smart-card');
            if (card) card.remove();
            showToast('Marked as not interested', 'success');
        });
    });
}

function matchClass(score) {
    if (score === null || score === undefined) return 'unknown';
    if (score >= 90) return 'excellent';
    if (score >= 75) return 'strong';
    if (score >= 60) return 'fair';
    return 'weak';
}

async function markApplied(jobId) {
    try {
        await fetchAPI('/applications', {
            method: 'POST',
            body: JSON.stringify({ job_id: jobId, status: 'APPLIED' }),
        });
        showToast('Marked as applied — follow-up scheduled', 'success');
        loadToday();
    } catch (err) {
        showToast(err.message || 'Could not record the application', 'error');
    }
}

// =============================================================================
// Application preparation
// =============================================================================

async function openPrepModal(jobId) {
    const modal = document.getElementById('prepModal');
    const body = document.getElementById('prepBody');
    modal.classList.add('active');
    body.innerHTML = `<div class="loading"><i class="fas fa-spinner fa-spin"></i> Preparing…</div>`;

    try {
        const prep = await fetchAPI(`/jobs/${jobId}/prepare`, { method: 'POST' });
        const job = await fetchAPI(`/jobs/${jobId}`);
        document.getElementById('prepTitle').textContent =
            `Prepare: ${job.title} @ ${job.company}`;

        const sensitive = prep.screening_questions.filter(q => q.sensitive);
        const answerable = prep.screening_questions.filter(q => !q.sensitive);

        body.innerHTML = `
        <div class="prep-warning">
            <i class="fas fa-triangle-exclamation"></i>
            ${escapeHtml(prep.disclaimer)}
        </div>

        <div class="prep-grid">
            <section class="prep-block">
                <h4>Match breakdown — ${prep.match_score}%</h4>
                ${breakdownBars(prep.breakdown)}
            </section>

            <section class="prep-block">
                <h4>Work authorization</h4>
                <p><strong>${(SPONSORSHIP_UI[prep.sponsorship.status] || SPONSORSHIP_UI.unknown).icon}
                   ${escapeHtml(prep.sponsorship.reason || 'Unknown')}</strong></p>
                ${prep.sponsorship.evidence
                    ? `<blockquote class="evidence">${escapeHtml(prep.sponsorship.evidence)}</blockquote>`
                    : `<p class="muted-note">No statement found in the posting.</p>`}
            </section>
        </div>

        <section class="prep-block">
            <h4>Resume recommendation</h4>
            <p>${escapeHtml(prep.resume_recommendation)}</p>
            <ul class="prep-list">
                ${prep.resume_bullets.map(b => `<li>
                    <strong>${escapeHtml(b.source)}</strong> — ${escapeHtml(b.why)}<br>
                    <span class="muted-note">${escapeHtml(b.action)}</span></li>`).join('')}
            </ul>
        </section>

        <section class="prep-block">
            <h4>Professional summary <button class="btn btn-xs" data-copy="summary">Copy</button></h4>
            <textarea class="prep-text" id="prepSummary" rows="4">${escapeHtml(prep.professional_summary)}</textarea>
        </section>

        <section class="prep-block">
            <h4>Cover letter draft <button class="btn btn-xs" data-copy="cover">Copy</button></h4>
            <textarea class="prep-text" id="prepCover" rows="14">${escapeHtml(prep.cover_letter)}</textarea>
        </section>

        <section class="prep-block">
            <h4>Likely questions — suggested drafts</h4>
            ${answerable.map(q => `<div class="prep-qa">
                <strong>${escapeHtml(q.question)}</strong>
                <p>${escapeHtml(q.suggested_answer)}</p>
                <span class="muted-note">${escapeHtml(q.note || '')}</span>
            </div>`).join('')}
        </section>

        <section class="prep-block danger">
            <h4><i class="fas fa-user-shield"></i> You must answer these yourself</h4>
            <p class="muted-note">Authorization, citizenship, demographic and legal
               questions are never pre-filled.</p>
            ${sensitive.map(q => `<div class="prep-qa sensitive">
                <strong>${escapeHtml(q.question)}</strong>
                <span class="pill pill-warn">${escapeHtml(q.category)}</span>
            </div>`).join('')}
        </section>

        <div class="prep-footer">
            ${job.can_apply
                ? `<a class="btn btn-primary" target="_blank" rel="noopener"
                      href="${escapeAttr(job.application_url)}">
                     <i class="fas fa-external-link-alt"></i> Open official application</a>`
                : `<button class="btn" disabled>No verified application URL</button>`}
            <button class="btn btn-ghost" data-mark-applied-modal="${jobId}">
                <i class="fas fa-check"></i> I submitted this — mark applied</button>
        </div>`;

        body.querySelector('[data-copy="summary"]')?.addEventListener('click', () =>
            copyText(document.getElementById('prepSummary').value));
        body.querySelector('[data-copy="cover"]')?.addEventListener('click', () =>
            copyText(document.getElementById('prepCover').value));
        body.querySelector(`[data-mark-applied-modal="${jobId}"]`)
            ?.addEventListener('click', async () => {
                await markApplied(jobId);
                modal.classList.remove('active');
            });
    } catch (err) {
        body.innerHTML = `<div class="empty-state"><i class="fas fa-exclamation-triangle"></i>
            <p>${escapeHtml(err.message || 'Could not prepare this application')}</p></div>`;
    }
}

function breakdownBars(breakdown) {
    const labels = {
        skills: 'Technical skills', responsibilities: 'Responsibilities',
        experience: 'Experience', education: 'Education', role: 'Role alignment',
        location: 'Location', authorization: 'Work authorization',
    };
    return `<div class="breakdown">${Object.entries(breakdown).map(([key, value]) => `
        <div class="breakdown-row">
            <span class="breakdown-label">${labels[key] || key}</span>
            <div class="breakdown-bar"><div class="breakdown-fill ${matchClass(value)}"
                 style="width:${Math.max(2, Math.min(100, value))}%"></div></div>
            <span class="breakdown-value">${value}</span>
        </div>`).join('')}</div>`;
}

async function copyText(text) {
    try {
        await navigator.clipboard.writeText(text);
        showToast('Copied to clipboard', 'success');
    } catch (err) {
        showToast('Could not copy automatically — select and copy manually', 'error');
    }
}

// =============================================================================
// Applications view
// =============================================================================

function initApplications() {
    const filter = document.getElementById('applicationStatusFilter');
    if (filter) filter.addEventListener('change', loadApplications);
}

async function loadApplications() {
    try {
        const [apps, followups] = await Promise.all([
            fetchAPI('/applications'),
            fetchAPI('/followups'),
        ]);

        const filter = document.getElementById('applicationStatusFilter');
        if (filter && filter.options.length <= 1) {
            apps.statuses.forEach(s => {
                const option = document.createElement('option');
                option.value = s;
                option.textContent = s.replace(/_/g, ' ');
                filter.appendChild(option);
            });
        }
        const selected = filter ? filter.value : '';

        const dueList = document.getElementById('followupList');
        dueList.innerHTML = followups.due.length
            ? followups.due.map(a => `
                <div class="followup-item">
                    <div>
                        <strong>${escapeHtml(a.company || '')}</strong> — ${escapeHtml(a.role || '')}
                        <span class="muted-note">due ${formatDate(a.next_followup_date)}</span>
                    </div>
                    <button class="btn btn-sm btn-primary" data-followup="${a.id}">
                        <i class="fas fa-check"></i> Logged follow-up</button>
                </div>`).join('')
            : `<div class="empty-state small"><i class="fas fa-check-circle"></i>
                 <p>No follow-ups are due.</p></div>`;

        dueList.querySelectorAll('[data-followup]').forEach(btn => {
            btn.addEventListener('click', async () => {
                await fetchAPI(`/applications/${btn.dataset.followup}/followup`,
                               { method: 'POST', body: JSON.stringify({}) });
                showToast('Follow-up recorded', 'success');
                loadApplications();
            });
        });

        const rows = apps.applications.filter(a => !selected || a.status === selected);
        document.getElementById('applicationsTableBody').innerHTML = rows.length
            ? rows.map(a => `
                <tr>
                    <td>${escapeHtml(a.company || '')}</td>
                    <td>${escapeHtml(a.role || '')}</td>
                    <td>
                        <select class="status-select" data-app-status="${a.id}">
                            ${apps.statuses.map(s =>
                                `<option value="${s}" ${s === a.status ? 'selected' : ''}>
                                   ${s.replace(/_/g, ' ')}</option>`).join('')}
                        </select>
                    </td>
                    <td>${a.date_applied ? formatDate(a.date_applied) : '—'}</td>
                    <td>${a.next_followup_date ? formatDate(a.next_followup_date) : '—'}</td>
                    <td>${a.application_url
                        ? `<a href="${escapeAttr(a.application_url)}" target="_blank" rel="noopener">
                             <i class="fas fa-external-link-alt"></i></a>` : ''}</td>
                </tr>`).join('')
            : `<tr><td colspan="6" class="muted-note">
                 No applications recorded yet. Mark a job as applied from Today.</td></tr>`;

        document.querySelectorAll('[data-app-status]').forEach(select => {
            select.addEventListener('change', async () => {
                await fetchAPI(`/applications/${select.dataset.appStatus}`, {
                    method: 'PUT',
                    body: JSON.stringify({ status: select.value }),
                });
                showToast('Status updated', 'success');
                loadApplications();
            });
        });
    } catch (err) {
        showToast(err.message || 'Could not load applications', 'error');
    }
}

// =============================================================================
// Companies view
// =============================================================================

function initCompanies() {
    const button = document.getElementById('addWatchlistBtn');
    if (!button) return;
    button.addEventListener('click', async () => {
        const input = document.getElementById('newWatchlistCompany');
        const name = (input.value || '').trim();
        if (!name) return;
        await fetchAPI('/watchlist', {
            method: 'POST',
            body: JSON.stringify({ name, priority: 1 }),
        });
        input.value = '';
        loadCompanies();
    });
}

async function loadCompanies() {
    try {
        const data = await fetchAPI('/watchlist');
        document.getElementById('companyGrid').innerHTML = data.companies.map(c => {
            const statuses = c.sponsorship_signals.posting_statuses || {};
            const chips = Object.entries(statuses).map(([status, count]) =>
                `<span class="pill pill-${status}">${(SPONSORSHIP_UI[status] || SPONSORSHIP_UI.unknown).icon} ${count}</span>`
            ).join('');
            return `
            <div class="company-card">
                <div class="company-head">
                    <h4>${escapeHtml(c.name)}</h4>
                    <button class="btn btn-xs btn-ghost" data-remove-company="${c.id}"
                            title="Remove from watchlist"><i class="fas fa-times"></i></button>
                </div>
                <div class="company-stats">
                    <span><strong>${c.jobs_found}</strong> jobs found</span>
                    <span><strong>${c.matching_jobs}</strong> strong matches</span>
                    <span><strong>${c.avg_match ?? '—'}</strong> avg match</span>
                    <span><strong>${c.applications}</strong> applications</span>
                    <span><strong>${c.interviews}</strong> interviews</span>
                    <span><strong>${c.offers}</strong> offers</span>
                </div>
                <div class="company-sponsorship">
                    ${chips || '<span class="muted-note">No postings scored yet</span>'}
                    ${c.sponsorship_signals.e_verify_listed
                        ? '<span class="pill pill-green">E-Verify listed</span>' : ''}
                </div>
                <p class="muted-note">${escapeHtml(c.sponsorship_signals.note)}</p>
            </div>`;
        }).join('');

        document.querySelectorAll('[data-remove-company]').forEach(btn => {
            btn.addEventListener('click', async () => {
                await fetchAPI(`/watchlist/${btn.dataset.removeCompany}`, { method: 'DELETE' });
                loadCompanies();
            });
        });
    } catch (err) {
        showToast(err.message || 'Could not load companies', 'error');
    }
}

// =============================================================================
// Insights view
// =============================================================================

async function loadInsights() {
    showLoading('analyticsPanel', 'Crunching your search history…');
    try {
        const [analytics, metrics, runs, external] = await Promise.all([
            fetchAPI('/analytics/outcomes'),
            fetchAPI('/sources/metrics'),
            fetchAPI('/search-runs?limit=15'),
            fetchAPI('/external-search'),
        ]);

        renderAnalytics(analytics);

        renderSourceHealth(metrics);

        document.getElementById('searchRunsBody').innerHTML = runs.runs.length
            ? runs.runs.map(r => `
                <tr>
                    <td>${formatDate(r.started_at)}</td>
                    <td>${escapeHtml(r.trigger)}</td>
                    <td>${escapeHtml(r.status)}</td>
                    <td>${r.jobs_discovered}</td>
                    <td>${r.jobs_accepted}</td>
                    <td>${r.duplicates}</td>
                    <td>${r.avg_match ?? '—'}</td>
                    <td>${r.error_count || 0}</td>
                </tr>`).join('')
            : `<tr><td colspan="8" class="muted-note">No searches recorded yet.</td></tr>`;

        document.getElementById('externalLinks').innerHTML = external.links.map(l => `
            <a class="quick-link" href="${escapeAttr(l.url)}" target="_blank" rel="noopener">
                <i class="fas fa-external-link-alt"></i> ${escapeHtml(l.name)}
                <span class="pill">External Search</span>
            </a>`).join('');
    } catch (err) {
        showToast(err.message || 'Could not load insights', 'error');
        showLoadError('analyticsPanel',
            `Could not load insights: ${err.message || 'unknown error'}`,
            loadInsights);
    }
}

const SOURCE_HEALTH_UI = {
    healthy:  { icon: '✓', cls: 'pill-ok' },
    failing:  { icon: '✕', cls: 'pill-risk' },
    warning:  { icon: '!', cls: 'pill-warn' },
    disabled: { icon: '—', cls: 'pill-muted' },
    quota:    { icon: '⏸', cls: 'pill-warn' },
    idle:     { icon: '·', cls: 'pill-muted' },
    running:  { icon: '⟳', cls: 'pill-info' },
};

// A source that produced nothing must say *why*: switched off, missing
// credentials, failing, or genuinely empty. "0 jobs" on its own hides a
// configuration gap behind a result that looks legitimate.
function renderSourceHealth(metrics) {
    const body = document.getElementById('sourceMetricsBody');
    if (!body) return;
    const sources = metrics.sources || [];
    if (!sources.length) {
        body.innerHTML = `<tr><td colspan="9" class="muted-note">
            No sources configured yet.</td></tr>`;
        return;
    }

    body.innerHTML = sources.map(s => {
        const ui = SOURCE_HEALTH_UI[s.health_state] || SOURCE_HEALTH_UI.idle;
        const note = s.disabled_reason
            ? `<div class="muted-note">${escapeHtml(s.disabled_reason)}${
                s.signup_url
                    ? ` — <a href="${escapeAttr(s.signup_url)}" target="_blank"
                             rel="noopener">get a free key</a>`
                    : ''}</div>`
            : (s.last_message
                ? `<div class="muted-note">${escapeHtml(s.last_message)}</div>` : '');
        const quotaNote = s.quota_summary
            ? `<div class="muted-note">Usage: ${escapeHtml(s.quota_summary)}</div>` : '';
        const rejectDetail = Object.entries(s.rejected_breakdown || {})
            .filter(([, n]) => n > 0)
            .map(([reason, n]) => `${reason.replace(/_/g, ' ')}: ${n}`)
            .join(', ');
        return `
            <tr>
                <td>
                    <strong>${escapeHtml(s.label || s.source)}</strong>
                    <span class="pill ${ui.cls}">${ui.icon} ${escapeHtml(s.health)}</span>
                    ${note}${quotaNote}
                </td>
                <td>${s.jobs_discovered}</td>
                <td>${s.jobs_accepted}</td>
                <td>${s.duplicates}</td>
                <td title="${escapeAttr(rejectDetail)}">${s.jobs_rejected ?? 0}</td>
                <td>${s.expired}</td>
                <td>${s.avg_match ?? '—'}</td>
                <td>${s.failures ? `<span class="pill pill-warn">${s.failures}</span>` : '0'}</td>
                <td>${!s.configured
                        ? '—'
                        : (s.last_successful_run
                            ? formatDate(s.last_successful_run) : 'never')}</td>
            </tr>`;
    }).join('');

    const summary = metrics.summary || {};
    const banner = document.getElementById('sourceHealthSummary');
    if (banner) {
        const parts = [];
        if (summary.healthy) parts.push(`${summary.healthy} healthy`);
        if (summary.failing) parts.push(`<strong>${summary.failing} failing</strong>`);
        if (summary.warning) parts.push(`${summary.warning} returning nothing`);
        if (summary.disabled) parts.push(`${summary.disabled} disabled`);
        banner.innerHTML = parts.length
            ? parts.join(' · ')
            : 'No source runs recorded yet.';
        banner.className = summary.failing ? 'health-banner risk' : 'health-banner';
    }
}

function renderAnalytics(a) {
    const panel = document.getElementById('analyticsPanel');
    if (!a.total_applications) {
        panel.innerHTML = `<div class="empty-state"><i class="fas fa-seedling"></i>
            <p>${escapeHtml(a.message)}</p></div>`;
        return;
    }
    const table = (title, rows) => rows.length ? `
        <div class="analytics-block">
            <h4>${title}</h4>
            <table class="application-table">
                <thead><tr><th></th><th>Apps</th><th>Interviews</th><th>Rate</th></tr></thead>
                <tbody>${rows.map(r => `<tr>
                    <td>${escapeHtml(String(r.key))}</td>
                    <td>${r.applications}</td>
                    <td>${r.interviews}</td>
                    <td>${r.interview_rate ?? '—'}%${r.confident ? '' :
                        ' <span class="muted-note">(small sample)</span>'}</td>
                </tr>`).join('')}</tbody>
            </table>
        </div>` : '';

    panel.innerHTML = `
        <div class="analytics-summary">
            <span><strong>${a.total_applications}</strong> applications</span>
            <span><strong>${a.interviews}</strong> interviews</span>
            <span><strong>${a.offers}</strong> offers</span>
            <span><strong>${a.overall_interview_rate ?? '—'}%</strong> interview rate</span>
        </div>
        ${table('By role', a.by_role_family)}
        ${table('By match band', a.by_score_band)}
        ${table('By company', a.by_company.slice(0, 10))}
        ${table('By source', a.by_source)}
        <div class="analytics-block">
            <h4>Most requested skills in your queue</h4>
            <div class="skill-demand">${a.skill_demand.map(s =>
                `<span class="pill">${escapeHtml(s.skill)} <strong>${s.share}%</strong></span>`
            ).join('')}</div>
        </div>
        <div class="analytics-block">
            <h4>Recommendations</h4>
            <ul class="prep-list">${a.recommendations.map(r =>
                `<li>${escapeHtml(r.text)}</li>`).join('')}</ul>
        </div>`;
}

async function loadDashboard() {
    try {
        const stats = await fetchAPI('/stats');
        state.stats = stats;
        
        document.getElementById('totalJobs').textContent = stats.total_jobs || 0;
        document.getElementById('newToday').textContent = stats.new_today || 0;
        document.getElementById('favoriteJobs').textContent = stats.favorite_jobs || 0;
        document.getElementById('appliedJobs').textContent = `${stats.applied_jobs || 0} (${stats.response_rate || 0}%)`;
        
        renderSourceChart(stats.by_source || {});
        renderStatusChart(stats.by_status || {});
        
        const jobs = await fetchAPI('/jobs?per_page=5');
        renderJobList('recentJobs', jobs.jobs || []);
    } catch (error) {
        console.error('Error loading dashboard:', error);
    }
}

function renderSourceChart(data) {
    const container = document.getElementById('sourceChart');
    const colors = {
        linkedin: '#0077b5',
        remoteok: '#ff5733',
        themuse: '#009688',
        remotive: '#8b5cf6',
        arbeitnow: '#4caf50',
        manual: '#64748b'
    };
    
    const maxValue = Math.max(...Object.values(data), 1);
    
    container.innerHTML = Object.entries(data).map(([source, count]) => `
        <div class="source-bar">
            <span class="label">${capitalizeFirst(source)}</span>
            <div class="bar-container">
                <div class="bar" style="width: ${(count / maxValue) * 100}%; background: ${colors[source] || '#64748b'}"></div>
            </div>
            <span class="count">${count}</span>
        </div>
    `).join('') || '<p class="empty-state">No data yet</p>';
}

function renderStatusChart(data) {
    const container = document.getElementById('statusChart');
    const statusColors = {
        not_applied: '#64748b',
        applied: '#3b82f6',
        interviewing: '#f59e0b',
        offer: '#10b981',
        rejected: '#ef4444',
        withdrawn: '#94a3b8'
    };
    
    const statusLabels = {
        not_applied: 'Not Applied',
        applied: 'Applied',
        interviewing: 'Interviewing',
        offer: 'Offer',
        rejected: 'Rejected',
        withdrawn: 'Withdrawn'
    };
    
    container.innerHTML = Object.entries(data).map(([status, count]) => `
        <div class="status-item">
            <span class="status-dot" style="background: ${statusColors[status] || '#64748b'}"></span>
            <span class="label">${statusLabels[status] || status}</span>
            <span class="count">${count}</span>
        </div>
    `).join('') || '<p class="empty-state">No applications yet</p>';
}

async function loadJobs() {
    showLoading('jobsList', 'Loading jobs…');
    try {
        const params = new URLSearchParams({
            page: state.currentPage,
            per_page: 20,
            sort_by: state.filters.sortBy || 'fresh_first',
            ...(state.filters.source && { source: state.filters.source }),
            ...(state.filters.location && { location: state.filters.location }),
            ...(state.filters.status && { status: state.filters.status }),
            ...(state.filters.dateFilter && { date_filter: state.filters.dateFilter }),
            ...(state.filters.search && { search: state.filters.search }),
            ...(state.filters.targetStatesOnly && { target_states_only: 'true' }),
            ...(state.filters.realisticOnly && { realistic_only: 'true' }),
            ...(state.filters.sponsorshipStatus && { sponsorship_status: state.filters.sponsorshipStatus }),
            ...(state.filters.roleTier && { role_tier: state.filters.roleTier }),
            ...(state.filters.minMatch && { min_match: state.filters.minMatch }),
            ...(state.filters.applyVerified && { apply_url_verified: 'true' }),
            // ---- Phase 5 §7 filters ----
            ...(state.filters.careerFamily && { career_family: state.filters.careerFamily }),
            ...(state.filters.industry && { industry: state.filters.industry }),
            ...(state.filters.remote && { remote: state.filters.remote }),
            ...(state.filters.market && { market: state.filters.market }),
            ...(state.filters.firstSeenHours && { first_seen_hours: state.filters.firstSeenHours }),
            ...(state.filters.workAuth && { work_auth: state.filters.workAuth }),
            ...(state.filters.startFit && { start_fit: state.filters.startFit }),
            ...(state.filters.priority && { recommendation: state.filters.priority }),
            ...(state.filters.freshnessCategory
                && { freshness_category: state.filters.freshnessCategory }),
            ...(state.filters.confidence && { match_confidence: state.filters.confidence }),
            ...(state.filters.lifecycle && { lifecycle_status: state.filters.lifecycle }),
            ...(state.filters.fullTimeOnly && { full_time_only: 'true' }),
            ...(state.filters.hiddenGems && { hidden_gems: 'true' }),
            ...(state.filters.underRadar && { under_the_radar: 'true' }),
        });
        
        const data = await fetchAPI(`/jobs?${params}`);
        state.jobs = data.jobs || [];
        state.totalPages = data.pages || 1;
        
        renderJobList('jobsList', state.jobs);
        renderPagination();
        loadMetroBreakdown();
    } catch (error) {
        console.error('Error loading jobs:', error);
        showLoadError('jobsList',
            `Could not load jobs: ${error.message || 'unknown error'}`, loadJobs);
    }
}

async function loadMetroBreakdown() {
    const el = document.getElementById('metroOpportunityPanel');
    if (!el) return;
    try {
        const data = await fetchAPI('/metros/opportunity?metros=Hartford,Dallas-Fort Worth,Boston');
        if (data.error) {
            el.innerHTML = `<p class="empty-state">${escapeHtml(data.error)}</p>`;
            return;
        }
        el.innerHTML = (data.metros || []).map(m => {
            if (m.error) return `<div class="metro-row"><strong>${escapeHtml(m.metro_name)}</strong>: ${escapeHtml(m.error)}</div>`;
            return `<div class="metro-row">
                <strong>${escapeHtml(m.metro_name || '')}</strong>
                <span class="metro-flag">${escapeHtml(m.flag || '')}</span>
                density ${m.sponsor_density ?? '—'} ·
                concentration ${m.concentration_penalty ?? '—'} ·
                <em>opportunity ${m.location_opportunity_score ?? '—'}</em>
                · filings ${m.de_filing_count ?? 0}
            </div>`;
        }).join('') + `<p class="metro-formula">${escapeHtml(data.formula || '')}</p>`;
    } catch (e) {
        el.innerHTML = '<p class="empty-state">Metro scores unavailable — load LCA data first</p>';
    }
}

async function loadFavorites() {
    try {
        const data = await fetchAPI('/jobs?is_favorite=true&per_page=100');
        renderJobList('favoritesList', data.jobs || []);
    } catch (error) {
        console.error('Error loading favorites:', error);
    }
}

async function loadApplied() {
    try {
        const applied = await fetchAPI('/jobs?status=applied&per_page=100');
        const interviewing = await fetchAPI('/jobs?status=interviewing&per_page=100');
        const offers = await fetchAPI('/jobs?status=offer&per_page=100');
        
        renderPipelineJobs('appliedList', applied.jobs || []);
        renderPipelineJobs('interviewingList', interviewing.jobs || []);
        renderPipelineJobs('offerList', offers.jobs || []);
    } catch (error) {
        console.error('Error loading applied jobs:', error);
    }
}

function renderJobList(containerId, jobs) {
    renderSmartJobList(containerId, jobs);
}

function getMatchLevel(score) {
    if (score >= 70) return 'excellent';
    if (score >= 50) return 'good';
    return 'moderate';
}

function renderPipelineJobs(containerId, jobs) {
    const container = document.getElementById(containerId);
    
    if (!jobs.length) {
        container.innerHTML = '<p class="empty-state" style="padding: 20px; font-size: 0.875rem;">No jobs</p>';
        return;
    }
    
    container.innerHTML = jobs.map(job => `
        <div class="pipeline-job" data-id="${job.id}">
            <div class="title">${escapeHtml(job.title)}</div>
            <div class="company">${escapeHtml(job.company)}</div>
        </div>
    `).join('');

    container.querySelectorAll('.pipeline-job').forEach(card => {
        card.addEventListener('click', () => {
            openJobModal(parseInt(card.dataset.id, 10));
        });
    });
}

function renderPagination() {
    const container = document.getElementById('pagination');
    
    if (state.totalPages <= 1) {
        container.innerHTML = '';
        return;
    }
    
    let html = `
        <button onclick="changePage(${state.currentPage - 1})" ${state.currentPage === 1 ? 'disabled' : ''}>
            <i class="fas fa-chevron-left"></i>
        </button>
    `;
    
    for (let i = 1; i <= Math.min(state.totalPages, 5); i++) {
        html += `
            <button onclick="changePage(${i})" class="${state.currentPage === i ? 'active' : ''}">
                ${i}
            </button>
        `;
    }
    
    html += `
        <button onclick="changePage(${state.currentPage + 1})" ${state.currentPage === state.totalPages ? 'disabled' : ''}>
            <i class="fas fa-chevron-right"></i>
        </button>
    `;
    
    container.innerHTML = html;
}

function changePage(page) {
    if (page < 1 || page > state.totalPages) return;
    state.currentPage = page;
    loadJobs();
}

function initFilters() {
    const bind = (id, key, transform) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('change', (e) => {
            const value = transform ? transform(e.target) : e.target.value;
            state.filters[key] = value;
            state.currentPage = 1;
            loadJobs();
        });
    };

    bind('sourceFilter', 'source');
    bind('sortFilter', 'sortBy');
    bind('locationFilter', 'location');
    bind('dateFilter', 'dateFilter');
    bind('statusFilter', 'status');
    bind('sponsorshipFilter', 'sponsorshipStatus');
    bind('roleTierFilter', 'roleTier');
    bind('minMatchFilter', 'minMatch');
    bind('realisticOnlyFilter', 'realisticOnly', (el) => el.checked);
    bind('applyVerifiedFilter', 'applyVerified', (el) => el.checked);
    // ---- Phase 5 §7 ----
    bind('careerFamilyFilter', 'careerFamily');
    bind('industryFilter', 'industry');
    bind('remoteFilter', 'remote');
    bind('marketFilter', 'market');
    bind('firstSeenFilter', 'firstSeenHours');
    bind('workAuthFilter', 'workAuth');
    bind('startFitFilter', 'startFit');
    bind('priorityFilter', 'priority');
    bind('freshnessCategoryFilter', 'freshnessCategory');
    bind('confidenceFilter', 'confidence');
    bind('lifecycleFilter', 'lifecycle');
    bind('fullTimeOnlyFilter', 'fullTimeOnly', (el) => el.checked);
    bind('hiddenGemsFilter', 'hiddenGems', (el) => el.checked);
    bind('underRadarFilter', 'underRadar', (el) => el.checked);

    // The default Jobs view leads with fresh postings (§8); the dropdown is
    // pre-selected in the markup, so mirror it into state on init.
    state.filters.freshnessCategory = state.filters.freshnessCategory ?? 'NEW,RECENT';
    state.filters.fullTimeOnly = state.filters.fullTimeOnly ?? true;

    populateTaxonomyFilters();

    const sortEl = document.getElementById('sortFilter');
    if (sortEl && !sortEl.value) sortEl.value = 'final_score';

    document.getElementById('clearFilters').addEventListener('click', () => {
        state.filters = {
            source: '', location: '', status: '', dateFilter: '', search: '',
            sortBy: 'fresh_first', targetStatesOnly: false, realisticOnly: true,
            sponsorshipStatus: '', roleTier: '', minMatch: '', applyVerified: false,
            // Clearing returns to the *default* scope, not to "everything" —
            // §8 says the default view leads with fresh full-time postings.
            careerFamily: '', industry: '', remote: '', priority: '',
            market: '', firstSeenHours: '', workAuth: '', startFit: '',
            freshnessCategory: 'NEW,RECENT', confidence: '', lifecycle: '',
            fullTimeOnly: true, hiddenGems: false, underRadar: false,
        };
        state.currentPage = 1;
        ['sourceFilter', 'locationFilter', 'dateFilter', 'statusFilter',
         'sponsorshipFilter', 'roleTierFilter', 'minMatchFilter',
         'careerFamilyFilter', 'industryFilter', 'remoteFilter',
         'marketFilter', 'firstSeenFilter', 'workAuthFilter', 'startFitFilter',
         'priorityFilter', 'confidenceFilter', 'lifecycleFilter'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.value = '';
        });
        const freshSel = document.getElementById('freshnessCategoryFilter');
        if (freshSel) freshSel.value = 'NEW,RECENT';
        [['fullTimeOnlyFilter', true], ['hiddenGemsFilter', false],
         ['underRadarFilter', false]].forEach(([id, on]) => {
            const el = document.getElementById(id);
            if (el) el.checked = on;
        });
        const sort = document.getElementById('sortFilter');
        if (sort) sort.value = 'final_score';
        const realistic = document.getElementById('realisticOnlyFilter');
        if (realistic) realistic.checked = true;
        const verified = document.getElementById('applyVerifiedFilter');
        if (verified) verified.checked = false;
        const search = document.getElementById('globalSearch');
        if (search) search.value = '';
        loadJobs();
    });
}

// Family and industry options come from /api/config/careers rather than being
// hard-coded, so the dropdowns cannot drift from the classifier taxonomy.
async function populateTaxonomyFilters() {
    try {
        const cfg = await fetchAPI('/config/careers');
        const famSel = document.getElementById('careerFamilyFilter');
        if (famSel && cfg.families) {
            famSel.innerHTML = '<option value="">All career families</option>'
                + cfg.families.map(f =>
                    `<option value="${escapeAttr(f.key)}">${escapeHtml(f.label)}</option>`
                ).join('');
        }
        const indSel = document.getElementById('industryFilter');
        if (indSel && cfg.industries) {
            const radar = cfg.industries.filter(i => i.under_the_radar);
            const core = cfg.industries.filter(i => !i.under_the_radar);
            const opt = i =>
                `<option value="${escapeAttr(i.key)}">${escapeHtml(i.label)}</option>`;
            indSel.innerHTML = '<option value="">All industries</option>'
                + `<optgroup label="Underrated / overlooked">${radar.map(opt).join('')}</optgroup>`
                + `<optgroup label="High-volume sectors">${core.map(opt).join('')}</optgroup>`;
        }
    } catch (err) {
        // A failed taxonomy fetch must not break the Jobs page; the hard-coded
        // "All …" options remain usable.
        console.warn('Could not load taxonomy filters:', err);
    }
}

function initModals() {
    const jobModal = document.getElementById('jobModal');
    const addJobModal = document.getElementById('addJobModal');
    const prepModal = document.getElementById('prepModal');
    const closeAll = () => {
        [jobModal, addJobModal, prepModal].forEach(m => m && m.classList.remove('active'));
    };

    document.getElementById('closeModal').addEventListener('click', closeAll);
    document.getElementById('closeAddModal').addEventListener('click', closeAll);
    document.getElementById('closePrepModal')?.addEventListener('click', closeAll);

    document.querySelectorAll('.modal-overlay').forEach(overlay => {
        overlay.addEventListener('click', closeAll);
    });

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') closeAll();
        // Keyboard shortcuts: g then t/j/a jumps between views
        if (e.target.matches('input, textarea, select')) return;
        const shortcuts = { t: 'today', j: 'jobs', a: 'applications',
                            c: 'companies', i: 'insights', s: 'scraper' };
        if (e.key === '/' ) {
            e.preventDefault();
            document.getElementById('globalSearch')?.focus();
        } else if (shortcuts[e.key]) {
            document.querySelector(`.nav-item[data-view="${shortcuts[e.key]}"]`)?.click();
        }
    });
    
    document.getElementById('addJobBtn').addEventListener('click', () => {
        addJobModal.classList.add('active');
    });
    
    document.getElementById('addJobForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const formData = new FormData(e.target);
        const data = Object.fromEntries(formData);
        
        try {
            await fetchAPI('/jobs/add', {
                method: 'POST',
                body: JSON.stringify(data)
            });
            
            addJobModal.classList.remove('active');
            e.target.reset();
            loadCurrentView();
        } catch (error) {
            console.error('Error adding job:', error);
        }
    });
}

async function openJobModal(jobId) {
    try {
        const job = await fetchAPI(`/jobs/${jobId}`);
        
        document.getElementById('modalTitle').textContent = job.title;
        document.getElementById('modalBody').innerHTML = `
            <div class="job-detail">
                <div class="detail-header">
                    <div class="company-logo large">${getCompanyInitials(job.company)}</div>
                    <div>
                        <h3>${escapeHtml(job.company)}</h3>
                        <p><i class="fas fa-map-marker-alt"></i> ${escapeHtml(job.location || 'Remote')}</p>
                    </div>
                    <span class="source-badge ${job.source}">${job.source}</span>
                </div>
                
                <div class="detail-info">
                    <div class="info-row">
                        <span class="label">Posted:</span>
                        <span>${job.date_posted ? formatDate(job.date_posted) : 'Unknown'}
                          <span class="muted-note">(${escapeHtml(job.date_posted_origin || 'unknown')})</span></span>
                    </div>
                    <div class="info-row">
                        <span class="label">Discovered:</span>
                        <span>${formatDate(job.discovered_at || job.date_scraped)}</span>
                    </div>
                    <div class="info-row">
                        <span class="label">Freshness:</span>
                        <span>${(FRESHNESS_UI[job.freshness_bucket] || FRESHNESS_UI.unknown).icon}
                          ${(FRESHNESS_UI[job.freshness_bucket] || FRESHNESS_UI.unknown).label}</span>
                    </div>
                    <div class="info-row">
                        <span class="label">Salary:</span>
                        <span>${escapeHtml(job.salary_display || 'Unknown')}</span>
                    </div>
                    ${job.role_family ? `<div class="info-row">
                        <span class="label">Role family:</span>
                        <span>${escapeHtml(job.role_family)}
                            ${job.hidden_fit ? '<span class="pill pill-green">💎 hidden fit</span>' : ''}</span>
                    </div>` : ''}
                    ${job.application_effort_estimate ? `<div class="info-row">
                        <span class="label">Effort:</span>
                        <span>~${escapeHtml(job.application_effort_estimate)}</span>
                    </div>` : ''}
                    ${job.competition_signal ? `<div class="info-row">
                        <span class="label">Competition:</span>
                        <span>${escapeHtml(job.competition_signal)}
                            ${job.applicant_count ? `· ${job.applicant_count} applicant(s)` : ''}</span>
                    </div>` : ''}
                    ${job.industry_label ? `<div class="info-row">
                        <span class="label">Industry:</span>
                        <span>${escapeHtml(job.industry_label)}
                            ${job.under_the_radar ? '<span class="pill pill-violet">under-the-radar</span>' : ''}
                            ${job.industry_opportunity ? `<span class="muted-note">${escapeHtml(job.industry_opportunity)} opportunity</span>` : ''}
                        </span>
                    </div>` : ''}
                    <div class="info-row">
                        <span class="label">Experience required:</span>
                        <span>${job.required_years !== null && job.required_years !== undefined
                            ? `${job.required_years} years` : 'Not stated'}</span>
                    </div>
                </div>
                ${shortlistExperience(job.experience_requirement)}
                <div class="detail-apply-link">
                    ${applyStatus(job.apply_link)}
                    <div class="sl-actions">${shortlistLink({ apply: job.apply_link, category: 'detail', is_applied: job.is_applied }, false)}</div>
                </div>

                <div class="detail-scores">
                    <div class="score-summary">
                        <span class="score-chip ${matchClass(job.candidate_match_score)}">
                            Match ${job.candidate_match_score ?? '—'}%</span>
                        <span class="score-chip subtle">Opportunity ${job.opportunity_score ?? '—'}</span>
                        <span class="score-chip subtle">Quality ${job.job_quality_score ?? '—'}</span>
                        <span class="score-chip subtle">Final ${job.final_score ?? '—'}</span>
                        ${recommendationBadge(job)}
                        ${job.application_readiness_score != null
                            ? `<span class="readiness-chip" title="Application readiness">📋 ${job.application_readiness_score}% ready</span>` : ''}
                    </div>
                    ${Object.keys(job.match_breakdown || {}).length
                        ? breakdownBars(job.match_breakdown) : ''}
                    ${(job.skill_gap_matrix || []).length ? skillMatrixBlock(job.skill_gap_matrix) : ''}
                </div>

                <div class="detail-explain">
                    ${(job.match_reasons || []).length ? `<div class="explain-block ok">
                        <span class="explain-label">Why apply</span>
                        <ul>${job.match_reasons.map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul>
                    </div>` : ''}
                    ${(job.match_gaps || []).length ? `<div class="explain-block warn">
                        <span class="explain-label">Gaps</span>
                        <ul>${job.match_gaps.map(g => `<li>${escapeHtml(g)}</li>`).join('')}</ul>
                    </div>` : ''}
                    ${(job.match_risks || []).length ? `<div class="explain-block risk">
                        <span class="explain-label">Why you might not apply</span>
                        <ul>${job.match_risks.map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul>
                    </div>` : ''}
                </div>

                <div class="detail-sponsorship">
                    <h4>Work authorization —
                        ${(SPONSORSHIP_UI[job.sponsorship_status] || SPONSORSHIP_UI.unknown).icon}
                        ${(SPONSORSHIP_UI[job.sponsorship_status] || SPONSORSHIP_UI.unknown).label}</h4>
                    <p>${escapeHtml(job.sponsorship_reason || 'No statement found in the posting.')}</p>
                    ${job.sponsorship_evidence ? `
                        <blockquote class="evidence">${escapeHtml(job.sponsorship_evidence)}</blockquote>
                        <span class="muted-note">Source: ${escapeHtml(job.sponsorship_evidence_source || 'unknown')}</span>
                    ` : '<span class="muted-note">No evidence text available.</span>'}
                </div>

                <div class="detail-v3" id="detailV3">
                    <h4><i class="fas fa-user-tie"></i> Hiring contact & outreach</h4>
                    <div class="v3-contact-block" id="detailContactBlock">Loading…</div>
                </div>

                <div class="detail-actions">
                    <select id="jobStatus" class="filter-select" data-job-id="${job.id}">
                        <option value="not_applied" ${job.application_status === 'not_applied' ? 'selected' : ''}>Not Applied</option>
                        <option value="applied" ${job.application_status === 'applied' ? 'selected' : ''}>Applied</option>
                        <option value="interviewing" ${job.application_status === 'interviewing' ? 'selected' : ''}>Interviewing</option>
                        <option value="offer" ${job.application_status === 'offer' ? 'selected' : ''}>Offer</option>
                        <option value="rejected" ${job.application_status === 'rejected' ? 'selected' : ''}>Rejected</option>
                        <option value="withdrawn" ${job.application_status === 'withdrawn' ? 'selected' : ''}>Withdrawn</option>
                    </select>
                    <button class="btn btn-ghost" id="prepareFromModalBtn" data-job-id="${job.id}">
                        <i class="fas fa-wand-magic-sparkles"></i> Prepare application
                    </button>
                    <button class="btn btn-ghost" id="verifyJobBtn" data-job-id="${job.id}">
                        <i class="fas fa-link"></i> Verify link
                    </button>
                    ${(job.apply_link || {}).verified ? applyButton(job.apply_link, true) : `
                        <button class="btn" disabled title="${escapeAttr((job.apply_link || {}).detail || 'Employer application link unverified')}">
                            <i class="fas fa-unlink"></i> ${escapeHtml((job.apply_link || {}).status_label || 'Employer application link unverified')}
                        </button>`}
                </div>
                
                ${job.description ? `
                    <div class="detail-description">
                        <h4>Description</h4>
                        <p>${escapeHtml(job.description)}</p>
                    </div>
                ` : ''}
                
                <div class="detail-notes">
                    <h4>Notes</h4>
                    <textarea id="jobNotes" placeholder="Add notes about this job..." rows="3">${escapeHtml(job.notes || '')}</textarea>
                    <button class="btn btn-secondary btn-sm" id="saveJobNotesBtn" data-job-id="${job.id}">
                        <i class="fas fa-save"></i> Save Notes
                    </button>
                </div>
            </div>
            
            <style>
                .job-detail { display: flex; flex-direction: column; gap: 20px; }
                .detail-header { display: flex; align-items: center; gap: 16px; }
                .detail-header h3 { margin-bottom: 4px; }
                .detail-header p { color: var(--text-muted); font-size: 0.875rem; }
                .company-logo.large { width: 64px; height: 64px; font-size: 1.5rem; }
                .detail-info { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px 24px; }
                .info-row { display: flex; gap: 8px; }
                .info-row .label { color: var(--text-muted); }
                .detail-scores { display: flex; flex-direction: column; gap: 12px; }
                .score-summary { display: flex; gap: 8px; flex-wrap: wrap; }
                .detail-explain { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
                .detail-sponsorship { background: var(--bg-tertiary); padding: 16px; border-radius: var(--border-radius-sm); }
                .detail-sponsorship h4 { margin-bottom: 8px; }
                .detail-actions { display: flex; gap: 12px; align-items: center; }
                .detail-description { background: var(--bg-tertiary); padding: 16px; border-radius: var(--border-radius-sm); }
                .detail-description h4 { margin-bottom: 12px; }
                .detail-description p { color: var(--text-secondary); line-height: 1.6; }
                .detail-notes h4 { margin-bottom: 12px; }
                .detail-notes textarea { width: 100%; padding: 12px; background: var(--bg-tertiary); border: 1px solid var(--border-color); border-radius: var(--border-radius-sm); color: var(--text-primary); margin-bottom: 12px; resize: vertical; }
            </style>
        `;
        
        const statusSelect = document.getElementById('jobStatus');
        if (statusSelect) {
            statusSelect.addEventListener('change', (e) => {
                updateJobStatus(parseInt(statusSelect.dataset.jobId, 10), e.target.value);
            });
        }

        const openJobBtn = document.getElementById('openJobPostingBtn');
        if (openJobBtn) {
            openJobBtn.addEventListener('click', (e) =>
                openJobUrl(e, job.application_url || job.job_url || ''));
        }

        const prepareBtn = document.getElementById('prepareFromModalBtn');
        if (prepareBtn) {
            prepareBtn.addEventListener('click', () => {
                document.getElementById('jobModal').classList.remove('active');
                openPrepModal(job.id);
            });
        }

        const verifyBtn = document.getElementById('verifyJobBtn');
        if (verifyBtn) {
            verifyBtn.addEventListener('click', async () => {
                verifyBtn.disabled = true;
                verifyBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Checking…';
                try {
                    const res = await fetchAPI(`/jobs/${job.id}/verify`, { method: 'POST' });
                    showToast(res.verification.detail,
                              res.verification.url_status === 'dead' ? 'error' : 'success');
                    openJobModal(job.id);
                } catch (err) {
                    showToast(err.message || 'Verification failed', 'error');
                    verifyBtn.disabled = false;
                    verifyBtn.innerHTML = '<i class="fas fa-link"></i> Verify link';
                }
            });
        }

        const saveNotesBtn = document.getElementById('saveJobNotesBtn');
        if (saveNotesBtn) {
            saveNotesBtn.addEventListener('click', () => {
                saveJobNotes(parseInt(saveNotesBtn.dataset.jobId, 10));
            });
        }

        document.getElementById('jobModal').classList.add('active');
        loadJobContactIntel(job.id);
    } catch (error) {
        console.error('Error opening job modal:', error);
    }
}

// V3 — load + render a job's hiring contact & outreach section
async function loadJobContactIntel(jobId) {
    const block = document.getElementById('detailContactBlock');
    if (!block) return;
    block.innerHTML = '<span class="muted-note">Loading contact evidence…</span>';
    let contacts = [];
    try {
        const res = await fetchAPI(`/jobs/${jobId}/contacts`);
        contacts = (res && res.contacts) || [];
    } catch (e) { contacts = []; }

    let outreachHTML = '';
    let draft = '';
    try {
        const o = await fetchAPI(`/jobs/${jobId}/outreach`);
        if (o && o.no_auto_send && (o.message_draft || o.email || o.linkedin_message)) {
            draft = o.message_draft || o.email || o.linkedin_message || '';
            outreachHTML = `
                ${draft.split('\n').filter(Boolean).map(p => `<p>${escapeHtml(p)}</p>`).join('')}
                <div class="muted-note">
                    <i class="fas fa-lock"></i> Draft only — outreach is never sent automatically.
                    ${o.channel === 'UNKNOWN' ? ' No verified channel; use your own judgment.' : `Suggested channel: ${escapeHtml(o.channel)}.`}
                </div>`;
        }
    } catch (e) { /* outreach optional */ }

    if (!contacts.length && !outreachHTML) {
        block.innerHTML = `<div class="muted-note"><i class="fas fa-user-slash"></i>
            No verified professional contact could be matched to this posting.
            Hiring contact: UNKNOWN.</div>`;
        return;
    }

    const contactHTML = contacts.map(c => {
        const emailBadge = c.email_state === 'VERIFIED_PUBLIC'
            ? '<span class="pill pill-green">🗂 verified</span>'
            : (c.email_state === 'PATTERN_INFERRED'
                ? '<span class="pill pill-warn">pattern email</span>'
                : '<span class="pill pill-violet">no verified email</span>');
        return `
            <div class="v3contact">
                <span class="v3-name">${escapeHtml(c.contact_name || 'Contact')} ${emailBadge}</span>
                <span class="v3-role">${escapeHtml(c.contact_role || '')} · ${escapeHtml(c.contact_type || '')}</span>
                ${c.email ? `<span class="v3-email">${escapeHtml(c.email)}</span>` : ''}
                ${c.source_url ? `<span class="v3-meta">source: ${escapeHtml(c.source_url)}</span>` : ''}
            </div>`;
    }).join('');

    const comp = contacts.length
        ? '<br><div style="margin-top:8px"><i class="fas fa-user-tie"></i> <strong>Contact:</strong>' + contactHTML + '</div>'
        : '';
    block.innerHTML = comp + (outreachHTML ? `<div style="margin-top:10px"><strong>Outreach draft (working copy):</strong>${outreachHTML}</div>` : '');
}

async function openOutreachFor(contact, jobId) {
    // Open the job modal (which renders the contact + draft) for this job.
    if (jobId) { openJobModal(parseInt(jobId, 10)); }
}

async function toggleFavorite(btn, jobId) {
    const isFavorited = btn.classList.contains('favorited');

    try {
        await fetchAPI(`/jobs/${jobId}`, {
            method: 'PUT',
            body: JSON.stringify({ is_favorite: !isFavorited })
        });

        btn.classList.toggle('favorited');
    } catch (error) {
        console.error('Error toggling favorite:', error);
    }
}

async function updateJobStatus(jobId, status) {
    try {
        await fetchAPI(`/jobs/${jobId}`, {
            method: 'PUT',
            body: JSON.stringify({ application_status: status })
        });
    } catch (error) {
        console.error('Error updating job status:', error);
    }
}

async function saveJobNotes(jobId) {
    const notes = document.getElementById('jobNotes').value;
    
    try {
        await fetchAPI(`/jobs/${jobId}`, {
            method: 'PUT',
            body: JSON.stringify({ notes })
        });
        alert('Notes saved!');
    } catch (error) {
        console.error('Error saving notes:', error);
    }
}

function openJobUrl(event, url) {
    if (event && typeof event.stopPropagation === 'function') {
        event.stopPropagation();
    }
    if (url) {
        window.open(url, '_blank', 'noopener,noreferrer');
    }
}

// =============================================================================
// Shared helpers
// =============================================================================

function showToast(message, tone = 'info') {
    let host = document.getElementById('toastHost');
    if (!host) {
        host = document.createElement('div');
        host.id = 'toastHost';
        host.className = 'toast-host';
        document.body.appendChild(host);
    }
    const toast = document.createElement('div');
    toast.className = `toast toast-${tone}`;
    toast.textContent = message;
    host.appendChild(toast);
    setTimeout(() => toast.classList.add('visible'), 10);
    setTimeout(() => {
        toast.classList.remove('visible');
        setTimeout(() => toast.remove(), 300);
    }, 4200);
}

/** Kick off a search using the saved daily source list. */
async function startScrapeRun() {
    const checked = Array.from(
        document.querySelectorAll('input[name="source"]:checked')
    ).map(i => i.value);
    const keywords = Array.from(
        document.querySelectorAll('input[name="keyword"]:checked')
    ).map(i => i.value);
    return fetchAPI('/scrape/start', {
        method: 'POST',
        body: JSON.stringify({
            sources: checked.length ? checked : undefined,
            keywords: keywords.length ? keywords : undefined,
            min_match_score: 25,
        }),
    });
}

/** Poll scrape status until it finishes, then invoke the callback. */
function pollScrapeUntilDone(onDone) {
    const tick = async () => {
        try {
            const status = await fetchAPI('/scrape/status');
            if (status.status === 'running') {
                const progress = status.progress || {};
                const done = (progress.sources_done || []).length;
                showToastOnce(
                    `Searching… ${done}/${progress.sources_total || '?'} sources, ` +
                    `${progress.total_new_jobs || 0} new jobs`
                );
                setTimeout(tick, 2500);
                return;
            }
            if (status.status === 'failed') {
                showToast(status.error || 'Search failed', 'error');
            } else {
                const results = status.results || {};
                showToast(
                    `Search complete: ${results.total_new_jobs || 0} new jobs`, 'success'
                );
            }
            if (onDone) onDone(status);
        } catch (err) {
            setTimeout(tick, 4000);
        }
    };
    setTimeout(tick, 1500);
}

let _lastProgressToast = 0;
function showToastOnce(message) {
    const now = Date.now();
    if (now - _lastProgressToast < 9000) return;
    _lastProgressToast = now;
    showToast(message, 'info');
}

function initScraper() {
    document.getElementById('startScrape').addEventListener('click', async () => {
        const sources = Array.from(document.querySelectorAll('input[name="source"]:checked')).map(i => i.value);
        const keywords = Array.from(document.querySelectorAll('input[name="keyword"]:checked')).map(i => i.value);
        const locations = Array.from(document.querySelectorAll('input[name="location"]:checked')).map(i => i.value);
        const minMatchScore = parseInt(document.getElementById('minMatchScore')?.value || '30');
        
        if (!sources.length || !keywords.length) {
            alert('Please select at least one source and keyword');
            return;
        }
        
        const statusEl = document.getElementById('scraperStatus');
        const resultsEl = document.getElementById('scraperResults');
        const startBtn = document.getElementById('startScrape');
        
        statusEl.style.display = 'block';
        document.getElementById('statusText').textContent = 'Starting scrape in background…';
        resultsEl.style.display = 'none';
        startBtn.disabled = true;
        
        try {
            const start = await fetchAPI('/scrape/start', {
                method: 'POST',
                body: JSON.stringify({ sources, keywords, locations, min_match_score: minMatchScore })
            });

            if (start.status === 'completed' && start.results) {
                renderScrapeResults(start.results, sources, minMatchScore);
                startBtn.disabled = false;
                return;
            }

            // Poll until finished; refresh jobs periodically so new rows appear live
            let lastJobsRefresh = 0;
            const poll = async () => {
                try {
                    const st = await fetchAPI('/scrape/status');
                    const msg = st.message || 'Scraping…';
                    const prog = st.progress || {};
                    const done = (prog.sources_done || []).length;
                    const total = prog.sources_total || sources.length;
                    document.getElementById('statusText').textContent =
                        `${msg} (${done}/${total} sources · ${prog.total_new_jobs || 0} new)`;

                    const now = Date.now();
                    if (now - lastJobsRefresh > 8000) {
                        lastJobsRefresh = now;
                        try {
                            if (typeof loadJobs === 'function') await loadJobs();
                            if (typeof loadDashboard === 'function') await loadDashboard();
                        } catch (_) { /* ignore mid-scrape refresh errors */ }
                    }

                    if (st.status === 'running') {
                        setTimeout(poll, 2000);
                        return;
                    }

                    statusEl.style.display = 'none';
                    startBtn.disabled = false;

                    if (st.status === 'failed') {
                        alert('Scraping failed: ' + (st.error || st.message || 'unknown error'));
                        if (st.results) {
                            renderScrapeResults(st.results, sources, minMatchScore);
                        }
                        return;
                    }

                    const results = st.results || {
                        sources: {},
                        total_new_jobs: 0,
                        total_matched_jobs: 0,
                    };
                    renderScrapeResults(results, sources, minMatchScore);
                } catch (pollErr) {
                    console.error(pollErr);
                    document.getElementById('statusText').textContent =
                        'Waiting for scrape status… (retrying)';
                    setTimeout(poll, 3000);
                }
            };
            setTimeout(poll, 1500);
        } catch (error) {
            if (error.status === 409) {
                document.getElementById('statusText').textContent = 'Scrape already running…';
                statusEl.style.display = 'block';
                startBtn.disabled = true;
                const resume = async () => {
                    try {
                        const st = await fetchAPI('/scrape/status');
                        document.getElementById('statusText').textContent = st.message || 'Scraping…';
                        if (st.status === 'running') {
                            setTimeout(resume, 2000);
                            return;
                        }
                        statusEl.style.display = 'none';
                        startBtn.disabled = false;
                        if (st.results) renderScrapeResults(st.results, sources, minMatchScore);
                    } catch (_) {
                        setTimeout(resume, 3000);
                    }
                };
                setTimeout(resume, 1500);
                return;
            }
            statusEl.style.display = 'none';
            startBtn.disabled = false;
            alert('Error during scraping: ' + error.message);
        }
    });
}

function renderScrapeResults(results, sources, minMatchScore) {
    const statusEl = document.getElementById('scraperStatus');
    const resultsEl = document.getElementById('scraperResults');
    statusEl.style.display = 'none';
    resultsEl.style.display = 'block';

    const viewFreshJobs = () => {
        state.filters.dateFilter = 'week';
        if (sources.length === 1) {
            state.filters.source = sources[0];
            const sourceSelect = document.getElementById('sourceFilter');
            if (sourceSelect) sourceSelect.value = sources[0];
        } else {
            state.filters.source = '';
            const sourceSelect = document.getElementById('sourceFilter');
            if (sourceSelect) sourceSelect.value = '';
        }
        const dateSelect = document.getElementById('dateFilter');
        if (dateSelect) dateSelect.value = 'week';
        switchView('jobs');
    };

    document.getElementById('resultsContent').innerHTML = `
        <p><strong>Total New Jobs (${minMatchScore}%+ match):</strong> ${results.total_new_jobs || 0}</p>
        <p><strong>Total Matched Jobs:</strong> ${results.total_matched_jobs || 0}</p>
        <p><strong>Match Output Rate:</strong> ${calculateOutputRate(results)}%</p>
        <div style="margin-top: 12px; display: flex; gap: 10px; flex-wrap: wrap;">
            <button class="btn btn-primary" id="viewFreshJobsBtn">
                <i class="fas fa-bolt"></i>
                View Fresh Jobs (Last 7 Days)
            </button>
            <button class="btn btn-secondary" id="viewAllJobsBtn">
                <i class="fas fa-list"></i>
                View All Jobs
            </button>
        </div>
        <div style="margin-top: 12px;">
            ${Object.entries(results.sources || {}).map(([source, data]) => `
                <div style="padding: 8px; background: var(--bg-primary); border-radius: 8px; margin-bottom: 8px;">
                    <strong>${capitalizeFirst(source)}:</strong>
                    ${data.new_jobs || 0} new
                    ${data.matched_jobs != null ? `(${data.matched_jobs} matched / ${data.total_found || 0} found)` : ''}
                    ${data.error ? `<br><small style="color: var(--warning);">${escapeHtml(data.error)}</small>` : ''}
                    ${data.errors?.length ? `<br><small style="color: var(--danger);">Errors: ${data.errors.length}</small>` : ''}
                </div>
            `).join('')}
        </div>
    `;

    document.getElementById('viewFreshJobsBtn')?.addEventListener('click', (e) => {
        e.preventDefault();
        viewFreshJobs();
    });
    document.getElementById('viewAllJobsBtn')?.addEventListener('click', (e) => {
        e.preventDefault();
        state.filters.dateFilter = '';
        const dateSelect = document.getElementById('dateFilter');
        if (dateSelect) dateSelect.value = '';
        switchView('jobs');
    });

    // Auto-open fresh jobs so new data is visible without an extra click
    viewFreshJobs();
}

function initProfile() {
    document.getElementById('profileForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        
        const data = {
            name: document.getElementById('profileName').value,
            email: document.getElementById('profileEmail').value,
            github_url: document.getElementById('profileGithub').value,
            linkedin_url: document.getElementById('profileLinkedin').value,
            target_role: document.getElementById('profileRole').value,
            resume_path: document.getElementById('profileResume').value
        };
        
        try {
            await fetchAPI('/profile', {
                method: 'PUT',
                body: JSON.stringify(data)
            });
            // The sidebar reads the same record, so refresh it rather than
            // letting the two drift until the next page load.
            await loadSidebarProfile();
            showToast('Profile saved', 'success');
        } catch (error) {
            console.error('Error saving profile:', error);
            showToast(error.message || 'Could not save profile', 'error');
        }
    });

    document.getElementById('saveLocationPrefs')?.addEventListener('click', saveLocationPrefs);
}

const STATE_CHIP_POOL = [
    'MA', 'ME', 'CT', 'NJ', 'TX', 'NY', 'PA', 'MD', 'VA', 'DC',
    'NH', 'RI', 'VT', 'DE', 'NC', 'OH', 'TN', 'MN', 'AZ', 'UT', 'CO', 'IL', 'GA',
    'CA', 'WA', 'OR', 'FL', 'MI', 'WI',
];

function renderStateChips(containerId, selected) {
    const container = document.getElementById(containerId);
    if (!container) return;
    const chosen = new Set((selected || []).map((s) => String(s).toUpperCase()));
    container.innerHTML = STATE_CHIP_POOL.map((code) => `
        <label class="state-chip ${chosen.has(code) ? 'active' : ''}">
            <input type="checkbox" value="${code}" ${chosen.has(code) ? 'checked' : ''}>
            ${code}
        </label>
    `).join('');
    container.querySelectorAll('input').forEach((input) => {
        input.addEventListener('change', () => {
            input.closest('.state-chip').classList.toggle('active', input.checked);
        });
    });
}

function selectedChips(containerId) {
    return Array.from(document.querySelectorAll(`#${containerId} input:checked`))
        .map((el) => el.value);
}

async function saveLocationPrefs() {
    const payload = {
        location_preferences: {
            preferred_states: selectedChips('prefPreferredStates'),
            acceptable_states: selectedChips('prefAcceptableStates'),
            excluded_states: selectedChips('prefExcludedStates'),
            allow_remote_us: document.getElementById('prefRemoteUs')?.checked !== false,
            allow_hybrid: document.getElementById('prefHybrid')?.checked !== false,
            allow_relocation: document.getElementById('prefRelocation')?.checked !== false,
        },
    };
    try {
        await fetchAPI('/preferences', { method: 'PUT', body: JSON.stringify(payload) });
        alert('Location preferences saved. New searches will use them.');
    } catch (error) {
        console.error('Error saving location preferences:', error);
        alert('Could not save location preferences.');
    }
}

function renderProfileLists(profile) {
    const edu = document.getElementById('profileEducation');
    if (edu) {
        const rows = profile.education || [];
        edu.innerHTML = rows.length
            ? rows.map((e) => `<div class="profile-row"><strong>${escapeHtml(e.degree || '')}</strong> ${escapeHtml(e.field || '')} — ${escapeHtml(e.school || 'Unknown')}${e.gpa != null ? ` · GPA ${e.gpa}` : ''}${e.end_date ? ` · ${escapeHtml(e.end_date)}` : ''}</div>`).join('')
            : '<p class="muted-note">No education records stored.</p>';
    }
    const skills = document.getElementById('profileSkills');
    if (skills) {
        const rows = profile.skills || [];
        skills.innerHTML = rows.length
            ? rows.map((s) => `<span class="pill">${escapeHtml(s.name)}</span>`).join('')
            : '<p class="muted-note">No skills stored.</p>';
    }
    const exp = document.getElementById('profileExperience');
    if (exp) {
        const rows = profile.experience || [];
        exp.innerHTML = rows.length
            ? rows.map((e) => `<div class="profile-row"><strong>${escapeHtml(e.title)}</strong> · ${escapeHtml(e.company || 'Unknown')}${e.location ? ` · ${escapeHtml(e.location)}` : ''}<div class="muted-note">${escapeHtml(e.description || '')}</div></div>`).join('')
            : '<p class="muted-note">No experience records stored.</p>';
    }
    const projects = document.getElementById('profileProjects');
    if (projects) {
        const rows = profile.projects || [];
        projects.innerHTML = rows.length
            ? rows.map((p) => `<div class="profile-row"><strong>${escapeHtml(p.name)}</strong><div class="muted-note">${escapeHtml(p.description || '')}</div></div>`).join('')
            : '<p class="muted-note">No projects stored. Add them in the database if you want them used in application prep — they will not be invented.</p>';
    }
}

async function loadProfile() {
    try {
        const profile = await fetchAPI('/profile');
        
        if (profile) {
            document.getElementById('profileName').value = profile.name || '';
            document.getElementById('profileEmail').value = profile.email || '';
            document.getElementById('profileGithub').value = profile.github_url || '';
            document.getElementById('profileLinkedin').value = profile.linkedin_url || '';
            document.getElementById('profileRole').value = profile.target_role || '';
            document.getElementById('profileResume').value = profile.resume_path || '';
            renderProfileLists(profile);
            const loc = (profile.preferences && profile.preferences.location_preferences) || {};
            renderStateChips('prefPreferredStates', loc.preferred_states);
            renderStateChips('prefAcceptableStates', loc.acceptable_states);
            renderStateChips('prefExcludedStates', loc.excluded_states);
            const remote = document.getElementById('prefRemoteUs');
            if (remote) remote.checked = loc.allow_remote_us !== false;
            const hybrid = document.getElementById('prefHybrid');
            if (hybrid) hybrid.checked = loc.allow_hybrid !== false;
            const reloc = document.getElementById('prefRelocation');
            if (reloc) reloc.checked = loc.allow_relocation !== false;
        }
    } catch (error) {
        console.error('Error loading profile:', error);
    }
}

async function fetchAPI(endpoint, options = {}) {
    const url = `${API_BASE}${endpoint}`;
    const config = {
        headers: {
            'Content-Type': 'application/json',
            ...options.headers
        },
        ...options
    };
    
    const response = await fetch(url, config);
    let data = null;
    try {
        data = await response.json();
    } catch (_) {
        data = null;
    }

    if (!response.ok) {
        const detail = (data && (data.error || data.message)) || `API error: ${response.status}`;
        const err = new Error(detail);
        err.status = response.status;
        err.data = data;
        throw err;
    }
    
    return data;
}

function getCompanyInitials(company) {
    if (!company) return '?';
    return company.split(' ').slice(0, 2).map(w => w[0]).join('').toUpperCase();
}

// The API sends UTC-aware ISO strings. This also repairs a bare naive string
// defensively: `new Date('2026-09-07T17:30:00')` is read as *local* time, and
// on a UTC-5 machine that put every timestamp hours in the future, so
// everything rendered as "Just now".
function parseApiDate(dateStr) {
    if (!dateStr) return null;
    const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(dateStr);
    const date = new Date(hasZone ? dateStr : `${dateStr}Z`);
    return Number.isNaN(date.getTime()) ? null : date;
}

function formatDate(dateStr) {
    const date = parseApiDate(dateStr);
    if (!date) return 'Unknown';
    const diff = Date.now() - date.getTime();

    // A timestamp in the future means clock skew, not a fresh event. Say so
    // rather than reporting it as "just now".
    if (diff < -60 * 1000) {
        return date.toLocaleString('en-US',
            { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
    }

    const minutes = Math.floor(diff / (1000 * 60));
    const hours = Math.floor(diff / (1000 * 60 * 60));
    const days = Math.floor(diff / (1000 * 60 * 60 * 24));

    if (minutes < 1) return 'Just now';
    if (minutes < 60) return `${minutes}m ago`;
    if (hours < 24) return `${hours}h ago`;
    if (days < 7) return `${days}d ago`;

    return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

function capitalizeFirst(str) {
    return str.charAt(0).toUpperCase() + str.slice(1);
}

function escapeHtml(str) {
    if (!str) return '';
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
}

function escapeAttr(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

function calculateOutputRate(results) {
    const sourceData = Object.values(results.sources || {});
    const totalFound = sourceData.reduce((sum, source) => sum + (source.total_found || 0), 0);
    if (!totalFound) return 0;
    const matched = results.total_matched_jobs || 0;
    return ((matched / totalFound) * 100).toFixed(2);
}

function debounce(func, wait) {
    let timeout;
    return function executedFunction(...args) {
        const later = () => {
            clearTimeout(timeout);
            func(...args);
        };
        clearTimeout(timeout);
        timeout = setTimeout(later, wait);
    };
}

// NUWorks Login Flow
const nuworksState = {
    isLoggedIn: false,
    isLoggingIn: false
};

// DORMANT: NUWorks is off by default (NUWORKS_ENABLED=false) and its markup is
// not in index.html, so nothing calls initNUWorks() and these handlers never
// bind. The backend routes (/api/nuworks/*) are still live, so this is kept
// rather than deleted — re-adding the markup and calling initNUWorks() from
// DOMContentLoaded is all it needs. Every lookup below is null-guarded.
function initNUWorks() {
    const startLoginBtn = document.getElementById('nuworksStartLogin');
    const checkDuoBtn = document.getElementById('nuworksCheckDuo');
    const scrapeJobsBtn = document.getElementById('nuworksScrapeJobs');
    const closeBtn = document.getElementById('nuworksClose');
    
    if (startLoginBtn) {
        startLoginBtn.addEventListener('click', startNUWorksLogin);
    }
    if (checkDuoBtn) {
        checkDuoBtn.addEventListener('click', checkNUWorksDuo);
    }
    if (scrapeJobsBtn) {
        scrapeJobsBtn.addEventListener('click', scrapeNUWorksJobs);
    }
    if (closeBtn) {
        closeBtn.addEventListener('click', closeNUWorksSession);
    }
}

async function startNUWorksLogin() {
    const username = document.getElementById('nuworksUsername').value;
    const password = document.getElementById('nuworksPassword').value;
    
    if (!username || !password) {
        updateNUWorksStatus('error', 'Please enter your Northeastern email and password');
        return;
    }
    
    const startBtn = document.getElementById('nuworksStartLogin');
    const checkDuoBtn = document.getElementById('nuworksCheckDuo');
    const closeBtn = document.getElementById('nuworksClose');
    
    startBtn.disabled = true;
    updateNUWorksStatus('waiting', 'Opening browser and entering credentials...');
    
    try {
        const result = await fetchAPI('/nuworks/login/start', {
            method: 'POST',
            body: JSON.stringify({ username, password })
        });
        
        if (result.status === 'waiting_duo') {
            updateNUWorksStatus('waiting', result.message);
            checkDuoBtn.style.display = 'inline-flex';
            closeBtn.style.display = 'inline-flex';
            nuworksState.isLoggingIn = true;
        } else if (result.status === 'error') {
            updateNUWorksStatus('error', result.message);
            startBtn.disabled = false;
        }
    } catch (error) {
        updateNUWorksStatus('error', 'Failed to start login: ' + error.message);
        startBtn.disabled = false;
    }
}

async function checkNUWorksDuo() {
    const checkDuoBtn = document.getElementById('nuworksCheckDuo');
    const scrapeJobsBtn = document.getElementById('nuworksScrapeJobs');
    const startBtn = document.getElementById('nuworksStartLogin');
    
    checkDuoBtn.disabled = true;
    updateNUWorksStatus('waiting', 'Checking login status...');
    
    try {
        const result = await fetchAPI('/nuworks/login/check');
        
        if (result.status === 'logged_in') {
            updateNUWorksStatus('success', result.message);
            nuworksState.isLoggedIn = true;
            nuworksState.isLoggingIn = false;
            checkDuoBtn.style.display = 'none';
            scrapeJobsBtn.style.display = 'inline-flex';
        } else if (result.status === 'waiting_duo') {
            updateNUWorksStatus('waiting', result.message + ' Please complete Duo authentication in the browser window.');
            checkDuoBtn.disabled = false;
        } else {
            updateNUWorksStatus('error', result.message);
            checkDuoBtn.disabled = false;
        }
    } catch (error) {
        updateNUWorksStatus('error', 'Failed to check status: ' + error.message);
        checkDuoBtn.disabled = false;
    }
}

async function scrapeNUWorksJobs() {
    const scrapeJobsBtn = document.getElementById('nuworksScrapeJobs');
    
    scrapeJobsBtn.disabled = true;
    updateNUWorksStatus('waiting', 'Scraping NUWorks jobs... This may take a few minutes.');
    
    const keywords = Array.from(document.querySelectorAll('input[name="keyword"]:checked')).map(i => i.value);
    const locations = Array.from(document.querySelectorAll('input[name="location"]:checked')).map(i => i.value);
    
    try {
        const result = await fetchAPI('/nuworks/scrape', {
            method: 'POST',
            body: JSON.stringify({ 
                keywords: keywords.length ? keywords : undefined,
                locations: locations.length ? locations : undefined
            })
        });
        
        if (result.status === 'success') {
            updateNUWorksStatus('success', `${result.message}! Refresh the dashboard to see new jobs.`);
        } else {
            updateNUWorksStatus('error', result.message);
        }
    } catch (error) {
        updateNUWorksStatus('error', 'Failed to scrape jobs: ' + error.message);
    }
    
    scrapeJobsBtn.disabled = false;
}

async function closeNUWorksSession() {
    try {
        await fetchAPI('/nuworks/close', { method: 'POST' });
        
        nuworksState.isLoggedIn = false;
        nuworksState.isLoggingIn = false;
        
        document.getElementById('nuworksStartLogin').disabled = false;
        document.getElementById('nuworksCheckDuo').style.display = 'none';
        document.getElementById('nuworksScrapeJobs').style.display = 'none';
        document.getElementById('nuworksClose').style.display = 'none';
        
        updateNUWorksStatus('success', 'NUWorks session closed');
        
        setTimeout(() => {
            document.getElementById('nuworksStatus').style.display = 'none';
        }, 2000);
    } catch (error) {
        updateNUWorksStatus('error', 'Failed to close session: ' + error.message);
    }
}

function updateNUWorksStatus(type, message) {
    const statusDiv = document.getElementById('nuworksStatus');
    const badge = document.getElementById('nuworksStatusBadge');
    const text = document.getElementById('nuworksStatusText');
    
    statusDiv.style.display = 'block';
    badge.className = 'status-badge ' + type;
    
    let icon = 'fa-spinner fa-spin';
    if (type === 'success') icon = 'fa-check-circle';
    if (type === 'error') icon = 'fa-exclamation-circle';
    if (type === 'waiting') icon = 'fa-spinner fa-spin';
    
    badge.innerHTML = `<i class="fas ${icon}"></i><span>${message}</span>`;
}
