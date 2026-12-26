"use strict";

/* =====================================================
   DAFTAR ALAMAT
   Frontend Hybrid: Backend Flask API (SQLite) + IndexedDB Offline Cache
   Version: 4.0 (Auto Natural Sort, Sticky Toolbar,
                 Dashboard Workspace with Accordions, Admin Category Rename/Delete,
                 Guest Without Categories, Historical Log Pagination 10/page,
                 Clear Confirmation Dialogs)
===================================================== */

(() => {
  const DB_NAME = "DaftarAlamatDB";
  const DB_VERSION = 3;

  const STORES = {
    addresses: "addresses",
    details: "personalDetails",
    changes: "changeQueue",
    categories: "categories"
  };

  const SESSION_KEY = "daftarAlamatSession";
  const TOKEN_KEY = "daftarAlamatToken";
  const GUEST_WORKSPACE_KEY = "daftarAlamatGuestWorkspace";
  const API_BASE_KEY = "daftarAlamatApiBase";
  const MAX_LOG_AGE_MS = 14 * 24 * 60 * 60 * 1000;
  const LOGS_PER_PAGE = 10;

  const DEFAULT_API_BASE =
    window.DA_API_BASE ||
    (location.protocol.startsWith("http") &&
    (location.hostname === "127.0.0.1" || location.hostname === "localhost")
      ? (location.port === "5000" ? location.origin : `${location.protocol}//${location.hostname}:5000`)
      : "http://127.0.0.1:5000");

  const EYE_OPEN_SVG = `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>`;
  const EYE_CLOSED_SVG = `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>`;
  const EDIT_ICON_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`;
  const TRASH_ICON_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>`;

  const ACTION_LABELS = {
    create_address: "Tambah Alamat",
    update_address: "Ubah Alamat",
    delete_address: "Hapus Permanen",
    block_address_team: "Blokir Tim",
    restore_address_team: "Pulihkan Tim",
    create_user: "Tambah Akun",
    update_user: "Ubah Akun",
    delete_user: "Hapus Akun",
    create_category: "Tambah Kategori",
    update_category: "Ubah Kategori",
    delete_category: "Hapus Kategori",
    restore: "Restore Backup",
    sync: "Sinkronisasi"
  };

  let db = null;
  let session = null;
  let authToken = null;
  let authMode = "login"; // "login" | "register-admin"
  let addresses = [];
  let personalDetails = [];
  let categories = [];
  let activityLogs = [];
  let logsCurrentPage = 1;
  let users = [];
  let blockedPersonal = [];
  let blockedTeam = [];
  let workspaceSummary = null;
  let editingId = null;
  let activeDetailId = null;
  let activeCategory = "semua";
  let pendingBackupData = null;
  let pendingConfirmAction = null;
  let isSyncing = false;
  const expandedAccordions = new Set();

  // Rate limit client-side untuk searchbar
  const searchTimestamps = [];
  let searchDebounceTimer = null;
  let searchBlockedUntil = 0;

  const $ = id => document.getElementById(id);

  const uid = () =>
    crypto.randomUUID
      ? crypto.randomUUID()
      : Date.now() + "-" + Math.random().toString(36).slice(2);

  const now = () => new Date().toISOString();

  /* ================= SAFE LOCALSTORAGE HELPERS ================= */
  function safeStorageGet(key) {
    try {
      return localStorage.getItem(key);
    } catch (err) {
      console.warn(`[Storage] Gagal membaca key "${key}":`, err);
      return null;
    }
  }

  function safeStorageSet(key, value) {
    try {
      localStorage.setItem(key, value);
      return true;
    } catch (err) {
      console.warn(`[Storage] Gagal menyimpan key "${key}":`, err);
      return false;
    }
  }

  function safeStorageRemove(key) {
    try {
      localStorage.removeItem(key);
      return true;
    } catch (err) {
      console.warn(`[Storage] Gagal menghapus key "${key}":`, err);
      return false;
    }
  }

  const escapeHTML = value =>
    String(value ?? "").replace(/[&<>"']/g, char => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#039;"
    })[char]);

  const sanitizeText = (value, maxLen = 400) =>
    String(value ?? "")
      .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, "")
      .trim()
      .slice(0, maxLen);

  const normalizeCategory = value => {
    const clean = sanitizeText(value, 80);
    return clean || "uncategory";
  };

  const formatDate = iso => {
    if (!iso) return "-";
    try {
      return new Intl.DateTimeFormat("id-ID", {
        dateStyle: "medium",
        timeStyle: "short"
      }).format(new Date(iso));
    } catch {
      return iso;
    }
  };

  function isGuestMode() {
    return Boolean(session && session.role === "guest");
  }

  function isAdminSession() {
    return Boolean(session && session.role === "admin" && isBackendSession());
  }

  /* ================= NATURAL SORT (1, 2, 10, A, a, B, b, Z, z) ================= */
  function isDigitToken(token) {
    return token.length > 0 && token[0] >= "0" && token[0] <= "9";
  }

  function isUpperChar(ch) {
    const lower = ch.toLowerCase();
    const upper = ch.toUpperCase();
    return lower !== upper && ch === upper;
  }

  function tokenizeSortValue(str) {
    const s = String(str ?? "");
    const tokens = [];
    let i = 0;
    while (i < s.length) {
      const ch = s[i];
      if (ch >= "0" && ch <= "9") {
        let j = i + 1;
        while (j < s.length && s[j] >= "0" && s[j] <= "9") j++;
        tokens.push(s.slice(i, j));
        i = j;
      } else {
        tokens.push(ch);
        i++;
      }
    }
    return tokens;
  }

  function compareNaturalUpperFirst(a, b) {
    const tokA = tokenizeSortValue(a);
    const tokB = tokenizeSortValue(b);
    const maxLen = Math.min(tokA.length, tokB.length);
    let secondaryCmp = 0;

    for (let i = 0; i < maxLen; i++) {
      const tA = tokA[i];
      const tB = tokB[i];
      if (tA === tB) continue;

      const dA = isDigitToken(tA);
      const dB = isDigitToken(tB);

      if (dA && dB) {
        try {
          const nA = BigInt(tA);
          const nB = BigInt(tB);
          if (nA !== nB) return nA < nB ? -1 : 1;
        } catch {
          const strippedA = tA.replace(/^0+/, "") || "0";
          const strippedB = tB.replace(/^0+/, "") || "0";
          if (strippedA.length !== strippedB.length) return strippedA.length < strippedB.length ? -1 : 1;
          if (strippedA !== strippedB) return strippedA < strippedB ? -1 : 1;
        }
        if (secondaryCmp === 0) {
          secondaryCmp = tA.length !== tB.length ? (tA.length < tB.length ? -1 : 1) : (tA < tB ? -1 : 1);
        }
        continue;
      }

      if (dA !== dB) {
        return dA ? -1 : 1;
      }

      const lA = tA.toLowerCase();
      const lB = tB.toLowerCase();
      if (lA !== lB) {
        return lA < lB ? -1 : 1;
      }

      if (secondaryCmp === 0) {
        const uA = isUpperChar(tA);
        const uB = isUpperChar(tB);
        if (uA !== uB) {
          secondaryCmp = uA ? -1 : 1;
        } else {
          secondaryCmp = tA < tB ? -1 : 1;
        }
      }
    }

    if (tokA.length !== tokB.length) {
      return tokA.length < tokB.length ? -1 : 1;
    }
    return secondaryCmp;
  }

  /* ================= STICKY OFFSET ================= */
  function updateStickyOffset() {
    const topbar = $("app-topbar");
    const h = topbar ? Math.ceil(topbar.getBoundingClientRect().height) : 63;
    document.documentElement.style.setProperty("--topbar-height", `${Math.max(48, h)}px`);
    document.documentElement.style.setProperty("--sticky-top-offset", `${Math.max(48, h)}px`);
  }

  /* ================= PHONE ================= */
  function normalizePhone(value) {
    let number = String(value || "").replace(/\D/g, "");
    if (number.startsWith("0062")) {
      number = "62" + number.slice(4);
    } else if (number.startsWith("620")) {
      number = "62" + number.slice(3);
    } else if (number.startsWith("0")) {
      number = "62" + number.slice(1);
    } else if (number.startsWith("8")) {
      number = "62" + number;
    }
    return number;
  }

  function validPhone(number) {
    return /^62[0-9]{8,13}$/.test(number);
  }

  /* ================= DATABASE (INDEXEDDB CACHE) ================= */
  function openDatabase() {
    return new Promise((resolve, reject) => {
      if (!("indexedDB" in window)) {
        reject(new Error("Browser tidak mendukung IndexedDB."));
        return;
      }

      const request = indexedDB.open(DB_NAME, DB_VERSION);

      request.onupgradeneeded = event => {
        const database = event.target.result;

        if (!database.objectStoreNames.contains(STORES.addresses)) {
          const store = database.createObjectStore(STORES.addresses, { keyPath: "id" });
          store.createIndex("workspace_id", "workspace_id");
          store.createIndex("phone_key", "phone_key");
        }

        if (!database.objectStoreNames.contains(STORES.details)) {
          const store = database.createObjectStore(STORES.details, { keyPath: "key" });
          store.createIndex("workspace_id", "workspace_id");
          store.createIndex("address_id", "address_id");
        }

        if (!database.objectStoreNames.contains(STORES.changes)) {
          const store = database.createObjectStore(STORES.changes, { keyPath: "id" });
          store.createIndex("workspace_id", "workspace_id");
        }

        if (!database.objectStoreNames.contains(STORES.categories)) {
          const store = database.createObjectStore(STORES.categories, { keyPath: "id" });
          store.createIndex("workspace_id", "workspace_id");
        }
      };

      request.onblocked = () => {
        console.warn("[IndexedDB] Database sedang diblokir oleh tab lain. Tutup tab lama lalu muat ulang.");
      };

      request.onsuccess = () => {
        db = request.result;
        resolve(db);
      };

      request.onerror = () => reject(request.error || new Error("Gagal membuka IndexedDB."));
    });
  }

  function getStore(name, mode = "readonly") {
    return db.transaction(name, mode).objectStore(name);
  }

  function getAll(name) {
    return new Promise((resolve, reject) => {
      const request = getStore(name).getAll();
      request.onsuccess = () => resolve(request.result || []);
      request.onerror = () => reject(request.error);
    });
  }

  function getOne(name, key) {
    return new Promise((resolve, reject) => {
      const request = getStore(name).get(key);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  function put(name, data) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction(name, "readwrite");
      tx.objectStore(name).put(data);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error("Transaksi penyimpanan lokal dibatalkan."));
    });
  }

  function remove(name, key) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction(name, "readwrite");
      tx.objectStore(name).delete(key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error("Transaksi hapus lokal dibatalkan."));
    });
  }

  /* ================= API CLIENT ================= */
  function getApiBase() {
    const saved = (safeStorageGet(API_BASE_KEY) || "").trim();
    return (saved || DEFAULT_API_BASE).replace(/\/+$/, "");
  }

  function isBackendSession() {
    return Boolean(authToken && session && session.role !== "guest");
  }

  function handleAuthError(error) {
    if (!error) return false;
    if (error.status === 401 || error.code === "ACCOUNT_FROZEN") {
      const msg =
        error.code === "ACCOUNT_FROZEN"
          ? "Akun Anda sedang dibekukan oleh Admin."
          : "Sesi telah berakhir. Silakan masuk kembali.";
      logout(msg);
      return true;
    }
    return false;
  }

  async function apiRequest(path, options = {}, timeoutMs = 6000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);

    try {
      const response = await fetch(`${getApiBase()}${path}`, {
        ...options,
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
          ...(options.headers || {})
        }
      });

      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const err = new Error(data.error || `HTTP ${response.status}`);
        err.status = response.status;
        err.code = data.code || null;
        throw err;
      }
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  /* ================= CONFIRM MODAL (UBAH / HAPUS) ================= */
  function openConfirmDialog({
    title = "Konfirmasi",
    message = "Yakin ingin melanjutkan?",
    confirmText = "Hapus",
    confirmVariant = "danger",
    onConfirm
  }) {
    pendingConfirmAction = onConfirm;
    if ($("confirm-dialog-title")) $("confirm-dialog-title").textContent = title;
    if ($("confirm-dialog-text")) $("confirm-dialog-text").textContent = message;

    const okBtn = $("btn-confirm-dialog-ok");
    if (okBtn) {
      okBtn.textContent = confirmText;
      okBtn.classList.remove("btn-danger", "btn-primary");
      okBtn.classList.add(confirmVariant === "primary" ? "btn-primary" : "btn-danger");
    }

    $("confirm-dialog-modal")?.classList.remove("hidden");
  }

  function closeConfirmDialog() {
    pendingConfirmAction = null;
    $("confirm-dialog-modal")?.classList.add("hidden");
  }

  /* ================= PASSWORD EYE TOGGLE (SVG DINAMIS) ================= */
  function setPasswordToggleVisual(btn, isVisible) {
    if (!btn) return;
    btn.setAttribute("aria-pressed", String(isVisible));
    btn.setAttribute("aria-label", isVisible ? "Sembunyikan password" : "Tampilkan password");
    btn.innerHTML = isVisible ? EYE_CLOSED_SVG : EYE_OPEN_SVG;
  }

  function bindPasswordToggles() {
    document.querySelectorAll("[data-toggle-password]").forEach(btn => {
      setPasswordToggleVisual(btn, false);
      btn.addEventListener("click", () => {
        const targetId = btn.dataset.togglePassword;
        const input = $(targetId);
        if (!input) return;
        const nextVisible = input.type === "password";
        input.type = nextVisible ? "text" : "password";
        setPasswordToggleVisual(btn, nextVisible);
      });
    });
  }

  /* ================= SESSION ================= */
  const workspaceId = () => session.workspace_id;
  const userId = () => session.user_id;

  function saveSession() {
    safeStorageSet(SESSION_KEY, JSON.stringify(session));
    if (authToken) {
      safeStorageSet(TOKEN_KEY, authToken);
    } else {
      safeStorageRemove(TOKEN_KEY);
    }
  }

  function loadSession() {
    try {
      const raw = safeStorageGet(SESSION_KEY);
      session = raw ? JSON.parse(raw) : null;
    } catch {
      session = null;
    }
    authToken = safeStorageGet(TOKEN_KEY) || null;
  }

  function setAuthMode(mode) {
    authMode = mode;
    const isRegister = mode === "register-admin";
    $("btn-auth-login")?.classList.toggle("active", !isRegister);
    $("btn-auth-login")?.setAttribute("aria-pressed", String(!isRegister));
    $("btn-toggle-auth-mode")?.classList.toggle("active", isRegister);
    $("btn-toggle-auth-mode")?.setAttribute("aria-pressed", String(isRegister));
    $("auth-workspace-field")?.classList.toggle("hidden", !isRegister);

    if ($("auth-submit-btn")) {
      $("auth-submit-btn").textContent = isRegister ? "Daftar Admin & Buat Workspace" : "Masuk ke Aplikasi";
    }
    if ($("auth-subtitle")) {
      $("auth-subtitle").textContent = isRegister
        ? "Buat akun Admin baru untuk workspace tim, atau pakai mode Guest offline."
        : "Masuk ke workspace Admin atau Karyawan, atau langsung pakai mode Guest offline.";
    }
    if ($("auth-message")) $("auth-message").textContent = "";
  }

  async function handleAuthSubmit(event) {
    event.preventDefault();
    const msgEl = $("auth-message");
    if (msgEl) msgEl.textContent = "";

    const username = sanitizeText($("auth-username")?.value || "", 64).toLowerCase();
    const password = $("auth-password")?.value || "";
    const workspaceName = sanitizeText($("auth-workspace-name")?.value || "", 100);

    if (username.length < 3 || password.length < 4) {
      if (msgEl) msgEl.textContent = "Username minimal 3 karakter dan password minimal 4 karakter.";
      return;
    }

    const submitBtn = $("auth-submit-btn");
    if (submitBtn) submitBtn.disabled = true;

    try {
      const endpoint = authMode === "register-admin" ? "/api/auth/register-admin" : "/api/auth/login";
      const payload =
        authMode === "register-admin"
          ? { username, password, ...(workspaceName ? { workspace_name: workspaceName } : {}) }
          : { username, password };

      const data = await apiRequest(endpoint, {
        method: "POST",
        body: JSON.stringify(payload)
      });

      authToken = data.token;
      session = {
        user_id: data.user.id,
        workspace_id: data.user.workspace_id,
        username: data.user.username,
        role: data.user.role,
        is_active: data.user.is_active !== false
      };
      saveSession();
      await enterApplication();
    } catch (error) {
      if (msgEl) msgEl.textContent = `${error.message || "Gagal terhubung ke server."}`;
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  async function createGuest() {
    const guestBtn = $("btn-guest-login");
    if (guestBtn) guestBtn.disabled = true;

    try {
      authToken = null;
      safeStorageRemove(TOKEN_KEY);

      let guestMeta = null;
      try {
        const rawGuest = safeStorageGet(GUEST_WORKSPACE_KEY);
        guestMeta = rawGuest ? JSON.parse(rawGuest) : null;
      } catch {
        guestMeta = null;
      }

      if (!guestMeta?.user_id || !guestMeta?.workspace_id) {
        const id = uid();
        guestMeta = { user_id: id, workspace_id: "guest-" + id };
        safeStorageSet(GUEST_WORKSPACE_KEY, JSON.stringify(guestMeta));
      }

      session = {
        user_id: guestMeta.user_id,
        workspace_id: guestMeta.workspace_id,
        username: "Guest",
        role: "guest",
        is_active: true
      };
      saveSession();
      await enterApplication();
    } catch (err) {
      console.error("[Guest] Gagal masuk mode Guest:", err);
      if ($("auth-message")) {
        $("auth-message").textContent = "Gagal masuk ke mode Guest: " + (err.message || "penyimpanan lokal bermasalah.");
      }
    } finally {
      if (guestBtn) guestBtn.disabled = false;
    }
  }

  function logout(message = "") {
    session = null;
    authToken = null;
    users = [];
    activityLogs = [];
    logsCurrentPage = 1;
    blockedPersonal = [];
    blockedTeam = [];
    workspaceSummary = null;
    activeCategory = "semua";
    // GUEST_WORKSPACE_KEY sengaja tidak dihapus agar data mode Guest tetap terhubung saat masuk kembali
    safeStorageRemove(SESSION_KEY);
    safeStorageRemove(TOKEN_KEY);
    closeSidebar();
    $("app-screen")?.classList.add("hidden");
    $("auth-screen")?.classList.remove("hidden");
    if ($("auth-message")) $("auth-message").textContent = message || "";
  }

  async function verifySessionWithServer() {
    if (!isBackendSession() || !navigator.onLine) return true;
    try {
      const data = await apiRequest("/api/auth/me", {}, 4000);
      if (data?.user) {
        session.username = data.user.username;
        session.role = data.user.role;
        session.workspace_id = data.user.workspace_id;
        session.is_active = Boolean(data.user.is_active);
        saveSession();
      }
      return true;
    } catch (error) {
      if (handleAuthError(error)) return false;
      return true;
    }
  }

  /* ================= CACHE-FIRST LOCAL READERS ================= */
  async function loadLocalCache() {
    if (!db) return;
    const [allAddresses, allDetails, allCats] = await Promise.all([
      getAll(STORES.addresses),
      getAll(STORES.details),
      getAll(STORES.categories)
    ]);

    const ws = workspaceId();
    const uidVal = userId();

    addresses = allAddresses.filter(item => item.workspace_id === ws);
    personalDetails = allDetails.filter(
      item => item.workspace_id === ws && item.user_id === uidVal
    );
    categories = isGuestMode() ? [] : allCats.filter(c => c.workspace_id === ws);

    renderCategoryControls();
    renderAddresses();
    renderDashboardSummary();
    renderDashboardCategories();
  }

  /* ================= APPLICATION ================= */
  async function enterApplication() {
    $("auth-screen")?.classList.add("hidden");
    $("app-screen")?.classList.remove("hidden");

    if ($("user-display")) $("user-display").textContent = "@" + session.username;
    if ($("role-badge")) {
      $("role-badge").textContent =
        session.role === "guest" ? "Guest" : session.role === "admin" ? "Admin" : "Karyawan";
    }

    const isAdmin = isAdminSession();
    const guest = isGuestMode();

    $("nav-dashboard")?.classList.toggle("hidden", !isAdmin);
    $("blocked-team-section")?.classList.toggle("hidden", !isAdmin);
    $("btn-sync-now")?.classList.toggle("hidden", !isBackendSession());

    // Mode Guest: tanpa kategori
    $("category-filter-wrap")?.classList.toggle("hidden", guest);
    $("addr-category-group")?.classList.toggle("hidden", guest);
    $("addr-meta-row")?.classList.toggle("single-col", guest);
    if (guest) activeCategory = "semua";

    if ($("search-input")) {
      $("search-input").placeholder = guest
        ? "Cari nama, nomor, daerah, alamat..."
        : "Cari nama, nomor, kategori, daerah, alamat...";
    }

    showView("home");
    updateStickyOffset();

    // 1. Tampilkan cache IndexedDB instan
    await loadLocalCache();

    // 2. Verifikasi sesi & sinkronisasi server di latar belakang
    const ok = await verifySessionWithServer();
    if (!ok || !session) return;

    await updateConnection();
    updateStickyOffset();

    if (isBackendSession() && navigator.onLine) {
      await loadCategories();
      await loadData(false);
      if (isAdminSession()) {
        await loadDashboardData();
      }
    }
  }

  /* ================= CATEGORIES (ADMIN-MANAGED, SYNC FULL) ================= */
  async function loadCategories() {
    if (isGuestMode()) {
      categories = [];
      renderCategoryControls();
      renderDashboardCategories();
      return;
    }

    const ws = workspaceId();
    if (isBackendSession() && navigator.onLine) {
      try {
        const res = await apiRequest("/api/categories");
        const serverCats = Array.isArray(res.categories) ? res.categories : [];
        const serverIds = new Set(serverCats.map(c => c.id));

        // Bersihkan kategori cache lokal milik workspace ini yang sudah dihapus Admin di server
        const existingLocal = await getAll(STORES.categories);
        for (const loc of existingLocal) {
          if (loc.workspace_id === ws && !serverIds.has(loc.id)) {
            await remove(STORES.categories, loc.id);
          }
        }
        for (const c of serverCats) {
          await put(STORES.categories, { ...c, workspace_id: ws });
        }
      } catch (error) {
        if (handleAuthError(error)) return;
      }
    }

    const allCats = await getAll(STORES.categories);
    categories = allCats
      .filter(c => c.workspace_id === ws)
      .sort((a, b) => compareNaturalUpperFirst(a.name, b.name));

    renderCategoryControls();
    renderDashboardCategories();
  }

  function renderCategoryControls(preserveExtraCategory = null) {
    const guest = isGuestMode();
    $("category-filter-wrap")?.classList.toggle("hidden", guest);
    $("addr-category-group")?.classList.toggle("hidden", guest);
    $("addr-meta-row")?.classList.toggle("single-col", guest);

    if (guest) {
      activeCategory = "semua";
      return;
    }

    const filterSelect = $("category-filter");
    const formSelect = $("addr-category-select");

    const detected = new Set(
      addresses
        .filter(a => !a.deleted_at && !a.hidden_local)
        .map(a => normalizeCategory(a.category))
    );
    detected.add("uncategory");

    const masterNames = categories.map(c => sanitizeText(c.name, 80)).filter(Boolean);
    const allFilterNames = Array.from(new Set([...detected, ...masterNames])).sort(
      compareNaturalUpperFirst
    );

    if (filterSelect) {
      const prev = activeCategory || "semua";
      filterSelect.innerHTML =
        `<option value="semua">Semua Kategori</option>` +
        allFilterNames
          .map(name => `<option value="${escapeHTML(name)}">${escapeHTML(name)}</option>`)
          .join("");
      filterSelect.value = Array.from(filterSelect.options).some(o => o.value === prev)
        ? prev
        : "semua";
      activeCategory = filterSelect.value;
    }

    if (formSelect) {
      const currentVal = preserveExtraCategory
        ? normalizeCategory(preserveExtraCategory)
        : normalizeCategory(formSelect.value || "uncategory");
      const formSet = new Set(["uncategory", ...masterNames]);
      if (preserveExtraCategory) {
        formSet.add(normalizeCategory(preserveExtraCategory));
      }
      const formNames = Array.from(formSet).sort(compareNaturalUpperFirst);

      formSelect.innerHTML = formNames
        .map(name => {
          const isLegacy =
            preserveExtraCategory &&
            name !== "uncategory" &&
            !masterNames.some(m => m.toLowerCase() === name.toLowerCase());
          const label = isLegacy ? `${name} (tidak ada di daftar master)` : name;
          return `<option value="${escapeHTML(name)}">${escapeHTML(label)}</option>`;
        })
        .join("");

      formSelect.value = formNames.includes(currentVal) ? currentVal : "uncategory";
    }
  }

  function countCategoryUsage(categoryName) {
    const targetLower = sanitizeText(categoryName, 80).toLowerCase();
    return addresses.filter(a => normalizeCategory(a.category).toLowerCase() === targetLower).length;
  }

  function renderDashboardCategories() {
    const listEl = $("categories-list");
    const countEl = $("categories-count");
    if (countEl) countEl.textContent = `${categories.length} kategori`;
    if (!listEl) return;

    if (!categories.length) {
      listEl.innerHTML = `<p class="hint-text">Belum ada kategori tambahan. Alamat tanpa kategori otomatis memakai <strong>uncategory</strong>.</p>`;
      return;
    }

    const usageMap = workspaceSummary?.category_usage || null;
    listEl.innerHTML = categories
      .map(cat => {
        const lower = sanitizeText(cat.name, 80).toLowerCase();
        const usedCount =
          usageMap && typeof usageMap[lower] === "number"
            ? usageMap[lower]
            : typeof cat.usage_count === "number"
              ? cat.usage_count
              : countCategoryUsage(cat.name);

        return `
          <div class="category-manage-item" data-category-id="${escapeHTML(cat.id)}">
            <div class="category-manage-info">
              <span class="category-manage-name">${escapeHTML(cat.name)}</span>
              <span class="category-manage-meta">${usedCount} alamat menggunakan kategori ini</span>
            </div>
            <div class="category-manage-actions">
              <button
                type="button"
                class="btn-card-action btn-icon-only"
                data-cat-action="edit"
                data-cat-id="${escapeHTML(cat.id)}"
                data-cat-name="${escapeHTML(cat.name)}"
                aria-label="Ubah nama kategori ${escapeHTML(cat.name)}"
                title="Ubah Nama"
              >${EDIT_ICON_SVG}</button>
              <button
                type="button"
                class="btn-card-action btn-icon-only danger-text"
                data-cat-action="delete"
                data-cat-id="${escapeHTML(cat.id)}"
                data-cat-name="${escapeHTML(cat.name)}"
                data-cat-usage="${usedCount}"
                aria-label="Hapus kategori ${escapeHTML(cat.name)}"
                title="Hapus"
              >${TRASH_ICON_SVG}</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function setStatusMessage(el, text, isSuccess = false) {
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("success", Boolean(isSuccess && text));
  }

  async function addCategoryFromDashboard(event) {
    event.preventDefault();
    if (!isAdminSession()) return;

    const input = $("dash-new-category-input");
    const msgEl = $("category-form-message");
    setStatusMessage(msgEl, "");

    const name = sanitizeText(input?.value || "", 80);
    if (!name) {
      setStatusMessage(msgEl, "Masukkan nama kategori terlebih dahulu.");
      input?.focus();
      return;
    }
    if (["semua", "uncategory"].includes(name.toLowerCase())) {
      setStatusMessage(msgEl, 'Nama kategori "semua" atau "uncategory" tidak dapat digunakan.');
      return;
    }
    if (categories.some(c => sanitizeText(c.name, 80).toLowerCase() === name.toLowerCase())) {
      setStatusMessage(msgEl, `Kategori "${name}" sudah ada.`);
      return;
    }

    const submitBtn = $("btn-dash-add-category");
    if (submitBtn) submitBtn.disabled = true;

    try {
      await apiRequest("/api/categories", {
        method: "POST",
        body: JSON.stringify({ name })
      });
      if (input) input.value = "";
      setStatusMessage(msgEl, `Kategori "${name}" berhasil ditambahkan.`, true);
      await loadCategories();
      await loadDashboardSummary();
      await loadActivityLogs();
    } catch (error) {
      if (handleAuthError(error)) return;
      setStatusMessage(msgEl, error.message || "Gagal menambahkan kategori.");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  function openCategoryEditModal(catId, currentName) {
    if (!isAdminSession()) return;
    if ($("category-edit-id")) $("category-edit-id").value = catId;
    if ($("category-edit-old-name")) $("category-edit-old-name").value = currentName;
    if ($("category-edit-name")) $("category-edit-name").value = currentName;
    setStatusMessage($("category-edit-message"), "");
    $("category-modal")?.classList.remove("hidden");
    $("category-edit-name")?.focus();
  }

  function closeCategoryEditModal() {
    $("category-modal")?.classList.add("hidden");
    $("category-edit-form")?.reset();
    setStatusMessage($("category-edit-message"), "");
  }

  function handleCategoryEditSubmit(event) {
    event.preventDefault();
    if (!isAdminSession()) return;

    const catId = ($("category-edit-id")?.value || "").trim();
    const oldName = sanitizeText($("category-edit-old-name")?.value || "", 80);
    const newName = sanitizeText($("category-edit-name")?.value || "", 80);
    const msgEl = $("category-edit-message");
    setStatusMessage(msgEl, "");

    if (!catId || !newName) {
      setStatusMessage(msgEl, "Nama kategori baru wajib diisi.");
      return;
    }
    if (["semua", "uncategory"].includes(newName.toLowerCase())) {
      setStatusMessage(msgEl, 'Nama kategori "semua" atau "uncategory" tidak dapat digunakan.');
      return;
    }
    if (newName === oldName) {
      setStatusMessage(msgEl, "Nama kategori belum berubah.");
      return;
    }

    const duplicate = categories.find(
      c => c.id !== catId && sanitizeText(c.name, 80).toLowerCase() === newName.toLowerCase()
    );
    if (duplicate) {
      setStatusMessage(msgEl, `Nama kategori "${duplicate.name}" sudah digunakan kategori lain.`);
      return;
    }

    openConfirmDialog({
      title: "Konfirmasi Ubah Kategori",
      message: `Ubah nama kategori "${oldName}" menjadi "${newName}"? Semua alamat yang memakai kategori "${oldName}" akan ikut berubah menjadi "${newName}".`,
      confirmText: "Ubah Nama",
      confirmVariant: "primary",
      onConfirm: async () => {
        const dashMsg = $("category-form-message");
        try {
          const res = await apiRequest(`/api/categories/${encodeURIComponent(catId)}`, {
            method: "PATCH",
            body: JSON.stringify({ name: newName })
          });
          if (activeCategory.toLowerCase() === oldName.toLowerCase()) {
            activeCategory = newName;
          }
          closeCategoryEditModal();
          const affected = Number(res?.updated_addresses || 0);
          setStatusMessage(
            dashMsg,
            `Kategori "${oldName}" diubah menjadi "${newName}" (${affected} alamat diperbarui).`,
            true
          );
          await loadCategories();
          await loadData(false);
          await loadDashboardSummary();
          await loadActivityLogs();
        } catch (error) {
          if (handleAuthError(error)) return;
          setStatusMessage(msgEl, error.message || "Gagal mengubah kategori.");
        }
      }
    });
  }

  function requestDeleteCategory(catId, catName, usageCount = 0) {
    if (!isAdminSession()) return;
    const extraNote =
      usageCount > 0
        ? ` Saat ini ada ${usageCount} alamat yang memakai kategori ini; label pada alamat tersebut TIDAK akan dihapus.`
        : " Kategori yang sudah tercantum pada alamat tidak akan dihapus.";

    openConfirmDialog({
      title: "Konfirmasi Hapus Kategori",
      message: `Hapus kategori "${catName}" dari daftar pilihan form?${extraNote}`,
      confirmText: "Hapus",
      confirmVariant: "danger",
      onConfirm: async () => {
        const dashMsg = $("category-form-message");
        try {
          await apiRequest(`/api/categories/${encodeURIComponent(catId)}`, {
            method: "DELETE"
          });
          await remove(STORES.categories, catId).catch(() => {});
          setStatusMessage(dashMsg, `Kategori "${catName}" dihapus dari daftar form.`, true);
          await loadCategories();
          await loadDashboardSummary();
          await loadActivityLogs();
        } catch (error) {
          if (handleAuthError(error)) return;
          setStatusMessage(dashMsg, error.message || "Gagal menghapus kategori.");
        }
      }
    });
  }

  /* ================= ADDRESS SYNC & CACHE ================= */
  async function cacheServerAddresses(serverItems, hiddenIds = []) {
    const ws = workspaceId();
    const uidVal = userId();
    const serverActiveIds = new Set(serverItems.map(item => item.id));
    const hiddenSet = new Set(hiddenIds);

    const allChanges = await getAll(STORES.changes);
    const pendingIds = new Set(
      allChanges
        .filter(c => c.workspace_id === ws && c.status === "pending" && c.payload?.id)
        .map(c => c.payload.id)
    );

    for (const item of serverItems) {
      const addrRecord = {
        id: item.id,
        workspace_id: item.workspace_id || ws,
        phone_key: item.phone_key,
        phone_original: item.phone_original || item.phone_key,
        nama: item.nama,
        tag_daerah: item.tag_daerah || "",
        category: normalizeCategory(item.category),
        alamat_lengkap: item.alamat_lengkap || "",
        link_maps: item.link_maps || "",
        created_at: item.created_at || now(),
        updated_at: item.updated_at || now(),
        deleted_at: item.deleted_at || null,
        hidden_local: false
      };
      await put(STORES.addresses, addrRecord);

      if (item.personal_detail) {
        const pd = item.personal_detail;
        await put(STORES.details, {
          key: pd.key || `${ws}::${uidVal}::${item.id}`,
          workspace_id: pd.workspace_id || ws,
          user_id: pd.user_id || uidVal,
          address_id: item.id,
          alamat_pribadi: pd.alamat_pribadi || "",
          catatan_pribadi: pd.catatan_pribadi || "",
          updated_at: pd.updated_at || now()
        });
      }
    }

    const allLocal = await getAll(STORES.addresses);
    for (const localItem of allLocal) {
      if (localItem.workspace_id !== ws) continue;
      if (pendingIds.has(localItem.id)) continue;

      if (hiddenSet.has(localItem.id)) {
        await put(STORES.addresses, { ...localItem, hidden_local: true });
      } else if (!serverActiveIds.has(localItem.id) && !localItem.deleted_at && !localItem.hidden_local) {
        await put(STORES.addresses, { ...localItem, deleted_at: now() });
      }
    }
  }

  async function loadData(isManualSync = false) {
    if (!addresses.length) {
      await loadLocalCache();
    }

    if (isBackendSession() && navigator.onLine) {
      try {
        await flushChangeQueue();
        const query = isManualSync ? "?sync=1" : "";
        const data = await apiRequest(`/api/addresses${query}`);
        const serverItems = Array.isArray(data.addresses) ? data.addresses : [];
        const hiddenIds = Array.isArray(data.hidden_address_ids) ? data.hidden_address_ids : [];
        await cacheServerAddresses(serverItems, hiddenIds);
      } catch (error) {
        if (handleAuthError(error)) return;
      }
    }

    await loadLocalCache();
  }

  async function manualSync() {
    if (!isBackendSession()) return;
    const btn = $("btn-sync-now");
    const label = $("sync-btn-label");
    if (btn) btn.disabled = true;
    if (label) label.textContent = "Menyinkronkan…";

    try {
      await flushChangeQueue();
      await loadData(true);
      await loadCategories();
      if (isAdminSession()) {
        await loadDashboardData();
      }
      if (!$("view-blocked")?.classList.contains("hidden")) await loadBlocked();
      await updateConnection();
      if (label) label.textContent = "Tersinkron ✓";
      setTimeout(() => {
        if (label) label.textContent = "Sinkronkan Data";
      }, 1800);
    } catch (error) {
      handleAuthError(error);
      if (label) label.textContent = "Sinkronkan Data";
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* ================= DASHBOARD WORKSPACE (ADMIN) ================= */
  async function loadDashboardData() {
    if (!isAdminSession()) return;
    await Promise.all([
      loadUsers(),
      loadCategories(),
      loadBlocked(),
      loadDashboardSummary(),
      loadActivityLogs()
    ]);
    renderDashboardSummary();
    renderDashboardCategories();
  }

  async function loadDashboardSummary() {
    if (!isAdminSession()) return;
    if (navigator.onLine) {
      try {
        const res = await apiRequest("/api/workspace/summary");
        if (res && typeof res === "object") {
          workspaceSummary = res;
          renderDashboardSummary();
          renderDashboardCategories();
          return;
        }
      } catch (error) {
        if (handleAuthError(error)) return;
      }
    }
    workspaceSummary = null;
    renderDashboardSummary();
  }

  function renderDashboardSummary() {
    const activeUsersLocal = users.filter(u => u.is_active !== 0 && u.is_active !== false).length;
    const frozenUsersLocal = users.length - activeUsersLocal;
    const activeAddrsLocal = addresses.filter(a => !a.deleted_at).length;
    const blockedAddrsLocal = blockedTeam.length;

    const uTotal = workspaceSummary?.users_total ?? users.length;
    const uActive = workspaceSummary?.users_active ?? activeUsersLocal;
    const uFrozen = workspaceSummary?.users_frozen ?? frozenUsersLocal;

    const aActive = workspaceSummary?.addresses_active ?? activeAddrsLocal;
    const aBlocked = workspaceSummary?.addresses_blocked ?? blockedAddrsLocal;
    const aTotal = workspaceSummary?.addresses_total ?? (aActive + aBlocked);

    if ($("dash-users-total")) $("dash-users-total").textContent = String(uTotal);
    if ($("dash-users-active")) $("dash-users-active").textContent = String(uActive);
    if ($("dash-users-frozen")) $("dash-users-frozen").textContent = String(uFrozen);

    if ($("dash-addresses-total")) $("dash-addresses-total").textContent = String(aTotal);
    if ($("dash-addresses-active")) $("dash-addresses-active").textContent = String(aActive);
    if ($("dash-addresses-blocked")) $("dash-addresses-blocked").textContent = String(aBlocked);
  }

  function toggleAccordion(name) {
    const item = $("accordion-" + name);
    const btn = document.querySelector(`[data-accordion-toggle="${name}"]`);
    if (!item) return;

    const willOpen = !expandedAccordions.has(name);
    if (willOpen) expandedAccordions.add(name);
    else expandedAccordions.delete(name);

    item.classList.toggle("open", willOpen);
    btn?.setAttribute("aria-expanded", String(willOpen));
  }

  /* ================= ACTIVITY LOGS (HISTORICAL, PAGINATED 10/PAGE) ================= */
  async function loadActivityLogs() {
    if (!isAdminSession()) return;
    try {
      const res = await apiRequest("/api/activity-logs");
      const rawLogs = Array.isArray(res.logs) ? res.logs : [];
      const cutoff = Date.now() - MAX_LOG_AGE_MS;
      activityLogs = rawLogs.filter(l => {
        const ts = Date.parse(l.created_at || "");
        return !Number.isFinite(ts) || ts >= cutoff;
      });
      const totalPages = Math.max(1, Math.ceil(activityLogs.length / LOGS_PER_PAGE));
      if (logsCurrentPage > totalPages) logsCurrentPage = totalPages;
      if (logsCurrentPage < 1) logsCurrentPage = 1;
      renderActivityLogs();
    } catch (error) {
      if (handleAuthError(error)) return;
    }
  }

  function renderActivityLogs() {
    const tbody = $("activity-logs-tbody");
    const countEl = $("logs-count");
    const infoEl = $("logs-pagination-info");
    const pageEl = $("logs-page-indicator");
    const prevBtn = $("btn-logs-prev");
    const nextBtn = $("btn-logs-next");

    const total = activityLogs.length;
    const totalPages = Math.max(1, Math.ceil(total / LOGS_PER_PAGE));
    if (logsCurrentPage > totalPages) logsCurrentPage = totalPages;
    if (logsCurrentPage < 1) logsCurrentPage = 1;

    if (countEl) countEl.textContent = `${total} log`;
    if (pageEl) pageEl.textContent = `Hal. ${logsCurrentPage} / ${totalPages}`;
    if (prevBtn) prevBtn.disabled = logsCurrentPage <= 1 || total === 0;
    if (nextBtn) nextBtn.disabled = logsCurrentPage >= totalPages || total === 0;

    if (!total) {
      if (infoEl) infoEl.textContent = "Menampilkan 0–0 dari 0 log";
      if (tbody) {
        tbody.innerHTML = `<tr><td colspan="4" class="hint-text">Belum ada log aktivitas dalam 14 hari terakhir.</td></tr>`;
      }
      return;
    }

    const startIdx = (logsCurrentPage - 1) * LOGS_PER_PAGE;
    const endIdx = Math.min(startIdx + LOGS_PER_PAGE, total);
    const pageRows = activityLogs.slice(startIdx, endIdx);

    if (infoEl) infoEl.textContent = `Menampilkan ${startIdx + 1}–${endIdx} dari ${total} log`;
    if (!tbody) return;

    tbody.innerHTML = pageRows
      .map(log => {
        const actionLabel = ACTION_LABELS[log.action] || log.action || "-";
        return `
          <tr>
            <td class="log-time">${escapeHTML(formatDate(log.created_at))}</td>
            <td>@${escapeHTML(log.actor_username || "-")} <span class="tag-chip">${escapeHTML(log.actor_role || "")}</span></td>
            <td><span class="action-badge">${escapeHTML(actionLabel)}</span></td>
            <td>${escapeHTML(log.detail || "-")}</td>
          </tr>
        `;
      })
      .join("");
  }

  /* ================= USERS (ADMIN) ================= */
  async function loadUsers() {
    if (!isAdminSession()) return;
    try {
      const data = await apiRequest("/api/users");
      users = Array.isArray(data.users) ? data.users : [];
      users.sort((a, b) => compareNaturalUpperFirst(a.username, b.username));
      renderUsers();
      renderDashboardSummary();
    } catch (error) {
      if (handleAuthError(error)) return;
    }
  }

  function renderUsers() {
    const listEl = $("users-list");
    const countEl = $("users-count");
    if (countEl) countEl.textContent = `${users.length} akun`;
    if (!listEl) return;

    if (!users.length) {
      listEl.innerHTML = `<p class="hint-text">Belum ada akun di workspace ini.</p>`;
      return;
    }

    const canManage = isAdminSession();
    listEl.innerHTML = users
      .map(u => {
        const isSelf = u.id === session?.user_id;
        const isActive = u.is_active !== 0 && u.is_active !== false;
        return `
          <article class="address-card" data-user-id="${escapeHTML(u.id)}">
            <div class="address-card-heading">
              <strong>@${escapeHTML(u.username)}${isSelf ? " (Anda)" : ""}</strong>
              <div class="status-badges-row">
                <span class="tag-chip">${escapeHTML(u.role === "admin" ? "Admin" : "Karyawan")}</span>
              </div>
            </div>
            <p class="address-card-phone">${escapeHTML(formatDate(u.created_at))}</p>
            ${
              canManage
                ? `
                  <div class="address-card-actions">
                    ${
                      !isSelf
                        ? `
                          <div class="status-switch-wrap">
                            <button
                              type="button"
                              role="switch"
                              class="status-switch"
                              aria-checked="${isActive ? "true" : "false"}"
                              aria-label="Status akun @${escapeHTML(u.username)}"
                              data-user-action="toggle-status"
                              data-user-id="${escapeHTML(u.id)}"
                              data-username="${escapeHTML(u.username)}"
                              data-next-active="${isActive ? "0" : "1"}"
                            ><span class="status-switch-thumb"></span></button>
                            <span class="status-switch-label">${isActive ? "ON" : "OFF"}</span>
                          </div>
                        `
                        : `<span class="tag-chip">Aktif</span>`
                    }
                    <div class="user-action-group">
                      <button
                        type="button"
                        class="btn-card-action btn-icon-only"
                        data-user-action="edit"
                        data-user-id="${escapeHTML(u.id)}"
                        aria-label="Edit akun @${escapeHTML(u.username)}"
                        title="Edit Akun"
                      >${EDIT_ICON_SVG}</button>
                      ${
                        !isSelf
                          ? `
                            <button
                              type="button"
                              class="btn-card-action btn-icon-only danger-text"
                              data-user-action="delete"
                              data-user-id="${escapeHTML(u.id)}"
                              data-username="${escapeHTML(u.username)}"
                              aria-label="Hapus akun @${escapeHTML(u.username)}"
                              title="Hapus"
                            >${TRASH_ICON_SVG}</button>
                          `
                          : ""
                      }
                    </div>
                  </div>
                `
                : ""
            }
          </article>
        `;
      })
      .join("");
  }

  function openUserModal(targetUser = null) {
    if (!isAdminSession()) return;
    const isEdit = Boolean(targetUser && targetUser.id);
    const isSelf = isEdit && targetUser.id === session?.user_id;

    $("user-form")?.reset();
    if ($("user-id")) $("user-id").value = isEdit ? targetUser.id : "";
    if ($("user-modal-title")) $("user-modal-title").textContent = isEdit ? "Edit Akun" : "Tambah Akun";
    if ($("user-username")) $("user-username").value = isEdit ? targetUser.username : "";
    if ($("user-role")) $("user-role").value = isEdit ? targetUser.role : "karyawan";

    $("user-status-field")?.classList.toggle("hidden", !isEdit);
    if ($("user-is-active")) {
      const isActive = !isEdit || (targetUser.is_active !== 0 && targetUser.is_active !== false);
      $("user-is-active").value = isActive ? "1" : "0";
      $("user-is-active").disabled = isSelf;
    }

    if ($("user-password")) {
      $("user-password").type = "password";
      $("user-password").value = "";
      $("user-password").required = !isEdit;
    }
    const eyeBtn = document.querySelector("[data-toggle-password='user-password']");
    setPasswordToggleVisual(eyeBtn, false);

    $("user-password-required")?.classList.toggle("hidden", isEdit);
    setStatusMessage($("user-form-message"), "");
    $("user-modal")?.classList.remove("hidden");
  }

  function closeUserModal() {
    $("user-modal")?.classList.add("hidden");
    $("user-form")?.reset();
    setStatusMessage($("user-form-message"), "");
  }

  async function saveUser(event) {
    event.preventDefault();
    if (!isAdminSession()) return;

    const msgEl = $("user-form-message");
    const actionMsgEl = $("users-action-message");
    setStatusMessage(msgEl, "");
    setStatusMessage(actionMsgEl, "");

    const targetId = ($("user-id")?.value || "").trim();
    const isEdit = Boolean(targetId);
    const username = sanitizeText($("user-username")?.value || "", 64).toLowerCase();
    const role = ($("user-role")?.value || "karyawan").toLowerCase();
    const password = $("user-password")?.value || "";
    const isActiveVal = $("user-is-active")?.value !== "0";

    if (
      username.length < 3 ||
      (!isEdit && password.length < 4) ||
      (isEdit && password && password.length < 4)
    ) {
      setStatusMessage(msgEl, "Username min. 3 karakter dan password min. 4 karakter.");
      return;
    }

    if (!isEdit) {
      try {
        await apiRequest("/api/users", {
          method: "POST",
          body: JSON.stringify({ username, password, role })
        });
        closeUserModal();
        setStatusMessage(actionMsgEl, `Akun @${username} berhasil ditambahkan.`, true);
        await loadUsers();
        await loadDashboardSummary();
        await loadActivityLogs();
      } catch (error) {
        if (handleAuthError(error)) return;
        setStatusMessage(msgEl, error.message);
      }
      return;
    }

    const oldUser = users.find(u => u.id === targetId);
    const statusLabel = isActiveVal ? "Aktif" : "Beku";
    const roleLabel = role === "admin" ? "Admin" : "Karyawan";
    const pwNote = password ? " Password baru juga akan diterapkan." : "";

    openConfirmDialog({
      title: "Konfirmasi Perubahan Akun",
      message: `Simpan perubahan pada akun @${oldUser?.username || username}? Data baru: username @${username}, role ${roleLabel}, status ${statusLabel}.${pwNote}`,
      confirmText: "Simpan Perubahan",
      confirmVariant: "primary",
      onConfirm: async () => {
        try {
          const body = { username, role, is_active: isActiveVal };
          if (password) body.password = password;
          await apiRequest(`/api/users/${encodeURIComponent(targetId)}`, {
            method: "PATCH",
            body: JSON.stringify(body)
          });
          closeUserModal();
          setStatusMessage(actionMsgEl, `Akun @${username} berhasil diperbarui.`, true);
          await loadUsers();
          await loadDashboardSummary();
          await loadActivityLogs();
        } catch (error) {
          if (handleAuthError(error)) return;
          setStatusMessage(msgEl, error.message);
        }
      }
    });
  }

  function requestToggleUserStatus(targetId, username, nextActive) {
    if (!isAdminSession()) return;
    const actionLabel = nextActive ? "Aktifkan" : "Bekukan";
    const extraMsg = nextActive
      ? `Akun @${username} akan dapat masuk kembali ke workspace.`
      : `Sesi aktif akun @${username} akan dihentikan sehingga tidak bisa masuk sampai diaktifkan kembali.`;

    openConfirmDialog({
      title: `${actionLabel} Akun`,
      message: `${actionLabel} akun @${username}? ${extraMsg}`,
      confirmText: actionLabel,
      confirmVariant: nextActive ? "primary" : "danger",
      onConfirm: async () => {
        const actionMsgEl = $("users-action-message");
        try {
          await apiRequest(`/api/users/${encodeURIComponent(targetId)}`, {
            method: "PATCH",
            body: JSON.stringify({ is_active: nextActive })
          });
          setStatusMessage(
            actionMsgEl,
            `Akun @${username} berhasil ${nextActive ? "diaktifkan" : "dibekukan"}.`,
            true
          );
          await loadUsers();
          await loadDashboardSummary();
          await loadActivityLogs();
        } catch (error) {
          if (handleAuthError(error)) return;
          setStatusMessage(actionMsgEl, error.message);
        }
      }
    });
  }

  function requestDeleteUser(targetId, username) {
    if (!isAdminSession()) return;
    openConfirmDialog({
      title: "Hapus Akun",
      message: `Hapus permanen akun @${username}? Sesi dan catatan pribadinya akan ikut dihapus.`,
      confirmText: "Hapus",
      confirmVariant: "danger",
      onConfirm: async () => {
        const actionMsgEl = $("users-action-message");
        try {
          await apiRequest(`/api/users/${encodeURIComponent(targetId)}`, { method: "DELETE" });
          setStatusMessage(actionMsgEl, `Akun @${username} berhasil dihapus.`, true);
          await loadUsers();
          await loadDashboardSummary();
          await loadActivityLogs();
        } catch (error) {
          if (handleAuthError(error)) return;
          setStatusMessage(actionMsgEl, error.message);
        }
      }
    });
  }

  /* ================= BLOCKED / ARCHIVED ================= */
  async function loadBlocked() {
    if (isBackendSession() && navigator.onLine) {
      try {
        const data = await apiRequest("/api/blocked");
        blockedPersonal = Array.isArray(data.personal) ? data.personal : [];
        blockedTeam = Array.isArray(data.team) ? data.team : [];
        renderBlocked();
        return;
      } catch (error) {
        if (handleAuthError(error)) return;
      }
    }

    const allAddresses = await getAll(STORES.addresses);
    const localWs = allAddresses.filter(item => item.workspace_id === workspaceId());
    blockedPersonal = localWs.filter(item => Boolean(item.hidden_local) && !item.deleted_at);
    blockedTeam = isAdminSession() ? localWs.filter(item => Boolean(item.deleted_at)) : [];
    renderBlocked();
  }

  function renderBlocked() {
    const isAdmin = isAdminSession();
    const guest = isGuestMode();
    const pList = $("blocked-personal-list");
    const pEmpty = $("blocked-personal-empty");
    if ($("blocked-personal-count")) {
      $("blocked-personal-count").textContent = `${blockedPersonal.length} alamat`;
    }

    if (pList) {
      if (!blockedPersonal.length) {
        pList.innerHTML = "";
        pEmpty?.classList.remove("hidden");
      } else {
        pEmpty?.classList.add("hidden");
        pList.innerHTML = blockedPersonal
          .map(
            item => `
              <article class="address-card">
                <div class="address-card-heading">
                  <strong>${escapeHTML(item.nama)}</strong>
                  ${guest ? "" : `<span class="tag-chip">${escapeHTML(normalizeCategory(item.category))}</span>`}
                </div>
                <p class="address-card-phone">${escapeHTML(item.phone_key)}</p>
                <div class="address-card-actions">
                  <button type="button" class="btn-card-action" data-blocked-action="restore" data-scope="personal" data-id="${escapeHTML(item.id)}" data-nama="${escapeHTML(item.nama)}">Pulihkan</button>
                </div>
              </article>
            `
          )
          .join("");
      }
    }

    const tSection = $("blocked-team-section");
    tSection?.classList.toggle("hidden", !isAdmin);
    if (!isAdmin) return;

    const tList = $("blocked-team-list");
    const tEmpty = $("blocked-team-empty");
    if ($("blocked-team-count")) {
      $("blocked-team-count").textContent = `${blockedTeam.length} alamat`;
    }

    if (tList) {
      if (!blockedTeam.length) {
        tList.innerHTML = "";
        tEmpty?.classList.remove("hidden");
      } else {
        tEmpty?.classList.add("hidden");
        tList.innerHTML = blockedTeam
          .map(
            item => `
              <article class="address-card">
                <div class="address-card-heading">
                  <strong>${escapeHTML(item.nama)}</strong>
                  <span class="status-chip status-chip-frozen">Blokir Tim</span>
                </div>
                <p class="address-card-phone">${escapeHTML(item.phone_key)}</p>
                <div class="address-card-actions">
                  <button type="button" class="btn-card-action ok-text" data-blocked-action="restore" data-scope="team" data-id="${escapeHTML(item.id)}" data-nama="${escapeHTML(item.nama)}">Pulihkan Tim</button>
                  <button type="button" class="btn-card-action danger-text" data-blocked-action="permanent" data-id="${escapeHTML(item.id)}" data-nama="${escapeHTML(item.nama)}">Hapus Permanen</button>
                </div>
              </article>
            `
          )
          .join("");
      }
    }
  }

  function requestRestoreBlockedAddress(id, scope = "personal", nama = "alamat") {
    const isTeam = scope === "team";
    openConfirmDialog({
      title: isTeam ? "Pulihkan Alamat Tim" : "Pulihkan Alamat",
      message: isTeam
        ? `Pulihkan "${nama}" agar tampil kembali untuk seluruh anggota tim?`
        : `Pulihkan "${nama}" ke daftar alamat Anda?`,
      confirmText: "Pulihkan",
      confirmVariant: "primary",
      onConfirm: async () => {
        await restoreBlockedAddress(id, scope);
      }
    });
  }

  async function restoreBlockedAddress(id, scope = "personal") {
    if (isBackendSession()) {
      try {
        await apiRequest(
          `/api/addresses/${encodeURIComponent(id)}/restore?scope=${encodeURIComponent(scope)}`,
          {
            method: "POST",
            body: JSON.stringify({ scope })
          }
        );
      } catch (error) {
        if (handleAuthError(error)) return;
        await queueChange("restore", { id, scope });
      }
    }
    const existing = await getOne(STORES.addresses, id);
    if (existing) {
      await put(STORES.addresses, {
        ...existing,
        hidden_local: scope === "personal" ? false : existing.hidden_local,
        deleted_at: scope === "team" ? null : existing.deleted_at,
        updated_at: now()
      });
    }
    await loadData();
    await loadBlocked();
    if (scope === "team" && isAdminSession()) {
      await loadDashboardSummary();
      await loadActivityLogs();
    }
  }

  function requestDeletePermanentAddress(id, nama = "alamat") {
    if (!isAdminSession()) return;
    openConfirmDialog({
      title: "Hapus Permanen",
      message: `Hapus "${nama}" secara permanen dari server dan seluruh tim? Tindakan ini tidak dapat dibatalkan.`,
      confirmText: "Hapus",
      confirmVariant: "danger",
      onConfirm: async () => {
        try {
          await apiRequest(`/api/addresses/${encodeURIComponent(id)}?permanent=1`, {
            method: "DELETE"
          });
        } catch (error) {
          if (handleAuthError(error)) return;
          openConfirmDialog({
            title: "Gagal Menghapus",
            message: error.message || "Gagal menghapus alamat dari server.",
            confirmText: "Tutup",
            confirmVariant: "primary",
            onConfirm: () => {}
          });
          return;
        }
        await remove(STORES.addresses, id);
        await loadData();
        await loadBlocked();
        await loadDashboardSummary();
        await loadActivityLogs();
      }
    });
  }

  /* ================= NAVIGATION ================= */
  function showView(name) {
    const isAdmin = isAdminSession();
    if (name === "users") name = isAdmin ? "dashboard" : "home";
    if (name === "dashboard" && !isAdmin) name = "home";

    document.querySelectorAll(".view-section").forEach(view => view.classList.add("hidden"));
    $("view-" + name)?.classList.remove("hidden");

    document.querySelectorAll(".nav-item").forEach(button => {
      const isActive = button.dataset.view === name;
      button.classList.toggle("active", isActive);
      if (isActive) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });

    const titles = {
      home: "Daftar Alamat",
      blocked: "Daftar Terblokir",
      backup: "Backup & Restore",
      dashboard: "Dashboard Workspace"
    };
    if ($("page-title")) $("page-title").textContent = titles[name] || name;

    if (name === "blocked") loadBlocked();
    else if (name === "dashboard") loadDashboardData();

    updateStickyOffset();
    closeSidebar();
  }

  function openSidebar() {
    $("sidebar")?.classList.add("open");
    $("sidebar-backdrop")?.classList.remove("hidden");
    requestAnimationFrame(() => $("sidebar-backdrop")?.classList.add("visible"));
  }

  function closeSidebar() {
    $("sidebar")?.classList.remove("open");
    $("sidebar-backdrop")?.classList.remove("visible");
    $("sidebar-backdrop")?.classList.add("hidden");
  }

  /* ================= SEARCH RATE LIMIT & RENDER ================= */
  function isSearchRateLimited() {
    const ts = Date.now();
    if (ts < searchBlockedUntil) return true;

    const windowMs = 5000;
    while (searchTimestamps.length && searchTimestamps[0] < ts - windowMs) {
      searchTimestamps.shift();
    }
    if (searchTimestamps.length >= 18) {
      searchBlockedUntil = ts + 2500;
      return true;
    }
    searchTimestamps.push(ts);
    return false;
  }

  function renderAddresses() {
    const container = $("address-list");
    const emptyState = $("address-empty-state");
    const countEl = $("address-count");
    const searchInput = $("search-input");
    const clearBtn = $("btn-clear-search");
    const keyword = sanitizeText(searchInput?.value || "", 120).toLowerCase();
    const guest = isGuestMode();

    clearBtn?.classList.toggle("hidden", keyword.length === 0);

    const active = addresses.filter(item => !item.deleted_at && !item.hidden_local);
    const filtered = active
      .filter(item => {
        const cat = normalizeCategory(item.category);
        if (!guest && activeCategory && activeCategory !== "semua" && cat !== activeCategory) {
          return false;
        }
        if (!keyword) return true;
        const fields = guest
          ? [item.nama, item.tag_daerah, item.alamat_lengkap, item.phone_key]
          : [item.nama, item.tag_daerah, cat, item.alamat_lengkap, item.phone_key];
        return fields.some(val => String(val || "").toLowerCase().includes(keyword));
      })
      .sort((a, b) => {
        const cmp = compareNaturalUpperFirst(a.nama, b.nama);
        if (cmp !== 0) return cmp;
        return compareNaturalUpperFirst(a.phone_key, b.phone_key);
      });

    if (countEl) countEl.textContent = String(filtered.length);
    if (!container) return;

    if (!filtered.length) {
      container.innerHTML = "";
      emptyState?.classList.remove("hidden");
      return;
    }

    emptyState?.classList.add("hidden");
    container.innerHTML = filtered
      .map(item => {
        const catBadge = guest
          ? ""
          : `<span class="tag-chip category">${escapeHTML(normalizeCategory(item.category))}</span>`;
        const tagBadge = item.tag_daerah
          ? `<span class="tag-chip">${escapeHTML(item.tag_daerah)}</span>`
          : "";
        return `
          <article class="address-card" data-action="open-detail" data-id="${escapeHTML(item.id)}" role="button" tabindex="0">
            <div class="address-card-heading">
              <button type="button" class="address-name-button" data-action="open-detail" data-id="${escapeHTML(item.id)}">
                <span class="address-name">${escapeHTML(item.nama)}</span>
              </button>
              <div class="status-badges-row">
                ${catBadge}
                ${tagBadge}
              </div>
            </div>
            <p class="address-card-phone">${escapeHTML(item.phone_key)}</p>
          </article>
        `;
      })
      .join("");
  }

  /* ================= ADDRESS FORM ================= */
  function openAddressForm(id = null) {
    editingId = id;
    const item = addresses.find(a => a.id === id);
    const personal = personalDetails.find(d => d.address_id === id);
    const guest = isGuestMode();

    $("address-form")?.reset();
    if ($("addr-id")) $("addr-id").value = id || "";
    setStatusMessage($("address-form-message"), "");
    if ($("modal-title")) $("modal-title").textContent = item ? "Edit Alamat" : "Tambah Alamat";

    if (item) {
      const legacyCategory = guest ? null : normalizeCategory(item.category);
      renderCategoryControls(legacyCategory);
      $("addr-nama").value = item.nama;
      $("addr-phone").value = item.phone_original || item.phone_key;
      $("addr-tag").value = item.tag_daerah || "";
      if (!guest && $("addr-category-select")) {
        $("addr-category-select").value = legacyCategory;
      }
      $("addr-full").value = item.alamat_lengkap || "";
      $("addr-maps").value = item.link_maps || "";
    } else {
      renderCategoryControls(null);
      if (!guest && $("addr-category-select")) {
        $("addr-category-select").value = "uncategory";
      }
    }

    if (personal) {
      $("addr-personal-full").value = personal.alamat_pribadi || "";
      $("addr-personal-note").value = personal.catatan_pribadi || "";
    }

    $("address-modal")?.classList.remove("hidden");
  }

  function closeAddressForm() {
    $("address-modal")?.classList.add("hidden");
    editingId = null;
  }

  async function persistAddressRecord({ record, old, personalAlamat, personalNote, isMainChanged, isPersonalChanged }) {
    const msgEl = $("address-form-message");
    const addressId = record.id;

    try {
      await put(STORES.addresses, record);
      if (isBackendSession() && (!old || isMainChanged)) {
        await queueChange(old ? "update" : "create", record);
      }

      if (personalAlamat || personalNote || personalDetails.some(d => d.address_id === addressId)) {
        const detailRecord = {
          key: `${workspaceId()}::${userId()}::${addressId}`,
          workspace_id: workspaceId(),
          user_id: userId(),
          address_id: addressId,
          alamat_pribadi: personalAlamat,
          catatan_pribadi: personalNote,
          updated_at: now()
        };
        await put(STORES.details, detailRecord);
        if (isBackendSession() && isPersonalChanged) {
          await queueChange("personal_detail", {
            ...detailRecord,
            address_snapshot: record
          });
        }
      }
    } catch (err) {
      console.error("[SaveAddress] Gagal menyimpan ke IndexedDB:", err);
      setStatusMessage(
        msgEl,
        "Gagal menyimpan ke penyimpanan lokal: " + (err.message || "kuota penuh atau izin storage diblokir.")
      );
      return;
    }

    if (isBackendSession() && navigator.onLine) {
      try {
        await apiRequest("/api/addresses", {
          method: "POST",
          body: JSON.stringify({
            ...record,
            personal_detail: { alamat_pribadi: personalAlamat, catatan_pribadi: personalNote }
          })
        });
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("[SaveAddress] Tersimpan lokal, gagal sinkron ke server:", error);
      }
    }

    closeAddressForm();
    await loadData();
    if (isAdminSession() && (!old || isMainChanged)) {
      await loadDashboardSummary();
      await loadActivityLogs();
    }
  }

  async function saveAddress(event) {
    event.preventDefault();
    const msgEl = $("address-form-message");
    setStatusMessage(msgEl, "");

    const guest = isGuestMode();
    const nama = sanitizeText($("addr-nama").value, 120);
    const phone = sanitizeText($("addr-phone").value, 40);
    const phoneKey = normalizePhone(phone);
    const tag = sanitizeText($("addr-tag").value, 100);
    const category = guest
      ? "uncategory"
      : normalizeCategory($("addr-category-select")?.value || "uncategory");
    const alamat = sanitizeText($("addr-full").value, 500);
    const maps = sanitizeText($("addr-maps").value, 400);
    const personalAlamat = sanitizeText($("addr-personal-full").value, 400);
    const personalNote = sanitizeText($("addr-personal-note").value, 400);

    if (!nama || !alamat || !validPhone(phoneKey)) {
      setStatusMessage(msgEl, "Periksa kembali nama, alamat, dan nomor telepon.");
      return;
    }

    if (maps) {
      try {
        const url = new URL(maps);
        if (!["http:", "https:"].includes(url.protocol)) throw new Error();
      } catch {
        setStatusMessage(msgEl, "Link Google Maps tidak valid.");
        return;
      }
    }

    const existing = addresses.find(
      item => item.phone_key === phoneKey && !item.deleted_at && !item.hidden_local
    );
    if (existing && existing.id !== editingId) {
      setStatusMessage(msgEl, "Nomor telepon sudah terdaftar.");
      return;
    }

    const old = addresses.find(item => item.id === editingId);
    const oldPersonal = personalDetails.find(d => d.address_id === editingId);
    const addressId = editingId || uid();

    const record = {
      id: addressId,
      workspace_id: workspaceId(),
      phone_key: phoneKey,
      phone_original: phone,
      nama,
      tag_daerah: tag,
      category,
      alamat_lengkap: alamat,
      link_maps: maps,
      created_at: old?.created_at || now(),
      updated_at: now(),
      deleted_at: null,
      hidden_local: false
    };

    const isMainChanged =
      !old ||
      old.nama !== record.nama ||
      old.phone_key !== record.phone_key ||
      old.phone_original !== record.phone_original ||
      (old.tag_daerah || "") !== record.tag_daerah ||
      normalizeCategory(old.category) !== record.category ||
      (old.alamat_lengkap || "") !== record.alamat_lengkap ||
      (old.link_maps || "") !== record.link_maps;

    const isPersonalChanged =
      (oldPersonal?.alamat_pribadi || "") !== personalAlamat ||
      (oldPersonal?.catatan_pribadi || "") !== personalNote;

    if (old) {
      openConfirmDialog({
        title: "Konfirmasi Perubahan Alamat",
        message: isMainChanged
          ? `Simpan perubahan pada alamat "${old.nama}"?`
          : `Simpan perubahan catatan pribadi untuk "${old.nama}"? (Catatan pribadi tidak tercatat di log aktivitas.)`,
        confirmText: "Simpan Perubahan",
        confirmVariant: "primary",
        onConfirm: async () => {
          await persistAddressRecord({
            record,
            old,
            personalAlamat,
            personalNote,
            isMainChanged,
            isPersonalChanged
          });
        }
      });
      return;
    }

    await persistAddressRecord({
      record,
      old: null,
      personalAlamat,
      personalNote,
      isMainChanged: true,
      isPersonalChanged
    });
  }

  /* ================= DETAIL MODAL ================= */
  function openDetail(id) {
    const item = addresses.find(a => a.id === id);
    if (!item) return;
    activeDetailId = id;
    const personal = personalDetails.find(d => d.address_id === id);
    const guest = isGuestMode();

    $("detail-name").textContent = item.nama;
    if (guest) {
      $("detail-tag").textContent = item.tag_daerah || "";
    } else {
      $("detail-tag").textContent = `${normalizeCategory(item.category)}${item.tag_daerah ? " · " + item.tag_daerah : ""}`;
    }

    $("detail-phone").textContent = item.phone_key;
    $("detail-phone-link").href = "https://wa.me/" + encodeURIComponent(item.phone_key);
    $("detail-main-address").textContent = item.alamat_lengkap || "Belum ada alamat utama.";

    const mapsLink = $("detail-maps-link");
    if (item.link_maps) {
      mapsLink.href = item.link_maps;
      mapsLink.classList.remove("hidden");
    } else {
      mapsLink.href = "#";
      mapsLink.classList.add("hidden");
    }

    const pAddr = (personal?.alamat_pribadi || "").trim();
    const pNote = (personal?.catatan_pribadi || "").trim();
    const pSection = $("detail-personal-section");
    const pAddrEl = $("detail-personal-address");
    const pNoteEl = $("detail-personal-note");

    if (!pAddr && !pNote) {
      pSection?.classList.add("hidden");
    } else {
      pSection?.classList.remove("hidden");
      if (pAddr) {
        pAddrEl.textContent = pAddr;
        pAddrEl.classList.remove("hidden");
      } else {
        pAddrEl.textContent = "";
        pAddrEl.classList.add("hidden");
      }
      if (pNote) {
        pNoteEl.textContent = `Catatan: ${pNote}`;
        pNoteEl.classList.remove("hidden");
      } else {
        pNoteEl.textContent = "";
        pNoteEl.classList.add("hidden");
      }
    }
    $("detail-created-at").textContent = "Dibuat: " + formatDate(item.created_at);
    $("detail-updated-at").textContent = "Diperbarui: " + formatDate(item.updated_at);
    $("address-detail-modal")?.classList.remove("hidden");
  }

  function closeDetail() {
    $("address-detail-modal")?.classList.add("hidden");
    activeDetailId = null;
  }

  /* ================= DELETE / BLOCK ================= */
  function confirmDelete(id) {
    const item = addresses.find(a => a.id === id);
    if (!item) return;
    const isAdmin = isAdminSession();

    $("confirm-delete-text").textContent = `Pilih tindakan untuk "${item.nama}":`;
    $("btn-confirm-delete-personal").dataset.targetId = id;
    $("btn-confirm-delete-team").dataset.targetId = id;
    $("btn-confirm-delete-permanent").dataset.targetId = id;
    $("btn-confirm-delete-team")?.classList.toggle("hidden", !isAdmin);
    $("btn-confirm-delete-permanent")?.classList.toggle("hidden", !isAdmin);
    $("confirm-delete-modal")?.classList.remove("hidden");
  }

  function closeDeleteModal() {
    $("confirm-delete-modal")?.classList.add("hidden");
  }

  async function executeDelete(targetId, scope = "personal", permanent = false) {
    const item = addresses.find(a => a.id === targetId);
    if (!item) return;

    const runAction = async () => {
      if (permanent) {
        if (!isAdminSession()) return;
        try {
          await apiRequest(`/api/addresses/${encodeURIComponent(item.id)}?permanent=1`, {
            method: "DELETE"
          });
        } catch (error) {
          if (handleAuthError(error)) return;
          if ($("confirm-delete-text")) {
            $("confirm-delete-text").textContent =
              "Gagal menghapus permanen: " + (error.message || "server tidak merespons.");
          }
          return;
        }
        await remove(STORES.addresses, item.id);
      } else if (scope === "team") {
        if (!isAdminSession()) return;
        item.deleted_at = now();
        item.updated_at = now();
        await put(STORES.addresses, item);
        await queueChange("delete", { id: item.id, scope: "team" });
        if (navigator.onLine) {
          try {
            await apiRequest(`/api/addresses/${encodeURIComponent(item.id)}?scope=team`, {
              method: "DELETE"
            });
          } catch (error) {
            if (handleAuthError(error)) return;
          }
        }
      } else {
        item.hidden_local = true;
        item.updated_at = now();
        await put(STORES.addresses, item);
        if (isBackendSession()) {
          await queueChange("delete", { id: item.id, scope: "personal" });
          if (navigator.onLine) {
            try {
              await apiRequest(`/api/addresses/${encodeURIComponent(item.id)}?scope=personal`, {
                method: "DELETE"
              });
            } catch (error) {
              if (handleAuthError(error)) return;
            }
          }
        }
      }

      closeDeleteModal();
      closeDetail();
      await loadData();
      if (isAdminSession() && (permanent || scope === "team")) {
        await loadDashboardSummary();
        await loadActivityLogs();
      }
      if (!$("view-blocked")?.classList.contains("hidden")) await loadBlocked();
    };

    const titleMap = {
      permanent: "Hapus Permanen",
      team: "Blokir untuk Tim",
      personal: "Sembunyikan Alamat"
    };
    const msgMap = {
      permanent: `Hapus permanen "${item.nama}" dari server dan seluruh tim? Tindakan ini tidak dapat dibatalkan.`,
      team: `Blokir "${item.nama}" untuk seluruh anggota tim?`,
      personal: `Sembunyikan "${item.nama}" dari daftar Anda? (Tidak tercatat di log aktivitas.)`
    };
    const modeKey = permanent ? "permanent" : scope;

    openConfirmDialog({
      title: titleMap[modeKey] || "Konfirmasi Hapus",
      message: msgMap[modeKey] || `Lanjutkan tindakan untuk "${item.nama}"?`,
      confirmText: permanent ? "Hapus" : "Lanjutkan",
      confirmVariant: modeKey === "personal" ? "primary" : "danger",
      onConfirm: runAction
    });
  }

  /* ================= CHANGE QUEUE ================= */
  async function queueChange(action, payload) {
    await put(STORES.changes, {
      id: uid(),
      workspace_id: workspaceId(),
      action,
      payload,
      created_at: now(),
      status: "pending"
    });
  }

  /* ================= BACKUP & RESTORE ================= */
  async function downloadBackup() {
    let backup = null;
    if (isBackendSession() && navigator.onLine) {
      try {
        backup = await apiRequest("/api/backup/export");
      } catch (error) {
        if (handleAuthError(error)) return;
      }
    }
    if (!backup) {
      const [allAddresses, allDetails, allCats] = await Promise.all([
        getAll(STORES.addresses),
        getAll(STORES.details),
        getAll(STORES.categories)
      ]);
      const ws = workspaceId();
      const uidVal = userId();
      const guest = isGuestMode();
      backup = {
        app: "DaftarAlamat",
        version: 2,
        exported_at: now(),
        workspace_id: ws,
        addresses: allAddresses
          .filter(item => item.workspace_id === ws)
          .map(item => (guest ? { ...item, category: "uncategory" } : item)),
        personal_details: allDetails.filter(
          item => item.workspace_id === ws && item.user_id === uidVal
        ),
        categories: guest
          ? []
          : allCats
              .filter(c => c.workspace_id === ws)
              .map(c => ({ id: c.id, name: c.name }))
      };
    }
    const blob = new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `backup-alamat-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    URL.revokeObjectURL(url);
    setStatusMessage($("backup-status"), "Backup berhasil diunduh.", true);
  }

  function hasWeirdFilename(name) {
    const str = String(name || "");
    if (!str || !str.toLowerCase().endsWith(".json")) return true;
    return /[\x00-\x1f\x7f\\/:*?"<>|;]/.test(str);
  }

  async function prepareRestore() {
    const file = $("restore-file-input")?.files[0];
    if (!file) {
      setStatusMessage($("backup-status"), "Pilih file backup terlebih dahulu.");
      return;
    }
    if (hasWeirdFilename(file.name)) {
      setStatusMessage($("backup-status"), "Nama file harus berekstensi .json dan tanpa karakter tidak valid.");
      return;
    }
    if (file.size > 15 * 1024 * 1024) {
      setStatusMessage($("backup-status"), "Ukuran file maksimal 15 MB.");
      return;
    }

    try {
      const data = JSON.parse(await file.text());
      if (
        data.app !== "DaftarAlamat" ||
        !Array.isArray(data.addresses) ||
        (data.version !== undefined && ![1, 2].includes(Number(data.version)))
      ) {
        throw new Error("Format file backup tidak dikenali.");
      }
      const guest = isGuestMode();
      pendingBackupData = {
        ...data,
        personal_details: Array.isArray(data.personal_details) ? data.personal_details : [],
        categories: guest ? [] : (Array.isArray(data.categories) ? data.categories : [])
      };
      $("restore-preview")?.classList.remove("hidden");
      if ($("restore-preview")) {
        $("restore-preview").textContent = guest
          ? `Ditemukan ${pendingBackupData.addresses.length} alamat dan ${pendingBackupData.personal_details.length} catatan pribadi. (Mode Guest tanpa kategori.)`
          : `Ditemukan ${pendingBackupData.addresses.length} alamat, ${pendingBackupData.personal_details.length} catatan pribadi, dan ${pendingBackupData.categories.length} kategori.`;
      }
      $("restore-confirm-modal")?.classList.remove("hidden");
    } catch (error) {
      setStatusMessage($("backup-status"), "Restore gagal: " + error.message);
    }
  }

  function closeRestoreModal() {
    $("restore-confirm-modal")?.classList.add("hidden");
    pendingBackupData = null;
  }

  async function executeRestore() {
    if (!pendingBackupData) return;
    const data = pendingBackupData;

    try {
      if (isBackendSession() && navigator.onLine) {
        try {
          const serverRes = await apiRequest("/api/backup/merge", {
            method: "POST",
            body: JSON.stringify(data)
          });
          closeRestoreModal();
          $("restore-file-input").value = "";
          $("restore-file-name").textContent = "Belum ada file dipilih";
          $("btn-restore-backup").disabled = true;
          await loadData();
          await loadCategories();
          if (isAdminSession()) {
            await loadDashboardSummary();
            await loadActivityLogs();
          }
          setStatusMessage(
            $("backup-status"),
            `Merge server selesai: ${serverRes.added} baru, ${serverRes.skipped_existing} sudah ada, ${serverRes.skipped_invalid} tidak valid.`,
            true
          );
          return;
        } catch (error) {
          if (handleAuthError(error)) return;
        }
      }

      // Restore lokal (Guest / offline)
      const ws = workspaceId();
      const uidVal = userId();
      const guest = isGuestMode();
      const [localAddrs, localCats] = await Promise.all([
        getAll(STORES.addresses),
        getAll(STORES.categories)
      ]);

      const byPhone = new Map(
        localAddrs.filter(item => item.workspace_id === ws).map(item => [item.phone_key, item])
      );
      const existingCatNames = new Set(
        localCats
          .filter(c => c.workspace_id === ws)
          .map(c => sanitizeText(c.name, 80).toLowerCase())
      );

      let added = 0;
      let skippedExisting = 0;
      let skippedInvalid = 0;
      let addedCats = 0;
      let addedDetails = 0;

      if (!guest) {
        for (const incomingCat of data.categories || []) {
          const catName = sanitizeText(
            typeof incomingCat === "string" ? incomingCat : incomingCat?.name,
            80
          );
          if (!catName || ["semua", "uncategory"].includes(catName.toLowerCase())) continue;
          const lower = catName.toLowerCase();
          if (existingCatNames.has(lower)) continue;
          await put(STORES.categories, {
            id: uid(),
            workspace_id: ws,
            name: catName,
            created_at: now()
          });
          existingCatNames.add(lower);
          addedCats++;
        }
      }

      const phoneToLocalId = new Map();
      for (const [pKey, localItem] of byPhone.entries()) {
        phoneToLocalId.set(pKey, localItem.id);
      }

      for (const incoming of data.addresses) {
        const phone = normalizePhone(incoming?.phone_key || incoming?.phone_original);
        if (!validPhone(phone)) {
          skippedInvalid++;
          continue;
        }
        const existing = byPhone.get(phone);
        if (existing) {
          skippedExisting++;
          phoneToLocalId.set(phone, existing.id);
          continue;
        }
        const record = {
          id: uid(),
          workspace_id: ws,
          phone_key: phone,
          phone_original: sanitizeText(incoming.phone_original || phone, 40),
          nama: sanitizeText(incoming.nama || "Tanpa Nama", 120),
          tag_daerah: sanitizeText(incoming.tag_daerah || "", 100),
          category: guest ? "uncategory" : normalizeCategory(incoming.category),
          alamat_lengkap: sanitizeText(incoming.alamat_lengkap || "", 500),
          link_maps: sanitizeText(incoming.link_maps || "", 400),
          created_at: incoming.created_at || now(),
          updated_at: now(),
          deleted_at: null,
          hidden_local: Boolean(incoming.hidden_local)
        };
        await put(STORES.addresses, record);
        byPhone.set(phone, record);
        phoneToLocalId.set(phone, record.id);
        added++;
      }

      const incomingAddrById = new Map();
      for (const a of data.addresses) {
        if (a && a.id) incomingAddrById.set(a.id, a);
      }
      for (const detail of data.personal_details || []) {
        if (!detail || !detail.address_id) continue;
        const srcAddr = incomingAddrById.get(detail.address_id);
        if (!srcAddr) continue;
        const phone = normalizePhone(srcAddr.phone_key || srcAddr.phone_original);
        const targetAddrId = phoneToLocalId.get(phone);
        if (!targetAddrId) continue;

        const pKey = `${ws}::${uidVal}::${targetAddrId}`;
        const existingDetail = await getOne(STORES.details, pKey);
        if (existingDetail) continue;

        await put(STORES.details, {
          key: pKey,
          workspace_id: ws,
          user_id: uidVal,
          address_id: targetAddrId,
          alamat_pribadi: sanitizeText(detail.alamat_pribadi || "", 400),
          catatan_pribadi: sanitizeText(detail.catatan_pribadi || "", 400),
          updated_at: now()
        });
        addedDetails++;
      }

      closeRestoreModal();
      $("restore-file-input").value = "";
      $("restore-file-name").textContent = "Belum ada file dipilih";
      $("btn-restore-backup").disabled = true;
      await loadData();
      setStatusMessage(
        $("backup-status"),
        guest
          ? `Merge lokal selesai: ${added} alamat baru, ${addedDetails} catatan, ${skippedExisting} sudah ada, ${skippedInvalid} tidak valid.`
          : `Merge lokal selesai: ${added} alamat baru, ${addedDetails} catatan, ${addedCats} kategori, ${skippedExisting} sudah ada, ${skippedInvalid} tidak valid.`,
        true
      );
    } catch (error) {
      closeRestoreModal();
      console.error("[Restore] Gagal restore lokal:", error);
      setStatusMessage($("backup-status"), "Restore gagal: " + error.message);
    }
  }

  /* ================= SYNC QUEUE ================= */
  async function flushChangeQueue() {
    if (!isBackendSession() || isSyncing || !navigator.onLine) return;
    isSyncing = true;
    try {
      const allChanges = await getAll(STORES.changes);
      const pending = allChanges.filter(
        c => c.workspace_id === workspaceId() && c.status === "pending"
      );
      for (const change of pending) {
        if (change.action === "delete" && change.payload?.id) {
          await apiRequest(
            `/api/addresses/${encodeURIComponent(change.payload.id)}?scope=${encodeURIComponent(change.payload.scope || "personal")}`,
            { method: "DELETE" }
          );
        } else if (change.action === "restore" && change.payload?.id) {
          await apiRequest(
            `/api/addresses/${encodeURIComponent(change.payload.id)}/restore?scope=${encodeURIComponent(change.payload.scope || "personal")}`,
            {
              method: "POST",
              body: JSON.stringify({ scope: change.payload.scope || "personal" })
            }
          );
        } else if (change.action === "personal_detail" && change.payload?.address_id) {
          const baseAddr =
            change.payload.address_snapshot ||
            (await getOne(STORES.addresses, change.payload.address_id));
          if (baseAddr) {
            await apiRequest("/api/addresses", {
              method: "POST",
              body: JSON.stringify({
                ...baseAddr,
                personal_detail: {
                  alamat_pribadi: change.payload.alamat_pribadi || "",
                  catatan_pribadi: change.payload.catatan_pribadi || ""
                }
              })
            });
          }
        } else if (change.action === "create" || change.action === "update") {
          await apiRequest("/api/addresses", {
            method: "POST",
            body: JSON.stringify(change.payload)
          });
        }
        await remove(STORES.changes, change.id);
      }
    } catch (error) {
      handleAuthError(error);
    } finally {
      isSyncing = false;
    }
  }

  /* ================= CONNECTION ================= */
  async function updateConnection() {
    const online = navigator.onLine;
    const statusPill = $("connection-status-text");
    if ($("auth-connection-text")) {
      $("auth-connection-text").textContent = online
        ? "Mode lokal siap digunakan"
        : "Offline · Mode lokal siap digunakan";
    }
    if (statusPill) {
      statusPill.textContent = online ? "Lokal" : "Offline";
      statusPill.classList.toggle("offline", !online);
    }
    if ($("sidebar-sync-text")) {
      $("sidebar-sync-text").textContent = online
        ? "Tersimpan di perangkat"
        : "Offline · Tersimpan lokal";
    }

    let backendReachable = false;
    if (online) {
      try {
        await apiRequest("/api/health", {}, 2500);
        backendReachable = true;
      } catch {
        backendReachable = false;
      }
    }
    if (backendReachable) {
      if (statusPill) {
        statusPill.textContent = "Server OK";
        statusPill.classList.remove("offline");
      }
      if ($("sidebar-sync-text")) $("sidebar-sync-text").textContent = "Terhubung ke backend";
      await flushChangeQueue();
    }
    $("offline-banner")?.classList.toggle("hidden", online);
    updateStickyOffset();
  }

  /* ================= EVENTS ================= */
  function bindEvents() {
    bindPasswordToggles();

    // Auth
    $("btn-guest-login")?.addEventListener("click", createGuest);
    $("auth-form")?.addEventListener("submit", handleAuthSubmit);
    $("btn-toggle-auth-mode")?.addEventListener("click", () => setAuthMode("register-admin"));
    $("btn-auth-login")?.addEventListener("click", () => setAuthMode("login"));

    // Accordions (Dashboard Workspace)
    document.querySelectorAll("[data-accordion-toggle]").forEach(btn => {
      btn.addEventListener("click", () => toggleAccordion(btn.dataset.accordionToggle));
    });

    // Users (Dashboard Workspace)
    $("btn-open-add-user")?.addEventListener("click", () => openUserModal(null));
    $("users-list")?.addEventListener("click", event => {
      const editBtn = event.target.closest("[data-user-action='edit']");
      if (editBtn) {
        const target = users.find(u => u.id === editBtn.dataset.userId);
        if (target) openUserModal(target);
        return;
      }
      const toggleBtn = event.target.closest("[data-user-action='toggle-status']");
      if (toggleBtn) {
        requestToggleUserStatus(
          toggleBtn.dataset.userId,
          toggleBtn.dataset.username,
          toggleBtn.dataset.nextActive === "1"
        );
        return;
      }
      const delBtn = event.target.closest("[data-user-action='delete']");
      if (delBtn) requestDeleteUser(delBtn.dataset.userId, delBtn.dataset.username);
    });
    $("btn-close-user-modal")?.addEventListener("click", closeUserModal);
    $("btn-cancel-user-modal")?.addEventListener("click", closeUserModal);
    $("user-form")?.addEventListener("submit", saveUser);

    // Categories (Dashboard Workspace)
    $("category-add-form")?.addEventListener("submit", addCategoryFromDashboard);
    $("categories-list")?.addEventListener("click", event => {
      const editBtn = event.target.closest("[data-cat-action='edit']");
      if (editBtn) {
        openCategoryEditModal(editBtn.dataset.catId, editBtn.dataset.catName);
        return;
      }
      const delBtn = event.target.closest("[data-cat-action='delete']");
      if (delBtn) {
        requestDeleteCategory(
          delBtn.dataset.catId,
          delBtn.dataset.catName,
          Number(delBtn.dataset.catUsage || 0)
        );
      }
    });
    $("btn-close-category-modal")?.addEventListener("click", closeCategoryEditModal);
    $("btn-cancel-category-modal")?.addEventListener("click", closeCategoryEditModal);
    $("category-edit-form")?.addEventListener("submit", handleCategoryEditSubmit);

    // Activity Log Pagination
    $("btn-logs-prev")?.addEventListener("click", () => {
      if (logsCurrentPage > 1) {
        logsCurrentPage--;
        renderActivityLogs();
      }
    });
    $("btn-logs-next")?.addEventListener("click", () => {
      const totalPages = Math.max(1, Math.ceil(activityLogs.length / LOGS_PER_PAGE));
      if (logsCurrentPage < totalPages) {
        logsCurrentPage++;
        renderActivityLogs();
      }
    });

    // Navigation & Sidebar
    document.querySelectorAll(".nav-item").forEach(button =>
      button.addEventListener("click", () => showView(button.dataset.view))
    );
    $("btn-sync-now")?.addEventListener("click", manualSync);
    $("btn-toggle-sidebar")?.addEventListener("click", openSidebar);
    $("btn-close-sidebar")?.addEventListener("click", closeSidebar);
    $("sidebar-backdrop")?.addEventListener("click", closeSidebar);
    $("btn-logout")?.addEventListener("click", () => logout(""));

    // Blocked view
    $("view-blocked")?.addEventListener("click", event => {
      const btn = event.target.closest("[data-blocked-action]");
      if (!btn) return;
      if (btn.dataset.blockedAction === "restore") {
        requestRestoreBlockedAddress(
          btn.dataset.id,
          btn.dataset.scope || "personal",
          btn.dataset.nama || "alamat"
        );
      } else if (btn.dataset.blockedAction === "permanent") {
        requestDeletePermanentAddress(btn.dataset.id, btn.dataset.nama);
      }
    });

    // Address modal & list
    $("btn-fab-add")?.addEventListener("click", () => openAddressForm());
    $("btn-empty-add")?.addEventListener("click", () => openAddressForm());
    $("btn-close-modal")?.addEventListener("click", closeAddressForm);
    $("btn-cancel-modal")?.addEventListener("click", closeAddressForm);
    $("address-form")?.addEventListener("submit", saveAddress);

    $("address-list")?.addEventListener("click", event => {
      const card = event.target.closest("[data-action='open-detail']");
      if (card) openDetail(card.dataset.id);
    });
    $("address-list")?.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        const card = event.target.closest("[data-action='open-detail']");
        if (card) {
          event.preventDefault();
          openDetail(card.dataset.id);
        }
      }
    });

    // Detail modal
    $("btn-close-detail")?.addEventListener("click", closeDetail);
    $("btn-detail-edit")?.addEventListener("click", () => {
      const id = activeDetailId;
      closeDetail();
      if (id) openAddressForm(id);
    });
    $("btn-detail-delete")?.addEventListener("click", () => {
      if (activeDetailId) confirmDelete(activeDetailId);
    });

    // Delete options modal
    $("btn-close-delete")?.addEventListener("click", closeDeleteModal);
    $("btn-cancel-delete")?.addEventListener("click", closeDeleteModal);
    $("btn-confirm-delete-personal")?.addEventListener("click", e =>
      executeDelete(e.currentTarget.dataset.targetId, "personal", false)
    );
    $("btn-confirm-delete-team")?.addEventListener("click", e =>
      executeDelete(e.currentTarget.dataset.targetId, "team", false)
    );
    $("btn-confirm-delete-permanent")?.addEventListener("click", e =>
      executeDelete(e.currentTarget.dataset.targetId, "team", true)
    );

    // Generic confirm modal
    $("btn-close-confirm-dialog")?.addEventListener("click", closeConfirmDialog);
    $("btn-cancel-dialog-ok")?.addEventListener("click", closeConfirmDialog);
    $("btn-confirm-dialog-ok")?.addEventListener("click", async () => {
      const fn = pendingConfirmAction;
      closeConfirmDialog();
      if (typeof fn === "function") await fn();
    });

    // Search & category filter
    $("search-input")?.addEventListener("input", () => {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = setTimeout(() => {
        if (isSearchRateLimited()) {
          if ($("search-hint")) {
            $("search-hint").textContent = "Terlalu cepat mencari, tunggu 2–3 detik…";
          }
          return;
        }
        if ($("search-hint")) {
          $("search-hint").textContent = "Daftar alamat diurutkan otomatis (angka, lalu huruf besar-kecil).";
        }
        renderAddresses();
      }, 180);
    });

    $("btn-clear-search")?.addEventListener("click", () => {
      if ($("search-input")) $("search-input").value = "";
      if ($("search-hint")) {
        $("search-hint").textContent = "Daftar alamat diurutkan otomatis (angka, lalu huruf besar-kecil).";
      }
      renderAddresses();
    });

    $("category-filter")?.addEventListener("change", e => {
      activeCategory = e.target.value || "semua";
      renderAddresses();
    });

    // Backup & Restore
    $("btn-download-backup")?.addEventListener("click", downloadBackup);
    $("restore-file-input")?.addEventListener("change", event => {
      const file = event.target.files[0];
      if ($("restore-file-name")) {
        $("restore-file-name").textContent = file ? file.name : "Belum ada file dipilih";
      }
      if ($("btn-restore-backup")) $("btn-restore-backup").disabled = !file;
    });
    $("btn-restore-backup")?.addEventListener("click", prepareRestore);
    $("btn-close-restore-confirm")?.addEventListener("click", closeRestoreModal);
    $("btn-cancel-restore")?.addEventListener("click", closeRestoreModal);
    $("btn-confirm-restore")?.addEventListener("click", executeRestore);

    // Keyboard escape untuk modal konfirmasi
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        if (!$("confirm-dialog-modal")?.classList.contains("hidden")) closeConfirmDialog();
      }
    });

    window.addEventListener("online", updateConnection);
    window.addEventListener("offline", updateConnection);
    window.addEventListener("resize", updateStickyOffset);
  }

  async function init() {
    bindEvents();
    try {
      await openDatabase();
      loadSession();
      if (session?.workspace_id && (session.role === "guest" || authToken)) {
        await enterApplication();
      } else {
        $("auth-screen")?.classList.remove("hidden");
        $("app-screen")?.classList.add("hidden");
        await updateConnection();
      }
    } catch (err) {
      console.error("[Init] Gagal membuka penyimpanan lokal:", err);
      if ($("auth-message")) {
        $("auth-message").textContent =
          "Gagal membuka penyimpanan lokal: " + (err.message || "pastikan browser mengizinkan IndexedDB.");
      }
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
