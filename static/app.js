'use strict';
// Marksman UI. No inline handlers (strict CSP), API data only via textContent.

(function () {
    const $ = (id) => document.getElementById(id);
    const TOKEN_KEY = 'marksman-token';
    const ADMIN_KEY = 'marksman-admin';   // admin session: sessionStorage, ends with the tab
    const THEME_KEY = 'theme';
    const VIEW_KEY = 'view';             // 'tiles' (default) or 'list', per browser
    const DEFAULT_NAME = 'Marksman';
    const PAGE_SIZE = 50;
    const MAX_ICON = 256 * 1024;
    const SAFE_SCHEMES = ['http:', 'https:', 'ftp:', 'mailto:'];

    let filter = { q: '', tag: '', starred: false };
    let page = 1;
    let loaded = [];
    let pendingIcon = null;      // data URL chosen in the edit form
    let removeIcon = false;
    let loadSeq = 0;
    const iconCache = new Map(); // icon id -> Promise<object URL|null>
    // Admin mode: without admin password on the server everyone may edit.
    let role = { adminEnabled: false, canEdit: false };

    // ---- storage (may be blocked) -----------------------------------------
    function store(key, value) {
        try {
            if (value === undefined) return localStorage.getItem(key);
            if (value === null) localStorage.removeItem(key);
            else localStorage.setItem(key, value);
        } catch (e) { /* private mode */ }
        return null;
    }
    function session(value) {
        try {
            if (value === undefined) return sessionStorage.getItem(ADMIN_KEY);
            if (value === null) sessionStorage.removeItem(ADMIN_KEY);
            else sessionStorage.setItem(ADMIN_KEY, value);
        } catch (e) { /* private mode */ }
        return null;
    }

    // ---- token ------------------------------------------------------------
    (function takeTokenFromHash() {
        const m = location.hash.match(/(?:^#|&)token=([^&]+)/);
        if (m) {
            store(TOKEN_KEY, decodeURIComponent(m[1]));
            history.replaceState(null, '', location.pathname + location.search);
        }
    })();

    // ---- theme ------------------------------------------------------------
    function applyTheme(t) { document.documentElement.setAttribute('data-theme', t); }
    applyTheme(store(THEME_KEY) ||
        (window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'));
    function toggleTheme() {
        const t = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        applyTheme(t);
        store(THEME_KEY, t);
    }

    // ---- API --------------------------------------------------------------
    class ApiError extends Error {
        constructor(status, message) { super(message); this.status = status; }
    }

    async function request(url, opts = {}) {
        const headers = Object.assign({}, opts.headers);
        const token = store(TOKEN_KEY);
        if (token) headers['X-Marksman-Token'] = token;
        const admin = session();
        if (admin) headers['X-Marksman-Admin'] = admin;
        if (opts.json !== undefined) {
            headers['Content-Type'] = 'application/json';
            opts = Object.assign({}, opts, { body: JSON.stringify(opts.json) });
        }
        const r = await fetch(url, Object.assign({}, opts, { headers, credentials: 'same-origin' }));
        if (r.status === 401) {
            showTokenModal();
            throw new ApiError(401, 'Access token missing or wrong.');
        }
        if (!r.ok) {
            let msg = 'Request failed (' + r.status + ')';
            try { const j = await r.json(); if (j && j.error) msg = j.error; } catch (e) { /* not JSON */ }
            if (r.status === 403 && /admin login/i.test(msg)) {
                // Session expired or server restarted: log in again.
                session(null);
                setRole({ adminEnabled: true, canEdit: false });
                showAdminModal();
            }
            throw new ApiError(r.status, msg);
        }
        return r;
    }
    const api = async (url, opts) => (await request(url, opts)).json();

    function setStatus(text, isError) {
        const s = $('status');
        s.textContent = text || '';
        s.classList.toggle('error', !!isError);
    }
    function fail(e) { if (!(e instanceof ApiError && e.status === 401)) setStatus(e.message, true); }

    // ---- icons --------------------------------------------------------------
    function hostOf(url) {
        try { const u = new URL(url); return u.hostname || u.pathname || url; } catch (e) { return url || ''; }
    }
    function letterIcon(b, cls) {
        const host = hostOf(b.url).replace(/^www\./, '');
        const span = document.createElement('span');
        let h = 0;
        for (const ch of host) h = (h * 31 + ch.codePointAt(0)) >>> 0;
        span.className = cls + ' c' + (h % 8);
        span.textContent = (Array.from(b.title || host)[0] || '?');
        span.setAttribute('aria-hidden', 'true');
        return span;
    }
    function iconUrl(id) {
        if (!iconCache.has(id)) {
            iconCache.set(id, request('/api/icons/' + id)
                .then((r) => r.blob())
                .then((blob) => URL.createObjectURL(blob))
                .catch(() => null));
        }
        return iconCache.get(id);
    }
    function iconElement(b, cls = 'bm-favicon') {
        const fallback = letterIcon(b, cls);
        if (!b.icon_id) return fallback;
        iconUrl(b.icon_id).then((src) => {
            if (!src || !fallback.isConnected) return;
            const img = document.createElement('img');
            img.className = cls;
            img.alt = '';
            img.src = src;
            img.addEventListener('error', () => img.replaceWith(letterIcon(b, cls)));
            fallback.replaceWith(img);
        });
        return fallback;
    }

    // ---- rendering ----------------------------------------------------------
    function safeHref(url) {
        try { return SAFE_SCHEMES.includes(new URL(url).protocol) ? url : null; } catch (e) { return null; }
    }
    function el(tag, cls, text) {
        const e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text !== undefined) e.textContent = text;
        return e;
    }
    function button(cls, text, title, onClick) {
        const b = el('button', cls, text);
        b.type = 'button';
        if (title) { b.title = title; b.setAttribute('aria-label', title); }
        b.addEventListener('click', onClick);
        return b;
    }

    // ---- view: tiles (default) or list --------------------------------------
    let view = store(VIEW_KEY) === 'list' ? 'list' : 'tiles';

    function applyView() {
        $('bmList').classList.toggle('tiles', view === 'tiles');
        $('viewBtn').textContent = view === 'tiles' ? '☰' : '▦';
        $('viewBtn').title = view === 'tiles' ? 'Show as list' : 'Show as tiles';
        $('viewBtn').setAttribute('aria-label', $('viewBtn').title);
    }
    function toggleView() {
        view = view === 'tiles' ? 'list' : 'tiles';
        store(VIEW_KEY, view);
        applyView();
        load(false);
    }

    function editActions(b, cls) {
        const actions = el('div', cls);
        if (role.canEdit) {
            actions.appendChild(button('star-btn' + (b.starred ? ' starred' : ''), b.starred ? '⭐' : '☆',
                b.starred ? 'Unstar' : 'Star', () => toggleStar(b)));
            actions.appendChild(button('btn btn-sm btn-ghost', '✏️', 'Edit', () => editBookmark(b.id)));
            actions.appendChild(button('btn btn-sm btn-danger', '🗑', 'Delete', () => deleteBookmark(b)));
        } else if (b.starred) {
            const star = el('span', 'star-btn starred', '⭐');
            star.title = 'Starred';
            actions.appendChild(star);
        }
        return actions;
    }

    function tile(b) {
        const wrap = el('div', 'tile-wrap');
        const href = safeHref(b.url);
        const t = el(href ? 'a' : 'div', 'tile');
        if (href) { t.href = href; t.target = '_blank'; t.rel = 'noopener noreferrer'; }
        t.title = b.title && b.title !== b.url ? b.title + '\n' + b.url : b.url;
        t.appendChild(iconElement(b, 'tile-icon'));
        t.appendChild(el('span', 'tile-title', b.title || hostOf(b.url)));
        wrap.appendChild(t);
        wrap.appendChild(editActions(b, 'tile-actions'));
        return wrap;
    }

    function card(b) {
        if (view === 'tiles') return tile(b);
        const c = el('div', 'bm-card');
        c.appendChild(iconElement(b));
        const info = el('div', 'bm-info');
        const href = safeHref(b.url);
        const title = el(href ? 'a' : 'span', 'bm-title', b.title || b.url);
        if (href) { title.href = href; title.target = '_blank'; title.rel = 'noopener noreferrer'; }
        info.appendChild(title);
        info.appendChild(el('div', 'bm-url', b.url));
        if (b.description) info.appendChild(el('div', 'bm-desc', b.description));
        if (b.tags) {
            const tags = el('div', 'bm-tags');
            b.tags.split(',').map((t) => t.trim()).filter(Boolean).forEach((t) => {
                tags.appendChild(button('bm-tag', t, '', () => filterByTag(t)));
            });
            info.appendChild(tags);
        }
        c.appendChild(info);
        c.appendChild(editActions(b, 'bm-actions'));
        return c;
    }

    async function load(append) {
        const seq = ++loadSeq;
        page = append ? page + 1 : 1;
        const p = new URLSearchParams({ page: String(page), limit: String(PAGE_SIZE) });
        if (filter.q) p.set('q', filter.q);
        if (filter.tag) p.set('tag', filter.tag);
        if (filter.starred) p.set('starred', 'true');
        let data;
        try { data = await api('/api/bookmarks?' + p.toString()); } catch (e) { fail(e); return; }
        if (seq !== loadSeq) return;            // a newer request is underway
        loaded = append ? loaded.concat(data.bookmarks) : data.bookmarks;
        const list = $('bmList');
        if (!append) list.replaceChildren();
        data.bookmarks.forEach((b) => list.appendChild(card(b)));

        $('countAll').textContent = data.counts.all || '';
        $('countStarred').textContent = data.counts.starred || '';
        const filtered = filter.q || filter.tag || filter.starred;
        $('emptyState').classList.toggle('hidden', loaded.length > 0);
        $('emptyText').textContent = filtered ? 'Nothing found.' : 'No bookmarks yet. Add one!';
        $('moreBox').classList.toggle('hidden', loaded.length >= data.total);
        setStatus(filtered && data.total ? data.total + ' found' : '');
    }

    async function loadTags() {
        let tags;
        try { tags = await api('/api/tags'); } catch (e) { fail(e); return; }
        const box = $('tagList');
        box.replaceChildren();
        tags.forEach((t) => {
            const item = button('tag-item' + (filter.tag.toLowerCase() === t.name.toLowerCase() ? ' active' : ''),
                undefined, '', () => filterByTag(t.name));
            item.appendChild(el('span', '', t.name));
            item.appendChild(el('span', 'tag-count', String(t.count)));
            box.appendChild(item);
        });
    }

    function refresh() { load(false); loadTags(); }

    // ---- filters ------------------------------------------------------------
    function setNav(id) {
        document.querySelectorAll('.nav-item').forEach((n) => n.classList.toggle('active', n.id === id));
    }
    function filterAll() {
        filter = { q: '', tag: '', starred: false };
        $('searchInput').value = '';
        setNav('navAll');
        refresh();
    }
    function filterStarred() {
        filter = { q: filter.q, tag: '', starred: true };
        setNav('navStarred');
        refresh();
    }
    function filterByTag(tag) {
        if (filter.tag.toLowerCase() === tag.toLowerCase()) { filter.tag = ''; }
        else { filter.tag = tag; }
        setNav(filter.starred ? 'navStarred' : (filter.tag ? '' : 'navAll'));
        refresh();
    }
    let searchTimer;
    function debounceSearch() {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => { filter.q = $('searchInput').value.trim(); load(false); }, 300);
    }

    // ---- modals -------------------------------------------------------------
    function openModal(id) { $(id).classList.add('active'); }
    function closeModal(id) { $(id).classList.remove('active'); }
    function closeAll() { ['editModal', 'importModal', 'adminModal', 'settingsModal'].forEach(closeModal); }

    // ---- name of the tool (set by the admin) --------------------------------
    function applyName(name) {
        name = name || DEFAULT_NAME;
        $('logoText').textContent = name;
        document.title = name + ' — Bookmarks';
    }

    function showSettings() {
        $('settingsName').value = $('logoText').textContent;
        $('settingsError').textContent = '';
        openModal('settingsModal');
        $('settingsName').focus();
    }

    async function saveSettings(ev) {
        ev.preventDefault();
        try {
            const r = await api('/api/settings', { method: 'PUT', json: { name: $('settingsName').value } });
            applyName(r.name);
        } catch (e) {
            $('settingsError').textContent = e.message;
            return;
        }
        closeModal('settingsModal');
    }

    // ---- admin mode ---------------------------------------------------------
    function setRole(r) {
        const changed = r.canEdit !== role.canEdit;
        role = r;
        $('addBtn').classList.toggle('hidden', !role.canEdit);
        $('importBtn').classList.toggle('hidden', !role.canEdit);
        $('adminBtn').classList.toggle('hidden', !role.adminEnabled);
        $('adminBtn').textContent = role.canEdit ? '🔓 Logout' : '🔒 Admin';
        $('adminBtn').title = role.canEdit ? 'Log out as admin' : 'Admin login';
        // Settings (name of the tool) for whoever may edit: the admin, or everyone
        // when no admin password is set (same rule as on the server).
        $('settingsBtn').classList.toggle('hidden', !role.canEdit);
        if (!role.canEdit) closeModal('editModal');
        if (!role.canEdit) closeModal('importModal');
        return changed;
    }

    async function loadInfo() {
        try {
            const info = await api('/api/info');
            applyName(info.name);
            if (info.admin_enabled && !info.can_edit) session(null);
            return setRole({ adminEnabled: !!info.admin_enabled, canEdit: !!info.can_edit });
        } catch (e) { fail(e); return false; }
    }

    function showAdminModal() {
        if ($('adminModal').classList.contains('active')) return;
        $('adminPassword').value = '';
        $('adminError').textContent = '';
        openModal('adminModal');
        $('adminPassword').focus();
    }

    async function adminLogin(ev) {
        ev.preventDefault();
        const password = $('adminPassword').value;
        if (!password) return;
        try {
            const r = await api('/api/admin/login', { method: 'POST', json: { password } });
            session(r.session);
        } catch (e) {
            $('adminError').textContent = e.message;
            $('adminPassword').select();
            return;
        }
        $('adminPassword').value = '';
        closeModal('adminModal');
        await loadInfo();
        refresh();
    }

    async function adminButton() {
        if (!role.canEdit) { showAdminModal(); return; }
        try { await api('/api/admin/logout', { method: 'POST', json: {} }); } catch (e) { /* ignore */ }
        session(null);
        await loadInfo();
        refresh();
    }

    function showTokenModal() {
        if ($('tokenModal').classList.contains('active')) return;
        $('tokenInput').value = '';
        openModal('tokenModal');
        $('tokenInput').focus();
    }

    function setPreview(src, b) {
        const box = $('iconPreview');
        box.replaceChildren();
        box.className = 'icon-preview';
        if (src) {
            const img = document.createElement('img');
            img.alt = '';
            img.src = src;
            box.appendChild(img);
        } else if (b && b.url) {
            const l = letterIcon(b, 'icon-preview');
            box.className = l.className;
            box.textContent = l.textContent;
        }
        $('iconRemove').classList.toggle('hidden', !src);
    }

    function fillForm(b) {
        $('editError').textContent = '';
        $('editId').value = b ? b.id : '';
        $('editUrl').value = b ? b.url : '';
        $('editTitle').value = b ? b.title : '';
        $('editDesc').value = b ? b.description : '';
        $('editTags').value = b ? b.tags.split(',').join(', ') : '';
        $('editIconFile').value = '';
        pendingIcon = null;
        removeIcon = false;
        setPreview(null, b);
        if (b && b.icon_id) iconUrl(b.icon_id).then((src) => { if (src && !pendingIcon && !removeIcon) setPreview(src, b); });
    }

    function showAddModal() {
        $('modalTitle').textContent = 'Add Bookmark';
        fillForm(null);
        openModal('editModal');
        $('editUrl').focus();
    }

    async function editBookmark(id) {
        let b;
        try { b = await api('/api/bookmarks/' + id); } catch (e) { fail(e); return; }
        $('modalTitle').textContent = 'Edit Bookmark';
        fillForm(b);
        openModal('editModal');
    }

    function onIconFile() {
        const file = $('editIconFile').files[0];
        $('editError').textContent = '';
        if (!file) return;
        if (file.size > MAX_ICON) {
            $('editError').textContent = 'Icon is larger than 256 KB.';
            $('editIconFile').value = '';
            return;
        }
        const reader = new FileReader();
        reader.addEventListener('load', () => {
            pendingIcon = String(reader.result);
            removeIcon = false;
            setPreview(pendingIcon);
        });
        reader.addEventListener('error', () => { $('editError').textContent = 'File could not be read.'; });
        reader.readAsDataURL(file);
    }

    function onIconRemove() {
        pendingIcon = null;
        removeIcon = true;
        $('editIconFile').value = '';
        setPreview(null, { url: $('editUrl').value, title: $('editTitle').value });
    }

    async function saveBookmark(ev) {
        ev.preventDefault();
        const id = $('editId').value;
        const body = {
            url: $('editUrl').value.trim(),
            title: $('editTitle').value,
            description: $('editDesc').value,
            tags: $('editTags').value,
        };
        if (!body.url) { $('editError').textContent = 'URL is required.'; $('editUrl').focus(); return; }
        try {
            const saved = id
                ? await api('/api/bookmarks/' + id, { method: 'PUT', json: body })
                : await api('/api/bookmarks', { method: 'POST', json: body });
            if (pendingIcon) {
                await api('/api/bookmarks/' + saved.id + '/icon', { method: 'PUT', json: { data: pendingIcon } });
            } else if (removeIcon && saved.icon_id) {
                await api('/api/bookmarks/' + saved.id + '/icon', { method: 'DELETE' });
            }
        } catch (e) {
            $('editError').textContent = e.message;
            return;
        }
        closeModal('editModal');
        refresh();
    }

    async function deleteBookmark(b) {
        if (!confirm('Delete "' + (b.title || b.url) + '"?')) return;
        try { await api('/api/bookmarks/' + b.id, { method: 'DELETE' }); } catch (e) { fail(e); return; }
        refresh();
    }

    async function toggleStar(b) {
        try { await api('/api/bookmarks/' + b.id, { method: 'PUT', json: { starred: !b.starred } }); }
        catch (e) { fail(e); return; }
        load(false);
    }

    // ---- import / export ----------------------------------------------------
    function showImportModal() {
        $('importResult').textContent = '';
        $('importFile').value = '';
        openModal('importModal');
    }

    async function doImport() {
        const file = $('importFile').files[0];
        if (!file) return;
        const btn = $('importDo');
        btn.disabled = true;
        $('importResult').textContent = 'Importing…';
        try {
            const content = await file.text();
            const d = await api('/api/import', { method: 'POST', json: { content } });
            let msg = '✅ Imported ' + d.imported + ' of ' + d.total_found + ' bookmarks';
            const extra = [];
            if (d.duplicates) extra.push(d.duplicates + ' already present');
            if (d.skipped) extra.push(d.skipped + ' skipped (invalid or unsupported URL)');
            if (extra.length) msg += ' (' + extra.join(', ') + ')';
            $('importResult').textContent = msg;
            refresh();
        } catch (e) {
            $('importResult').textContent = '❌ ' + e.message;
        } finally {
            btn.disabled = false;
        }
    }

    async function doExport() {
        try {
            const r = await request('/api/export');
            const blob = await r.blob();
            const m = /filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') || '');
            const a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = m ? m[1] : 'marksman.json';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(a.href), 10000);
        } catch (e) { fail(e); }
    }

    // ---- wiring -------------------------------------------------------------
    function init() {
        $('logo').addEventListener('click', filterAll);
        $('searchInput').addEventListener('input', debounceSearch);
        $('addBtn').addEventListener('click', showAddModal);
        $('importBtn').addEventListener('click', showImportModal);
        $('exportBtn').addEventListener('click', doExport);
        $('themeBtn').addEventListener('click', toggleTheme);
        $('adminBtn').addEventListener('click', adminButton);
        $('adminForm').addEventListener('submit', adminLogin);
        $('adminCancel').addEventListener('click', () => closeModal('adminModal'));
        $('viewBtn').addEventListener('click', toggleView);
        $('settingsBtn').addEventListener('click', showSettings);
        $('settingsForm').addEventListener('submit', saveSettings);
        $('settingsCancel').addEventListener('click', () => closeModal('settingsModal'));
        $('settingsReset').addEventListener('click', () => { $('settingsName').value = ''; });
        applyView();
        $('navAll').addEventListener('click', filterAll);
        $('navStarred').addEventListener('click', filterStarred);
        $('moreBtn').addEventListener('click', () => load(true));

        $('editForm').addEventListener('submit', saveBookmark);
        $('editCancel').addEventListener('click', () => closeModal('editModal'));
        $('editIconFile').addEventListener('change', onIconFile);
        $('iconRemove').addEventListener('click', onIconRemove);
        $('importCancel').addEventListener('click', () => closeModal('importModal'));
        $('importDo').addEventListener('click', doImport);
        $('tokenForm').addEventListener('submit', (ev) => {
            ev.preventDefault();
            const t = $('tokenInput').value.trim();
            if (!t) return;
            store(TOKEN_KEY, t);
            closeModal('tokenModal');
            iconCache.clear();
            setStatus('');
            loadInfo().then(refresh);
        });

        ['editModal', 'importModal', 'adminModal', 'settingsModal'].forEach((id) => {
            $(id).addEventListener('mousedown', (ev) => { if (ev.target === ev.currentTarget) closeModal(id); });
        });
        document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeAll(); });

        loadInfo().then(refresh);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
