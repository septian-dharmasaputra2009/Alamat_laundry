"use strict";

/* =====================================================
   DAFTAR ALAMAT
   Frontend Offline - IndexedDB
   Version: 2.2 (Persistent Guest Workspace)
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
  const GUEST_WORKSPACE_KEY = "daftarAlamatGuestWorkspace";

  let db = null;
  let session = null;
  let addresses = [];
  let personalDetails = [];
  let editingId = null;
  let deletingId = null;
  let activeDetailId = null;
  let sortAsc = true;
  let pendingBackupData = null;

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

  /* ================= SESSION ================= */
  const workspaceId = () => session.workspace_id;
  const userId = () => session.user_id;

  function saveSession() {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
  }

  function loadSession() {
    try {
      session = JSON.parse(localStorage.getItem(SESSION_KEY));
    } catch {
      session = null;
    }
  }

  async function createGuest() {
    const guestBtn = $("btn-guest-login");
    if (guestBtn) {
      guestBtn.disabled = true;
      guestBtn.innerHTML = `<span aria-hidden="true">⏳</span> Membuka workspace lokal…`;
    }

    try {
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
        role: "guest"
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

  function logout() {
    session = null;
    localStorage.removeItem(SESSION_KEY);
    closeSidebar();
    $("app-screen").classList.add("hidden");
    $("auth-screen").classList.remove("hidden");
    $("auth-message").textContent = "";
  }

  /* ================= APPLICATION ================= */
  async function enterApplication() {
    $("auth-screen").classList.add("hidden");
    $("app-screen").classList.remove("hidden");

    $("user-display").textContent = "@" + session.username;
    $("role-badge").textContent = session.role === "guest" ? "Guest" : session.role;
    $("nav-users")?.classList.add("hidden");

    await loadData();
    showView("home");
    updateConnection();
  }

  async function loadData() {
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

  /* ================= NAVIGATION ================= */
  function showView(name) {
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
      backup: "💾 Backup & Restore",
      users: "👥 Kelola Akun"
    };

    $("page-title").textContent = titles[name] || name;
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

    const active = addresses.filter(item => !item.deleted_at);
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

    const existing = addresses.find(item => item.phone_key === phoneKey && !item.deleted_at);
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
      deleted_at: null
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

  /* ================= DELETE ================= */
  function confirmDelete(id) {
    deletingId = id;
    const item = addresses.find(a => a.id === id);
    $("confirm-delete-text").textContent =
      `Hapus "${item?.nama || "alamat"}" dari tampilan lokal?`;
    $("confirm-delete-modal").classList.remove("hidden");
  }

  function closeDeleteModal() {
    $("confirm-delete-modal").classList.add("hidden");
    deletingId = null;
  }

  async function deleteAddress() {
    const item = addresses.find(a => a.id === deletingId);
    if (!item) return;

    item.deleted_at = now();
    item.updated_at = now();

    await put(STORES.addresses, item);
    await queueChange("delete", item);

    closeDeleteModal();
    closeDetail();
    await loadData();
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
    const [allAddresses, allDetails] = await Promise.all([
      getAll(STORES.addresses),
      getAll(STORES.details)
    ]);

    const backup = {
      app: "DaftarAlamat",
      version: 1,
      exported_at: now(),
      workspace_id: workspaceId(),
      addresses: allAddresses.filter(item => item.workspace_id === workspaceId()),
      personal_details: allDetails.filter(
        item => item.workspace_id === workspaceId() && item.user_id === userId()
      )
    };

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
          updated_at: now()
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

  /* ================= CONNECTION ================= */
  function updateConnection() {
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

    if (banner) {
      banner.classList.toggle("hidden", online);
    }
  }

  /* ================= EVENTS ================= */
  function bindEvents() {
    // Tombol Guest (langsung terpasang & aktif)
    const guestBtn = $("btn-guest-login");
    if (guestBtn) {
      guestBtn.addEventListener("click", createGuest);
    }

    // Form Login / Daftar (Info Offline)
    $("auth-form")?.addEventListener("submit", event => {
      event.preventDefault();
      $("auth-message").textContent =
        "ℹ️ Login Admin/Karyawan membutuhkan backend. Untuk penggunaan offline, klik 'Lanjut sebagai Guest'.";
    });

    $("btn-toggle-auth-mode")?.addEventListener("click", () => {
      $("auth-message").textContent =
        "ℹ️ Pendaftaran Admin membutuhkan backend. Gunakan mode Guest untuk mencoba aplikasi secara lokal.";
    });

    $("btn-auth-login")?.addEventListener("click", () => {
      $("auth-message").textContent = "";
    });

    // Navigasi
    document.querySelectorAll(".nav-item").forEach(button => {
      button.addEventListener("click", () => showView(button.dataset.view));
    });

    $("btn-toggle-sidebar")?.addEventListener("click", openSidebar);
    $("btn-close-sidebar")?.addEventListener("click", closeSidebar);
    $("sidebar-backdrop")?.addEventListener("click", closeSidebar);
    $("btn-logout")?.addEventListener("click", logout);

    // Tambah / Edit Alamat
    $("btn-fab-add")?.addEventListener("click", () => openAddressForm());
    $("btn-empty-add")?.addEventListener("click", () => openAddressForm());
    $("btn-close-modal")?.addEventListener("click", closeAddressForm);
    $("btn-cancel-modal")?.addEventListener("click", closeAddressForm);
    $("address-form")?.addEventListener("submit", saveAddress);

    // Aksi Kartu Alamat (klik kartu kecil untuk membuka kartu besar/detail)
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

    // Modal Hapus
    $("btn-close-delete")?.addEventListener("click", closeDeleteModal);
    $("btn-cancel-delete")?.addEventListener("click", closeDeleteModal);
    $("btn-confirm-delete")?.addEventListener("click", deleteAddress);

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
    updateConnection();

    try {
      await openDatabase();
      loadSession();

      if (session?.role === "guest" && session.workspace_id) {
        await enterApplication();
      } else {
        session = null;
        localStorage.removeItem(SESSION_KEY);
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
