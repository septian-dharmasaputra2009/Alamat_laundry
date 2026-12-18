// Sesuaikan API_URL saat uji di Android (LAN IP) atau produksi (PythonAnywhere)
const API_URL = "http://127.0.0.1:5000/api";
const SESSION_KEY = "daftar_alamat_session_v2";
const CACHE_PREFIX = "daftar_alamat_cache_v2_";
const SIDEBAR_WIDTH = 260;

// --- ELEMEN DOM: AUTH ---
const authScreen = document.getElementById("auth-screen");
const btnToggleAuthMode = document.getElementById("btn-toggle-auth-mode");
const authSubtitle = document.getElementById("auth-subtitle");
const authForm = document.getElementById("auth-form");
const authSubmitBtn = document.getElementById("auth-submit-btn");
const authMessage = document.getElementById("auth-message");

// --- ELEMEN DOM: APP & SIDEBAR ---
const appScreen = document.getElementById("app-screen");
const sidebar = document.getElementById("sidebar");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const btnToggleSidebar = document.getElementById("btn-toggle-sidebar");
const btnCloseSidebar = document.getElementById("btn-close-sidebar");
const userDisplay = document.getElementById("user-display");
const roleBadge = document.getElementById("role-badge");
const navItems = document.querySelectorAll(".nav-item");
const navUsers = document.getElementById("nav-users");
const pageTitle = document.getElementById("page-title");
const offlineBanner = document.getElementById("offline-banner");

// --- ELEMEN DOM: VIEWS ---
const views = {
  home: document.getElementById("view-home"),
  backup: document.getElementById("view-backup"),
  users: document.getElementById("view-users"),
};

// --- ELEMEN DOM: HOME & SEARCH ---
const searchInput = document.getElementById("search-input");
const btnClearSearch = document.getElementById("btn-clear-search");
const searchHint = document.getElementById("search-hint");
const addressList = document.getElementById("address-list");
const btnFabAdd = document.getElementById("btn-fab-add");

// --- ELEMEN DOM: BACKUP / RESTORE ---
const btnDownloadBackup = document.getElementById("btn-download-backup");
const restoreFileInput = document.getElementById("restore-file-input");
const btnRestoreBackup = document.getElementById("btn-restore-backup");
const backupStatus = document.getElementById("backup-status");

// --- ELEMEN DOM: KELOLA KARYAWAN ---
const usersList = document.getElementById("users-list");
const btnOpenAddUser = document.getElementById("btn-open-add-user");

// --- ELEMEN DOM: MODAL ALAMAT ---
const addressModal = document.getElementById("address-modal");
const addressModalTitle = document.getElementById("modal-title");
const addressForm = document.getElementById("address-form");

// --- ELEMEN DOM: MODAL KONFIRMASI HAPUS ---
const confirmDeleteModal = document.getElementById("confirm-delete-modal");
const confirmDeleteText = document.getElementById("confirm-delete-text");
const btnCancelDelete = document.getElementById("btn-cancel-delete");
const btnConfirmDelete = document.getElementById("btn-confirm-delete");

// --- ELEMEN DOM: MODAL USER ---
const userModal = document.getElementById("user-modal");
const userModalTitle = document.getElementById("user-modal-title");
const userForm = document.getElementById("user-form");
const userPwHint = document.getElementById("user-pw-hint");
const userModalError = document.getElementById("user-modal-error");

// --- STATE APLIKASI ---
let session = null;
let authMode = "login"; // "login" | "register_admin"
let isOfflineReadOnly = !navigator.onLine;
let authRetryTimer = null;
let authRetryInProgress = false;
let currentView = "home";
let searchTimeout = null;
let pendingDeleteId = null;

const addressCache = new Map();
const allAddresses = [];
const userCache = new Map();

// --- 1. STORAGE SESI, CACHE WORKSPACE & API HELPER ---
function getSession() {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function saveSession(nextSession) {
  session = nextSession;
  localStorage.setItem(SESSION_KEY, JSON.stringify(nextSession));
}

function clearSession() {
  session = null;
  localStorage.removeItem(SESSION_KEY);
}

function getWorkspaceCacheKey() {
  const wsId = session?.user?.workspace_id ?? "default";
  const userId = session?.user?.id ?? "guest";
  return `${CACHE_PREFIX}${wsId}_${userId}`;
}

function saveAddressesToCache(items) {
  try {
    localStorage.setItem(
      getWorkspaceCacheKey(),
      JSON.stringify({
        savedAt: Date.now(),
        addresses: items || [],
      })
    );
  } catch {
    // Abaikan jika kuota storage penuh
  }
}

function loadAddressesFromCache() {
  try {
    const raw = localStorage.getItem(getWorkspaceCacheKey());
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed?.addresses) ? parsed.addresses : [];
  } catch {
    return [];
  }
}

function forceLogout(reason = "Sesi berakhir. Silakan masuk kembali.") {
  if (authRetryTimer) {
    clearTimeout(authRetryTimer);
    authRetryTimer = null;
  }
  clearSession();
  closeSidebar();
  setAuthMode("login");
  authMessage.textContent = reason;
  showAuthScreen();
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (session?.token) {
    headers.Authorization = `Bearer ${session.token}`;
  }
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  let res;
  try {
    res = await fetch(`${API_URL}${path}`, {
      ...options,
      headers,
    });
  } catch (err) {
    // Gagal jaringan / server mati -> masuk mode offline (hanya lihat)
    setOfflineState(true);
    throw new Error("NETWORK_ERROR");
  }

  if (res.status === 401) {
    let data = {};
    try {
      data = await res.json();
    } catch {
      data = {};
    }
    forceLogout(data.error || "Sesi dicabut atau akun dinonaktifkan.");
    throw new Error("UNAUTHORIZED");
  }

  setOfflineState(false);
  return res;
}

// --- 2. MODE OFFLINE (READ-ONLY GUARD) ---
function setOfflineState(offline) {
  isOfflineReadOnly = Boolean(offline || !navigator.onLine);
  offlineBanner.classList.toggle("hidden", !isOfflineReadOnly);
  applyReadOnlyUI();
}

function applyReadOnlyUI() {
  const canMutate = !isOfflineReadOnly;

  // Sembunyikan FAB tambah saat offline atau di luar Home
  btnFabAdd.classList.toggle("hidden", !canMutate || currentView !== "home");

  // Kunci tombol mutasi di Backup/Restore & Kelola Karyawan
  btnDownloadBackup.disabled = !canMutate;
  btnRestoreBackup.disabled = !canMutate;
  restoreFileInput.disabled = !canMutate;
  btnOpenAddUser.disabled = !canMutate;

  // Sembunyikan/tampilkan tombol Edit & Hapus pada kartu alamat
  document.querySelectorAll(".card-actions-address").forEach((el) => {
    el.classList.toggle("hidden", !canMutate);
  });
}

window.addEventListener("offline", () => {
  setOfflineState(true);
  if (session?.token) {
    const cached = loadAddressesFromCache();
    renderAddressCollection(cached);
  }
});

window.addEventListener("online", () => {
  setOfflineState(false);
  if (session?.token) {
    bootstrapAuth();
  }
});

// --- 3. AUTENTIKASI (LOGIN DEFAULT & DAFTAR ADMIN) ---
function setAuthMode(mode) {
  authMode = mode === "register_admin" ? "register_admin" : "login";
  authMessage.textContent = "";

  if (authMode === "register_admin") {
    btnToggleAuthMode.textContent = "🔐 Kembali ke Login";
    authSubtitle.textContent = "Daftar akun Admin baru (workspace terpisah)";
    authSubmitBtn.textContent = "✨ Daftar Admin";
  } else {
    btnToggleAuthMode.textContent = "✨ Daftar Admin";
    authSubtitle.textContent = "Masuk ke akun Admin atau Karyawan Anda";
    authSubmitBtn.textContent = "🔐 Masuk";
  }
}

btnToggleAuthMode.addEventListener("click", () => {
  setAuthMode(authMode === "login" ? "register_admin" : "login");
});

function showAuthScreen() {
  appScreen.classList.add("hidden");
  authScreen.classList.remove("hidden");
}

function applyRoleUI() {
  const role = session?.user?.role || "karyawan";
  userDisplay.textContent = `@${session.user.username}`;
  roleBadge.textContent = role;

  if (role === "admin") {
    navUsers.classList.remove("hidden");
  } else {
    navUsers.classList.add("hidden");
    if (currentView === "users") {
      switchView("home");
    }
  }
  applyReadOnlyUI();
}

function scheduleAuthRetry() {
  if (authRetryTimer || !session?.token) return;

  setOfflineState(true);
  const cached = loadAddressesFromCache();
  authScreen.classList.add("hidden");
  appScreen.classList.remove("hidden");
  if (session?.user) {
    applyRoleUI();
  }
  renderAddressCollection(cached);

  authRetryTimer = setTimeout(() => {
    authRetryTimer = null;
    bootstrapAuth();
  }, 5000);
}

async function bootstrapAuth() {
  if (authRetryInProgress) return;
  authRetryInProgress = true;
  session = getSession();

  if (!session?.token) {
    authRetryInProgress = false;
    setAuthMode("login");
    showAuthScreen();
    return;
  }

  // Jika offline sejak awal, langsung tampilkan cache lokal dengan sesi tersimpan
  if (!navigator.onLine) {
    authRetryInProgress = false;
    setOfflineState(true);
    authScreen.classList.add("hidden");
    appScreen.classList.remove("hidden");
    if (session?.user) {
      applyRoleUI();
    }
    renderAddressCollection(loadAddressesFromCache());
    return;
  }

  try {
    const res = await apiFetch("/auth/me");
    if (!res.ok) {
      scheduleAuthRetry();
      return;
    }
    const data = await res.json();
    if (authRetryTimer) {
      clearTimeout(authRetryTimer);
      authRetryTimer = null;
    }
    saveSession({ token: session.token, user: data.user });
    authMessage.textContent = "";
    authScreen.classList.add("hidden");
    appScreen.classList.remove("hidden");
    setOfflineState(false);
    applyRoleUI();
    switchView(currentView);
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      scheduleAuthRetry();
    }
  } finally {
    authRetryInProgress = false;
  }
}

authForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = document.getElementById("auth-username").value.trim();
  const password = document.getElementById("auth-password").value.trim();
  authMessage.textContent = "";

  const endpoint = authMode === "register_admin" ? "/auth/register-admin" : "/auth/login";

  try {
    const res = await fetch(`${API_URL}${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json();

    if (!res.ok) {
      authMessage.textContent = data.error || "Gagal memproses autentikasi.";
      return;
    }

    if (authRetryTimer) {
      clearTimeout(authRetryTimer);
      authRetryTimer = null;
    }
    saveSession({ token: data.token, user: data.user });
    authForm.reset();
    authScreen.classList.add("hidden");
    appScreen.classList.remove("hidden");
    setOfflineState(false);
    applyRoleUI();
    switchView("home");
  } catch {
    authMessage.textContent = "Gagal terhubung ke server backend.";
  }
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  try {
    await apiFetch("/auth/logout", { method: "POST" });
  } catch {
    // Tetap bersihkan sesi lokal walau jaringan gagal
  }
  forceLogout("");
});

// --- 4. SIDEBAR SMOOTH (BACKDROP + SWIPE GESTURE) ---
function isMobileViewport() {
  return window.innerWidth <= 768;
}

function openSidebar() {
  if (!isMobileViewport()) return;
  sidebar.classList.remove("dragging");
  sidebar.style.transform = "";
  sidebar.classList.add("open");
  sidebarBackdrop.classList.remove("hidden");
  requestAnimationFrame(() => sidebarBackdrop.classList.add("visible"));
}

function closeSidebar() {
  sidebar.classList.remove("dragging");
  sidebar.style.transform = "";
  sidebar.classList.remove("open");
  sidebarBackdrop.classList.remove("visible");
  setTimeout(() => {
    if (!sidebar.classList.contains("open")) {
      sidebarBackdrop.classList.add("hidden");
    }
  }, 260);
}

btnToggleSidebar.addEventListener("click", openSidebar);
btnCloseSidebar.addEventListener("click", closeSidebar);
sidebarBackdrop.addEventListener("click", closeSidebar);

let touchStartX = 0;
let touchStartY = 0;
let touchCurrentX = 0;
let gestureMode = null;

document.addEventListener(
  "touchstart",
  (e) => {
    if (!isMobileViewport() || appScreen.classList.contains("hidden")) return;
    if (
      !addressModal.classList.contains("hidden") ||
      !userModal.classList.contains("hidden") ||
      !confirmDeleteModal.classList.contains("hidden")
    ) {
      return;
    }

    const touch = e.touches[0];
    touchStartX = touch.clientX;
    touchStartY = touch.clientY;
    touchCurrentX = touch.clientX;
    gestureMode = null;

    if (sidebar.classList.contains("open")) {
      if (touchStartX <= SIDEBAR_WIDTH + 24) {
        gestureMode = "close";
        sidebar.classList.add("dragging");
      }
    } else if (touchStartX <= 28) {
      gestureMode = "open";
      sidebarBackdrop.classList.remove("hidden");
      sidebar.classList.add("dragging");
    }
  },
  { passive: true }
);

document.addEventListener(
  "touchmove",
  (e) => {
    if (!gestureMode) return;
    const touch = e.touches[0];
    touchCurrentX = touch.clientX;
    const dx = touchCurrentX - touchStartX;
    const dy = touch.clientY - touchStartY;

    if (Math.abs(dy) > Math.abs(dx) * 1.35 && Math.abs(dx) < 18) return;

    if (gestureMode === "open") {
      const clamped = Math.max(0, Math.min(SIDEBAR_WIDTH, dx));
      sidebar.style.transform = `translateX(${-SIDEBAR_WIDTH + clamped}px)`;
      sidebarBackdrop.style.opacity = String(clamped / SIDEBAR_WIDTH);
    } else if (gestureMode === "close") {
      const clamped = Math.max(-SIDEBAR_WIDTH, Math.min(0, dx));
      sidebar.style.transform = `translateX(${clamped}px)`;
      sidebarBackdrop.style.opacity = String(1 + clamped / SIDEBAR_WIDTH);
    }
  },
  { passive: true }
);

function finishSwipeGesture() {
  if (!gestureMode) return;
  const dx = touchCurrentX - touchStartX;
  sidebar.classList.remove("dragging");
  sidebarBackdrop.style.opacity = "";

  if (gestureMode === "open") {
    if (dx > SIDEBAR_WIDTH * 0.3) openSidebar();
    else closeSidebar();
  } else if (gestureMode === "close") {
    if (dx < -SIDEBAR_WIDTH * 0.3) closeSidebar();
    else openSidebar();
  }
  gestureMode = null;
}

document.addEventListener("touchend", finishSwipeGesture);
document.addEventListener("touchcancel", finishSwipeGesture);

window.addEventListener("resize", () => {
  if (!isMobileViewport()) {
    sidebar.classList.remove("open", "dragging");
    sidebar.style.transform = "";
    sidebarBackdrop.classList.remove("visible");
    sidebarBackdrop.classList.add("hidden");
  }
});

// --- 5. NAVIGASI VIEW ---
const VIEW_TITLES = {
  home: "🏠 Home (A–Z)",
  backup: "💾 Backup / Restore",
  users: "👥 Kelola Karyawan",
};

function switchView(viewName) {
  if (viewName === "users" && session?.user?.role !== "admin") {
    viewName = "home";
  }

  currentView = viewName;
  pageTitle.textContent = VIEW_TITLES[viewName] || "🏠 Home (A–Z)";

  navItems.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });

  Object.entries(views).forEach(([key, el]) => {
    el.classList.toggle("hidden", key !== viewName);
  });

  applyReadOnlyUI();
  closeSidebar();

  if (viewName === "home") {
    loadAddresses();
  } else if (viewName === "users" && !isOfflineReadOnly) {
    loadUsers();
  }
}

navItems.forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});

// --- 6. UTILITAS FORMAT & KEAMANAN ---
function formatWaLink(item) {
  const rawNormalized = String(item?.no_telepon_wa || "").replace(/\D/g, "");
  if (rawNormalized) {
    return `https://wa.me/${rawNormalized}`;
  }
  // Fallback lokal bila data cache lama belum punya no_telepon_wa
  let clean = String(item?.no_telepon || "").replace(/\D/g, "");
  if (clean.startsWith("0")) clean = "62" + clean.slice(1);
  return `https://wa.me/${clean}`;
}

function formatMapsLink(rawUrl) {
  const trimmed = String(rawUrl || "").trim();
  if (!trimmed) return "";
  return /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toggleAddressDetail(addressId) {
  const panel = document.getElementById(`detail-${addressId}`);
  if (!panel) return;
  panel.classList.toggle("hidden");
}

// --- 7. RENDER DAFTAR ALAMAT A-Z & PENCARIAN (>= 3 HURUF) ---
function renderAddressCollection(items) {
  const sorted = [...(items || [])].sort((a, b) =>
    String(a.nama || "").localeCompare(String(b.nama || ""), "id", { sensitivity: "base" })
  );

  allAddresses.length = 0;
  allAddresses.push(...sorted);

  addressCache.clear();
  sorted.forEach((item) => addressCache.set(Number(item.id), item));

  applySearchFilter();
}

function applySearchFilter() {
  const q = searchInput.value.trim().toLowerCase();
  btnClearSearch.classList.toggle("hidden", q.length === 0);

  let filtered = allAddresses;
  if (q.length === 0) {
    searchHint.textContent = `Menampilkan seluruh alamat (A–Z) • Total: ${allAddresses.length}`;
  } else if (q.length < 3) {
    searchHint.textContent = `Ketik ${3 - q.length} huruf lagi untuk memfilter (menampilkan semua A–Z).`;
  } else {
    filtered = allAddresses.filter((item) => {
      const nama = String(item.nama || "").toLowerCase();
      const tag = String(item.tag_daerah || "").toLowerCase();
      const alamat = String(item.alamat_lengkap || "").toLowerCase();
      return nama.includes(q) || tag.includes(q) || alamat.includes(q);
    });
    searchHint.textContent = `Hasil untuk "${searchInput.value.trim()}" (${filtered.length} data)`;
  }

  renderAddressCards(filtered);
}

function renderAddressCards(items) {
  addressList.innerHTML = "";
  if (!items || items.length === 0) {
    addressList.innerHTML = `<p class="hint-text">📭 Belum ada data alamat yang cocok.</p>`;
    return;
  }

  items.forEach((item) => {
    const card = document.createElement("div");
    card.className = "address-card";

    const waUrl = formatWaLink(item);
    const mapsUrl = formatMapsLink(item.link_maps);
    const tagHtml = item.tag_daerah
      ? `<span class="tag-badge">${escapeHtml(item.tag_daerah)}</span>`
      : "";
    const mapsHtml = mapsUrl
      ? `<a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer" class="btn-maps-action">🗺️ Buka di Google Maps</a>`
      : `<span class="hint-text">Link Google Maps belum diisi.</span>`;

    card.innerHTML = `
      <div class="card-top">
        <button type="button" class="name-trigger" onclick="toggleAddressDetail(${item.id})" title="Klik untuk lihat kartu lengkap">
          ${escapeHtml(item.nama)}
        </button>
        ${tagHtml}
      </div>

      <div id="detail-${item.id}" class="card-detail-panel hidden">
        <p class="card-detail"><strong>🏠 Alamat Lengkap:</strong><br />${escapeHtml(item.alamat_lengkap)}</p>
        <div class="card-links">
          <a href="${escapeHtml(waUrl)}" target="_blank" rel="noopener noreferrer" class="link-wa">
            💬 WhatsApp: ${escapeHtml(item.no_telepon)}
          </a>
        </div>
        <div>${mapsHtml}</div>
        <div class="card-actions card-actions-address ${isOfflineReadOnly ? "hidden" : ""}">
          <button type="button" class="btn-edit" onclick="openEditAddressModal(${item.id})">✏️ Edit</button>
          <button type="button" class="btn-delete" onclick="openDeleteAddressModal(${item.id})">🗑️ Hapus</button>
        </div>
      </div>
    `;
    addressList.appendChild(card);
  });
}

searchInput.addEventListener("input", () => {
  clearTimeout(searchTimeout);
  searchTimeout = setTimeout(applySearchFilter, 150);
});

btnClearSearch.addEventListener("click", () => {
  searchInput.value = "";
  applySearchFilter();
});

async function loadAddresses() {
  // Tampilkan cache dulu agar terasa instan di HP Android
  const cached = loadAddressesFromCache();
  if (cached.length > 0 && allAddresses.length === 0) {
    renderAddressCollection(cached);
  }

  if (!navigator.onLine) {
    setOfflineState(true);
    renderAddressCollection(cached);
    return;
  }

  try {
    const res = await apiFetch("/addresses");
    const data = await res.json();
    if (!res.ok) return;
    saveAddressesToCache(data);
    renderAddressCollection(data);
  } catch (err) {
    if (err.message === "NETWORK_ERROR") {
      renderAddressCollection(loadAddressesFromCache());
    }
  }
}

// --- 8. MODAL TAMBAH / EDIT ALAMAT & KONFIRMASI HAPUS ---
btnFabAdd.addEventListener("click", () => {
  if (isOfflineReadOnly) return;
  addressModalTitle.textContent = "📝 Tambah Alamat";
  addressForm.reset();
  document.getElementById("addr-id").value = "";
  addressModal.classList.remove("hidden");
});

function openEditAddressModal(addressId) {
  if (isOfflineReadOnly) return;
  const item = addressCache.get(Number(addressId));
  if (!item) return;

  addressModalTitle.textContent = "✏️ Edit Alamat";
  document.getElementById("addr-id").value = item.id;
  document.getElementById("addr-nama").value = item.nama || "";
  document.getElementById("addr-phone").value = item.no_telepon || "";
  document.getElementById("addr-tag").value = item.tag_daerah || "";
  document.getElementById("addr-full").value = item.alamat_lengkap || "";
  document.getElementById("addr-maps").value = item.link_maps || "";
  addressModal.classList.remove("hidden");
}

function closeAddressModal() {
  addressModal.classList.add("hidden");
}

document.getElementById("btn-close-modal").addEventListener("click", closeAddressModal);
document.getElementById("btn-cancel-modal").addEventListener("click", closeAddressModal);

addressForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (isOfflineReadOnly) return;

  const id = document.getElementById("addr-id").value;
  const payload = {
    nama: document.getElementById("addr-nama").value.trim(),
    no_telepon: document.getElementById("addr-phone").value.trim(),
    tag_daerah: document.getElementById("addr-tag").value.trim(),
    alamat_lengkap: document.getElementById("addr-full").value.trim(),
    link_maps: document.getElementById("addr-maps").value.trim(),
  };

  const path = id ? `/addresses/${id}` : "/addresses";
  const method = id ? "PUT" : "POST";

  try {
    const res = await apiFetch(path, {
      method,
      body: JSON.stringify(payload),
    });
    if (!res.ok) return;

    closeAddressModal();
    await loadAddresses();
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      alert("Gagal menyimpan alamat (pastikan sedang online).");
    }
  }
});

function openDeleteAddressModal(addressId) {
  if (isOfflineReadOnly) return;
  const item = addressCache.get(Number(addressId));
  pendingDeleteId = Number(addressId);
  confirmDeleteText.textContent = `Yakin ingin menghapus "${item?.nama || "alamat ini"}"?`;
  confirmDeleteModal.classList.remove("hidden");
}

function closeDeleteModal() {
  pendingDeleteId = null;
  confirmDeleteModal.classList.add("hidden");
}

btnCancelDelete.addEventListener("click", closeDeleteModal);

btnConfirmDelete.addEventListener("click", async () => {
  if (!pendingDeleteId || isOfflineReadOnly) return;
  const targetId = pendingDeleteId;

  try {
    const res = await apiFetch(`/addresses/${targetId}`, { method: "DELETE" });
    if (!res.ok) return;
    closeDeleteModal();
    await loadAddresses();
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      alert("Gagal menghapus alamat (pastikan sedang online).");
    }
  }
});

// --- 9. BACKUP & RESTORE (PER WORKSPACE, MODE TIMPA) ---
btnDownloadBackup.addEventListener("click", async () => {
  if (isOfflineReadOnly) return;
  backupStatus.textContent = "⏳ Mengunduh backup...";

  try {
    const res = await apiFetch("/backup");
    const data = await res.json();
    if (!res.ok) {
      backupStatus.textContent = data.error || "Gagal mengunduh backup.";
      return;
    }

    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const stamp = new Date().toISOString().slice(0, 10);
    a.href = url;
    a.download = `daftar-alamat-backup-${stamp}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);

    backupStatus.textContent = `✅ Backup berhasil diunduh (${data.addresses?.length || 0} alamat).`;
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      backupStatus.textContent = "⚠️ Gagal mengunduh backup saat offline.";
    }
  }
});

btnRestoreBackup.addEventListener("click", async () => {
  if (isOfflineReadOnly) return;
  const file = restoreFileInput.files?.[0];
  if (!file) {
    backupStatus.textContent = "Pilih file backup (.json) terlebih dahulu.";
    return;
  }

  const yakin = confirm(
    "PERINGATAN: Restore akan MENIMPA seluruh data alamat tim saat ini. Lanjutkan?"
  );
  if (!yakin) return;

  backupStatus.textContent = "⏳ Memproses restore...";
  try {
    const text = await file.text();
    const jsonPayload = JSON.parse(text);

    const res = await apiFetch("/restore", {
      method: "POST",
      body: JSON.stringify(jsonPayload),
    });
    const data = await res.json();

    if (!res.ok) {
      backupStatus.textContent = data.error || "Gagal melakukan restore.";
      return;
    }

    restoreFileInput.value = "";
    backupStatus.textContent = `✅ Restore selesai (${data.restored_count} alamat ditimpa).`;
    await loadAddresses();
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      backupStatus.textContent = "⚠️ File JSON tidak valid atau gagal diproses.";
    }
  }
});

// --- 10. KELOLA KARYAWAN & ADMIN TURUNAN (KHUSUS ADMIN) ---
async function loadUsers() {
  if (isOfflineReadOnly) {
    usersList.innerHTML = `<p class="hint-text">📡 Kelola karyawan hanya tersedia saat online.</p>`;
    return;
  }

  try {
    const res = await apiFetch("/users");
    const users = await res.json();
    if (!res.ok) {
      usersList.innerHTML = `<p class="hint-text">${escapeHtml(users.error || "Akses ditolak.")}</p>`;
      return;
    }
    renderUsers(users);
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      usersList.innerHTML = `<p class="hint-text">Gagal memuat daftar akun.</p>`;
    }
  }
}

function renderUsers(users) {
  usersList.innerHTML = "";
  userCache.clear();

  users.forEach((u) => {
    userCache.set(Number(u.id), u);
    const active = Number(u.is_active) === 1;
    const isSelf = Number(u.id) === Number(session?.user?.id);

    const card = document.createElement("div");
    card.className = "address-card";
    card.innerHTML = `
      <div class="card-top">
        <div>
          <h3>@${escapeHtml(u.username)}</h3>
          <span class="tag-badge">${escapeHtml(u.role)}</span>
        </div>
        <span class="status-pill ${active ? "active" : "inactive"}">
          ${active ? "Aktif" : "Nonaktif"}
        </span>
      </div>
      <div class="card-actions">
        <button type="button" class="btn-edit" onclick="openEditUserModal(${u.id})">✏️ Edit</button>
        <button
          type="button"
          class="btn-toggle-status ${active ? "deactivate" : "activate"}"
          ${isSelf && active ? "disabled title='Tidak bisa menonaktifkan akun sendiri'" : ""}
          onclick="toggleUserStatus(${u.id}, ${active ? 0 : 1})"
        >
          ${active ? "Nonaktifkan" : "Aktifkan"}
        </button>
      </div>
    `;
    usersList.appendChild(card);
  });
}

btnOpenAddUser.addEventListener("click", () => {
  if (isOfflineReadOnly) return;
  userModalTitle.textContent = "👤 Tambah Akun";
  userForm.reset();
  document.getElementById("user-id").value = "";
  document.getElementById("user-role").value = "karyawan";
  document.getElementById("user-password").required = true;
  userPwHint.textContent = "(wajib)";
  userModalError.textContent = "";
  userModal.classList.remove("hidden");
});

function openEditUserModal(userId) {
  if (isOfflineReadOnly) return;
  const u = userCache.get(Number(userId));
  if (!u) return;

  userModalTitle.textContent = "✏️ Edit Akun";
  document.getElementById("user-id").value = u.id;
  document.getElementById("user-username").value = u.username;
  document.getElementById("user-password").value = "";
  document.getElementById("user-password").required = false;
  document.getElementById("user-role").value = u.role;
  userPwHint.textContent = "(kosongkan jika tidak diubah)";
  userModalError.textContent = "";
  userModal.classList.remove("hidden");
}

function closeUserModal() {
  userModal.classList.add("hidden");
}

document.getElementById("btn-close-user-modal").addEventListener("click", closeUserModal);
document.getElementById("btn-cancel-user-modal").addEventListener("click", closeUserModal);

userForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (isOfflineReadOnly) return;
  userModalError.textContent = "";

  const id = document.getElementById("user-id").value;
  const payload = {
    username: document.getElementById("user-username").value.trim(),
    role: document.getElementById("user-role").value,
  };
  const password = document.getElementById("user-password").value.trim();
  if (password) payload.password = password;

  const path = id ? `/users/${id}` : "/users";
  const method = id ? "PUT" : "POST";

  try {
    const res = await apiFetch(path, {
      method,
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      userModalError.textContent = data.error || "Gagal menyimpan akun.";
      return;
    }

    closeUserModal();
    loadUsers();
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      userModalError.textContent = "Terjadi kesalahan jaringan.";
    }
  }
});

async function toggleUserStatus(userId, nextActive) {
  if (isOfflineReadOnly) return;
  const u = userCache.get(Number(userId));
  const label = nextActive === 1 ? "mengaktifkan" : "menonaktifkan dan mencabut sesi";
  if (!confirm(`Yakin ingin ${label} akun "@${u?.username || userId}"?`)) return;

  try {
    const res = await apiFetch(`/users/${userId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ is_active: nextActive === 1 }),
    });
    const data = await res.json();
    if (!res.ok) {
      alert(data.error || "Gagal mengubah status akun.");
      return;
    }
    loadUsers();
  } catch (err) {
    if (err.message !== "UNAUTHORIZED") {
      alert("Gagal mengubah status akun.");
    }
  }
}

// Mulai aplikasi
setAuthMode("login");
setOfflineState(!navigator.onLine);
bootstrapAuth();
