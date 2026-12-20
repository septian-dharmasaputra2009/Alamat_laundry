"use strict";

/* =====================================================
   DAFTAR ALAMAT
   Frontend Hybrid: Backend Flask API (MongoDB Atlas) + IndexedDB Offline
   Version: 2.6 (Blokir Bertingkat, Bekukan Akun & Sinkron)
===================================================== */

(() => {
  /* ================= CONFIG ================= */
  const DB_NAME = "DaftarAlamatDB";
  const DB_VERSION = 1;

  const STORES = {
    addresses: "addresses",
    details: "personalDetails",
    changes: "changeQueue"
  };

  const SESSION_KEY = "daftarAlamatSession";
  const TOKEN_KEY = "daftarAlamatToken";
  const GUEST_WORKSPACE_KEY = "daftarAlamatGuestWorkspace";
  const API_BASE_KEY = "daftarAlamatApiBase";

  const DEFAULT_API_BASE =
    window.DA_API_BASE ||
    (location.protocol.startsWith("http") &&
    (location.hostname === "127.0.0.1" || location.hostname === "localhost")
      ? (location.port === "5000" ? location.origin : `${location.protocol}//${location.hostname}:5000`)
      : "https://alamat-laundry-ae8t81b4l-tayeons-projects.vercel.app");

  let db = null;
  let session = null;
  let authToken = null;
  let authMode = "login"; // "login" | "register-admin"
  let addresses = [];
  let personalDetails = [];
  let users = [];
  let blockedPersonal = [];
  let blockedTeam = [];
  let editingId = null;
  let deletingId = null;
  let activeDetailId = null;
  let sortAsc = true;
  let pendingBackupData = null;
  let isSyncing = false;
  const $ = id => document.getElementById(id);

  const uid = () =>
    crypto.randomUUID
      ? crypto.randomUUID()
      : Date.now() + "-" + Math.random().toString(36).slice(2);

  const now = () => new Date().toISOString();

  const escapeHTML = value =>
    String(value ?? "").replace(/[&<>"']/g, char => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#039;"
    })[char]);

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

  /* ================= DATABASE ================= */
  function openDatabase() {
    return new Promise((resolve, reject) => {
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
      };

      request.onsuccess = () => {
        db = request.result;
        resolve(db);
      };

      request.onerror = () => reject(request.error);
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
      tx.onabort = () => reject(tx.error);
    });
  }

  function remove(name, key) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction(name, "readwrite");
      tx.objectStore(name).delete(key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  }

  /* ================= API CLIENT ================= */
  function getApiBase() {
    const saved = (localStorage.getItem(API_BASE_KEY) || "").trim();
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
          ? "🧊 Akun Anda sedang dibekukan oleh Admin."
          : "🔒 Sesi telah berakhir. Silakan masuk kembali.";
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

  /* ================= SESSION ================= */
  const workspaceId = () => session.workspace_id;
  const userId = () => session.user_id;

  function saveSession() {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    if (authToken) {
      localStorage.setItem(TOKEN_KEY, authToken);
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  }

  function loadSession() {
    try {
      session = JSON.parse(localStorage.getItem(SESSION_KEY));
    } catch {
      session = null;
    }
    authToken = localStorage.getItem(TOKEN_KEY) || null;
  }

  function setAuthMode(mode) {
    authMode = mode;
    const isRegister = mode === "register-admin";
    const loginTab = $("btn-auth-login");
    const regTab = $("btn-toggle-auth-mode");
    const submitBtn = $("auth-submit-btn");
    const subtitle = $("auth-subtitle");
    const wsField = $("auth-workspace-field");

    loginTab?.classList.toggle("active", !isRegister);
    loginTab?.setAttribute("aria-pressed", String(!isRegister));
    regTab?.classList.toggle("active", isRegister);
    regTab?.setAttribute("aria-pressed", String(isRegister));
    wsField?.classList.toggle("hidden", !isRegister);

    if (submitBtn) {
      submitBtn.textContent = isRegister ? "✨ Daftar Admin & Buat Workspace" : "🚀 Masuk ke Aplikasi";
    }
    if (subtitle) {
      subtitle.textContent = isRegister
        ? "Buat akun Admin baru untuk workspace tim, atau pakai mode Guest offline."
        : "Masuk ke workspace Admin atau Karyawan, atau langsung pakai mode Guest offline.";
    }
    $("auth-message").textContent = "";
  }

  async function handleAuthSubmit(event) {
    event.preventDefault();
    const msgEl = $("auth-message");
    msgEl.textContent = "";

    const username = ($("auth-username")?.value || "").trim().toLowerCase();
    const password = $("auth-password")?.value || "";
    const workspaceName = ($("auth-workspace-name")?.value || "").trim();

    if (username.length < 3 || password.length < 4) {
      msgEl.textContent = "⚠️ Username minimal 3 karakter dan password minimal 4 karakter.";
      return;
    }

    const submitBtn = $("auth-submit-btn");
    if (submitBtn) submitBtn.disabled = true;

    try {
      const endpoint =
        authMode === "register-admin" ? "/api/auth/register-admin" : "/api/auth/login";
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
      msgEl.textContent =
        `❌ ${error.message || "Gagal terhubung ke server."} Gunakan Guest jika ingin mode offline murni.`;
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  async function createGuest() {
    const guestBtn = $("btn-guest-login");
    if (guestBtn) {
      guestBtn.disabled = true;
      guestBtn.innerHTML = `<span aria-hidden="true">⏳</span> Membuka workspace lokal…`;
    }

    try {
      authToken = null;
      localStorage.removeItem(TOKEN_KEY);

      let guestMeta = null;
      try {
        guestMeta = JSON.parse(localStorage.getItem(GUEST_WORKSPACE_KEY));
      } catch {
        guestMeta = null;
      }

      if (!guestMeta?.user_id || !guestMeta?.workspace_id) {
        const id = uid();
        guestMeta = {
          user_id: id,
          workspace_id: "guest-" + id
        };
        localStorage.setItem(GUEST_WORKSPACE_KEY, JSON.stringify(guestMeta));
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
    } catch (error) {
      console.error("Gagal membuka workspace:", error);
      $("app-screen").classList.add("hidden");
      $("auth-screen").classList.remove("hidden");
      $("auth-message").textContent = "Workspace gagal dibuka. Silakan muat ulang aplikasi.";
    } finally {
      if (guestBtn) {
        guestBtn.disabled = false;
        guestBtn.innerHTML = `<span aria-hidden="true">🙋</span> Lanjut sebagai Guest`;
      }
    }
  }

  function logout(message = "") {
    session = null;
    authToken = null;
    users = [];
    blockedPersonal = [];
    blockedTeam = [];
    localStorage.removeItem(SESSION_KEY);
    localStorage.removeItem(TOKEN_KEY);
    closeSidebar();
    $("app-screen").classList.add("hidden");
    $("auth-screen").classList.remove("hidden");
    $("auth-message").textContent = typeof message === "string" ? message : "";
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

  /* ================= APPLICATION ================= */
  async function enterApplication() {
    $("auth-screen").classList.add("hidden");
    $("app-screen").classList.remove("hidden");

    const ok = await verifySessionWithServer();
    if (!ok || !session) return;

    $("user-display").textContent = "@" + session.username;
    $("role-badge").textContent =
      session.role === "guest" ? "Guest" : session.role === "admin" ? "Admin" : "Karyawan";

    const isAdmin = session.role === "admin" && isBackendSession();
    $("nav-users")?.classList.toggle("hidden", !isAdmin);
    $("blocked-team-section")?.classList.toggle("hidden", !isAdmin);
    $("btn-sync-now")?.classList.toggle("hidden", !isBackendSession());

    await loadData();
    if (isAdmin) {
      await loadUsers();
    }
    showView("home");
    await updateConnection();
  }

  async function cacheServerAddresses(serverItems, hiddenIds = []) {
    const ws = workspaceId();
    const uidVal = userId();
    const serverActiveIds = new Set(serverItems.map(item => item.id));
    const hiddenSet = new Set(hiddenIds);

    for (const item of serverItems) {
      const addrRecord = {
        id: item.id,
        workspace_id: item.workspace_id || ws,
        phone_key: item.phone_key,
        phone_original: item.phone_original || item.phone_key,
        nama: item.nama,
        tag_daerah: item.tag_daerah || "",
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
        const detailRecord = {
          key: pd.key || `${ws}::${uidVal}::${item.id}`,
          workspace_id: pd.workspace_id || ws,
          user_id: pd.user_id || uidVal,
          address_id: item.id,
          alamat_pribadi: pd.alamat_pribadi || "",
          catatan_pribadi: pd.catatan_pribadi || "",
          updated_at: pd.updated_at || now()
        };
        await put(STORES.details, detailRecord);
      }
    }

    const allLocal = await getAll(STORES.addresses);
    for (const localItem of allLocal) {
      if (localItem.workspace_id !== ws) continue;
      if (hiddenSet.has(localItem.id)) {
        await put(STORES.addresses, { ...localItem, hidden_local: true });
      } else if (!serverActiveIds.has(localItem.id) && !localItem.deleted_at && !localItem.hidden_local) {
        await put(STORES.addresses, { ...localItem, deleted_at: now() });
      }
    }
  }

  async function loadData() {
    if (isBackendSession()) {
      try {
        await flushChangeQueue();
        const data = await apiRequest("/api/addresses");
        const serverItems = Array.isArray(data.addresses) ? data.addresses : [];
        const hiddenIds = Array.isArray(data.hidden_address_ids) ? data.hidden_address_ids : [];
        await cacheServerAddresses(serverItems, hiddenIds);
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Gagal memuat dari backend, pakai cache lokal:", error);
      }
    }

    const [allAddresses, allDetails] = await Promise.all([
      getAll(STORES.addresses),
      getAll(STORES.details)
    ]);

    addresses = allAddresses.filter(item => item.workspace_id === workspaceId());
    personalDetails = allDetails.filter(
      item => item.workspace_id === workspaceId() && item.user_id === userId()
    );

    renderAddresses();
  }

  async function manualSync() {
    if (!isBackendSession()) return;
    const btn = $("btn-sync-now");
    const label = $("sync-btn-label");
    if (btn) btn.disabled = true;
    if (label) label.textContent = "Menyinkronkan…";

    try {
      await flushChangeQueue();
      await loadData();
      if (session?.role === "admin") {
        await loadUsers();
      }
      if (!$("view-blocked")?.classList.contains("hidden")) {
        await loadBlocked();
      }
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

  /* ================= USERS (ADMIN - KARYAWAN) ================= */
  async function loadUsers() {
    if (!(session?.role === "admin" && isBackendSession())) return;
    try {
      const data = await apiRequest("/api/users");
      users = Array.isArray(data.users) ? data.users : [];
      renderUsers();
    } catch (error) {
      if (handleAuthError(error)) return;
      console.warn("Gagal memuat daftar akun:", error);
    }
  }

  function renderUsers() {
    const listEl = $("users-list");
    const countEl = $("users-count");
    if (!listEl) return;

    if (countEl) {
      countEl.textContent = `${users.length} akun`;
    }

    if (!users.length) {
      listEl.innerHTML = `<p class="hint-text">Belum ada anggota tambahan di workspace ini.</p>`;
      return;
    }

    const canManage = session?.role === "admin" && isBackendSession();
    listEl.innerHTML = users.map(u => {
      const isSelf = u.id === session?.user_id;
      const isActive = u.is_active !== 0 && u.is_active !== false;
      return `
      <article class="address-card" data-user-id="${escapeHTML(u.id)}">
        <div class="address-card-heading">
          <strong>@${escapeHTML(u.username)}${isSelf ? " (Anda)" : ""}</strong>
          <div class="status-badges-row">
            <span class="tag-chip">${escapeHTML(u.role)}</span>
            <span class="status-chip ${isActive ? "status-chip-active" : "status-chip-frozen"}">
              ${isActive ? "Aktif" : "Beku"}
            </span>
          </div>
        </div>
        <p class="address-card-phone">Dibuat: ${escapeHTML(formatDate(u.created_at))}</p>
        ${canManage ? `
          <div class="address-card-actions">
            <button type="button" class="btn-card-action" data-user-action="edit" data-user-id="${escapeHTML(u.id)}">
              ✏️ Edit Akun
            </button>
          </div>
        ` : ""}
      </article>
    `;
    }).join("");
  }

  function openUserModal(targetUser = null) {
    if (!(session?.role === "admin" && isBackendSession())) return;
    const isEdit = Boolean(targetUser && targetUser.id);
    const isSelf = isEdit && targetUser.id === session?.user_id;

    $("user-form")?.reset();
    if ($("user-id")) $("user-id").value = isEdit ? targetUser.id : "";
    if ($("user-modal-title")) {
      $("user-modal-title").textContent = isEdit ? "✏️ Edit Akun" : "👤 Tambah Akun";
    }
    if ($("user-username")) $("user-username").value = isEdit ? targetUser.username : "";
    if ($("user-role")) $("user-role").value = isEdit ? targetUser.role : "karyawan";

    const statusField = $("user-status-field");
    const statusSelect = $("user-is-active");
    const statusHint = $("user-status-hint");
    statusField?.classList.toggle("hidden", !isEdit);
    if (statusSelect) {
      const isActive = !isEdit || (targetUser.is_active !== 0 && targetUser.is_active !== false);
      statusSelect.value = isActive ? "1" : "0";
      statusSelect.disabled = isSelf;
    }
    if (statusHint) {
      statusHint.textContent = isSelf
        ? "Anda tidak dapat membekukan akun Anda sendiri."
        : "Akun yang dibekukan tidak dapat login sampai diaktifkan kembali.";
    }

    const passInput = $("user-password");
    const reqMark = $("user-password-required");
    const passHint = $("user-password-hint");
    if (passInput) {
      passInput.value = "";
      passInput.required = !isEdit;
    }
    if (reqMark) reqMark.classList.toggle("hidden", isEdit);
    if (passHint) {
      passHint.textContent = isEdit
        ? "Kosongkan jika tidak ingin mengganti password (min. 4 karakter jika diisi)."
        : "Minimal 4 karakter.";
    }

    if ($("user-form-message")) $("user-form-message").textContent = "";
    $("user-modal")?.classList.remove("hidden");
    setTimeout(() => $("user-username")?.focus(), 80);
  }

  function openEditUserModal(targetId) {
    const target = users.find(u => u.id === targetId);
    if (!target) return;
    openUserModal(target);
  }

  function closeUserModal() {
    $("user-modal")?.classList.add("hidden");
    $("user-form")?.reset();
    if ($("user-id")) $("user-id").value = "";
    if ($("user-form-message")) $("user-form-message").textContent = "";
  }

  async function saveUser(event) {
    event.preventDefault();
    if (!(session?.role === "admin" && isBackendSession())) return;

    const msgEl = $("user-form-message");
    if (msgEl) msgEl.textContent = "";

    const targetId = ($("user-id")?.value || "").trim();
    const isEdit = Boolean(targetId);
    const username = ($("user-username")?.value || "").trim().toLowerCase();
    const role = ($("user-role")?.value || "karyawan").trim().toLowerCase();
    const password = $("user-password")?.value || "";
    const isActiveVal = $("user-is-active")?.value !== "0";

    if (username.length < 3) {
      if (msgEl) msgEl.textContent = "⚠️ Username minimal 3 karakter.";
      return;
    }
    if (!isEdit && password.length < 4) {
      if (msgEl) msgEl.textContent = "⚠️ Password minimal 4 karakter.";
      return;
    }
    if (isEdit && password && password.length < 4) {
      if (msgEl) msgEl.textContent = "⚠️ Password baru minimal 4 karakter.";
      return;
    }
    if (!["admin", "karyawan"].includes(role)) {
      if (msgEl) msgEl.textContent = "⚠️ Role harus admin atau karyawan.";
      return;
    }

    const submitBtn = $("btn-save-user");
    if (submitBtn) submitBtn.disabled = true;

    try {
      let res;
      if (isEdit) {
        const body = { username, role, is_active: isActiveVal };
        if (password) body.password = password;
        res = await apiRequest(`/api/users/${encodeURIComponent(targetId)}`, {
          method: "PATCH",
          body: JSON.stringify(body)
        });
      } else {
        res = await apiRequest("/api/users", {
          method: "POST",
          body: JSON.stringify({ username, password, role })
        });
      }

      if (isEdit && targetId === session.user_id && res?.user) {
        session.username = res.user.username;
        session.role = res.user.role;
        saveSession();
        $("user-display").textContent = "@" + session.username;
        $("role-badge").textContent = session.role === "admin" ? "Admin" : "Karyawan";
        if (session.role !== "admin") {
          $("nav-users")?.classList.add("hidden");
          $("blocked-team-section")?.classList.add("hidden");
          closeUserModal();
          showView("home");
          return;
        }
      }

      closeUserModal();
      await loadUsers();
    } catch (error) {
      if (handleAuthError(error)) return;
      if (msgEl) msgEl.textContent = `❌ Gagal menyimpan akun: ${error.message}`;
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  /* ================= BLOCKED / ARCHIVED ================= */
  async function loadBlocked() {
    if (isBackendSession()) {
      try {
        const data = await apiRequest("/api/blocked");
        blockedPersonal = Array.isArray(data.personal) ? data.personal : [];
        blockedTeam = Array.isArray(data.team) ? data.team : [];
        renderBlocked();
        return;
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Gagal memuat daftar terblokir dari server, pakai cache lokal:", error);
      }
    }

    const allAddresses = await getAll(STORES.addresses);
    const localWs = allAddresses.filter(item => item.workspace_id === workspaceId());
    blockedPersonal = localWs.filter(item => Boolean(item.hidden_local) && !item.deleted_at);
    blockedTeam =
      session?.role === "admin" && isBackendSession()
        ? localWs.filter(item => Boolean(item.deleted_at))
        : [];
    renderBlocked();
  }

  function renderBlocked() {
    const isAdmin = session?.role === "admin" && isBackendSession();

    const pList = $("blocked-personal-list");
    const pEmpty = $("blocked-personal-empty");
    const pCount = $("blocked-personal-count");
    if (pCount) pCount.textContent = `${blockedPersonal.length} alamat`;

    if (pList) {
      if (!blockedPersonal.length) {
        pList.innerHTML = "";
        pEmpty?.classList.remove("hidden");
      } else {
        pEmpty?.classList.add("hidden");
        pList.innerHTML = blockedPersonal.map(item => `
          <article class="address-card" data-blocked-id="${escapeHTML(item.id)}">
            <div class="address-card-heading">
              <strong>👤 ${escapeHTML(item.nama)}</strong>
              <span class="tag-chip">${escapeHTML(item.tag_daerah || "Tanpa tag")}</span>
            </div>
            <p class="address-card-phone">📞 ${escapeHTML(item.phone_key)}</p>
            <div class="address-card-actions">
              <button
                type="button"
                class="btn-card-action"
                data-blocked-action="restore"
                data-scope="personal"
                data-id="${escapeHTML(item.id)}"
              >
                ↩️ Pulihkan
              </button>
            </div>
          </article>
        `).join("");
      }
    }

    const tSection = $("blocked-team-section");
    tSection?.classList.toggle("hidden", !isAdmin);
    if (!isAdmin) return;

    const tList = $("blocked-team-list");
    const tEmpty = $("blocked-team-empty");
    const tCount = $("blocked-team-count");
    if (tCount) tCount.textContent = `${blockedTeam.length} alamat`;

    if (tList) {
      if (!blockedTeam.length) {
        tList.innerHTML = "";
        tEmpty?.classList.remove("hidden");
      } else {
        tEmpty?.classList.add("hidden");
        tList.innerHTML = blockedTeam.map(item => `
          <article class="address-card" data-blocked-id="${escapeHTML(item.id)}">
            <div class="address-card-heading">
              <strong>👤 ${escapeHTML(item.nama)}</strong>
              <span class="status-chip status-chip-frozen">Blokir Tim</span>
            </div>
            <p class="address-card-phone">📞 ${escapeHTML(item.phone_key)}</p>
            <div class="address-card-actions">
              <button
                type="button"
                class="btn-card-action"
                data-blocked-action="restore"
                data-scope="team"
                data-id="${escapeHTML(item.id)}"
              >
                ↩️ Pulihkan Tim
              </button>
              <button
                type="button"
                class="btn-card-action danger-text"
                data-blocked-action="permanent"
                data-id="${escapeHTML(item.id)}"
              >
                🗑️ Hapus Permanen
              </button>
            </div>
          </article>
        `).join("");
      }
    }
  }

  async function restoreBlockedAddress(id, scope = "personal") {
    if (isBackendSession()) {
      try {
        await apiRequest(`/api/addresses/${encodeURIComponent(id)}/restore?scope=${encodeURIComponent(scope)}`, {
          method: "POST",
          body: JSON.stringify({ scope })
        });
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Pulihkan via server gagal, antre lokal:", error);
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
  }

  async function deletePermanentAddress(id) {
    if (!(session?.role === "admin" && isBackendSession())) return;
    if (!confirm("Hapus alamat ini secara permanen dari server dan seluruh tim?")) return;

    try {
      await apiRequest(`/api/addresses/${encodeURIComponent(id)}?permanent=1`, {
        method: "DELETE"
      });
    } catch (error) {
      if (handleAuthError(error)) return;
      alert(`Gagal menghapus permanen: ${error.message}`);
      return;
    }

    await remove(STORES.addresses, id);
    await loadData();
    await loadBlocked();
  }

  /* ================= NAVIGATION ================= */
  function showView(name) {
    if (name === "users" && !(session?.role === "admin" && isBackendSession())) {
      name = "home";
    }
    document.querySelectorAll(".view-section").forEach(view => {
      view.classList.add("hidden");
    });

    $("view-" + name)?.classList.remove("hidden");

    document.querySelectorAll(".nav-item").forEach(button => {
      const isActive = button.dataset.view === name;
      button.classList.toggle("active", isActive);
      if (isActive) {
        button.setAttribute("aria-current", "page");
      } else {
        button.removeAttribute("aria-current");
      }
    });

    const titles = {
      home: "🏠 Daftar Alamat",
      blocked: "🚫 Daftar Terblokir",
      backup: "💾 Backup & Restore",
      users: "👥 Kelola Akun"
    };

    $("page-title").textContent = titles[name] || name;
    if (name === "users") {
      loadUsers();
    } else if (name === "blocked") {
      loadBlocked();
    }
    closeSidebar();
  }

  function openSidebar() {
    const sidebar = $("sidebar");
    const backdrop = $("sidebar-backdrop");
    sidebar.classList.add("open");
    backdrop.classList.remove("hidden");
    requestAnimationFrame(() => backdrop.classList.add("visible"));
  }

  function closeSidebar() {
    const sidebar = $("sidebar");
    const backdrop = $("sidebar-backdrop");
    sidebar.classList.remove("open");
    backdrop.classList.remove("visible");
    backdrop.classList.add("hidden");
  }

  /* ================= RENDER ADDRESSES ================= */
  function renderAddresses() {
    const container = $("address-list");
    const emptyState = $("address-empty-state");
    const countEl = $("address-count");
    const searchInput = $("search-input");
    const clearBtn = $("btn-clear-search");
    const keyword = searchInput.value.trim().toLowerCase();

    clearBtn.classList.toggle("hidden", keyword.length === 0);

    const active = addresses.filter(item => !item.deleted_at && !item.hidden_local);
    const filtered = active
      .filter(item => {
        if (!keyword) return true;
        return [
          item.nama,
          item.tag_daerah,
          item.alamat_lengkap,
          item.phone_key
        ].some(val => String(val || "").toLowerCase().includes(keyword));
      })
      .sort((a, b) => {
        const cmp = a.nama.localeCompare(b.nama, "id");
        return sortAsc ? cmp : -cmp;
      });

    if (countEl) {
      countEl.textContent = String(filtered.length);
    }

    if (!filtered.length) {
      container.innerHTML = "";
      emptyState?.classList.remove("hidden");
      return;
    }

    emptyState?.classList.add("hidden");

    container.innerHTML = filtered.map(item => `
      <article class="address-card" data-action="open-detail" data-id="${escapeHTML(item.id)}" role="button" tabindex="0">
        <div class="address-card-heading">
          <button
            type="button"
            class="address-name-button"
            data-action="open-detail"
            data-id="${escapeHTML(item.id)}"
          >
            <span class="address-name">👤 ${escapeHTML(item.nama)}</span>
          </button>
          <span class="tag-chip address-tag">
            ${escapeHTML(item.tag_daerah || "Tanpa tag")}
          </span>
        </div>
        <p class="address-card-phone">📞 ${escapeHTML(item.phone_key)}</p>
      </article>
    `).join("");
  }

  /* ================= ADDRESS FORM ================= */
  function openAddressForm(id = null, focusPersonal = false) {
    editingId = id;
    const item = addresses.find(a => a.id === id);
    const personal = personalDetails.find(d => d.address_id === id);

    $("address-form").reset();
    $("addr-id").value = id || "";
    $("address-form-message").textContent = "";
    $("modal-title").textContent = item ? "✏️ Edit Alamat" : "📝 Tambah Alamat";

    if (item) {
      $("addr-nama").value = item.nama;
      $("addr-phone").value = item.phone_original || item.phone_key;
      $("addr-tag").value = item.tag_daerah || "";
      $("addr-full").value = item.alamat_lengkap || "";
      $("addr-maps").value = item.link_maps || "";
    }

    if (personal) {
      $("addr-personal-full").value = personal.alamat_pribadi || "";
      $("addr-personal-note").value = personal.catatan_pribadi || "";
    }

    $("address-modal").classList.remove("hidden");

    if (focusPersonal) {
      setTimeout(() => $("addr-personal-full").focus(), 80);
    }
  }

  function closeAddressForm() {
    $("address-modal").classList.add("hidden");
    editingId = null;
  }

  async function saveAddress(event) {
    event.preventDefault();
    const msgEl = $("address-form-message");
    msgEl.textContent = "";

    const nama = $("addr-nama").value.trim();
    const phone = $("addr-phone").value.trim();
    const phoneKey = normalizePhone(phone);
    const tag = $("addr-tag").value.trim();
    const alamat = $("addr-full").value.trim();
    const maps = $("addr-maps").value.trim();
    const personalAlamat = $("addr-personal-full").value.trim();
    const personalNote = $("addr-personal-note").value.trim();

    if (!nama || !alamat || !validPhone(phoneKey)) {
      msgEl.textContent = "⚠️ Periksa kembali nama, alamat, dan nomor telepon (contoh: 081234567890).";
      return;
    }

    if (maps) {
      try {
        const url = new URL(maps);
        if (!["http:", "https:"].includes(url.protocol)) throw new Error();
      } catch {
        msgEl.textContent = "⚠️ Link Google Maps tidak valid. Awali dengan https://";
        return;
      }
    }

    const existing = addresses.find(item => item.phone_key === phoneKey && !item.deleted_at && !item.hidden_local);
    if (existing && existing.id !== editingId) {
      msgEl.textContent = "⚠️ Nomor telepon sudah terdaftar. Edit data yang sudah ada.";
      return;
    }

    const old = addresses.find(item => item.id === editingId);
    const addressId = editingId || uid();

    const record = {
      id: addressId,
      workspace_id: workspaceId(),
      phone_key: phoneKey,
      phone_original: phone,
      nama,
      tag_daerah: tag,
      alamat_lengkap: alamat,
      link_maps: maps,
      created_at: old?.created_at || now(),
      updated_at: now(),
      deleted_at: null,
      hidden_local: false
    };

    await put(STORES.addresses, record);
    await queueChange(old ? "update" : "create", record);

    if (personalAlamat || personalNote || personalDetails.some(d => d.address_id === addressId)) {
      const detailRecord = {
        key: workspaceId() + "::" + userId() + "::" + addressId,
        workspace_id: workspaceId(),
        user_id: userId(),
        address_id: addressId,
        alamat_pribadi: personalAlamat,
        catatan_pribadi: personalNote,
        updated_at: now()
      };
      await put(STORES.details, detailRecord);
      await queueChange("personal_detail", detailRecord);
    }

    if (isBackendSession()) {
      try {
        const res = await apiRequest("/api/addresses", {
          method: "POST",
          body: JSON.stringify({
            ...record,
            personal_detail: {
              alamat_pribadi: personalAlamat,
              catatan_pribadi: personalNote
            }
          })
        });
        if (res?.address?.id && res.address.id !== record.id) {
          await remove(STORES.addresses, record.id);
          await put(STORES.addresses, { ...record, id: res.address.id });
        }
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Tersimpan lokal, antre sinkronisasi:", error);
      }
    }

    closeAddressForm();
    await loadData();
  }

  /* ================= DETAIL MODAL ================= */
  function openDetail(id) {
    const item = addresses.find(a => a.id === id);
    if (!item) return;

    activeDetailId = id;
    const personal = personalDetails.find(d => d.address_id === id);

    $("detail-name").textContent = item.nama;
    $("detail-tag").textContent = item.tag_daerah || "Tanpa tag";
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

    $("detail-personal-address").textContent =
      personal?.alamat_pribadi || "Belum ada detail pribadi.";
    $("detail-personal-note").textContent =
      personal?.catatan_pribadi ? `Catatan: ${personal.catatan_pribadi}` : "";

    $("detail-created-at").textContent = "Dibuat: " + formatDate(item.created_at);
    $("detail-updated-at").textContent = "Diperbarui: " + formatDate(item.updated_at);

    $("address-detail-modal").classList.remove("hidden");
  }

  function closeDetail() {
    $("address-detail-modal").classList.add("hidden");
    activeDetailId = null;
  }

  /* ================= DELETE / BLOCK ================= */
  function confirmDelete(id) {
    deletingId = id;
    const item = addresses.find(a => a.id === id);
    const isAdmin = session?.role === "admin" && isBackendSession();

    $("confirm-delete-text").textContent =
      `Pilih tindakan untuk "${item?.nama || "alamat"}":`;
    $("btn-confirm-delete-team")?.classList.toggle("hidden", !isAdmin);
    $("btn-confirm-delete-permanent")?.classList.toggle("hidden", !isAdmin);
    $("confirm-delete-modal").classList.remove("hidden");
  }

  function closeDeleteModal() {
    $("confirm-delete-modal").classList.add("hidden");
    deletingId = null;
  }

  async function executeDelete(scope = "personal", permanent = false) {
    const item = addresses.find(a => a.id === deletingId);
    if (!item) return;

    if (permanent) {
      if (!(session?.role === "admin" && isBackendSession())) return;
      try {
        await apiRequest(`/api/addresses/${encodeURIComponent(item.id)}?permanent=1`, {
          method: "DELETE"
        });
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Hapus permanen gagal:", error);
      }
      await remove(STORES.addresses, item.id);
    } else if (scope === "team") {
      if (!(session?.role === "admin" && isBackendSession())) return;
      item.deleted_at = now();
      item.updated_at = now();
      await put(STORES.addresses, item);
      await queueChange("delete", { id: item.id, scope: "team" });
      try {
        await apiRequest(`/api/addresses/${encodeURIComponent(item.id)}?scope=team`, {
          method: "DELETE"
        });
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Blokir tim tersimpan lokal, antre sinkronisasi:", error);
      }
    } else {
      item.hidden_local = true;
      item.updated_at = now();
      await put(STORES.addresses, item);
      if (isBackendSession()) {
        await queueChange("delete", { id: item.id, scope: "personal" });
        try {
          await apiRequest(`/api/addresses/${encodeURIComponent(item.id)}?scope=personal`, {
            method: "DELETE"
          });
        } catch (error) {
          if (handleAuthError(error)) return;
          console.warn("Arsip pribadi tersimpan lokal, antre sinkronisasi:", error);
        }
      }
    }

    closeDeleteModal();
    closeDetail();
    await loadData();
    if (!$("view-blocked")?.classList.contains("hidden")) {
      await loadBlocked();
    }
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

  /* ================= BACKUP ================= */
  async function downloadBackup() {
    let backup = null;

    if (isBackendSession()) {
      try {
        backup = await apiRequest("/api/backup/export");
      } catch (error) {
        if (handleAuthError(error)) return;
        console.warn("Export backend gagal, pakai data lokal:", error);
      }
    }

    if (!backup) {
      const [allAddresses, allDetails] = await Promise.all([
        getAll(STORES.addresses),
        getAll(STORES.details)
      ]);

      backup = {
        app: "DaftarAlamat",
        version: 1,
        exported_at: now(),
        workspace_id: workspaceId(),
        addresses: allAddresses.filter(item => item.workspace_id === workspaceId()),
        personal_details: allDetails.filter(
          item => item.workspace_id === workspaceId() && item.user_id === userId()
        )
      };
    }

    const blob = new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "backup-alamat-" + new Date().toISOString().slice(0, 10) + ".json";
    link.click();
    URL.revokeObjectURL(url);

    $("backup-status").textContent = "✅ Backup berhasil diunduh.";
  }

  async function prepareRestore() {
    const file = $("restore-file-input").files[0];
    if (!file) {
      $("backup-status").textContent = "⚠️ Pilih file backup terlebih dahulu.";
      return;
    }

    if (file.size > 15 * 1024 * 1024) {
      $("backup-status").textContent = "⚠️ Ukuran file maksimal 15 MB.";
      return;
    }

    try {
      const data = JSON.parse(await file.text());
      if (
        data.app !== "DaftarAlamat" ||
        !Array.isArray(data.addresses) ||
        !Array.isArray(data.personal_details)
      ) {
        throw new Error("Format file backup tidak dikenali.");
      }

      pendingBackupData = data;
      $("restore-preview").classList.remove("hidden");
      $("restore-preview").textContent =
        `📦 Ditemukan ${data.addresses.length} data alamat dan ${data.personal_details.length} catatan pribadi.`;
      $("restore-confirm-modal").classList.remove("hidden");
    } catch (error) {
      $("backup-status").textContent = "❌ Restore gagal: " + error.message;
    }
  }

  function closeRestoreModal() {
    $("restore-confirm-modal").classList.add("hidden");
    pendingBackupData = null;
  }

  async function executeRestore() {
    if (!pendingBackupData) return;
    const data = pendingBackupData;

    try {
      if (isBackendSession()) {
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
          $("backup-status").textContent =
            `✅ Merge server selesai: ${serverRes.added} ditambahkan, ${serverRes.skipped_existing} nomor sudah ada, ${serverRes.skipped_invalid} tidak valid.`;
          return;
        } catch (error) {
          if (handleAuthError(error)) return;
          console.warn("Merge backend gagal, fallback ke merge lokal:", error);
        }
      }

      const local = await getAll(STORES.addresses);
      const byPhone = new Map(
        local
          .filter(item => item.workspace_id === workspaceId())
          .map(item => [item.phone_key, item])
      );

      let added = 0;
      let skippedExisting = 0;
      let skippedInvalid = 0;

      for (const incoming of data.addresses) {
        const phone = normalizePhone(incoming.phone_key || incoming.phone_original);
        if (!validPhone(phone)) {
          skippedInvalid++;
          continue;
        }

        const existing = byPhone.get(phone);
        if (existing) {
          const oldDate = Date.parse(existing.created_at);
          const newDate = Date.parse(incoming.created_at);
          if (Number.isFinite(newDate) && (!Number.isFinite(oldDate) || newDate < oldDate)) {
            const merged = {
              ...incoming,
              id: existing.id,
              workspace_id: workspaceId(),
              phone_key: phone
            };
            await put(STORES.addresses, merged);
            byPhone.set(phone, merged);
          }
          skippedExisting++;
          continue;
        }

        const record = {
          ...incoming,
          id: uid(),
          workspace_id: workspaceId(),
          phone_key: phone,
          created_at: incoming.created_at || now(),
          updated_at: now(),
          hidden_local: false
        };
        await put(STORES.addresses, record);
        byPhone.set(phone, record);
        added++;
      }

      for (const detail of data.personal_details) {
        const phoneRecord = data.addresses.find(item => item.id === detail.address_id);
        if (!phoneRecord) continue;

        const phone = normalizePhone(phoneRecord.phone_key || phoneRecord.phone_original);
        const localRecord = byPhone.get(phone);
        if (!localRecord) continue;

        const personal = {
          ...detail,
          key: workspaceId() + "::" + userId() + "::" + localRecord.id,
          workspace_id: workspaceId(),
          user_id: userId(),
          address_id: localRecord.id
        };

        const oldPersonal = await getOne(STORES.details, personal.key);
        if (!oldPersonal) {
          await put(STORES.details, personal);
        }
      }

      closeRestoreModal();
      $("restore-file-input").value = "";
      $("restore-file-name").textContent = "Belum ada file dipilih";
      $("btn-restore-backup").disabled = true;

      await loadData();
      $("backup-status").textContent =
        `✅ Merge selesai: ${added} ditambahkan, ${skippedExisting} nomor sudah ada, ${skippedInvalid} tidak valid.`;
    } catch (error) {
      closeRestoreModal();
      $("backup-status").textContent = "❌ Restore gagal: " + error.message;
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
          const scope = change.payload.scope || "personal";
          await apiRequest(
            `/api/addresses/${encodeURIComponent(change.payload.id)}?scope=${encodeURIComponent(scope)}`,
            { method: "DELETE" }
          );
        } else if (change.action === "restore" && change.payload?.id) {
          const scope = change.payload.scope || "personal";
          await apiRequest(
            `/api/addresses/${encodeURIComponent(change.payload.id)}/restore?scope=${encodeURIComponent(scope)}`,
            {
              method: "POST",
              body: JSON.stringify({ scope })
            }
          );
        } else if (change.action === "create" || change.action === "update") {
          await apiRequest("/api/addresses", {
            method: "POST",
            body: JSON.stringify(change.payload)
          });
        } else if (change.action === "personal_detail" && change.payload?.address_id) {
          const addr = addresses.find(a => a.id === change.payload.address_id);
          if (addr) {
            await apiRequest("/api/addresses", {
              method: "POST",
              body: JSON.stringify({
                ...addr,
                personal_detail: {
                  alamat_pribadi: change.payload.alamat_pribadi || "",
                  catatan_pribadi: change.payload.catatan_pribadi || ""
                }
              })
            });
          }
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
    const authText = $("auth-connection-text");
    const statusText = $("connection-status-text");
    const sidebarText = $("sidebar-sync-text");
    const banner = $("offline-banner");

    if (authText) {
      authText.textContent = online
        ? "🟢 Mode lokal siap digunakan"
        : "📡 Offline · Mode lokal siap digunakan";
    }
    if (statusText) {
      statusText.textContent = online ? "Lokal" : "Offline";
    }
    if (sidebarText) {
      sidebarText.textContent = online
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
      if (statusText) statusText.textContent = "Server OK";
      if (sidebarText) sidebarText.textContent = "Terhubung ke backend";
      await flushChangeQueue();
    }

    if (banner) {
      banner.classList.toggle("hidden", online);
    }
  }

  /* ================= EVENTS ================= */
  function bindEvents() {
    const guestBtn = $("btn-guest-login");
    if (guestBtn) {
      guestBtn.addEventListener("click", createGuest);
    }

    $("auth-form")?.addEventListener("submit", handleAuthSubmit);
    $("btn-toggle-auth-mode")?.addEventListener("click", () => setAuthMode("register-admin"));
    $("btn-auth-login")?.addEventListener("click", () => setAuthMode("login"));

    $("btn-open-add-user")?.addEventListener("click", () => openUserModal(null));
    $("users-list")?.addEventListener("click", event => {
      const btn = event.target.closest("[data-user-action='edit']");
      if (!btn) return;
      openEditUserModal(btn.dataset.userId);
    });
    $("btn-close-user-modal")?.addEventListener("click", closeUserModal);
    $("btn-cancel-user-modal")?.addEventListener("click", closeUserModal);
    $("user-form")?.addEventListener("submit", saveUser);

    // Navigasi & Sinkron
    document.querySelectorAll(".nav-item").forEach(button => {
      button.addEventListener("click", () => showView(button.dataset.view));
    });
    $("btn-sync-now")?.addEventListener("click", manualSync);

    $("btn-toggle-sidebar")?.addEventListener("click", openSidebar);
    $("btn-close-sidebar")?.addEventListener("click", closeSidebar);
    $("sidebar-backdrop")?.addEventListener("click", closeSidebar);
    $("btn-logout")?.addEventListener("click", () => logout(""));

    // Daftar Terblokir
    $("view-blocked")?.addEventListener("click", event => {
      const btn = event.target.closest("[data-blocked-action]");
      if (!btn) return;
      const { blockedAction, scope, id } = btn.dataset;
      if (blockedAction === "restore") {
        restoreBlockedAddress(id, scope || "personal");
      } else if (blockedAction === "permanent") {
        deletePermanentAddress(id);
      }
    });

    // Tambah / Edit Alamat
    $("btn-fab-add")?.addEventListener("click", () => openAddressForm());
    $("btn-empty-add")?.addEventListener("click", () => openAddressForm());
    $("btn-close-modal")?.addEventListener("click", closeAddressForm);
    $("btn-cancel-modal")?.addEventListener("click", closeAddressForm);
    $("address-form")?.addEventListener("submit", saveAddress);

    // Aksi Kartu Alamat
    $("address-list")?.addEventListener("click", event => {
      const card = event.target.closest("[data-action='open-detail']");
      if (!card) return;
      openDetail(card.dataset.id);
    });

    $("address-list")?.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const card = event.target.closest("[data-action='open-detail']");
      if (!card) return;
      event.preventDefault();
      openDetail(card.dataset.id);
    });

    // Modal Detail
    $("btn-close-detail")?.addEventListener("click", closeDetail);
    $("btn-detail-edit")?.addEventListener("click", () => {
      const id = activeDetailId;
      closeDetail();
      if (id) openAddressForm(id);
    });
    $("btn-detail-delete")?.addEventListener("click", () => {
      if (activeDetailId) confirmDelete(activeDetailId);
    });

    // Modal Hapus / Blokir
    $("btn-close-delete")?.addEventListener("click", closeDeleteModal);
    $("btn-cancel-delete")?.addEventListener("click", closeDeleteModal);
    $("btn-confirm-delete-personal")?.addEventListener("click", () => executeDelete("personal", false));
    $("btn-confirm-delete-team")?.addEventListener("click", () => executeDelete("team", false));
    $("btn-confirm-delete-permanent")?.addEventListener("click", () => executeDelete("team", true));

    // Pencarian & Urutan
    $("search-input")?.addEventListener("input", renderAddresses);
    $("btn-clear-search")?.addEventListener("click", () => {
      $("search-input").value = "";
      renderAddresses();
    });
    $("btn-sort-address")?.addEventListener("click", () => {
      sortAsc = !sortAsc;
      $("sort-label").textContent = sortAsc ? "A–Z" : "Z–A";
      $("search-hint").textContent = `Daftar alamat diurutkan berdasarkan nama (${sortAsc ? "A–Z" : "Z–A"}).`;
      renderAddresses();
    });

    // Backup & Restore
    $("btn-download-backup")?.addEventListener("click", downloadBackup);
    $("restore-file-input")?.addEventListener("change", event => {
      const file = event.target.files[0];
      $("restore-file-name").textContent = file ? `📄 ${file.name}` : "Belum ada file dipilih";
      $("btn-restore-backup").disabled = !file;
    });
    $("btn-restore-backup")?.addEventListener("click", prepareRestore);
    $("btn-close-restore-confirm")?.addEventListener("click", closeRestoreModal);
    $("btn-cancel-restore")?.addEventListener("click", closeRestoreModal);
    $("btn-confirm-restore")?.addEventListener("click", executeRestore);

    // Koneksi
    window.addEventListener("online", updateConnection);
    window.addEventListener("offline", updateConnection);
  }

  /* ================= START ================= */
  async function init() {
    bindEvents();
    await updateConnection();

    try {
      await openDatabase();
      loadSession();

      if (session?.workspace_id && (session.role === "guest" || authToken)) {
        await enterApplication();
      } else {
        session = null;
        authToken = null;
        localStorage.removeItem(SESSION_KEY);
        localStorage.removeItem(TOKEN_KEY);
        $("auth-screen").classList.remove("hidden");
        $("app-screen").classList.add("hidden");
      }
    } catch (error) {
      console.error("Application initialization failed:", error);
      $("auth-message").textContent =
        "❌ Gagal membuka penyimpanan lokal. Gunakan browser yang mendukung IndexedDB.";
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
