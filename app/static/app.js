/* ClauseGuard Frontend Application */
(() => {
  "use strict";

  const MAX_FILE_BYTES = 10 * 1024 * 1024;
  const ALLOWED_EXTENSIONS = [".pdf", ".docx"];
  const AI_DISCLAIMER = "AI assistance, not legal advice.";

  const state = {
    currentPage: "dashboard",
    contracts: [],
    selectedContractId: "",
    selectedContract: null,
    notes: [],
    notesSearchActive: false,
    notesSearchQuery: "",
    chatSessions: {}, // contractId -> sessionId
    chatHistories: {}, // contractId -> [{ role: "user"|"agent", text: string }]
    confirmCallback: null,
  };

  // ---------- DOM helpers ----------
  const $ = (id) => document.getElementById(id);

  function showAlert(message, type = "error") {
    const container = $("alert-container");
    const box = $("alert-box");
    const icon = $("alert-icon");
    const msg = $("alert-message");

    box.className = "rounded-lg p-4 border flex items-start justify-between gap-3 shadow-sm";
    if (type === "success") {
      box.classList.add("bg-emerald-50", "border-emerald-200", "text-emerald-900");
      icon.textContent = "OK";
    } else if (type === "info") {
      box.classList.add("bg-indigo-50", "border-indigo-200", "text-indigo-900");
      icon.textContent = "INFO";
    } else {
      box.classList.add("bg-red-50", "border-red-200", "text-red-900");
      icon.textContent = "ERROR";
    }

    msg.textContent = message;
    container.classList.remove("hidden");
  }

  function clearAlert() {
    $("alert-container").classList.add("hidden");
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str == null ? "" : String(str);
    return div.innerHTML;
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return "-";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatDate(iso) {
    if (!iso) return "-";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString();
  }

  function riskBadgeHtml(level) {
    const map = {
      High: "bg-red-100 text-red-800 border-red-200",
      Medium: "bg-amber-100 text-amber-800 border-amber-200",
      Low: "bg-emerald-100 text-emerald-800 border-emerald-200",
      "Not analysed": "bg-slate-100 text-slate-700 border-slate-200",
    };
    const cls = map[level] || map["Not analysed"];
    return `<span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border ${cls}">${escapeHtml(level || "Not analysed")}</span>`;
  }

  async function apiFetch(url, options = {}) {
    let response;
    try {
      response = await fetch(url, options);
    } catch (_networkErr) {
      throw new Error("Network error: could not reach the ClauseGuard server. Check your connection.");
    }

    let payload = null;
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      try {
        payload = await response.json();
      } catch (_parseErr) {
        payload = null;
      }
    }

    if (!response.ok) {
      const detail =
        (payload && (payload.detail || payload.message)) ||
        `Request failed with HTTP ${response.status}.`;
      throw new Error(detail);
    }
    return payload;
  }

  // ---------- Confirmation Modal ----------
  function openConfirmModal(title, message, onConfirm) {
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = message;
    state.confirmCallback = onConfirm;
    $("confirm-modal").classList.remove("hidden");
  }

  function closeConfirmModal() {
    $("confirm-modal").classList.add("hidden");
    state.confirmCallback = null;
  }

  // ---------- Navigation ----------
  function navigateTo(page) {
    state.currentPage = page;
    document.querySelectorAll(".page-section").forEach((el) => el.classList.add("hidden"));
    const target = $(`page-${page}`);
    if (target) target.classList.remove("hidden");

    document.querySelectorAll(".nav-btn").forEach((btn) => {
      const active = btn.dataset.nav === page;
      btn.classList.toggle("nav-btn-active", active);
      btn.classList.toggle("nav-btn-inactive", !active);
    });

    $("mobile-nav").classList.add("hidden");
    syncContractSelectors();

    if (page === "dashboard") {
      loadContracts();
    } else if (page === "detail" && state.selectedContractId) {
      loadContractDetail(state.selectedContractId);
    } else if (page === "notes") {
      if (state.notesSearchActive) {
        performNoteSearch(state.notesSearchQuery);
      } else {
        loadNotesForSelected();
      }
    } else if (page === "chat") {
      renderChatMessages();
    }
  }

  function syncContractSelectors() {
    const selectors = [
      $("detail-contract-select"),
      $("notes-contract-select"),
      $("chat-contract-select"),
    ];
    selectors.forEach((select) => {
      if (!select) return;
      const current = state.selectedContractId;
      select.innerHTML = '<option value="">-- Choose a contract --</option>';
      state.contracts.forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.contract_id;
        opt.textContent = `${c.filename} (${c.overall_risk})`;
        if (c.contract_id === current) opt.selected = true;
        select.appendChild(opt);
      });
    });
  }

  function setSelectedContractId(contractId) {
    state.selectedContractId = contractId || "";
    syncContractSelectors();
  }

  // ---------- Page 1: Dashboard ----------
  async function loadContracts() {
    $("dashboard-loading").classList.remove("hidden");
    try {
      const contracts = await apiFetch("/api/contracts");
      state.contracts = Array.isArray(contracts) ? contracts : [];
      if (
        state.selectedContractId &&
        !state.contracts.some((c) => c.contract_id === state.selectedContractId)
      ) {
        state.selectedContractId = "";
        state.selectedContract = null;
      }
      renderContractsTable();
      syncContractSelectors();
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("dashboard-loading").classList.add("hidden");
    }
  }

  function renderContractsTable() {
    const tbody = $("contracts-tbody");
    const empty = $("contracts-empty");
    const wrapper = $("contracts-table-wrapper");
    $("contracts-count").textContent = `${state.contracts.length} contract${state.contracts.length === 1 ? "" : "s"}`;

    if (state.contracts.length === 0) {
      tbody.innerHTML = "";
      empty.classList.remove("hidden");
      wrapper.classList.add("hidden");
      return;
    }

    empty.classList.add("hidden");
    wrapper.classList.remove("hidden");

    tbody.innerHTML = state.contracts
      .map(
        (c) => `
      <tr class="hover:bg-slate-50 transition">
        <td class="px-6 py-4 font-medium text-slate-900">
          <button type="button" class="open-contract-link text-indigo-600 hover:text-indigo-800 hover:underline text-left font-semibold" data-id="${escapeHtml(c.contract_id)}">
            ${escapeHtml(c.filename)}
          </button>
        </td>
        <td class="px-6 py-4 text-slate-600 whitespace-nowrap">${escapeHtml(formatDate(c.uploaded_at))}</td>
        <td class="px-6 py-4 text-slate-600 whitespace-nowrap">${escapeHtml(formatBytes(c.file_size))}</td>
        <td class="px-6 py-4 whitespace-nowrap">${riskBadgeHtml(c.overall_risk)}</td>
        <td class="px-6 py-4 text-right whitespace-nowrap space-x-2">
          <button type="button" class="open-contract-btn px-3 py-1.5 text-xs font-semibold bg-indigo-50 text-indigo-700 hover:bg-indigo-100 rounded-md transition" data-id="${escapeHtml(c.contract_id)}">
            Open
          </button>
          <button type="button" class="delete-contract-btn px-3 py-1.5 text-xs font-semibold bg-red-50 text-red-700 hover:bg-red-100 rounded-md transition" data-id="${escapeHtml(c.contract_id)}" data-name="${escapeHtml(c.filename)}">
            Delete
          </button>
        </td>
      </tr>`
      )
      .join("");

    tbody.querySelectorAll(".open-contract-link, .open-contract-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        setSelectedContractId(btn.dataset.id);
        navigateTo("detail");
      });
    });

    tbody.querySelectorAll(".delete-contract-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cid = btn.dataset.id;
        const name = btn.dataset.name;
        openConfirmModal(
          "Delete Contract",
          `Delete "${name}" and all of its analysis reports and case notes? This cannot be undone.`,
          () => deleteContract(cid)
        );
      });
    });
  }

  async function handleFileUpload(file) {
    clearAlert();
    if (!file) return;

    const lower = file.name.toLowerCase();
    const validExt = ALLOWED_EXTENSIONS.some((ext) => lower.endsWith(ext));
    if (!validExt) {
      showAlert("Wrong file type. Please select a .pdf or .docx contract file.", "error");
      return;
    }

    if (file.size === 0) {
      showAlert("The selected file is empty (0 bytes).", "error");
      return;
    }

    if (file.size > MAX_FILE_BYTES) {
      showAlert("File is over 10 MB. Please upload a file smaller than 10 MB.", "error");
      return;
    }

    const formData = new FormData();
    formData.append("file", file);

    $("upload-spinner").classList.remove("hidden");
    $("upload-trigger-btn").disabled = true;

    try {
      const created = await apiFetch("/api/contracts", {
        method: "POST",
        body: formData,
      });
      showAlert(`Uploaded "${created.filename}". Opening contract detail...`, "success");
      await loadContracts();
      setSelectedContractId(created.contract_id);
      navigateTo("detail");
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("upload-spinner").classList.add("hidden");
      $("upload-trigger-btn").disabled = false;
      $("contract-file-input").value = "";
    }
  }

  async function deleteContract(contractId) {
    clearAlert();
    try {
      await apiFetch(`/api/contracts/${encodeURIComponent(contractId)}`, {
        method: "DELETE",
      });
      delete state.chatSessions[contractId];
      delete state.chatHistories[contractId];
      if (state.selectedContractId === contractId) {
        state.selectedContractId = "";
        state.selectedContract = null;
      }
      showAlert("Contract deleted.", "success");
      await loadContracts();
    } catch (err) {
      showAlert(err.message, "error");
    }
  }

  // ---------- Page 2: Contract Detail ----------
  async function loadContractDetail(contractId) {
    if (!contractId) {
      state.selectedContract = null;
      renderContractDetail();
      return;
    }

    $("detail-spinner-text").textContent = "Loading contract details...";
    $("detail-spinner").classList.remove("hidden");
    try {
      const record = await apiFetch(`/api/contracts/${encodeURIComponent(contractId)}`);
      state.selectedContract = record;
      renderContractDetail();
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("detail-spinner").classList.add("hidden");
    }
  }

  function renderContractDetail() {
    const c = state.selectedContract;
    const empty = $("detail-empty-state");
    const content = $("detail-content");
    const badge = $("detail-risk-badge");

    if (!c) {
      $("detail-filename").textContent = "Select a Contract";
      $("detail-meta").textContent = "";
      badge.classList.add("hidden");
      empty.classList.remove("hidden");
      content.classList.add("hidden");
      $("analyse-btn").disabled = true;
      $("generate-email-btn").disabled = true;
      return;
    }

    empty.classList.add("hidden");
    content.classList.remove("hidden");
    $("analyse-btn").disabled = false;
    $("generate-email-btn").disabled = false;

    $("detail-filename").textContent = c.filename;
    $("detail-meta").textContent = `Uploaded ${formatDate(c.uploaded_at)} • ${formatBytes(c.file_size)} • Status: ${c.status}`;
    badge.innerHTML = riskBadgeHtml(c.overall_risk);
    badge.classList.remove("hidden");

    // Summary
    if (c.summary) {
      $("summary-placeholder").classList.add("hidden");
      $("summary-grid").classList.remove("hidden");
      $("sum-parties").textContent = (c.summary.parties && c.summary.parties.length)
        ? c.summary.parties.join(", ")
        : "Not specified";
      $("sum-effective-date").textContent = c.summary.effective_date || "Not specified";
      $("sum-term").textContent = c.summary.term || "Not specified";
      $("sum-payment").textContent = c.summary.payment_terms || "Not specified";
      $("sum-termination").textContent = c.summary.termination || "Not specified";

      const obList = $("sum-obligations");
      const obs = c.summary.key_obligations || [];
      obList.innerHTML = obs.length
        ? obs.map((item) => `<li>${escapeHtml(item)}</li>`).join("")
        : "<li>Not specified</li>";
    } else {
      $("summary-placeholder").classList.remove("hidden");
      $("summary-grid").classList.add("hidden");
    }

    // Risk report
    if (c.risk_report) {
      const flags = c.risk_report.flags || [];
      $("risk-placeholder").classList.add("hidden");
      $("risk-flag-count").textContent = `${flags.length} flag${flags.length === 1 ? "" : "s"} found`;
      if (flags.length === 0) {
        $("risk-table-wrapper").classList.add("hidden");
        $("risk-placeholder").textContent = "No high or medium risk clauses detected from our checklist. AI assistance, not legal advice.";
        $("risk-placeholder").classList.remove("hidden");
      } else {
        $("risk-table-wrapper").classList.remove("hidden");
        $("risk-tbody").innerHTML = flags
          .map(
            (f) => `
          <tr class="align-top hover:bg-slate-50">
            <td class="px-5 py-4 whitespace-nowrap">${riskBadgeHtml(f.severity)}</td>
            <td class="px-5 py-4 font-semibold text-slate-900 whitespace-nowrap">${escapeHtml(f.category)}</td>
            <td class="px-5 py-4 text-slate-700 max-w-xs"><blockquote class="border-l-2 border-slate-300 pl-2 italic text-xs">${escapeHtml(f.clause_text)}</blockquote></td>
            <td class="px-5 py-4 text-slate-700">${escapeHtml(f.reason)}</td>
            <td class="px-5 py-4 text-emerald-900 bg-emerald-50/40">${escapeHtml(f.safer_alternative)}</td>
          </tr>`
          )
          .join("");
      }
    } else {
      $("risk-placeholder").innerHTML =
        "Run <strong>Analyse</strong> to inspect the contract against the 9 risk checklist categories.";
      $("risk-placeholder").classList.remove("hidden");
      $("risk-table-wrapper").classList.add("hidden");
      $("risk-flag-count").textContent = "";
    }

    // Negotiation Email
    if (c.negotiation_email) {
      $("email-placeholder").classList.add("hidden");
      $("email-output").textContent = c.negotiation_email;
      $("email-output").classList.remove("hidden");
      $("copy-email-btn").classList.remove("hidden");
    } else {
      $("email-placeholder").classList.remove("hidden");
      $("email-output").classList.add("hidden");
      $("copy-email-btn").classList.add("hidden");
    }
  }

  async function analyseSelectedContract() {
    if (!state.selectedContractId) {
      showAlert("Please select a contract first.", "info");
      return;
    }
    clearAlert();
    $("detail-spinner-text").textContent = "Extracting text, summarising terms, and checking risky clauses...";
    $("detail-spinner").classList.remove("hidden");
    $("analyse-btn").disabled = true;
    $("generate-email-btn").disabled = true;

    try {
      await apiFetch(`/api/contracts/${encodeURIComponent(state.selectedContractId)}/analyse`, {
        method: "POST",
      });
      showAlert("Contract analysis complete. AI assistance, not legal advice.", "success");
      await loadContracts();
      await loadContractDetail(state.selectedContractId);
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("detail-spinner").classList.add("hidden");
      $("analyse-btn").disabled = false;
      $("generate-email-btn").disabled = false;
    }
  }

  async function generateEmailForSelectedContract() {
    if (!state.selectedContractId) {
      showAlert("Please select a contract first.", "info");
      return;
    }
    clearAlert();
    $("detail-spinner-text").textContent = "Drafting negotiation email from flagged risks...";
    $("detail-spinner").classList.remove("hidden");
    $("analyse-btn").disabled = true;
    $("generate-email-btn").disabled = true;

    try {
      await apiFetch(`/api/contracts/${encodeURIComponent(state.selectedContractId)}/email`, {
        method: "POST",
      });
      showAlert("Negotiation email drafted. AI assistance, not legal advice.", "success");
      await loadContracts();
      await loadContractDetail(state.selectedContractId);
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("detail-spinner").classList.add("hidden");
      $("analyse-btn").disabled = false;
      $("generate-email-btn").disabled = false;
    }
  }

  let copyFeedbackTimer = null;

  async function copyEmailToClipboard() {
    const text = $("email-output").textContent || "";
    if (!text) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const tmp = document.createElement("textarea");
        tmp.value = text;
        tmp.style.position = "fixed";
        tmp.style.opacity = "0";
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand("copy");
        document.body.removeChild(tmp);
      }
      const btn = $("copy-email-btn");
      btn.textContent = "Copied!";
      if (copyFeedbackTimer) clearTimeout(copyFeedbackTimer);
      copyFeedbackTimer = setTimeout(() => {
        btn.textContent = "Copy to clipboard";
        copyFeedbackTimer = null;
      }, 2000);
    } catch (_err) {
      showAlert("Could not copy automatically. Please select and copy the email text manually.", "error");
    }
  }

  // ---------- Page 3: Case Notes ----------
  function contractNameById(contractId) {
    const found = state.contracts.find((c) => c.contract_id === contractId);
    return found ? found.filename : contractId;
  }

  async function loadNotesForSelected() {
    state.notesSearchActive = false;
    $("notes-clear-search-btn").classList.add("hidden");
    $("notes-list-heading").textContent = state.selectedContractId
      ? `Notes for ${contractNameById(state.selectedContractId)}`
      : "Contract Notes";

    if (!state.selectedContractId) {
      state.notes = [];
      renderNotesList("Select a contract from the dropdown to view or add case notes.");
      return;
    }

    $("notes-loading").classList.remove("hidden");
    try {
      state.notes = await apiFetch(
        `/api/contracts/${encodeURIComponent(state.selectedContractId)}/notes`
      );
      renderNotesList("No case notes added for this contract yet.");
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("notes-loading").classList.add("hidden");
    }
  }

  async function performNoteSearch(query) {
    clearAlert();
    state.notesSearchActive = true;
    state.notesSearchQuery = query;
    $("notes-clear-search-btn").classList.remove("hidden");
    $("notes-list-heading").textContent = query.trim()
      ? `Search results for "${query.trim()}"`
      : "All Case Notes";

    $("notes-loading").classList.remove("hidden");
    try {
      state.notes = await apiFetch(
        `/api/notes/search?q=${encodeURIComponent(query.trim())}`
      );
      renderNotesList("No case notes matched your search.");
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("notes-loading").classList.add("hidden");
    }
  }

  function renderNotesList(emptyMessage) {
    const container = $("notes-list");
    if (!state.notes || state.notes.length === 0) {
      container.innerHTML = `<p class="text-sm text-slate-500 py-4">${escapeHtml(emptyMessage)}</p>`;
      return;
    }

    container.innerHTML = state.notes
      .map(
        (n) => `
      <div class="border border-slate-200 rounded-lg p-4 bg-slate-50/70 space-y-2" data-note-id="${escapeHtml(n.note_id)}" data-contract-id="${escapeHtml(n.contract_id)}">
        <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
          <span class="font-semibold text-indigo-700">${escapeHtml(contractNameById(n.contract_id))}</span>
          <span>Updated ${escapeHtml(formatDate(n.updated_at))}</span>
        </div>
        <p class="note-content text-sm text-slate-800 whitespace-pre-wrap">${escapeHtml(n.content)}</p>
        <div class="note-edit-area hidden space-y-2">
          <textarea class="note-edit-input w-full px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white" rows="3">${escapeHtml(n.content)}</textarea>
          <div class="flex gap-2">
            <button type="button" class="save-edit-note-btn px-3 py-1 bg-indigo-600 text-white text-xs font-semibold rounded-md hover:bg-indigo-700">Save</button>
            <button type="button" class="cancel-edit-note-btn px-3 py-1 bg-white border border-slate-300 text-slate-700 text-xs font-medium rounded-md hover:bg-slate-50">Cancel</button>
          </div>
        </div>
        <div class="note-actions flex gap-2 pt-1">
          <button type="button" class="edit-note-btn text-xs font-semibold text-indigo-600 hover:text-indigo-800">Edit</button>
          <button type="button" class="delete-note-btn text-xs font-semibold text-red-600 hover:text-red-800">Delete</button>
        </div>
      </div>`
      )
      .join("");

    container.querySelectorAll(".edit-note-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const card = btn.closest("[data-note-id]");
        card.querySelector(".note-content").classList.add("hidden");
        card.querySelector(".note-actions").classList.add("hidden");
        card.querySelector(".note-edit-area").classList.remove("hidden");
      });
    });

    container.querySelectorAll(".cancel-edit-note-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const card = btn.closest("[data-note-id]");
        card.querySelector(".note-content").classList.remove("hidden");
        card.querySelector(".note-actions").classList.remove("hidden");
        card.querySelector(".note-edit-area").classList.add("hidden");
      });
    });

    container.querySelectorAll(".save-edit-note-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const card = btn.closest("[data-note-id]");
        const cid = card.dataset.contractId;
        const nid = card.dataset.noteId;
        const newContent = card.querySelector(".note-edit-input").value.trim();
        if (!newContent) {
          showAlert("Note content cannot be empty.", "error");
          return;
        }
        try {
          await apiFetch(
            `/api/contracts/${encodeURIComponent(cid)}/notes/${encodeURIComponent(nid)}`,
            {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ content: newContent }),
            }
          );
          showAlert("Case note updated.", "success");
          if (state.notesSearchActive) {
            await performNoteSearch(state.notesSearchQuery);
          } else {
            await loadNotesForSelected();
          }
        } catch (err) {
          showAlert(err.message, "error");
        }
      });
    });

    container.querySelectorAll(".delete-note-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const card = btn.closest("[data-note-id]");
        const cid = card.dataset.contractId;
        const nid = card.dataset.noteId;
        openConfirmModal("Delete Case Note", "Delete this case note permanently?", async () => {
          try {
            await apiFetch(
              `/api/contracts/${encodeURIComponent(cid)}/notes/${encodeURIComponent(nid)}`,
              { method: "DELETE" }
            );
            showAlert("Case note deleted.", "success");
            if (state.notesSearchActive) {
              await performNoteSearch(state.notesSearchQuery);
            } else {
              await loadNotesForSelected();
            }
          } catch (err) {
            showAlert(err.message, "error");
          }
        });
      });
    });
  }

  async function handleAddNote(event) {
    event.preventDefault();
    clearAlert();
    if (!state.selectedContractId) {
      showAlert("Please select a contract before saving a case note.", "error");
      return;
    }
    const content = $("new-note-input").value.trim();
    if (!content) {
      showAlert("Please write a note before saving.", "error");
      return;
    }

    $("add-note-btn").disabled = true;
    try {
      await apiFetch(
        `/api/contracts/${encodeURIComponent(state.selectedContractId)}/notes`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        }
      );
      $("new-note-input").value = "";
      showAlert("Case note saved.", "success");
      await loadNotesForSelected();
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("add-note-btn").disabled = false;
    }
  }

  // ---------- Page 4: Agent Chat ----------
  function renderChatMessages() {
    const container = $("chat-messages");
    const cid = state.selectedContractId;
    if (!cid) {
      container.innerHTML =
        '<div class="text-sm text-slate-500 text-center py-12">Select a contract above and ask a question to start chatting with ClauseGuard.</div>';
      return;
    }

    const history = state.chatHistories[cid] || [];
    if (history.length === 0) {
      container.innerHTML = `<div class="text-sm text-slate-500 text-center py-12">Ready to answer questions about <strong>${escapeHtml(contractNameById(cid))}</strong>.</div>`;
      return;
    }

    container.innerHTML = history
      .map((msg) => {
        if (msg.role === "user") {
          return `
            <div class="flex justify-end">
              <div class="max-w-xl bg-indigo-600 text-white rounded-2xl rounded-br-sm px-4 py-2.5 text-sm shadow-sm whitespace-pre-wrap">${escapeHtml(msg.text)}</div>
            </div>`;
        }
        return `
          <div class="flex justify-start">
            <div class="max-w-2xl bg-slate-100 text-slate-900 border border-slate-200 rounded-2xl rounded-bl-sm px-4 py-3 text-sm shadow-sm space-y-2">
              <div class="whitespace-pre-wrap leading-relaxed">${escapeHtml(msg.text)}</div>
              <div class="text-[11px] text-slate-500 border-t border-slate-200 pt-1">${escapeHtml(AI_DISCLAIMER)}</div>
            </div>
          </div>`;
      })
      .join("");
    container.scrollTop = container.scrollHeight;
  }

  async function sendChatMessage(rawText) {
    clearAlert();
    const cid = state.selectedContractId;
    if (!cid) {
      showAlert("Please select a contract to chat about.", "error");
      return;
    }
    const message = (rawText || "").trim();
    if (!message) return;

    state.chatHistories[cid] = state.chatHistories[cid] || [];
    state.chatHistories[cid].push({ role: "user", text: message });
    $("chat-input").value = "";
    renderChatMessages();

    $("chat-typing").classList.remove("hidden");
    $("chat-send-btn").disabled = true;

    try {
      const res = await apiFetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          contract_id: cid,
          message,
          session_id: state.chatSessions[cid] || null,
        }),
      });
      state.chatSessions[cid] = res.session_id;
      state.chatHistories[cid].push({ role: "agent", text: res.reply });
      renderChatMessages();
    } catch (err) {
      showAlert(err.message, "error");
    } finally {
      $("chat-typing").classList.add("hidden");
      $("chat-send-btn").disabled = false;
    }
  }

  // ---------- Event Wiring ----------
  function init() {
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => navigateTo(btn.dataset.nav));
    });

    $("mobile-menu-btn").addEventListener("click", () => {
      $("mobile-nav").classList.toggle("hidden");
    });

    $("alert-close").addEventListener("click", clearAlert);

    $("confirm-cancel-btn").addEventListener("click", closeConfirmModal);
    $("confirm-ok-btn").addEventListener("click", async () => {
      const fn = state.confirmCallback;
      closeConfirmModal();
      if (fn) await fn();
    });

    // Dashboard upload & refresh
    $("upload-trigger-btn").addEventListener("click", () => {
      $("contract-file-input").click();
    });
    $("contract-file-input").addEventListener("change", (e) => {
      const file = e.target.files && e.target.files[0];
      if (file) handleFileUpload(file);
    });
    $("refresh-contracts-btn").addEventListener("click", loadContracts);

    // Detail page
    $("back-to-dashboard-btn").addEventListener("click", () => navigateTo("dashboard"));
    $("detail-contract-select").addEventListener("change", (e) => {
      setSelectedContractId(e.target.value);
      loadContractDetail(e.target.value);
    });
    $("analyse-btn").addEventListener("click", analyseSelectedContract);
    $("generate-email-btn").addEventListener("click", generateEmailForSelectedContract);
    $("copy-email-btn").addEventListener("click", copyEmailToClipboard);

    // Notes page
    $("notes-contract-select").addEventListener("change", (e) => {
      setSelectedContractId(e.target.value);
      loadNotesForSelected();
    });
    $("add-note-form").addEventListener("submit", handleAddNote);
    $("notes-search-form").addEventListener("submit", (e) => {
      e.preventDefault();
      performNoteSearch($("notes-search-input").value);
    });
    $("notes-clear-search-btn").addEventListener("click", () => {
      $("notes-search-input").value = "";
      loadNotesForSelected();
    });

    // Chat page
    $("chat-contract-select").addEventListener("change", (e) => {
      setSelectedContractId(e.target.value);
      renderChatMessages();
    });
    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      sendChatMessage($("chat-input").value);
    });
    document.querySelectorAll(".chat-prompt-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const text = chip.textContent.trim();
        $("chat-input").value = text;
        if (state.selectedContractId) {
          sendChatMessage(text);
        } else {
          showAlert("Please select a contract before asking a question.", "info");
        }
      });
    });

    navigateTo("dashboard");
  }

  document.addEventListener("DOMContentLoaded", init);
})();
