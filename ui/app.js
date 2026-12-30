/* Relay Desktop UI Controller */

const COLUMNS = [
  { key: "backlog", label: "Backlog" },
  { key: "planned", label: "Planned" },
  { key: "in_progress", label: "In Progress" },
  { key: "review", label: "Review" },
  { key: "done", label: "Done" },
];

const COLUMN_LABEL_MAP = Object.fromEntries(COLUMNS.map((c) => [c.key, c.label]));

const STATUS_LABELS = {
  pending: "Menunggu",
  in_progress: "Dikerjakan",
  needs_review: "Perlu Review",
  changes_requested: "Perlu Revisi",
  done: "Selesai",
};

const STATUS_TONES = {
  pending: "warn",
  in_progress: "warn",
  needs_review: "warn",
  changes_requested: "err",
  done: "ok",
};

const PRIORITY_LABELS = {
  critical: "Critical",
  high: "High",
  normal: "Normal",
  low: "Low",
};

const DEAL_LABELS = {
  open: "",
  executing: "Dikerjakan",
  awaiting_review: "Menunggu Review",
  revising: "Revisi",
  final_deal: "Final Deal",
};

const DISPATCH_LABELS = {
  auto: "Jalankan (Auto)",
  antigravity: "Jalankan di Antigravity",
  gemini: "Kerjakan di Gemini",
  opencode: "Jalankan di OpenCode",
};

function dispatchLabelFor(execValue) {
  return DISPATCH_LABELS[String(execValue || "auto").toLowerCase()] || DISPATCH_LABELS.auto;
}

const state = {
  data: null,
  activeTab: "connect",
  projects: [],
  activeProjectFilterId: null,
  collapsedProjects: new Set(),
  projectsFilter: "active",
  projectsSearch: "",
  opencodeSessions: [],
  opencodeModels: [],
  opencodeFreeModels: [],
  opencodeRecommendedPrimary: "",
  opencodeFallbackFreeChain: [],
  opencodeModelsSource: "",
  opencodeCooldowns: {},
  opencodeFilter: "all",
  opencodeLogTaskId: null,
  opencodeLogText: "",
  opencodeApiError: "",
  geminiQuota: null,
  dependencies: null,
  swarmRuns: [],
  tunnelDiag: null,
  tunnelDiagLoading: false,
  agyCapabilities: null,
  modelSearchQuery: "",
  refreshingCap: false,
  skillsCatalog: null,
  skillsQuery: "",
  skillsProvider: "",
  crudDialogContext: null,
  boards: [],
  defaultBoardId: null,
  activeBoardId: Number(localStorage.getItem("relayswitcher_board_id")) || 0,
  activeBoard: null,
  tasks: [],
  roles: [],
  rolesById: {},
  priorityFilter: "all",
  featureFilter: "",
  roleFilter: "",
  searchFilter: "",
  taskSort: localStorage.getItem("relayswitcher_task_sort") || "updated",
  expandedCompletedProjects: new Set(),
  compactMode: localStorage.getItem("relayswitcher_compact") === "1",
  taskViewMode: localStorage.getItem("relayswitcher_view_mode") || "kanban",
  boardPickerOpen: false,
  boardPickerTab: "active",
  boardPickerQuery: "",
  expandedCardIds: new Set(),
  inspectorTaskId: null,
  inspectorTask: null,
  inspectorTab: "details",
  notesMode: "split",
  pendingDeleteId: null,
  draggedTaskId: null,
  localProbeResult: null,
  ws: null,
  wsRetryTimer: null,
  wsBackoffMs: 2000,
  wsRefreshTimer: null,
  toastTimer: null,
};

function isTaskDone(task) {
  if (!task) return false;
  return normalizeColumnKey(task) === "done" || String(task.status || "").toLowerCase() === "done";
}

function getProjectNameById(projectId) {
  if (projectId === null || projectId === undefined || projectId === "") return "";
  const found = (state.projects || []).find((p) => Number(p.id) === Number(projectId));
  return found ? String(found.name || "") : "";
}

function formatResetTime(iso) {
  if (!iso) return "-";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const now = new Date();
    const sameDay =
      d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    if (sameDay) {
      return d.toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" });
    }
    return d.toLocaleDateString("id-ID", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  } catch {
    return String(iso);
  }
}

function populateProjectSelects() {
  const projects = Array.isArray(state.projects) ? state.projects : [];
  for (const selId of ["#new-board-project", "#edit-board-project"]) {
    const sel = $(selId);
    if (!sel) continue;
    const prev = sel.value;
    sel.innerHTML = "";
    const optNone = document.createElement("option");
    optNone.value = "";
    optNone.textContent = "Tanpa project";
    sel.appendChild(optNone);
    for (const p of projects) {
      const opt = document.createElement("option");
      opt.value = String(p.id);
      opt.textContent = p.name;
      sel.appendChild(opt);
    }
    const optNew = document.createElement("option");
    optNew.value = "__new__";
    optNew.textContent = "+ Project baru...";
    sel.appendChild(optNew);
    if (prev && Array.from(sel.options).some((o) => o.value === prev)) {
      sel.value = prev;
    }
  }
}

function populateModelSelects() {
  const cap = state.agyCapabilities;
  const items = Array.isArray(cap?.models?.items) ? cap.models.items : [];
  const source = cap?.models?.source || "fallback";
  for (const selId of ["#new-task-model", "#inspector-model-select"]) {
    const sel = $(selId);
    if (!sel) continue;
    if (document.activeElement === sel) continue;
    const prev = sel.value;
    sel.innerHTML = "";
    const optAuto = document.createElement("option");
    optAuto.value = "";
    optAuto.textContent = selId === "#new-task-model" ? "Otomatis (default)" : "Otomatis";
    sel.appendChild(optAuto);

    if (items.length) {
      const byProv = new Map();
      for (const m of items) {
        const grp = source === "fallback" ? "Fallback Registry" : (String(m.provider || "other").toUpperCase());
        if (!byProv.has(grp)) byProv.set(grp, []);
        byProv.get(grp).push(m);
      }
      for (const [grpLabel, list] of byProv.entries()) {
        const og = document.createElement("optgroup");
        og.label = grpLabel;
        for (const m of list) {
          const opt = document.createElement("option");
          opt.value = m.id;
          opt.textContent = m.label && m.label !== m.id ? `${m.id} (${m.label})` : m.id;
          og.appendChild(opt);
        }
        sel.appendChild(og);
      }
    }
    if (prev && Array.from(sel.options).some((o) => o.value === prev)) {
      sel.value = prev;
    }
  }
}

function closeSidebarContextMenu() {
  const menu = $("#sidebar-context-menu");
  if (menu) {
    menu.hidden = true;
    menu.innerHTML = "";
  }
}

function openSidebarContextMenu(x, y, headerText, items) {
  const menu = $("#sidebar-context-menu");
  if (!menu) return;
  menu.innerHTML = "";
  if (headerText) {
    const hdr = document.createElement("div");
    hdr.className = "ctx-header";
    hdr.textContent = headerText;
    menu.appendChild(hdr);
  }
  for (const it of items) {
    if (it.sep) {
      const sep = document.createElement("div");
      sep.className = "ctx-sep";
      menu.appendChild(sep);
      continue;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.role = "menuitem";
    btn.className = `ctx-item${it.danger ? " is-danger" : ""}`;
    btn.textContent = it.label;
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeSidebarContextMenu();
      it.onClick();
    });
    menu.appendChild(btn);
  }
  menu.hidden = false;
  const rect = menu.getBoundingClientRect();
  const maxX = Math.max(8, window.innerWidth - rect.width - 8);
  const maxY = Math.max(8, window.innerHeight - rect.height - 8);
  menu.style.left = `${Math.max(8, Math.min(x, maxX))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, maxY))}px`;
}

function closeCrudDialog() {
  state.crudDialogContext = null;
  const bd = $("#sidebar-crud-backdrop");
  const dlg = $("#sidebar-crud-dialog");
  if (bd) bd.hidden = true;
  if (dlg) dlg.hidden = true;
}

function openCrudDialog(ctx) {
  state.crudDialogContext = ctx;
  const bd = $("#sidebar-crud-backdrop");
  const dlg = $("#sidebar-crud-dialog");
  const titleEl = $("#crud-dialog-title");
  const descEl = $("#crud-dialog-desc");
  const nameWrap = $("#crud-name-wrap");
  const nameLbl = $("#crud-label-name");
  const nameIn = $("#crud-input-name");
  const descWrap = $("#crud-desc-wrap");
  const descIn = $("#crud-input-desc");
  const okBtn = $("#btn-confirm-crud-dialog");
  if (!dlg || !bd) return;

  titleEl.textContent = ctx.title || "Kelola";
  if (ctx.message) {
    descEl.textContent = ctx.message;
    descEl.hidden = false;
  } else {
    descEl.hidden = true;
  }

  const isConfirmOnly = Boolean(ctx.confirmOnly);
  nameWrap.hidden = isConfirmOnly;
  descWrap.hidden = !ctx.showDescription;
  if (!isConfirmOnly) {
    nameLbl.textContent = ctx.nameLabel || "Nama";
    nameIn.value = ctx.initialName || "";
    nameIn.placeholder = ctx.namePlaceholder || "";
    nameIn.required = true;
  } else {
    nameIn.required = false;
  }
  if (ctx.showDescription) {
    descIn.value = ctx.initialDesc || "";
  }

  okBtn.textContent = ctx.confirmLabel || "Simpan";
  okBtn.classList.toggle("btn-danger-solid", Boolean(ctx.danger));
  okBtn.classList.toggle("btn-primary", !ctx.danger);

  bd.hidden = false;
  dlg.hidden = false;
  setTimeout(() => {
    if (!isConfirmOnly) nameIn.focus();
    else okBtn.focus();
  }, 15);
}

function openProjectContextMenu(ev, projectObj) {
  ev.preventDefault();
  ev.stopPropagation();
  const rect = ev.currentTarget?.getBoundingClientRect?.();
  const x = ev.clientX || (rect ? rect.right : 180);
  const y = ev.clientY || (rect ? rect.bottom : 180);
  openSidebarContextMenu(x, y, `Project: ${projectObj.name}`, [
    {
      label: "Lihat Semua Task Project",
      onClick: () => {
        state.activeProjectFilterId = Number(projectObj.id);
        if (state.activeTab !== "tasks") {
          switchTab("tasks");
        } else {
          loadBoardsAndTasks(state.activeBoardId);
        }
      },
    },
    {
      label: "+ Board Baru di Project ini",
      onClick: () => {
        state.activeProjectFilterId = null;
        if (state.activeTab !== "tasks") switchTab("tasks");
        populateProjectSelects();
        toggleInlineForm("#form-new-board", "#btn-toggle-new-board", true);
        if ($("#new-board-project")) $("#new-board-project").value = String(projectObj.id);
        if ($("#new-board-new-project-wrap")) $("#new-board-new-project-wrap").hidden = true;
      },
    },
    { sep: true },
    {
      label: "Ubah Nama Project",
      onClick: () => {
        openCrudDialog({
          mode: "rename_project",
          projectId: projectObj.id,
          title: "Ubah Project",
          nameLabel: "Nama Project",
          initialName: projectObj.name || "",
          showDescription: true,
          initialDesc: projectObj.description || "",
          confirmLabel: "Simpan",
        });
      },
    },
    {
      label: "Hapus Project",
      danger: true,
      onClick: () => {
        const bCount = Number(projectObj.board_count || 0);
        openCrudDialog({
          mode: "delete_project",
          projectId: projectObj.id,
          projectName: projectObj.name,
          confirmOnly: true,
          danger: true,
          title: `Hapus Project "${projectObj.name}"?`,
          message:
            bCount > 0
              ? `Project ini masih memiliki ${bCount} board. Board tersebut tidak akan hilang dan akan dipindahkan ke "Tanpa project".`
              : "Project kosong ini akan dihapus permanen.",
          confirmLabel: bCount > 0 ? "Hapus & Lepas Board" : "Hapus Project",
          forceDelete: bCount > 0,
        });
      },
    },
  ]);
}

function openBoardContextMenu(ev, boardObj) {
  ev.preventDefault();
  ev.stopPropagation();
  const rect = ev.currentTarget?.getBoundingClientRect?.();
  const x = ev.clientX || (rect ? rect.right : 180);
  const y = ev.clientY || (rect ? rect.bottom : 180);
  const isMain = Number(boardObj.id) === 1;
  const items = [
    {
      label: "Buka Board",
      onClick: () => {
        state.activeProjectFilterId = null;
        if (state.activeTab !== "tasks") {
          state.activeBoardId = Number(boardObj.id);
          switchTab("tasks");
        } else {
          switchToBoard(boardObj.id);
        }
      },
    },
    {
      label: "Edit Board / Pindah Project",
      onClick: async () => {
        state.activeProjectFilterId = null;
        state.activeBoardId = Number(boardObj.id);
        if (state.activeTab !== "tasks") {
          switchTab("tasks");
        }
        await loadBoardsAndTasks(boardObj.id);
        populateProjectSelects();
        toggleInlineForm("#form-edit-board", "#btn-toggle-edit-board", true);
      },
    },
    {
      label: boardObj.pinned ? "Lepas Pin" : "Pin Board",
      onClick: async () => {
        try {
          await apiFetch(`/api/boards/${boardObj.id}`, {
            method: "PATCH",
            body: JSON.stringify({ pinned: !boardObj.pinned }),
          });
          showToast(boardObj.pinned ? `Pin dilepas dari "${boardObj.name}".` : `Board "${boardObj.name}" dipin.`);
          await refreshState();
          await loadBoardsAndTasks(state.activeBoardId);
        } catch (err) {
          showToast(err.message);
        }
      },
    },
  ];
  if (!isMain) {
    items.push({ sep: true });
    if (boardObj.archived) {
      items.push({
        label: "Pulihkan Board",
        onClick: async () => {
          try {
            await apiFetch(`/api/boards/${boardObj.id}`, {
              method: "PATCH",
              body: JSON.stringify({ archived: false }),
            });
            showToast(`Board "${boardObj.name}" dipulihkan.`);
            await refreshState();
            await loadBoardsAndTasks(state.activeBoardId);
          } catch (err) {
            showToast(err.message);
          }
        },
      });
    } else {
      items.push({
        label: "Arsipkan Board",
        onClick: async () => {
          try {
            await apiFetch(`/api/boards/${boardObj.id}`, {
              method: "PATCH",
              body: JSON.stringify({ archived: true }),
            });
            showToast(`Board "${boardObj.name}" diarsipkan.`);
            const fallbackId = Number(state.activeBoardId) === Number(boardObj.id) ? (state.defaultBoardId || null) : state.activeBoardId;
            await refreshState();
            await loadBoardsAndTasks(fallbackId);
          } catch (err) {
            showToast(err.message);
          }
        },
      });
    }
    const tCount = Number(boardObj.task_count || 0);
    items.push({
      label: "Hapus Board",
      danger: true,
      onClick: () => {
        openCrudDialog({
          mode: "delete_board",
          boardId: boardObj.id,
          boardName: boardObj.name,
          confirmOnly: true,
          danger: true,
          title: `Hapus Board "${boardObj.name}"?`,
          message:
            tCount > 0
              ? `Board ini masih memiliki ${tCount} task. Menghapus board akan menghapus permanen seluruh task di dalamnya.`
              : "Board kosong ini akan dihapus permanen.",
          confirmLabel: tCount > 0 ? "Hapus Board & Semua Task" : "Hapus Board",
          forceDelete: tCount > 0,
        });
      },
    });
  }
  openSidebarContextMenu(x, y, `Board: ${boardObj.name}`, items);
}

function formatElapsedSeconds(sec) {
  const n = Math.max(0, Math.round(Number(sec) || 0));
  if (n < 60) return `${n}s`;
  const m = Math.floor(n / 60);
  const s = n % 60;
  if (m < 60) return `${m}m ${s}s`;
  const h = Math.floor(m / 60);
  return `${h}j ${m % 60}m`;
}

function formatBytesCompact(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function formatRelativeTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
  if (diffSec < 45) return "Baru saja";
  const m = Math.floor(diffSec / 60);
  if (m < 60) return `${m} mnt lalu`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} jam lalu`;
  const days = Math.floor(h / 24);
  if (days < 30) return `${days} hari lalu`;
  return d.toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "numeric" });
}

function getBoardSpStats(boardObj) {
  const totalTasks = Number(boardObj?.task_count || 0);
  const cc = boardObj?.column_counts || {};
  const doneTasks = Number(boardObj?.done_count ?? cc.done ?? 0);
  const runningTasks = Number(boardObj?.running_count ?? cc.in_progress ?? 0);
  const spTotalRaw = boardObj?.story_points_total ?? boardObj?.total_sp;
  const spDoneRaw = boardObj?.story_points_done ?? boardObj?.done_sp;
  const hasSp = spTotalRaw !== undefined && spTotalRaw !== null && Number(spTotalRaw) > 0;
  const totalSp = hasSp ? Number(spTotalRaw) : 0;
  const doneSp = hasSp ? Number(spDoneRaw || 0) : 0;
  const pct = hasSp
    ? Math.min(100, Math.round((doneSp / Math.max(1, totalSp)) * 100))
    : totalTasks > 0
      ? Math.min(100, Math.round((doneTasks / totalTasks) * 100))
      : 0;
  return { totalTasks, doneTasks, runningTasks, hasSp, totalSp, doneSp, pct };
}

function getBoardLifecycle(b) {
  if (!b) return "active";
  if (b.lifecycle_state) return String(b.lifecycle_state);
  if (b.archived) return "archived";
  const { totalTasks, doneTasks } = getBoardSpStats(b);
  if (totalTasks > 0 && doneTasks >= totalTasks) return "completed";
  return "active";
}

function isBoardCompleted(b) {
  return getBoardLifecycle(b) === "completed";
}

function isBoardActive(b) {
  return getBoardLifecycle(b) === "active";
}

function getBoardActivityTs(b) {
  const raw = b?.last_activity_at || b?.updated_at || b?.created_at || "";
  const ms = raw ? new Date(raw).getTime() : 0;
  return Number.isNaN(ms) ? 0 : ms;
}

function renderSidebarProjectTree() {
  const allBoards = Array.isArray(state.boards) ? state.boards : [];
  const activeBoards = allBoards.filter(isBoardActive);
  const currentBoard =
    allBoards.find((b) => Number(b.id) === Number(state.activeBoardId)) ||
    activeBoards[0] ||
    allBoards[0] ||
    null;

  // Update clean compact "Board Aktif" card in the sidebar
  const projEl = $("#sidebar-active-project");
  const nameEl = $("#sidebar-active-name");
  const cntEl = $("#sidebar-active-count");
  if (currentBoard) {
    const pName = getProjectNameById(currentBoard.project_id);
    if (projEl) {
      projEl.textContent = pName || "Tanpa project";
    }
    if (nameEl) {
      nameEl.textContent = currentBoard.phase_label
        ? `${currentBoard.name} (${currentBoard.phase_label})`
        : currentBoard.name || `Board #${currentBoard.id}`;
    }
    const { totalTasks, doneTasks, runningTasks } = getBoardSpStats(currentBoard);
    if (cntEl) {
      cntEl.textContent =
        isBoardCompleted(currentBoard)
          ? `Selesai ${doneTasks}/${totalTasks}`
          : runningTasks > 0
            ? `${runningTasks} aktif / ${totalTasks} task`
            : `${totalTasks} task`;
    }
  } else {
    if (projEl) projEl.textContent = "Tanpa project";
    if (nameEl) nameEl.textContent = "Belum ada board";
    if (cntEl) cntEl.textContent = "0 task";
  }

  // Update nav badge for Project & Board tab with TRUE active board count
  const projBadge = $("#tab-projects-count");
  if (projBadge) {
    if (activeBoards.length > 0) {
      projBadge.textContent = String(activeBoards.length);
      projBadge.hidden = false;
    } else {
      projBadge.hidden = true;
    }
  }

  if (state.activeTab === "projects") {
    renderProjectsDirectory();
  }
}

function createProjectBoardCard(b) {
  const isCurrent = !state.activeProjectFilterId && Number(b.id) === Number(state.activeBoardId);
  const completed = isBoardCompleted(b);
  const card = document.createElement("article");
  card.className = `proj-board-card${isCurrent ? " is-active" : ""}${completed ? " is-completed" : ""}`;
  card.tabIndex = 0;
  card.addEventListener("contextmenu", (ev) => openBoardContextMenu(ev, b));
  const openThisBoard = () => {
    state.activeProjectFilterId = null;
    state.activeBoardId = Number(b.id);
    try { localStorage.setItem("relayswitcher_board_id", String(state.activeBoardId)); } catch { /* ignore */ }
    switchTab("tasks");
  };
  card.addEventListener("click", (ev) => {
    if (ev.target.closest("button, a")) return;
    openThisBoard();
  });
  card.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      if (ev.target !== card) return;
      ev.preventDefault();
      openThisBoard();
    }
  });

  const head = document.createElement("div");
  head.className = "proj-board-head";

  const title = document.createElement("h4");
  title.className = "proj-board-title";
  title.textContent = b.name || `Board #${b.id}`;

  const moreBtn = document.createElement("button");
  moreBtn.type = "button";
  moreBtn.className = "icon-mini-btn";
  moreBtn.setAttribute("aria-label", `Menu board ${b.name}`);
  moreBtn.title = "Aksi board (Pin, Edit, Arsip, Hapus)";
  moreBtn.textContent = "...";
  moreBtn.addEventListener("click", (ev) => openBoardContextMenu(ev, b));
  head.append(title, moreBtn);
  card.appendChild(head);

  const badges = document.createElement("div");
  badges.className = "proj-board-badges";
  if (b.phase_label) {
    const phaseChip = document.createElement("span");
    phaseChip.className = "chip";
    phaseChip.dataset.tone = "accent";
    phaseChip.textContent = b.phase_label;
    badges.appendChild(phaseChip);
  }
  if (completed) {
    const doneChip = document.createElement("span");
    doneChip.className = "chip";
    doneChip.dataset.tone = "ok";
    doneChip.textContent = "Selesai";
    badges.appendChild(doneChip);
  }
  if (b.pinned) {
    const pinChip = document.createElement("span");
    pinChip.className = "chip";
    pinChip.dataset.tone = "ok";
    pinChip.textContent = "Dipin";
    badges.appendChild(pinChip);
  }
  if (b.archived) {
    const archChip = document.createElement("span");
    archChip.className = "chip";
    archChip.textContent = "Arsip";
    badges.appendChild(archChip);
  }
  const { totalTasks, doneTasks, runningTasks, hasSp, totalSp, doneSp, pct } = getBoardSpStats(b);
  if (!completed && runningTasks > 0) {
    const runChip = document.createElement("span");
    runChip.className = "chip";
    runChip.dataset.tone = "warn";
    runChip.textContent = `${runningTasks} berjalan`;
    badges.appendChild(runChip);
  }
  if (badges.childElementCount > 0) card.appendChild(badges);

  if (b.goal) {
    const goal = document.createElement("p");
    goal.className = "proj-board-goal";
    goal.textContent = b.goal;
    goal.title = b.goal;
    card.appendChild(goal);
  }

  const progWrap = document.createElement("div");
  progWrap.className = "proj-board-progress";
  const track = document.createElement("div");
  track.className = "progress-track";
  const fill = document.createElement("div");
  fill.className = `progress-fill${completed ? " is-complete" : ""}`;
  fill.style.width = `${completed ? 100 : pct}%`;
  track.appendChild(fill);
  const stats = document.createElement("div");
  stats.className = "proj-board-stats";
  const leftStat = document.createElement("span");
  leftStat.textContent = hasSp ? `${doneSp}/${totalSp} SP` : `${doneTasks}/${totalTasks} selesai`;
  const rightStat = document.createElement("span");
  rightStat.textContent = `${totalTasks} task (${completed ? 100 : pct}%)`;
  stats.append(leftStat, rightStat);
  progWrap.append(track, stats);
  card.appendChild(progWrap);

  const foot = document.createElement("div");
  foot.className = "proj-board-foot";
  const relTs = formatRelativeTime(b.last_activity_at || b.updated_at || b.created_at);
  if (relTs) {
    const recEl = document.createElement("span");
    recEl.className = "proj-board-recency";
    recEl.textContent = completed ? `Tuntas ${relTs}` : `Diubah ${relTs}`;
    recEl.title = String(b.last_activity_at || b.updated_at || "");
    foot.appendChild(recEl);
  }

  if (b.archived) {
    const unarchBtn = document.createElement("button");
    unarchBtn.type = "button";
    unarchBtn.className = "link-btn link-muted";
    unarchBtn.textContent = "Pulihkan";
    unarchBtn.addEventListener("click", async () => {
      try {
        await apiFetch(`/api/boards/${b.id}`, {
          method: "PATCH",
          body: JSON.stringify({ archived: false }),
        });
        showToast(`Board "${b.name}" dipulihkan.`);
        await refreshState();
        await loadBoardsAndTasks(state.activeBoardId);
        renderProjectsDirectory();
      } catch (err) {
        showToast(err.message);
      }
    });
    foot.appendChild(unarchBtn);
  } else {
    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = isCurrent ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
    openBtn.textContent = isCurrent ? "Board Aktif" : "Buka";
    openBtn.addEventListener("click", openThisBoard);
    foot.appendChild(openBtn);
  }
  card.appendChild(foot);
  return card;
}

function renderProjectsDirectory() {
  const host = $("#projects-directory");
  if (!host) return;

  const allBoards = Array.isArray(state.boards) ? state.boards : [];
  const projects = Array.isArray(state.projects) ? state.projects : [];
  const activeBoards = allBoards.filter(isBoardActive);
  const completedBoards = allBoards.filter(isBoardCompleted);
  const pinnedBoards = allBoards.filter((b) => !b.archived && Boolean(b.pinned));
  const archivedBoards = allBoards.filter((b) => Boolean(b.archived));
  const totalTasks = allBoards.filter((b) => !b.archived).reduce((s, b) => s + Number(b.task_count || 0), 0);
  const boardInProgressSum = allBoards
    .filter((b) => !b.archived)
    .reduce((s, b) => s + Number(b?.column_counts?.in_progress ?? b?.running_count ?? 0), 0);
  const totalRunning = Math.max(boardInProgressSum, Number(state.data?.tasks?.in_progress || 0));

  const isProjCompleted = (p) => {
    if (p.lifecycle_state) return p.lifecycle_state === "completed";
    const pBoards = allBoards.filter((b) => Number(b.project_id) === Number(p.id) && !b.archived);
    return pBoards.length > 0 && pBoards.every(isBoardCompleted);
  };
  const activeProjectsCount = projects.filter((p) => !isProjCompleted(p)).length;

  if ($("#proj-metric-projects")) $("#proj-metric-projects").textContent = String(activeProjectsCount);
  if ($("#proj-metric-projects-sub")) $("#proj-metric-projects-sub").textContent = `${projects.length} total project`;
  if ($("#proj-metric-boards")) $("#proj-metric-boards").textContent = String(activeBoards.length);
  if ($("#proj-metric-pinned")) $("#proj-metric-pinned").textContent = `${pinnedBoards.length} dipin | ${completedBoards.length} selesai`;
  if ($("#proj-metric-running")) $("#proj-metric-running").textContent = String(totalRunning);
  if ($("#proj-metric-tasks")) $("#proj-metric-tasks").textContent = `${totalTasks} total task`;
  if ($("#proj-metric-completed")) $("#proj-metric-completed").textContent = String(completedBoards.length);
  if ($("#proj-metric-archived-sub")) $("#proj-metric-archived-sub").textContent = `${archivedBoards.length} arsip`;

  const q = (state.projectsSearch || "").trim().toLowerCase();
  const f = state.projectsFilter || "active";

  const boardMatchesFilter = (b) => {
    const lc = getBoardLifecycle(b);
    if (f === "active" && lc !== "active") return false;
    if (f === "completed" && lc !== "completed") return false;
    if (f === "pinned" && (b.archived || !b.pinned)) return false;
    if (f === "archived" && !b.archived) return false;
    if (!q) return true;
    const pName = getProjectNameById(b.project_id);
    const hay = `${b.name || ""} ${b.phase_label || ""} ${b.goal || ""} ${pName}`.toLowerCase();
    return hay.includes(q);
  };

  const sortBoardsRecency = (list) =>
    list.slice().sort((a, b) => {
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
      const diff = getBoardActivityTs(b) - getBoardActivityTs(a);
      if (diff !== 0) return diff;
      return Number(b.id) - Number(a.id);
    });

  host.innerHTML = "";
  const groups = [];
  for (const p of projects) {
    const pAllUnarch = allBoards.filter((b) => Number(b.project_id) === Number(p.id) && !b.archived);
    const pActive = sortBoardsRecency(pAllUnarch.filter(isBoardActive));
    const pDone = sortBoardsRecency(pAllUnarch.filter(isBoardCompleted));
    const pBoards = sortBoardsRecency(allBoards.filter((b) => Number(b.project_id) === Number(p.id) && boardMatchesFilter(b)));
    const projMatches = !q || `${p.name || ""} ${p.description || ""}`.toLowerCase().includes(q);
    if (pBoards.length || (f === "all" && projMatches)) {
      const latestTs = Math.max(
        p.last_activity_at ? new Date(p.last_activity_at).getTime() : 0,
        ...pAllUnarch.map(getBoardActivityTs)
      );
      groups.push({
        project: p,
        name: p.name,
        desc: p.description || "",
        boards: pBoards,
        activeBoards: pActive,
        doneBoards: pDone,
        allUnarchCount: pAllUnarch.length,
        isCompleted: isProjCompleted(p),
        latestTs: Number.isNaN(latestTs) ? 0 : latestTs,
      });
    }
  }
  const ungrouped = sortBoardsRecency(
    allBoards.filter(
      (b) => (b.project_id === null || b.project_id === undefined || b.project_id === "") && boardMatchesFilter(b)
    )
  );
  if (ungrouped.length) {
    groups.push({
      project: null,
      name: "Tanpa Project",
      desc: "Board yang belum dikelompokkan ke project.",
      boards: ungrouped,
      activeBoards: ungrouped.filter(isBoardActive),
      doneBoards: ungrouped.filter(isBoardCompleted),
      allUnarchCount: ungrouped.length,
      isCompleted: ungrouped.length > 0 && ungrouped.every(isBoardCompleted),
      latestTs: Math.max(0, ...ungrouped.map(getBoardActivityTs)),
    });
  }

  // Active projects first, then most recently updated
  groups.sort((a, b) => {
    if (a.isCompleted !== b.isCompleted) return a.isCompleted ? 1 : -1;
    return b.latestTs - a.latestTs;
  });

  if (!groups.length) {
    const empty = document.createElement("div");
    empty.className = "card empty-state";
    empty.innerHTML =
      '<h3 class="empty-title">Tidak ada Project atau Board yang cocok</h3>' +
      '<p class="empty-desc">Coba ubah filter status, bersihkan pencarian, atau buat Project dan Board baru.</p>';
    host.appendChild(empty);
    return;
  }

  for (const g of groups) {
    const sec = document.createElement("section");
    sec.className = "proj-section-card";
    if (g.project) {
      sec.addEventListener("contextmenu", (ev) => openProjectContextMenu(ev, g.project));
    }

    const head = document.createElement("div");
    head.className = "proj-section-head";
    const info = document.createElement("div");
    info.className = "proj-section-info";

    const titleRow = document.createElement("div");
    titleRow.className = "proj-section-title-row";
    const h3 = document.createElement("h3");
    h3.className = "proj-section-title";
    h3.textContent = g.name;
    titleRow.appendChild(h3);

    if (g.isCompleted) {
      const doneChip = document.createElement("span");
      doneChip.className = "chip";
      doneChip.dataset.tone = "ok";
      doneChip.textContent = "Selesai";
      titleRow.appendChild(doneChip);
    }

    const countChip = document.createElement("span");
    countChip.className = "chip";
    countChip.textContent = `${g.boards.length} board`;
    titleRow.appendChild(countChip);

    if (g.project && g.allUnarchCount > 0) {
      const sumChip = document.createElement("span");
      sumChip.className = "chip";
      sumChip.textContent = `${g.doneBoards.length}/${g.allUnarchCount} selesai`;
      titleRow.appendChild(sumChip);
    }

    const pRun = g.boards.reduce((s, b) => s + getBoardSpStats(b).runningTasks, 0);
    if (pRun > 0) {
      const rChip = document.createElement("span");
      rChip.className = "chip";
      rChip.dataset.tone = "warn";
      rChip.textContent = `${pRun} task berjalan`;
      titleRow.appendChild(rChip);
    }

    if (g.latestTs > 0) {
      const recChip = document.createElement("span");
      recChip.className = "proj-board-recency";
      recChip.textContent = formatRelativeTime(new Date(g.latestTs).toISOString());
      titleRow.appendChild(recChip);
    }
    info.appendChild(titleRow);

    if (g.desc) {
      const desc = document.createElement("p");
      desc.className = "proj-section-desc";
      desc.textContent = g.desc;
      info.appendChild(desc);
    }

    const actions = document.createElement("div");
    actions.className = "proj-section-actions";
    if (g.project) {
      const viewAllBtn = document.createElement("button");
      viewAllBtn.type = "button";
      viewAllBtn.className = "btn btn-secondary btn-sm";
      viewAllBtn.textContent = "Lihat Task";
      viewAllBtn.addEventListener("click", () => {
        state.activeProjectFilterId = Number(g.project.id);
        switchTab("tasks");
      });

      const addBoardBtn = document.createElement("button");
      addBoardBtn.type = "button";
      addBoardBtn.className = "btn btn-secondary btn-sm";
      addBoardBtn.textContent = "+ Board";
      addBoardBtn.addEventListener("click", () => {
        state.activeProjectFilterId = null;
        switchTab("tasks");
        populateProjectSelects();
        toggleInlineForm("#form-new-board", "#btn-toggle-new-board", true);
        if ($("#new-board-project")) $("#new-board-project").value = String(g.project.id);
        if ($("#new-board-new-project-wrap")) $("#new-board-new-project-wrap").hidden = true;
      });

      const menuBtn = document.createElement("button");
      menuBtn.type = "button";
      menuBtn.className = "icon-mini-btn";
      menuBtn.setAttribute("aria-label", `Menu project ${g.name}`);
      menuBtn.title = "Ubah nama atau hapus project";
      menuBtn.textContent = "...";
      menuBtn.addEventListener("click", (ev) => openProjectContextMenu(ev, g.project));

      actions.append(viewAllBtn, addBoardBtn, menuBtn);
    }

    head.append(info, actions);
    sec.appendChild(head);

    if (g.boards.length) {
      const projKey = g.project ? `p-${g.project.id}` : "p-none";
      const showDoneSplit = f === "all" && g.doneBoards.length > 0 && g.activeBoards.length > 0;
      const doneExpanded = state.expandedCompletedProjects.has(projKey);
      const visibleBoards = showDoneSplit && !doneExpanded ? g.boards.filter((b) => !isBoardCompleted(b)) : g.boards;

      const grid = document.createElement("div");
      grid.className = "proj-boards-grid";
      for (const b of visibleBoards) {
        grid.appendChild(createProjectBoardCard(b));
      }
      sec.appendChild(grid);

      if (showDoneSplit) {
        const toggleDoneBtn = document.createElement("button");
        toggleDoneBtn.type = "button";
        toggleDoneBtn.className = "proj-completed-toggle";
        toggleDoneBtn.textContent = doneExpanded
          ? `Sembunyikan ${g.doneBoards.length} board selesai`
          : `Tampilkan ${g.doneBoards.length} board selesai`;
        toggleDoneBtn.addEventListener("click", () => {
          if (state.expandedCompletedProjects.has(projKey)) state.expandedCompletedProjects.delete(projKey);
          else state.expandedCompletedProjects.add(projKey);
          renderProjectsDirectory();
        });
        sec.appendChild(toggleDoneBtn);
      }
    } else {
      const emptyB = document.createElement("div");
      emptyB.className = "proj-board-empty";
      emptyB.textContent = "Belum ada board pada filter ini.";
      sec.appendChild(emptyB);
    }

    host.appendChild(sec);
  }
}

/* ---------------- OpenCode Live Sessions & Tunnel Diagnostics ---------------- */

function formatContextWindow(tokens) {
  const n = Number(tokens) || 0;
  if (n <= 0) return "";
  if (n >= 1000000) {
    const m = n / 1000000;
    return `${Number.isInteger(m) ? m : m.toFixed(1)}M ctx`;
  }
  if (n >= 1000) {
    return `${Math.round(n / 1000)}k ctx`;
  }
  return `${n} ctx`;
}

function formatGeminiTierLabel(tier) {
  const map = {
    free: "Free",
    ai_pro: "AI Pro",
    ai_ultra: "AI Ultra",
    workspace: "Workspace",
    custom: "Custom",
  };
  return map[String(tier || "").toLowerCase()] || String(tier || "Custom");
}

function toDatetimeLocalValue(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function getGeminiCountdownInfo(q) {
  if (!q || !q.reset_at) return { label: "Reset belum dijadwalkan", elapsed: false, seconds: null };
  const targetMs = new Date(q.reset_at).getTime();
  if (Number.isNaN(targetMs)) return { label: "Format reset tidak valid", elapsed: false, seconds: null };
  const sec = Math.floor((targetMs - Date.now()) / 1000);
  if (sec <= 0) return { label: "Waktunya reset", elapsed: true, seconds: 0 };
  return { label: `Reset dalam ${formatElapsedSeconds(sec)}`, elapsed: false, seconds: sec };
}

function getAgyGeminiBucket(cap) {
  const groups = Array.isArray(cap?.quota?.groups) ? cap.quota.groups : [];
  const found =
    groups.find((g) => /gemini/i.test(`${g.name || ""} ${g.id || ""} ${g.label || ""}`)) ||
    groups[0] ||
    null;
  return found;
}

function formatGeminiWindowReset(iso, fallbackLabel, mode) {
  if (!iso) return fallbackLabel || "Reset belum dijadwalkan";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return fallbackLabel || "Format reset tidak valid";
  const diffSec = Math.floor((d.getTime() - Date.now()) / 1000);
  if (diffSec <= 0) return "Waktunya reset";
  const pad = (x) => String(x).padStart(2, "0");
  const hm = `${pad(d.getHours())}.${pad(d.getMinutes())}`;
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (mode === "current" || sameDay) {
    return `Direset pukul ${hm} (${formatElapsedSeconds(diffSec)})`;
  }
  const dayMonth = d.toLocaleDateString("id-ID", { day: "numeric", month: "short" });
  return `Direset pada ${dayMonth} pukul ${hm} (${formatElapsedSeconds(diffSec)})`;
}

function renderGeminiQuota(qView, cap) {
  const q = qView || state.geminiQuota || null;
  const srcRaw = String(q?.source || "manual").toLowerCase();
  const is429 = Boolean(q?.rate_limit_active) || srcRaw === "event_429";
  const sourceLabel = q?.source_label || (is429
    ? "Limit tercatat (429)"
    : srcRaw === "agy_shared"
      ? "Referensi AGY"
      : "Manual / Estimasi");
  const sourceTone = is429 ? "err" : "warn";

  // 2-window % digunakan (backward-compatible fallback from legacy remaining_pct)
  const legacyUsed =
    typeof q?.remaining_pct === "number" && Number.isFinite(q.remaining_pct)
      ? Math.max(0, Math.min(100, Math.round(100 - q.remaining_pct)))
      : 0;
  const curUsed =
    typeof q?.current_used_pct === "number" && Number.isFinite(q.current_used_pct)
      ? Math.max(0, Math.min(100, Math.round(q.current_used_pct)))
      : 0;
  const wkUsed =
    typeof q?.weekly_used_pct === "number" && Number.isFinite(q.weekly_used_pct)
      ? Math.max(0, Math.min(100, Math.round(q.weekly_used_pct)))
      : legacyUsed;
  const curResetIso = q?.current_reset_at || null;
  const wkResetIso = q?.weekly_reset_at || q?.reset_at || null;
  const curResetLabel = formatGeminiWindowReset(curResetIso, q?.current_reset_label, "current");
  const wkResetLabel = formatGeminiWindowReset(wkResetIso, q?.weekly_reset_label || q?.reset_label, "weekly");
  const tierLabel = q?.plan_tier_label || formatGeminiTierLabel(q?.plan_tier || "ai_pro");
  const toneForUsed = (u) => (u >= 90 ? "err" : u >= 75 ? "warn" : "");

  // Compact sidebar indicator
  const sideChip = $("#sidebar-gemini-chip");
  const sideLine = $("#sidebar-gemini-line");
  if (sideChip) {
    sideChip.textContent = is429 ? "429" : "Manual";
    sideChip.dataset.tone = sourceTone;
  }
  if (sideLine) {
    sideLine.textContent = `Saat ini ${curUsed}% | Mgg ${wkUsed}%`;
  }

  // Full settings card
  const srcChip = $("#gem-quota-source-chip");
  if (srcChip) {
    srcChip.textContent = sourceLabel;
    srcChip.dataset.tone = sourceTone;
  }
  const tierChip = $("#gem-quota-tier-chip");
  if (tierChip) tierChip.textContent = tierLabel;

  const curPctEl = $("#gem-current-pct-text");
  if (curPctEl) curPctEl.textContent = `${curUsed}% digunakan`;
  const curBarEl = $("#gem-current-bar");
  if (curBarEl) {
    curBarEl.style.width = `${curUsed}%`;
    const t = toneForUsed(curUsed);
    if (t) curBarEl.dataset.tone = t;
    else delete curBarEl.dataset.tone;
  }
  const curResetEl = $("#gem-current-reset-text");
  if (curResetEl) curResetEl.textContent = curResetLabel;

  const wkPctEl = $("#gem-weekly-pct-text");
  if (wkPctEl) wkPctEl.textContent = `${wkUsed}% digunakan`;
  const wkBarEl = $("#gem-weekly-bar");
  if (wkBarEl) {
    wkBarEl.style.width = `${wkUsed}%`;
    const t = toneForUsed(wkUsed);
    if (t) wkBarEl.dataset.tone = t;
    else delete wkBarEl.dataset.tone;
  }
  const wkResetEl = $("#gem-weekly-reset-text");
  if (wkResetEl) wkResetEl.textContent = wkResetLabel;

  const metaEl = $("#gem-quota-meta-line");
  if (metaEl) {
    const parts = [];
    if (q?.note) parts.push(`Catatan: ${q.note}`);
    if (q?.updated_at) parts.push(`Diperbarui: ${formatResetTime(q.updated_at)}`);
    if (!parts.length) parts.push(q?.honesty_note || "Tanpa cookie scraping atau akses endpoint privat.");
    metaEl.textContent = parts.join(" | ");
  }

  // Hydrate form inputs only when user is not editing them
  const form = $("#form-gemini-quota");
  const isEditing = Boolean(form && form.contains(document.activeElement));
  if (!isEditing && q) {
    if ($("#gem-input-tier") && q.plan_tier) $("#gem-input-tier").value = q.plan_tier;
    if ($("#gem-input-current-pct")) $("#gem-input-current-pct").value = String(curUsed);
    if ($("#gem-input-current-reset")) $("#gem-input-current-reset").value = toDatetimeLocalValue(curResetIso);
    if ($("#gem-input-weekly-pct")) $("#gem-input-weekly-pct").value = String(wkUsed);
    if ($("#gem-input-weekly-reset")) $("#gem-input-weekly-reset").value = toDatetimeLocalValue(wkResetIso);
    if ($("#gem-input-note")) $("#gem-input-note").value = q.note || "";
  }

  // Side-by-side read-only AGY Gemini Models CLI bucket reference (prefer backend agy_gemini_reference from #53)
  const agyRef = q?.agy_gemini_reference || null;
  const agyBucket = getAgyGeminiBucket(cap || state.agyCapabilities);
  const agyChip = $("#gem-agy-ref-chip");
  const agyPct = $("#gem-agy-ref-pct");
  const agyReset = $("#gem-agy-ref-reset");
  const agyBar = $("#gem-agy-ref-bar");
  if (agyRef && agyRef.buckets) {
    const w = agyRef.buckets.weekly || null;
    const h5 = agyRef.buckets["5h"] || null;
    const primaryB = h5 || w;
    const pVal =
      typeof primaryB?.remaining_pct === "number"
        ? Math.round(primaryB.remaining_pct)
        : typeof primaryB?.pct === "number"
          ? Math.round(primaryB.pct)
          : null;
    const wVal =
      typeof w?.remaining_pct === "number"
        ? Math.round(w.remaining_pct)
        : typeof w?.pct === "number"
          ? Math.round(w.pct)
          : null;
    if (agyChip) {
      agyChip.textContent = agyRef.source_label || (agyRef.is_live ? "CLI Live" : "Cache");
      agyChip.dataset.tone = agyRef.is_live ? "ok" : "warn";
    }
    if (agyPct) {
      agyPct.textContent =
        h5 && w && pVal !== null && wVal !== null
          ? `5j: ${pVal}% | Mgg: ${wVal}%`
          : pVal !== null
            ? `${pVal}%`
            : "-";
    }
    if (agyReset) {
      const rAt = primaryB?.reset_at || w?.reset_at;
      agyReset.textContent = rAt
        ? `Reset ${formatResetTime(rAt)}`
        : agyRef.group_name || "Gemini Models";
    }
    if (agyBar) agyBar.style.width = `${pVal !== null ? Math.max(0, Math.min(100, pVal)) : 0}%`;
  } else if (agyBucket) {
    const bPct = typeof agyBucket.remaining_pct === "number"
      ? Math.round(agyBucket.remaining_pct)
      : typeof agyBucket.pct === "number"
        ? Math.round(agyBucket.pct)
        : null;
    if (agyChip) {
      agyChip.textContent = cap?.quota?.source === "live" ? "CLI Live" : "Cache";
      agyChip.dataset.tone = cap?.quota?.source === "live" ? "ok" : "warn";
    }
    if (agyPct) agyPct.textContent = bPct !== null ? `${bPct}%` : "-";
    if (agyReset) {
      agyReset.textContent = agyBucket.reset_at
        ? `Reset ${formatResetTime(agyBucket.reset_at)}`
        : agyBucket.name || "Lihat kartu Kuota & Model AGY";
    }
    if (agyBar) agyBar.style.width = `${bPct !== null ? Math.max(0, Math.min(100, bPct)) : 0}%`;
  } else {
    if (agyChip) {
      agyChip.textContent = "Tidak tersedia";
      agyChip.dataset.tone = "";
    }
    if (agyPct) agyPct.textContent = "-";
    if (agyReset) agyReset.textContent = "Segarkan Kuota AGY di atas";
    if (agyBar) agyBar.style.width = "0%";
  }
}

function renderAppUpdateStatus(u) {
  const chip = $("#update-status-chip");
  const badge = $("#tab-settings-update-badge");
  const curEl = $("#update-current-ver");
  const latEl = $("#update-latest-ver");
  const srcEl = $("#update-source-text");
  const dlLink = $("#link-update-download");
  const notesEl = $("#update-notes-excerpt");
  if (!u) return;

  const curVer = u.current_version ? `v${String(u.current_version).replace(/^v/, "")}` : "v1.2.0";
  const latVer = u.latest_version ? `v${String(u.latest_version).replace(/^v/, "")}` : "-";
  if (curEl) curEl.textContent = curVer;
  if (latEl) latEl.textContent = latVer;

  if (u.update_available) {
    if (chip) {
      chip.textContent = "Pembaruan tersedia";
      chip.dataset.tone = "warn";
    }
    if (badge) badge.hidden = false;
    if (srcEl) srcEl.textContent = `Tersedia di GitHub (${u.source || "github"})`;
    const href = u.installer_url || u.release_url || "";
    if (dlLink && href) {
      dlLink.href = href;
      dlLink.textContent = u.installer_name ? "Unduh Installer (.exe)" : "Buka Rilis GitHub";
      dlLink.hidden = false;
    }
  } else if (!u.checked_at && !u.update_available && !u.latest_version) {
    if (chip) {
      chip.textContent = "Belum dicek";
      delete chip.dataset.tone;
    }
    if (badge) badge.hidden = true;
    if (srcEl) srcEl.textContent = u.error || "Klik Cek Pembaruan";
    if (dlLink) dlLink.hidden = true;
  } else if (u.ok === false || u.source === "offline") {
    if (chip) {
      chip.textContent = "Offline / Gagal";
      chip.dataset.tone = "err";
    }
    if (badge) badge.hidden = true;
    if (srcEl) srcEl.textContent = u.error || "Tidak dapat menghubungi GitHub";
    if (dlLink) dlLink.hidden = true;
  } else {
    if (chip) {
      chip.textContent = "Versi terbaru";
      chip.dataset.tone = "ok";
    }
    if (badge) badge.hidden = true;
    if (srcEl) srcEl.textContent = `Terbaru (${u.source || "github"})`;
    if (dlLink) dlLink.hidden = true;
  }

  if (notesEl) {
    if (u.notes_excerpt) {
      notesEl.textContent = u.notes_excerpt;
      notesEl.hidden = false;
    } else {
      notesEl.hidden = true;
    }
  }

  // Dismissible top banner (only when update_available and not dismissed for this version in session)
  const banner = $("#update-banner");
  const bannerText = $("#update-banner-text");
  const bannerDl = $("#update-banner-download");
  if (banner) {
    let dismissedVer = "";
    try {
      dismissedVer = sessionStorage.getItem("relayswitcher_dismissed_update") || "";
    } catch {
      dismissedVer = "";
    }
    const targetVer = String(u.latest_version || "").replace(/^v/, "");
    if (u.update_available && targetVer && dismissedVer !== targetVer) {
      state.latestUpdateVersion = targetVer;
      if (bannerText) {
        bannerText.textContent = `Pembaruan RelaySwitcher v${targetVer} tersedia (terpasang ${curVer}).`;
      }
      if (bannerDl) {
        const href = u.installer_url || u.release_url || "https://github.com/aldyardnsyh/RelaySwitcher/releases";
        bannerDl.href = href;
        bannerDl.textContent = u.installer_name ? "Unduh Installer" : "Buka Rilis";
      }
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }
}

async function checkAppUpdate(forceRefresh = false) {
  const btn = $("#btn-check-update");
  const chip = $("#update-status-chip");
  if (btn) btn.disabled = true;
  if (chip) {
    chip.textContent = "Memeriksa...";
    chip.dataset.tone = "warn";
  }
  try {
    const res = await apiFetch(`/api/update/check?refresh=${forceRefresh ? "1" : "0"}`);
    renderAppUpdateStatus(res);
    if (forceRefresh) {
      showToast(res?.update_available ? `Pembaruan ${res.latest_version} tersedia.` : "Aplikasi sudah versi terbaru.");
    }
  } catch (err) {
    renderAppUpdateStatus({ ok: false, source: "offline", error: err.message });
    if (forceRefresh) showToast(err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadGeminiQuota() {
  try {
    const res = await apiFetch("/api/gemini/quota");
    const q = res?.gemini_quota || res?.tracker || res?.quota || res || null;
    if (q) {
      state.geminiQuota = q;
      renderGeminiQuota(q, state.agyCapabilities);
    }
  } catch {
    renderGeminiQuota(state.geminiQuota, state.agyCapabilities);
  }
}

function renderOpenCodeFreeModels() {
  const host = $("#oc-free-models-list");
  const chip = $("#oc-free-source-chip");
  const summary = $("#oc-free-summary");
  const freeModels = Array.isArray(state.opencodeFreeModels) ? state.opencodeFreeModels : [];
  const cooldowns = state.opencodeCooldowns || {};

  if (chip) {
    chip.textContent = state.opencodeModelsSource
      ? `${state.opencodeModelsSource.toUpperCase()} | ${freeModels.length} gratis`
      : `${freeModels.length} gratis`;
    chip.dataset.tone = freeModels.length > 0 ? "ok" : "warn";
  }

  if (summary) {
    if (state.opencodeRecommendedPrimary || (state.opencodeFallbackFreeChain || []).length) {
      summary.hidden = false;
      const prim = escapeHtml(state.opencodeRecommendedPrimary || "-");
      const chain = (state.opencodeFallbackFreeChain || []).map((x) => escapeHtml(x)).join(" -> ");
      summary.innerHTML =
        `<strong>Utama:</strong> <span class="mono-inline">${prim}</span>` +
        (chain ? ` | <strong>Cadangan:</strong> <span class="mono-inline">${chain}</span>` : "");
    } else {
      summary.hidden = true;
    }
  }

  if (!host) return;
  if (!freeModels.length) {
    host.innerHTML = '<p class="log-empty">Belum ada model free-tier terdeteksi. Klik Sinkron Ulang untuk memindai ulang OpenCode CLI.</p>';
    return;
  }

  host.innerHTML = "";
  freeModels.forEach((m, idx) => {
    const id = typeof m === "string" ? m : m.id || m.name || "";
    const rank = Number(m.rank) || idx + 1;
    const isPrimary = rank === 1 || (state.opencodeRecommendedPrimary && id === state.opencodeRecommendedPrimary);
    const cdInfo = (typeof m === "object" && m.cooldown) || cooldowns[id] || null;
    const card = document.createElement("div");
    card.className = `oc-free-card${isPrimary ? " is-primary" : ""}`;

    const head = document.createElement("div");
    head.className = "oc-free-head";
    const rankBadge = document.createElement("span");
    rankBadge.className = `oc-rank-badge${isPrimary ? " is-primary" : ""}`;
    rankBadge.textContent = isPrimary ? `#${rank} Utama` : `#${rank}`;
    const stateChip = document.createElement("span");
    stateChip.className = "chip";
    if (cdInfo) {
      stateChip.dataset.tone = "warn";
      const rem = typeof cdInfo === "object" ? cdInfo.remaining_seconds : 0;
      stateChip.textContent = rem > 0 ? `Cooldown ${rem}s` : "Cooldown 429";
    } else {
      stateChip.dataset.tone = "ok";
      stateChip.textContent = "Siap";
    }
    head.append(rankBadge, stateChip);

    const nameEl = document.createElement("div");
    nameEl.className = "oc-model-name";
    nameEl.textContent = id;

    const pills = document.createElement("div");
    pills.className = "oc-free-pills";
    const benchStatus = String(m.benchmark_status || "").toLowerCase();
    if (benchStatus) {
      const bChip = document.createElement("span");
      bChip.className = "chip";
      if (benchStatus === "verified") {
        bChip.dataset.tone = "ok";
        bChip.textContent = "Terverifikasi";
      } else if (benchStatus === "partial") {
        bChip.dataset.tone = "warn";
        bChip.textContent = "Parsial";
      } else {
        bChip.textContent = "Belum terverifikasi / Stealth";
      }
      if (m.benchmark_source) bChip.title = `Sumber: ${m.benchmark_source}`;
      pills.appendChild(bChip);
    }
    if (typeof m.benchmark_score === "number") {
      const bsChip = document.createElement("span");
      bsChip.className = "chip";
      bsChip.dataset.tone = "accent";
      bsChip.textContent = `Bench ${Math.round(m.benchmark_score)}`;
      pills.appendChild(bsChip);
    }
    if (m.reasoning) {
      const rChip = document.createElement("span");
      rChip.className = "chip";
      rChip.textContent = "Reasoning";
      pills.appendChild(rChip);
    }
    if (m.thinking) {
      const tChip = document.createElement("span");
      tChip.className = "chip";
      tChip.textContent = "Thinking";
      pills.appendChild(tChip);
    }
    const ctxText = formatContextWindow(m.context_length);
    if (ctxText) {
      const cChip = document.createElement("span");
      cChip.className = "chip";
      cChip.textContent = ctxText;
      if (m.max_output) {
        cChip.title = `Max output: ${formatContextWindow(m.max_output).replace(" ctx", " tokens")}`;
      }
      pills.appendChild(cChip);
    }
    if (m.toolcall) {
      const tcChip = document.createElement("span");
      tcChip.className = "chip";
      tcChip.textContent = "Toolcall";
      pills.appendChild(tcChip);
    }
    if (typeof m.score === "number") {
      const sChip = document.createElement("span");
      sChip.className = "chip";
      sChip.textContent = `Skor ${Math.round(m.score)}`;
      pills.appendChild(sChip);
    }

    card.append(head, nameEl);
    if (pills.childElementCount > 0) card.appendChild(pills);
    if (m.benchmark_summary) {
      const benchEl = document.createElement("div");
      benchEl.className = "oc-bench-summary";
      benchEl.textContent = m.benchmark_summary;
      if (m.benchmark_source) benchEl.title = `Sumber: ${m.benchmark_source}`;
      card.appendChild(benchEl);
    }
    if (m.rank_reason) {
      const cleanReason = m.benchmark_summary
        ? String(m.rank_reason).replace(String(m.benchmark_summary), "").replace(/^[\s|;,:-]+|[\s|;,:-]+$/g, "").trim()
        : String(m.rank_reason).trim();
      if (cleanReason && cleanReason.toLowerCase() !== String(m.benchmark_summary || "").trim().toLowerCase()) {
        const reasonEl = document.createElement("div");
        reasonEl.className = "oc-free-reason";
        reasonEl.textContent = cleanReason;
        card.appendChild(reasonEl);
      }
    }
    host.appendChild(card);
  });
}

/* ---------------- Dependencies Readiness & Swarm Monitor (v5.1) ---------------- */

function renderDependenciesStatus(deps) {
  const d = deps || state.dependencies || null;
  if (!d) return;

  const cf = d.cloudflared || {};
  const agy = d.antigravity || {};
  const oc = d.opencode || {};
  const gem = d.gemini || {};

  const cfChip = $("#dep-cf-chip");
  const cfMeta = $("#dep-cf-meta");
  const cfBtn = $("#btn-dep-install-cf");
  if (cfChip) {
    if (cf.found) {
      const srcMap = { bundled: "Bundled", managed: "Terpasang", system: "Sistem" };
      cfChip.textContent = srcMap[cf.source] || "Siap";
      cfChip.dataset.tone = "ok";
    } else {
      cfChip.textContent = "Belum terpasang";
      cfChip.dataset.tone = "warn";
    }
  }
  if (cfMeta) {
    cfMeta.textContent = cf.found
      ? `${cf.version || "cloudflared"} (${cf.source || "lokal"})${cf.path ? ` - ${cf.path}` : ""}`
      : "Belum ditemukan. Klik Pasang Otomatis untuk mengunduh rilis resmi Cloudflare.";
  }
  if (cfBtn) cfBtn.hidden = Boolean(cf.found);

  const agyChip = $("#dep-agy-chip");
  const agyMeta = $("#dep-agy-meta");
  if (agyChip) {
    const ok = Boolean(agy.mcp_configured && agy.hook_installed);
    agyChip.textContent = ok ? "Siap" : agy.cli_found || agy.installed ? "Parsial" : "Belum siap";
    agyChip.dataset.tone = ok ? "ok" : agy.cli_found || agy.installed ? "warn" : "";
  }
  if (agyMeta) {
    agyMeta.textContent = `CLI: ${agy.cli_found ? "Ada" : "Tidak"} | MCP: ${agy.mcp_configured ? "Ya" : "Belum"} | Hook: ${agy.hook_installed ? "Ya" : "Belum"} | Skill: ${agy.skill_installed ? "Ya" : "Belum"}`;
  }

  const ocChip = $("#dep-oc-chip");
  const ocMeta = $("#dep-oc-meta");
  const ocBtn = $("#btn-dep-config-oc");
  if (ocChip) {
    if (oc.cli_found && oc.mcp_configured) {
      ocChip.textContent = "Siap + MCP";
      ocChip.dataset.tone = "ok";
    } else if (oc.cli_found) {
      ocChip.textContent = "Perlu hubungkan";
      ocChip.dataset.tone = "warn";
    } else {
      ocChip.textContent = "CLI belum ada";
      delete ocChip.dataset.tone;
    }
  }
  if (ocMeta) {
    ocMeta.textContent = oc.cli_found
      ? `MCP gemini-agy-hub: ${oc.mcp_configured ? "Terhubung" : "Belum terhubung"}${oc.config_path ? ` (${oc.config_path})` : ""}`
      : "OpenCode CLI tidak terdeteksi di PATH.";
  }
  if (ocBtn) ocBtn.hidden = !(oc.cli_found && !oc.mcp_configured);

  const gemChip = $("#dep-gem-chip");
  const gemMeta = $("#dep-gem-meta");
  if (gemChip) {
    gemChip.textContent = gem.needs_manual_paste === false ? "Siap" : "Manual";
    gemChip.dataset.tone = gem.needs_manual_paste === false ? "ok" : "warn";
  }
  if (gemMeta && gem.hint) gemMeta.textContent = gem.hint;

  const sumChip = $("#deps-summary-chip");
  if (sumChip) {
    const readyCount = [Boolean(cf.found), Boolean(agy.mcp_configured), Boolean(oc.cli_found && oc.mcp_configured)].filter(Boolean).length;
    sumChip.textContent = `${readyCount}/3 otomatis siap`;
    sumChip.dataset.tone = readyCount === 3 ? "ok" : readyCount > 0 ? "warn" : "";
  }
}

async function loadDependenciesStatus(forceRefresh = false) {
  try {
    const res = await apiFetch(`/api/deps/status?refresh=${forceRefresh ? "1" : "0"}`);
    const d = res?.dependencies || res || null;
    if (d) {
      state.dependencies = d;
      renderDependenciesStatus(d);
    }
  } catch {
    /* keep existing state gracefully */
  }
}

async function installCloudflaredOneClick() {
  const btn = $("#btn-dep-install-cf");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Mengunduh...";
  }
  try {
    const res = await apiFetch("/api/deps/install-cloudflared", { method: "POST" });
    if (res?.dependencies) {
      state.dependencies = res.dependencies;
      renderDependenciesStatus(res.dependencies);
    }
    if (res?.ok === false) {
      showToast(res.error || "Gagal memasang cloudflared.");
    } else {
      showToast("cloudflared resmi berhasil dipasang.");
    }
    await refreshState();
  } catch (err) {
    showToast(err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Pasang Otomatis (1-Klik)";
    }
  }
}

async function configureOpenCodeMcp() {
  const btn = $("#btn-dep-config-oc");
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch("/api/deps/configure-opencode", { method: "POST" });
    if (res?.dependencies) {
      state.dependencies = res.dependencies;
      renderDependenciesStatus(res.dependencies);
    }
    if (res?.ok === false) {
      showToast(res.error || "Gagal menghubungkan MCP OpenCode.");
    } else {
      showToast("MCP gemini-agy-hub berhasil dihubungkan ke OpenCode.");
    }
  } catch (err) {
    showToast(err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderSwarmRuns(runs) {
  const host = $("#swarm-runs-container");
  const chip = $("#swarm-active-chip");
  const list = Array.isArray(runs) ? runs : Array.isArray(state.swarmRuns) ? state.swarmRuns : [];
  const activeCount = list.filter((r) => {
    const st = String(r.status || "").toLowerCase();
    return st === "running" || st === "active" || st === "spawning";
  }).length;

  if (chip) {
    chip.textContent = `${activeCount} aktif`;
    chip.dataset.tone = activeCount > 0 ? "warn" : list.length ? "ok" : "";
  }
  if (!host) return;
  if (!list.length) {
    host.innerHTML = '<p class="log-empty">Belum ada eksekusi swarm aktif maupun riwayat terbaru.</p>';
    return;
  }

  host.innerHTML = "";
  for (const r of list) {
    const st = String(r.status || "unknown").toLowerCase();
    const isRunning = st === "running" || st === "active" || st === "spawning";
    const card = document.createElement("div");
    card.className = "swarm-run-card";

    const head = document.createElement("div");
    head.className = "swarm-run-head";
    const info = document.createElement("div");
    info.className = "swarm-run-info";
    const title = document.createElement("h3");
    title.className = "swarm-run-title";
    title.textContent = r.goal || `Swarm ${r.swarm_id || ""}`;
    const meta = document.createElement("div");
    meta.className = "swarm-run-meta";
    const workers = Array.isArray(r.workers) ? r.workers : [];
    meta.textContent = `ID: ${r.swarm_id || "-"} | Oleh: ${r.created_by || "-"} | Worker: ${workers.length} | Board #${r.board_id || "-"}`;
    info.append(title, meta);

    const actions = document.createElement("div");
    actions.className = "action-row";
    const stChip = document.createElement("span");
    stChip.className = "chip";
    stChip.textContent = r.status || "-";
    stChip.dataset.tone =
      isRunning || st === "needs_review" || st === "awaiting_gemini" || st === "partial_failure"
        ? "warn"
        : st === "completed" || st === "done"
          ? "ok"
          : st === "stopped" || st === "cancelled"
            ? ""
            : "err";
    actions.appendChild(stChip);

    if (isRunning && r.swarm_id) {
      const stopBtn = document.createElement("button");
      stopBtn.type = "button";
      stopBtn.className = "btn btn-secondary btn-sm";
      stopBtn.textContent = "Hentikan Swarm";
      stopBtn.addEventListener("click", () => stopSwarmRun(r.swarm_id));
      actions.appendChild(stopBtn);
    }

    head.append(info, actions);
    card.appendChild(head);

    if (workers.length) {
      const grid = document.createElement("div");
      grid.className = "swarm-workers-grid";
      for (const w of workers) {
        const wCard = document.createElement("div");
        wCard.className = "swarm-worker-card";

        const wHead = document.createElement("div");
        wHead.className = "swarm-worker-head";
        const roleChip = document.createElement("span");
        roleChip.className = "chip";
        roleChip.dataset.tone = "accent";
        roleChip.textContent = w.role || "worker";
        const wSt = String(w.status || "pending").toLowerCase();
        const wStChip = document.createElement("span");
        wStChip.className = "chip";
        wStChip.textContent = w.status || "pending";
        wStChip.dataset.tone =
          wSt === "running" || wSt === "revising" || wSt === "queued" || wSt === "pending_gemini"
            ? "warn"
            : wSt === "done" || wSt === "completed" || wSt === "approved" || wSt === "needs_review" || wSt === "dispatched_agy"
              ? "ok"
              : wSt === "failed" || wSt === "rate_limited" || wSt === "needs_revision"
                ? "err"
                : "";
        wHead.append(roleChip, wStChip);

        const wTitle = document.createElement("div");
        wTitle.className = "swarm-worker-title";
        wTitle.textContent = w.task_id ? `#${w.task_id} ${w.title || ""}` : w.title || "-";

        const wMeta = document.createElement("div");
        wMeta.className = "oc-session-sub";
        wMeta.textContent = `${w.executor || "auto"}${w.model ? ` / ${w.model}` : ""}`;

        wCard.append(wHead, wTitle, wMeta);

        const owns = Array.isArray(w.owns_files) ? w.owns_files : [];
        if (owns.length) {
          const filesEl = document.createElement("div");
          filesEl.className = "swarm-worker-files";
          filesEl.textContent = owns.join(", ");
          filesEl.title = owns.join("\n");
          wCard.appendChild(filesEl);
        }
        grid.appendChild(wCard);
      }
      card.appendChild(grid);
    }
    host.appendChild(card);
  }
}

async function loadSwarmRuns() {
  try {
    const res = await apiFetch("/api/swarm/runs?limit=20");
    const runs = Array.isArray(res?.runs) ? res.runs : Array.isArray(res?.swarms) ? res.swarms : Array.isArray(res) ? res : [];
    state.swarmRuns = runs;
    renderSwarmRuns(runs);
  } catch {
    renderSwarmRuns(state.swarmRuns);
  }
}

async function stopSwarmRun(swarmId) {
  try {
    await apiFetch(`/api/swarm/stop/${encodeURIComponent(swarmId)}`, { method: "POST" });
    showToast(`Permintaan berhenti dikirim ke swarm ${swarmId}.`);
    await loadSwarmRuns();
  } catch (err) {
    showToast(err.message);
  }
}

async function loadOpenCodeOverview(forceRefreshModels = false) {
  const container = $("#oc-sessions-container");
  const subtitle = $("#oc-sessions-subtitle");
  state.opencodeApiError = "";
  try {
    const modelsUrl = forceRefreshModels ? "/api/opencode/models?refresh=1" : "/api/opencode/models?refresh=0";
    const [sRes, mRes] = await Promise.all([
      apiFetch("/api/opencode/sessions?limit=30").catch((err) => ({ __err: err.message })),
      apiFetch(modelsUrl).catch((err) => ({ __err: err.message })),
    ]);

    if (sRes && sRes.__err) {
      state.opencodeSessions = [];
      state.opencodeApiError = sRes.__err;
      if (subtitle) subtitle.textContent = `Endpoint sesi belum merespons (${sRes.__err}).`;
    } else {
      const rawSessions = Array.isArray(sRes?.sessions)
        ? sRes.sessions
        : Array.isArray(sRes?.items)
          ? sRes.items
          : Array.isArray(sRes)
            ? sRes
            : [];
      state.opencodeSessions = rawSessions;
      if (subtitle) {
        subtitle.textContent = "Memantau PID, agen, model, durasi, kode keluar, serta status rate limit secara read-only.";
      }
    }

    if (mRes && !mRes.__err) {
      const rawModels = Array.isArray(mRes?.models)
        ? mRes.models
        : Array.isArray(mRes?.items)
          ? mRes.items
          : Array.isArray(mRes)
            ? mRes
            : [];
      state.opencodeModels = rawModels;
      state.opencodeFreeModels = Array.isArray(mRes?.free_models) ? mRes.free_models : [];
      state.opencodeRecommendedPrimary = String(mRes?.recommended_primary_free || "");
      state.opencodeFallbackFreeChain = Array.isArray(mRes?.fallback_free_chain)
        ? mRes.fallback_free_chain
        : [];
      state.opencodeModelsSource = String(mRes?.source || "");
      state.opencodeCooldowns = mRes?.cooldowns && typeof mRes.cooldowns === "object" ? mRes.cooldowns : {};
    } else {
      state.opencodeModels = [];
      state.opencodeFreeModels = [];
      state.opencodeRecommendedPrimary = "";
      state.opencodeFallbackFreeChain = [];
      state.opencodeModelsSource = "";
      state.opencodeCooldowns = {};
    }
    if (sRes && !sRes.__err && sRes.cooldowns && typeof sRes.cooldowns === "object" && !Object.keys(state.opencodeCooldowns).length) {
      state.opencodeCooldowns = sRes.cooldowns;
    }
  } catch (err) {
    state.opencodeApiError = err.message;
    if (container) {
      container.innerHTML = `<p class="log-empty">Gagal memuat sesi OpenCode: ${escapeHtml(err.message)}</p>`;
    }
  }
  renderOpenCodeSessions();
  renderOpenCodeFreeModels();
  renderOpenCodeModels();
}

function renderOpenCodeSessions() {
  const container = $("#oc-sessions-container");
  const sessions = Array.isArray(state.opencodeSessions) ? state.opencodeSessions : [];
  const activeCount = sessions.filter((s) => String(s.status || "").toLowerCase() === "running").length;
  const doneCount = sessions.filter((s) => {
    const st = String(s.status || "").toLowerCase();
    return st === "completed" || st === "done" || st === "succeeded";
  }).length;
  const rateLimitCount = sessions.filter((s) => Boolean(s.rate_limited)).length;

  if ($("#oc-metric-active")) $("#oc-metric-active").textContent = String(activeCount);
  if ($("#oc-metric-total")) $("#oc-metric-total").textContent = String(sessions.length);
  if ($("#oc-metric-done")) $("#oc-metric-done").textContent = `${doneCount} selesai`;
  if ($("#oc-metric-ratelimit")) $("#oc-metric-ratelimit").textContent = String(rateLimitCount);
  const rlChip = $("#oc-chip-ratelimit");
  if (rlChip) {
    rlChip.textContent = rateLimitCount > 0 ? "Terdeteksi" : "Aman";
    rlChip.dataset.tone = rateLimitCount > 0 ? "warn" : "ok";
  }
  const activeChip = $("#oc-chip-active");
  if (activeChip) {
    activeChip.textContent = activeCount > 0 ? "Aktif" : "Siap";
    activeChip.dataset.tone = activeCount > 0 ? "warn" : "ok";
  }
  const ocBadge = $("#tab-opencode-count");
  if (ocBadge) {
    if (activeCount > 0) {
      ocBadge.textContent = String(activeCount);
      ocBadge.hidden = false;
    } else {
      ocBadge.hidden = true;
    }
  }

  if (!container) return;
  const filter = state.opencodeFilter || "all";
  const filtered = sessions.filter((s) => {
    const st = String(s.status || "").toLowerCase();
    if (filter === "running") return st === "running";
    if (filter === "rate_limited") return Boolean(s.rate_limited);
    if (filter === "finished") return st !== "running";
    return true;
  });

  if (!filtered.length) {
    container.innerHTML = "";
    const p = document.createElement("p");
    p.className = "log-empty";
    p.textContent = state.opencodeApiError
      ? "Sesi OpenCode belum tersedia di server aktif. Jalankan ulang setelah pembaruan backend."
      : sessions.length
        ? "Tidak ada sesi OpenCode pada filter ini."
        : "Belum ada sesi OpenCode aktif maupun riwayat terbaru.";
    container.appendChild(p);
    return;
  }

  const table = document.createElement("table");
  table.className = "oc-table";
  table.innerHTML =
    "<thead><tr>" +
    "<th>Task</th><th>Agen / Model</th><th>PID</th><th>Status</th><th>Durasi</th><th>Output</th><th>Aksi</th>" +
    "</tr></thead>";
  const tbody = document.createElement("tbody");

  for (const s of filtered) {
    const tr = document.createElement("tr");
    const st = String(s.status || "unknown").toLowerCase();
    const isRunning = st === "running";

    const tdTask = document.createElement("td");
    const titleDiv = document.createElement("div");
    titleDiv.className = "oc-session-title";
    titleDiv.textContent = s.title ? `#${s.task_id} ${s.title}` : `Task #${s.task_id}`;
    tdTask.appendChild(titleDiv);
    if (s.last_line) {
      const sub = document.createElement("div");
      sub.className = "oc-session-sub";
      sub.textContent = String(s.last_line).slice(0, 96);
      tdTask.appendChild(sub);
    }

    const tdModel = document.createElement("td");
    tdModel.innerHTML =
      `<div>${escapeHtml(s.agent || "-")}</div>` +
      `<div class="oc-session-sub">${escapeHtml(s.model || "default")}</div>`;

    const tdPid = document.createElement("td");
    tdPid.className = "mono-inline";
    tdPid.textContent = s.pid ? String(s.pid) : "-";

    const tdStatus = document.createElement("td");
    const statusChip = document.createElement("span");
    statusChip.className = "chip";
    const statusLabels = {
      running: "Running",
      completed: "Selesai",
      done: "Selesai",
      failed: "Gagal",
      timeout: "Timeout",
      stopped: "Dihentikan",
      rate_limited: "Rate Limit",
      unknown: "Tidak Diketahui",
    };
    statusChip.textContent = s.timed_out ? "Timeout" : statusLabels[st] || s.status || "-";
    statusChip.dataset.tone =
      isRunning
        ? "warn"
        : st === "completed" || st === "done" || s.exit_code === 0
          ? "ok"
          : st === "stopped"
            ? "warn"
            : "err";
    tdStatus.appendChild(statusChip);
    if (s.rate_limited) {
      const rl = document.createElement("span");
      rl.className = "chip";
      rl.dataset.tone = "err";
      rl.style.marginLeft = "4px";
      rl.textContent = s.retry_after_seconds ? `429 (${s.retry_after_seconds}s)` : "429 Limit";
      tdStatus.appendChild(rl);
    }

    const tdElapsed = document.createElement("td");
    tdElapsed.className = "mono-inline";
    tdElapsed.textContent = formatElapsedSeconds(s.elapsed_seconds);

    const tdOut = document.createElement("td");
    tdOut.className = "mono-inline";
    const exitPart = s.exit_code !== null && s.exit_code !== undefined ? `exit ${s.exit_code}` : "live";
    tdOut.textContent = `${exitPart} / ${formatBytesCompact(s.bytes_written)}`;

    const tdAct = document.createElement("td");
    const actWrap = document.createElement("div");
    actWrap.className = "oc-actions-cell";

    const logBtn = document.createElement("button");
    logBtn.type = "button";
    logBtn.className = "btn btn-secondary btn-sm";
    logBtn.textContent = "Log";
    logBtn.addEventListener("click", () => openOpenCodeLog(s.task_id));
    actWrap.appendChild(logBtn);

    if (isRunning) {
      const stopBtn = document.createElement("button");
      stopBtn.type = "button";
      stopBtn.className = "btn btn-secondary btn-sm";
      stopBtn.textContent = "Hentikan";
      stopBtn.addEventListener("click", () => stopOpenCodeSession(s.task_id));
      actWrap.appendChild(stopBtn);
    }

    tdAct.appendChild(actWrap);
    tr.append(tdTask, tdModel, tdPid, tdStatus, tdElapsed, tdOut, tdAct);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  container.innerHTML = "";
  container.appendChild(table);
}

function renderOpenCodeModels() {
  const host = $("#oc-models-list");
  const models = Array.isArray(state.opencodeModels) ? state.opencodeModels : [];
  const cooldowns = state.opencodeCooldowns || {};
  const cdCount = Object.keys(cooldowns).length;

  if ($("#oc-metric-models")) $("#oc-metric-models").textContent = String(models.length);
  if ($("#oc-metric-cooldown")) $("#oc-metric-cooldown").textContent = `${cdCount} cooldown`;
  if (!host) return;

  if (!models.length) {
    host.innerHTML = '<p class="log-empty">Belum ada katalog model OpenCode yang tersedia.</p>';
    return;
  }

  host.innerHTML = "";
  for (const m of models) {
    const id = typeof m === "string" ? m : m.id || m.name || m.model || "";
    const provider = typeof m === "object" && m.provider ? String(m.provider) : "";
    const cdInfo = (typeof m === "object" && (m.cooldown || m.cooldown_until)) || cooldowns[id] || null;
    const item = document.createElement("div");
    item.className = "oc-model-item";
    const nameEl = document.createElement("div");
    nameEl.className = "oc-model-name";
    nameEl.textContent = id;
    if (provider) {
      const provEl = document.createElement("div");
      provEl.className = "oc-session-sub";
      provEl.textContent = provider;
      item.append(nameEl, provEl);
    } else {
      item.appendChild(nameEl);
    }
    const badge = document.createElement("span");
    badge.className = "chip";
    if (cdInfo) {
      badge.dataset.tone = "warn";
      const rem = typeof cdInfo === "object" ? cdInfo.remaining_seconds : 0;
      badge.textContent = rem > 0 ? `Cooldown ${rem}s` : "Cooldown 429";
    } else {
      badge.dataset.tone = "ok";
      badge.textContent = "Siap";
    }
    item.appendChild(badge);
    host.appendChild(item);
  }
}

async function openOpenCodeLog(taskId) {
  state.opencodeLogTaskId = taskId;
  const card = $("#oc-log-card");
  const lbl = $("#oc-log-task-label");
  const pre = $("#opencode-log-pre");
  const meta = $("#oc-log-meta");
  if (card) card.hidden = false;
  if (lbl) lbl.textContent = `#${taskId}`;
  if (pre) pre.textContent = "Memuat log...";

  try {
    const res = await apiFetch(`/api/opencode/sessions/${encodeURIComponent(taskId)}/log`);
    const text =
      typeof res === "string"
        ? res
        : res?.text !== undefined
          ? res.text
          : Array.isArray(res?.lines)
            ? res.lines.join("\n")
            : res?.content || res?.log || res?.tail || "";
    state.opencodeLogText = text || "(Log kosong)";
    if (pre) pre.textContent = state.opencodeLogText;
    if (meta) {
      const rl = res?.rate_limit;
      const isRl = Boolean(res?.rate_limited || (rl && rl.rate_limited));
      const rateTag = isRl ? ` | Rate limit${rl?.retry_after_seconds ? ` (${rl.retry_after_seconds}s)` : ""}` : "";
      const truncTag = res?.truncated ? " | Sebagian (dipotong)" : "";
      const sizeTag = res?.bytes_total ? ` | ${formatBytesCompact(res.bytes_total)}` : "";
      meta.textContent = `Tail read-only (rahasia disensor otomatis)${sizeTag}${truncTag}${rateTag}.`;
    }
  } catch (err) {
    state.opencodeLogText = "";
    if (pre) pre.textContent = `Gagal membaca log sesi: ${err.message}`;
  }
}

async function stopOpenCodeSession(taskId) {
  try {
    await apiFetch(`/api/opencode/sessions/${encodeURIComponent(taskId)}/stop`, { method: "POST" });
    showToast(`Permintaan berhenti dikirim ke sesi OpenCode #${taskId}.`);
    await loadOpenCodeOverview();
  } catch (err) {
    showToast(err.message);
  }
}

async function runTunnelDiagnose() {
  const btn = $("#btn-diagnose-tunnel");
  const chip = $("#diag-status-chip");
  const box = $("#tunnel-diag-result");
  if (btn) btn.disabled = true;
  if (chip) {
    chip.textContent = "Memeriksa...";
    chip.dataset.tone = "warn";
  }
  if (box) {
    box.hidden = false;
    box.innerHTML = '<p class="log-empty">Menjalankan diagnostik cloudflared, DNS, dan listener lokal...</p>';
  }
  try {
    const res = await apiFetch("/api/tunnel/diagnose", { method: "POST" });
    const d = res?.diagnostics || res || {};
    state.tunnelDiag = d;
    renderTunnelDiagnostics(d, null);
  } catch (err) {
    renderTunnelDiagnostics(null, err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderTunnelDiagnostics(d, errMsg) {
  const chip = $("#diag-status-chip");
  const box = $("#tunnel-diag-result");
  if (!box) return;
  box.hidden = false;
  if (errMsg) {
    if (chip) {
      chip.textContent = "Gagal";
      chip.dataset.tone = "err";
    }
    box.innerHTML = `<div class="diag-fix-box"><strong>Diagnostik belum tersedia:</strong> ${escapeHtml(errMsg)}</div>`;
    return;
  }
  const binaryFound = d.binary_found ?? Boolean(d.binary_path);
  const version = d.version || d.cloudflared_version || "-";
  const dnsReady = d.dns_ready ?? d.dns_ok ?? d.dns_check?.ok;
  const dnsStatus = d.dns_status || (dnsReady === true ? "ready" : dnsReady === false ? "pending" : "idle");
  const zombies = Array.isArray(d.zombie_pids) ? d.zombie_pids : d.stale_pids || [];
  const errCat = d.last_error_category || d.error_category || "none";
  const protoText = d.protocol
    ? `${String(d.protocol).toUpperCase()} / edge-ip ${d.edge_ip_version || "auto"}`
    : "-";
  const listenerText =
    d.port_listening === true
      ? `Port ${d.port || ""} listening`
      : d.port_listening === false
        ? `Port ${d.port || ""} tidak listening`
        : "N/A";
  const dnsChecks = d.dns_checks && typeof d.dns_checks === "object" ? Object.entries(d.dns_checks) : [];
  const dnsSummary = dnsChecks.length
    ? `${dnsChecks.filter(([, v]) => v && v.ok).length}/${dnsChecks.length} host OK`
    : "";
  const fix =
    d.recommended_action ||
    (Array.isArray(d.recommendations) ? d.recommendations.join(" | ") : d.recommendation) ||
    "Tidak ada masalah kritis terdeteksi.";

  const hasIssue =
    !binaryFound ||
    dnsReady === false ||
    d.port_listening === false ||
    zombies.length > 0 ||
    (errCat && errCat !== "none");
  if (chip) {
    chip.textContent = hasIssue ? "Perlu Perhatian" : "Sehat";
    chip.dataset.tone = hasIssue ? "warn" : "ok";
  }

  const cells = [
    {
      label: "Binary & Versi",
      val: binaryFound ? `${version}` : "Tidak ditemukan",
      tone: binaryFound ? "ok" : "err",
    },
    {
      label: "Protokol & Listener",
      val: `${protoText} | ${listenerText}`,
      tone: d.port_listening === false ? "err" : "ok",
    },
    {
      label: "Cek DNS",
      val: `${dnsStatus}${dnsSummary ? ` (${dnsSummary})` : ""}`,
      tone: dnsReady === true ? "ok" : dnsReady === false ? "warn" : "",
    },
    {
      label: "WARP / IPv6",
      val: `WARP: ${d.warp_dns_detected ? "Ya" : "Tidak"} | IPv6: ${d.ipv6_global_available ? "Ada" : "Tidak"}`,
      tone: d.warp_dns_detected ? "warn" : "",
    },
    {
      label: "Zombie PID",
      val: zombies.length ? zombies.join(", ") : "0 (bersih)",
      tone: zombies.length ? "warn" : "ok",
    },
    {
      label: "Kategori Error",
      val: String(errCat || "none"),
      tone: errCat && errCat !== "none" ? "err" : "ok",
    },
  ];
  const grid = document.createElement("div");
  grid.className = "diag-grid";
  for (const c of cells) {
    const el = document.createElement("div");
    el.className = "diag-cell";
    const lbl = document.createElement("span");
    lbl.className = "diag-label";
    lbl.textContent = c.label;
    const val = document.createElement("span");
    val.className = "diag-val";
    if (c.tone) val.dataset.tone = c.tone;
    val.textContent = c.val;
    el.append(lbl, val);
    grid.appendChild(el);
  }
  const fixBox = document.createElement("div");
  fixBox.className = "diag-fix-box";
  fixBox.innerHTML = `<strong>Rekomendasi:</strong> ${escapeHtml(fix)}`;
  box.innerHTML = "";
  box.append(grid, fixBox);
}

function renderSidebarQuota(cap, guard, data) {
  const chip = $("#sidebar-quota-chip");
  const bars = $("#sidebar-quota-bars");
  const execRow = $("#sidebar-active-exec");
  if (!chip || !bars) return;

  const src = cap?.source || "manual";
  if (src === "live") {
    chip.textContent = "Live";
    chip.dataset.tone = guard?.critical ? "err" : "ok";
  } else if (src === "stale") {
    chip.textContent = "Stale";
    chip.dataset.tone = "warn";
  } else {
    chip.textContent = "Manual";
    chip.dataset.tone = guard?.critical ? "warn" : "";
  }

  bars.innerHTML = "";
  const groups = Array.isArray(cap?.quota?.groups) ? cap.quota.groups : [];
  if (!groups.length) {
    const manualPct = Number(data?.app?.agy_quota_pct ?? 100);
    const thr = Number(data?.app?.agy_quota_threshold ?? 10);
    const row = document.createElement("div");
    row.className = "sq-bar-row";
    const lbl = document.createElement("span");
    lbl.textContent = "Manual";
    const trk = document.createElement("div");
    trk.className = "sq-bar-track";
    const fill = document.createElement("div");
    fill.className = "sq-bar-fill";
    fill.dataset.tone = manualPct < thr ? "err" : manualPct <= 25 ? "warn" : "ok";
    fill.style.width = `${Math.max(0, Math.min(100, manualPct))}%`;
    trk.appendChild(fill);
    const pct = document.createElement("span");
    pct.className = "sq-bar-pct";
    pct.textContent = `${Math.round(manualPct)}%`;
    row.append(lbl, trk, pct);
    bars.appendChild(row);
  } else {
    const thr = Number(cap?.threshold ?? 10);
    for (const g of groups.slice(0, 2)) {
      const gLbl = document.createElement("div");
      gLbl.className = "sq-group-label";
      gLbl.textContent = g.name || "AGY";
      bars.appendChild(gLbl);
      for (const b of g.buckets || []) {
        const row = document.createElement("div");
        row.className = "sq-bar-row";
        const lbl = document.createElement("span");
        lbl.textContent = b.window === "weekly" ? "Weekly" : "5-jam";
        const trk = document.createElement("div");
        trk.className = "sq-bar-track";
        const fill = document.createElement("div");
        fill.className = "sq-bar-fill";
        const pVal = Number(b.remaining_pct ?? 0);
        if (b.disabled) {
          fill.style.width = "0%";
        } else {
          fill.style.width = `${Math.max(0, Math.min(100, pVal))}%`;
          fill.dataset.tone = pVal < thr ? "err" : pVal <= 25 ? "warn" : "ok";
        }
        trk.appendChild(fill);
        const pct = document.createElement("span");
        pct.className = "sq-bar-pct";
        pct.textContent = b.disabled ? "Off" : `${Math.round(pVal)}%`;
        row.append(lbl, trk, pct);
        bars.appendChild(row);
      }
    }
  }

  if (execRow) {
    const runningTasks = Number(data?.tasks?.in_progress || 0);
    if (runningTasks > 0) {
      execRow.hidden = false;
      execRow.textContent = `${runningTasks} task berjalan`;
    } else {
      execRow.hidden = true;
    }
  }
}

function renderAgyCapabilitiesCard(cap, guard, data) {
  const chip = $("#cap-source-chip");
  const meta = $("#cap-meta-line");
  const banner = $("#cap-banner");
  const groupsEl = $("#cap-quota-groups");
  const countChip = $("#cap-models-count");
  const srcChip = $("#cap-models-source");
  const listEl = $("#cap-models-list");
  if (!chip || !groupsEl || !listEl) return;

  const src = cap?.source || "manual";
  const thr = Number(cap?.threshold ?? data?.app?.agy_quota_threshold ?? 10);
  if (src === "live") {
    chip.textContent = "Live";
    chip.dataset.tone = guard?.critical ? "err" : "ok";
  } else if (src === "stale") {
    chip.textContent = "Stale";
    chip.dataset.tone = "warn";
  } else {
    chip.textContent = "Manual";
    chip.dataset.tone = "";
  }

  if (meta) {
    const fetched = cap?.fetched_at ? `Diambil ${formatResetTime(cap.fetched_at)}` : "Belum ada snapshot live";
    meta.textContent = `${fetched} · Guard mengalihkan ke Gemini bila sisa bucket < ${thr}%.`;
  }

  if (banner) {
    if (cap?.error && src !== "live") {
      banner.hidden = false;
      banner.dataset.tone = "err";
      banner.textContent = String(cap.error);
    } else if (src === "stale") {
      banner.hidden = false;
      banner.dataset.tone = "warn";
      banner.textContent = "Data kuota belum diperbarui dalam batas waktu stale. Nilai terakhir tetap dipakai untuk guard; klik Segarkan untuk memperbarui.";
    } else if (src === "manual") {
      banner.hidden = false;
      banner.dataset.tone = "";
      banner.textContent = "Data live CLI AGY belum tersedia. Guard menggunakan nilai sisa kuota manual di kartu Eksekutor.";
    } else {
      banner.hidden = true;
    }
  }

  groupsEl.innerHTML = "";
  const groups = Array.isArray(cap?.quota?.groups) ? cap.quota.groups : [];
  if (!groups.length) {
    const empty = document.createElement("p");
    empty.className = "card-desc";
    empty.textContent = "Belum ada bucket kuota live dari agy CLI. Klik Segarkan untuk mengambil kuota weekly dan 5-jam.";
    groupsEl.appendChild(empty);
  } else {
    for (const g of groups) {
      const card = document.createElement("div");
      card.className = "cap-group-card";
      const h3 = document.createElement("h3");
      h3.className = "cap-group-title";
      h3.textContent = g.name || "Model Group";
      card.appendChild(h3);

      const tbl = document.createElement("table");
      tbl.className = "cap-bucket-table";
      tbl.innerHTML = "<thead><tr><th>Jendela</th><th>Sisa kuota</th><th>Reset</th><th>Status</th></tr></thead>";
      const tbody = document.createElement("tbody");
      for (const b of g.buckets || []) {
        const tr = document.createElement("tr");
        const pVal = Number(b.remaining_pct ?? 0);
        const winTd = document.createElement("td");
        winTd.textContent = b.window === "weekly" ? "Weekly" : "5-jam";

        const meterTd = document.createElement("td");
        if (b.disabled) {
          meterTd.textContent = "-";
        } else {
          const wrap = document.createElement("div");
          wrap.className = "cap-meter-cell";
          const trk = document.createElement("div");
          trk.className = "cap-meter-track";
          const fill = document.createElement("div");
          fill.className = "sq-bar-fill";
          fill.dataset.tone = pVal < thr ? "err" : pVal <= 25 ? "warn" : "ok";
          fill.style.width = `${Math.max(0, Math.min(100, pVal))}%`;
          trk.appendChild(fill);
          const pctSpan = document.createElement("span");
          pctSpan.className = "sq-bar-pct";
          pctSpan.textContent = `${Math.round(pVal)}%`;
          wrap.append(trk, pctSpan);
          meterTd.appendChild(wrap);
        }

        const resetTd = document.createElement("td");
        resetTd.textContent = b.disabled ? "-" : formatResetTime(b.reset_time);

        const stTd = document.createElement("td");
        const stChip = document.createElement("span");
        stChip.className = "chip";
        if (b.disabled) {
          stChip.textContent = "Nonaktif";
        } else if (pVal < thr) {
          stChip.textContent = "Kritis";
          stChip.dataset.tone = "err";
        } else if (pVal <= 25) {
          stChip.textContent = "Rendah";
          stChip.dataset.tone = "warn";
        } else {
          stChip.textContent = "Aktif";
          stChip.dataset.tone = "ok";
        }
        stTd.appendChild(stChip);
        tr.append(winTd, meterTd, resetTd, stTd);
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      card.appendChild(tbl);
      groupsEl.appendChild(card);
    }
  }

  const models = Array.isArray(cap?.models?.items) ? cap.models.items : [];
  const mSource = cap?.models?.source || "fallback";
  if (countChip) countChip.textContent = `${models.length} model`;
  if (srcChip) {
    srcChip.textContent = mSource === "live" ? "Live" : "Fallback";
    srcChip.dataset.tone = mSource === "live" ? "ok" : "warn";
  }

  const q = (state.modelSearchQuery || "").trim().toLowerCase();
  const filtered = q
    ? models.filter(
        (m) =>
          String(m.id || "").toLowerCase().includes(q) ||
          String(m.label || "").toLowerCase().includes(q) ||
          String(m.family || "").toLowerCase().includes(q)
      )
    : models;

  listEl.innerHTML = "";
  if (!filtered.length) {
    const empty = document.createElement("p");
    empty.className = "bp-empty";
    empty.style.margin = "14px";
    empty.textContent = q
      ? `Tidak ada model yang cocok dengan "${state.modelSearchQuery}".`
      : "Katalog model kosong. Sementara ini task memakai model default.";
    listEl.appendChild(empty);
    return;
  }

  for (const m of filtered) {
    const row = document.createElement("div");
    row.className = "cap-model-row";
    const idSpan = document.createElement("span");
    idSpan.className = "cap-model-id";
    idSpan.textContent = m.id;
    const metaBox = document.createElement("div");
    metaBox.className = "cap-model-meta";
    const prov = document.createElement("span");
    prov.className = "chip";
    prov.textContent = m.provider || "agy";
    metaBox.appendChild(prov);
    const tl = document.createElement("span");
    tl.className = "chip";
    if (m.thinking_level) {
      tl.dataset.tone = "accent";
      tl.textContent = `thinking: ${m.thinking_level}`;
    } else {
      tl.textContent = "tanpa thinking";
    }
    metaBox.appendChild(tl);
    row.append(idSpan, metaBox);
    listEl.appendChild(row);
  }
}

async function triggerAgyRefresh() {
  if (state.refreshingCap) return;
  state.refreshingCap = true;
  const btn = $("#btn-refresh-agy-cap");
  const lbl = $("#btn-refresh-agy-cap-label");
  const miniBtn = $("#btn-sidebar-quota-refresh");
  if (btn) btn.disabled = true;
  if (lbl) lbl.textContent = "Menyegarkan...";
  if (miniBtn) miniBtn.disabled = true;
  try {
    await apiFetch("/api/agy/refresh", { method: "POST", body: "{}" });
    showToast("Menyegarkan kuota dan katalog model AGY di latar belakang...");
    setTimeout(() => refreshState(), 2500);
    setTimeout(() => refreshState(), 8500);
  } catch (err) {
    showToast(err.message);
  } finally {
    state.refreshingCap = false;
    if (btn) btn.disabled = false;
    if (lbl) lbl.textContent = "Segarkan";
    if (miniBtn) miniBtn.disabled = false;
  }
}

function getRoleMeta(roleId) {
  const key = String(roleId || "").trim().toLowerCase();
  if (!key) return null;
  if (state.rolesById[key]) return state.rolesById[key];
  return { id: key, label: key, short_label: key, tone: "slate" };
}

const ROLE_CATEGORY_LABELS = {
  research: "Riset & Analisa",
  product: "Produk & Komunikasi",
  engineering: "Engineering & Infra",
  creative: "Kreatif & Media",
  dynamic: "Role Klaster Skill (Dinamis)",
};

const ROLE_CATEGORY_ORDER = ["research", "product", "engineering", "creative", "dynamic"];

function populateRoleSelects() {
  const fill = (selectEl, blankLabel) => {
    if (!selectEl) return;
    const prev = selectEl.value;
    selectEl.innerHTML = "";
    const opt0 = document.createElement("option");
    opt0.value = "";
    opt0.textContent = blankLabel;
    selectEl.appendChild(opt0);

    const grouped = new Map();
    for (const r of state.roles) {
      const cat = r.source === "skill-cluster" ? "dynamic" : (r.category || "engineering");
      if (!grouped.has(cat)) grouped.set(cat, []);
      grouped.get(cat).push(r);
    }

    const cats = [
      ...ROLE_CATEGORY_ORDER.filter((c) => grouped.has(c)),
      ...Array.from(grouped.keys()).filter((c) => !ROLE_CATEGORY_ORDER.includes(c)),
    ];

    for (const cat of cats) {
      const og = document.createElement("optgroup");
      og.label = ROLE_CATEGORY_LABELS[cat] || cat;
      for (const r of grouped.get(cat)) {
        const opt = document.createElement("option");
        opt.value = r.id;
        opt.textContent = r.label;
        og.appendChild(opt);
      }
      selectEl.appendChild(og);
    }

    if (prev && Array.from(selectEl.options).some((o) => o.value === prev)) {
      selectEl.value = prev;
    }
  };
  fill($("#filter-role"), "Semua Role");
  fill($("#new-task-agent"), "Otomatis / Umum");
  fill($("#inspector-role-select"), "Otomatis / Umum");
}

async function loadRoles() {
  try {
    const res = await apiFetch("/api/roles");
    state.roles = Array.isArray(res.roles) ? res.roles : [];
    state.rolesById = Object.fromEntries(state.roles.map((r) => [r.id, r]));
    populateRoleSelects();
  } catch {
    /* non-fatal fallback */
  }
}

function setWsStatus(mode, label) {
  const pill = $("#ws-status-pill");
  const text = $("#ws-status-label");
  if (!pill || !text) return;
  pill.dataset.state = mode;
  text.textContent = label;
}

function scheduleBoardRefresh() {
  if (state.wsRefreshTimer) clearTimeout(state.wsRefreshTimer);
  state.wsRefreshTimer = setTimeout(async () => {
    await refreshState();
    if (state.activeTab === "tasks") {
      await loadBoardsAndTasks(state.activeBoardId);
    } else if (state.activeTab === "projects") {
      try {
        const bRes = await apiFetch("/api/boards");
        if (Array.isArray(bRes?.boards)) state.boards = bRes.boards;
      } catch { /* ignore */ }
      renderSidebarProjectTree();
      renderProjectsDirectory();
    }
  }, 150);
}

function connectBoardWebSocket() {
  if (state.wsRetryTimer) {
    clearTimeout(state.wsRetryTimer);
    state.wsRetryTimer = null;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${window.location.host}/ws/board`;
  setWsStatus("connecting", "Sync");
  try {
    const ws = new WebSocket(url);
    state.ws = ws;
    ws.addEventListener("open", () => {
      state.wsBackoffMs = 2000;
      setWsStatus("live", "Live");
    });
    ws.addEventListener("message", (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg && msg.type === "board_changed") {
          scheduleBoardRefresh();
        } else if (msg && msg.type === "tunnel_status") {
          refreshState();
        } else if (msg && msg.type === "update_status" && msg.update_status) {
          renderAppUpdateStatus(msg.update_status);
        }
      } catch {
        /* ignore malformed ws message */
      }
    });
    ws.addEventListener("close", () => {
      state.ws = null;
      setWsStatus("offline", "Polling");
      const delay = Math.min(state.wsBackoffMs, 10000);
      state.wsBackoffMs = Math.min(delay * 1.5, 10000);
      state.wsRetryTimer = setTimeout(connectBoardWebSocket, delay);
    });
    ws.addEventListener("error", () => {
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    });
  } catch {
    setWsStatus("offline", "Polling");
  }
}

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function showToast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  if (state.toastTimer) clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 3200);
}

async function copyText(text, label) {
  if (!text) {
    showToast("Belum ada teks yang siap disalin.");
    return false;
  }
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  if (label) showToast(label);
  return true;
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const payload = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const errObj = payload.error;
    const msg =
      (errObj && typeof errObj === "object" ? errObj.message : errObj) ||
      payload.detail ||
      `Permintaan gagal (HTTP ${resp.status})`;
    throw new Error(String(msg));
  }
  return payload;
}

function escapeHtml(raw) {
  return String(raw || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatProtocol(raw) {
  const val = String(raw || "").trim().toLowerCase();
  if (!val) return "HTTP/2";
  if (val === "http2") return "HTTP/2";
  if (val === "quic") return "QUIC";
  if (val === "ssh-443") return "SSH 443";
  if (val === "ssh-22") return "SSH 22";
  if (val === "tailscale") return "Funnel 443";
  return val.toUpperCase();
}

function formatUptime(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
    return "";
  }
  const s = Math.floor(seconds);
  if (s < 60) return `${s} dtk`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} mnt`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  if (h < 24) return remM > 0 ? `${h}j ${remM}m` : `${h} jam`;
  const d = Math.floor(h / 24);
  const remH = h % 24;
  return remH > 0 ? `${d}h ${remH}j` : `${d} hari`;
}

function formatShortTime(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

function applyTheme(theme) {
  const safe = theme === "dark" ? "dark" : "light";
  const html = document.documentElement;
  const changed = html.getAttribute("data-theme") !== safe;
  if (changed) {
    html.classList.add("theme-switching");
  }
  html.setAttribute("data-theme", safe);
  if (changed) {
    void html.offsetHeight;
    html.classList.remove("theme-switching");
  }
  const btn = $("#btn-theme");
  btn.setAttribute("aria-pressed", String(safe === "dark"));
  btn.setAttribute("aria-label", safe === "dark" ? "Ganti ke mode terang" : "Ganti ke mode gelap");
  $("#theme-label").textContent = safe === "dark" ? "Mode Terang" : "Mode Gelap";
}

function deriveEffectiveTunnelState(tunnel) {
  if (!tunnel) return "stopped";
  if (tunnel.effective_state) return tunnel.effective_state;
  const raw = tunnel.state || "stopped";
  if (raw !== "connected") return raw;
  if (tunnel.dns_ready || tunnel.dns_status === "ready") return "connected";
  if (tunnel.dns_status === "nxdomain" || tunnel.dns_status === "error") return "dns_error";
  return "dns_pending";
}

function renderProbeTelemetry(probe, effTunnelState) {
  const valueEl = $("#metric-probe-value");
  const chipEl = $("#metric-probe-chip");
  const subEl = $("#metric-probe-sub");

  if (!probe || (!probe.local && !probe.remote)) {
    if (effTunnelState === "dns_pending") {
      valueEl.textContent = "Menunggu";
      chipEl.textContent = "DNS";
      chipEl.dataset.tone = "warn";
      subEl.textContent = "DNS tunnel sedang propagasi";
      subEl.title = subEl.textContent;
      subEl.dataset.tone = "warn";
      return;
    }
    if (effTunnelState === "dns_error") {
      valueEl.textContent = "DNS gagal";
      chipEl.textContent = "NXDOMAIN";
      chipEl.dataset.tone = "err";
      subEl.textContent = "Hostname belum ada di DNS";
      subEl.title = "Hostname Cloudflare belum teresolusi (NXDOMAIN). Klik Restart Tunnel.";
      subEl.dataset.tone = "err";
      return;
    }
    valueEl.textContent = "Belum diuji";
    chipEl.textContent = "Siap uji";
    chipEl.dataset.tone = "";
    subEl.textContent = "Klik Tes Koneksi di atas";
    subEl.title = subEl.textContent;
    subEl.dataset.tone = "";
    return;
  }

  const localOk = Boolean(probe.local?.ok);
  const remoteOk = Boolean(probe.remote?.ok);
  const testedAt = probe.tested_at ? formatShortTime(probe.tested_at) : "";

  if (localOk && remoteOk) {
    const ms = typeof probe.remote.latency_ms === "number" ? `${probe.remote.latency_ms} ms` : "OK";
    const tools = typeof probe.remote.tool_count === "number" ? `${probe.remote.tool_count} tool` : "OK";
    valueEl.textContent = ms;
    chipEl.textContent = tools;
    chipEl.dataset.tone = "ok";
    subEl.textContent = testedAt ? `Lokal & HTTPS OK (${testedAt})` : "Lokal & HTTPS OK";
    subEl.title = subEl.textContent;
    subEl.dataset.tone = "";
  } else if (localOk) {
    const localMs = typeof probe.local.latency_ms === "number" ? `${probe.local.latency_ms} ms` : "Lokal OK";
    const errText = probe.remote?.error || "Tunnel HTTPS belum merespons";
    const errCode = probe.remote?.error_code || "";
    const isNx = errCode === "dns_nxdomain";
    const isLocalCache = errCode === "dns_local_cache";
    valueEl.textContent = localMs;
    chipEl.textContent = isLocalCache ? "DNS global OK" : isNx ? "DNS NXDOMAIN" : "HTTPS gagal";
    chipEl.dataset.tone = isNx ? "err" : "warn";
    subEl.textContent = errText;
    subEl.title = errText;
    subEl.dataset.tone = isNx ? "err" : "warn";
  } else {
    const errText = probe.local?.error || "Server lokal tidak merespons";
    valueEl.textContent = "Gagal";
    chipEl.textContent = "Error";
    chipEl.dataset.tone = "err";
    subEl.textContent = errText;
    subEl.title = errText;
    subEl.dataset.tone = "err";
  }
}

function renderBridgeStatus(bridge) {
  const tagEl = $("#agy-bridge-tag");
  const descEl = $("#agy-bridge-desc");
  const btnEl = $("#btn-install-bridge");
  if (!tagEl || !descEl || !btnEl) return;

  const connected = Boolean(bridge?.connected);
  const hookInstalled = Boolean(bridge?.hook_installed);

  if (connected) {
    tagEl.textContent = "Auto-Dispatch Aktif";
    tagEl.dataset.tone = "ok";
    const addr = bridge.ls_address ? ` (${bridge.ls_address})` : "";
    descEl.textContent = `Terhubung ke Antigravity Desktop${addr}. Task dapat langsung membuka percakapan baru otomatis.`;
    btnEl.textContent = hookInstalled ? "Perbarui Hook Otomatis" : "Pasang Hook Otomatis";
  } else if (hookInstalled) {
    tagEl.textContent = "Hook Terpasang";
    tagEl.dataset.tone = "warn";
    descEl.textContent = "Hook SessionStart sudah terpasang. Mulai sesi baru di Antigravity Desktop agar bridge terhubung otomatis.";
    btnEl.textContent = "Perbarui Hook Otomatis";
  } else {
    tagEl.textContent = "Belum Aktif";
    tagEl.dataset.tone = "";
    descEl.textContent = "Pasang hook agar Relay dapat membuka percakapan baru otomatis di Antigravity Desktop saat task dijalankan.";
    btnEl.textContent = "Pasang Hook Otomatis";
  }
}

function renderState(data) {
  state.data = data;
  applyTheme(data.app.theme);

  const port = data.app.port;
  $("#sidebar-port").textContent = `:${port}`;
  $("#metric-port-value").textContent = `:${port}`;
  $("#arch-relay-port").textContent = `Lokal :${port}`;

  const uptimeText = formatUptime(data.app.uptime_seconds);
  const sidebarUptime = $("#sidebar-uptime");
  if (uptimeText) {
    sidebarUptime.textContent = uptimeText;
    sidebarUptime.hidden = false;
    $("#metric-uptime-sub").textContent = `Aktif ${uptimeText}`;
  } else {
    sidebarUptime.hidden = true;
    $("#metric-uptime-sub").textContent = "127.0.0.1";
  }

  // Sidebar live status (single truthful state accounting for DNS readiness)
  const rawTunnelState = data.tunnel.state;
  const tState = deriveEffectiveTunnelState(data.tunnel);
  const protocolLabel = formatProtocol(data.tunnel.protocol);
  const dot = $("#header-dot");
  dot.dataset.state = tState;

  const statusTextMap = {
    connected: "Terhubung (HTTPS)",
    dns_pending: "Propagasi DNS...",
    dns_error: "DNS belum siap",
    connecting: "Menghubungkan...",
    error: "Tunnel bermasalah",
    stopped: "Hanya lokal",
  };
  $("#header-status-label").textContent = statusTextMap[tState] || "Siap";

  // Telemetry Tile 1: Tunnel HTTPS
  const tunnelVal = $("#metric-tunnel-value");
  const protoChip = $("#metric-protocol-chip");
  const tunnelSub = $("#metric-tunnel-sub");
  const baseProviderLabel =
    data.tunnel.provider_label || (data.tunnel.named_mode ? "Named Tunnel" : "Cloudflare Quick");
  const modeLabel = data.tunnel.failover_active ? `${baseProviderLabel} · Failover` : baseProviderLabel;

  const provSelect = $("#select-tunnel-provider");
  if (provSelect) {
    if (document.activeElement !== provSelect) {
      provSelect.value = data.tunnel.provider || "auto";
    }
    provSelect.disabled = Boolean(data.tunnel.named_mode);
    provSelect.title = data.tunnel.named_mode
      ? "Named Tunnel aktif. Kosongkan di Pengaturan untuk memilih penyedia otomatis."
      : "Pilih penyedia tunnel HTTPS (Otomatis beralih ke Pinggy jika Cloudflare NXDOMAIN)";
  }

  if (tState === "connected") {
    tunnelVal.textContent = "Aktif";
    protoChip.textContent = protocolLabel;
    protoChip.dataset.tone = "ok";
    tunnelSub.textContent = modeLabel;
  } else if (tState === "dns_pending") {
    tunnelVal.textContent = "Propagasi DNS";
    protoChip.textContent = "Menunggu";
    protoChip.dataset.tone = "warn";
    tunnelSub.textContent =
      data.tunnel.active_provider === "cloudflare"
        ? "Antrean DNS · jangan restart"
        : `${modeLabel} · ${protocolLabel}`;
  } else if (tState === "dns_error") {
    tunnelVal.textContent = "DNS Gagal";
    protoChip.textContent = "NXDOMAIN";
    protoChip.dataset.tone = "err";
    tunnelSub.textContent = "Restart atau Named Tunnel";
  } else if (tState === "connecting") {
    tunnelVal.textContent = "Menghubungkan";
    protoChip.textContent = protocolLabel;
    protoChip.dataset.tone = "warn";
    tunnelSub.textContent = modeLabel;
  } else if (tState === "error") {
    tunnelVal.textContent = "Bermasalah";
    protoChip.textContent = "Error";
    protoChip.dataset.tone = "err";
    tunnelSub.textContent = modeLabel;
  } else {
    tunnelVal.textContent = "Nonaktif";
    protoChip.textContent = "Lokal";
    protoChip.dataset.tone = "";
    tunnelSub.textContent = "Tunnel dihentikan";
  }

  // Telemetry Tile 3: Antigravity MCP
  const agyInstalled = Boolean(data.antigravity.installed);
  const bridge = data.agy_bridge || null;
  const bridgeConnected = Boolean(bridge?.connected);
  $("#metric-agy-value").textContent = agyInstalled ? "Terpasang" : "Belum";
  const agyChip = $("#metric-agy-chip");
  agyChip.textContent = agyInstalled ? (bridgeConnected ? "Bridge OK" : "Siap") : "Perlu pasang";
  agyChip.dataset.tone = agyInstalled ? "ok" : "warn";

  // Telemetry Tile 4: Last Probe (sync null on tunnel restart/stop so stale errors vanish)
  state.localProbeResult = data.probe_last || null;
  renderProbeTelemetry(state.localProbeResult, tState);

  // Band 2: Visual Connection Architecture Strip
  $("#arch-node-gemini").dataset.state = tState;
  $("#arch-link-remote").dataset.state = tState;
  $("#arch-remote-label").textContent =
    tState === "stopped"
      ? "Tunnel nonaktif"
      : tState === "dns_pending"
        ? "Propagasi DNS"
        : tState === "dns_error"
          ? "DNS NXDOMAIN"
          : `HTTPS (${protocolLabel})`;

  const agyFlowState = agyInstalled ? "connected" : "connecting";
  $("#arch-link-local").dataset.state = agyFlowState;
  $("#arch-node-agy").dataset.state = agyFlowState;
  const localLabel = $("#arch-local-label");
  if (bridgeConnected) {
    localLabel.textContent = "MCP + Auto-Dispatch";
    $("#arch-agy-sub").textContent = "Auto-Dispatch aktif";
    $("#arch-node-agy").title = "Antigravity Desktop terhubung dengan Auto-Dispatch Bridge";
  } else {
    localLabel.textContent = "Local MCP";
    $("#arch-agy-sub").textContent = agyInstalled ? "MCP Tools aktif" : "Belum dipasang";
    $("#arch-node-agy").title = agyInstalled
      ? "MCP Tools aktif (pasang Hook Otomatis untuk Auto-Dispatch)"
      : "Belum dipasang ke Antigravity";
  }

  // Error banner (also surface clear notice for DNS NXDOMAIN & 1-click Tailscale activation)
  const errBanner = $("#tunnel-error-banner");
  const bannerTitle = $("#tunnel-banner-title");
  const actionBtn = $("#btn-tunnel-action-link");
  const rawActionUrl = String(data.tunnel.action_url || "").trim();
  const safeTailscaleUrl =
    rawActionUrl.startsWith("https://tailscale.com/") || rawActionUrl.startsWith("https://login.tailscale.com/")
      ? rawActionUrl
      : "";
  const needsAction = Boolean(data.tunnel.needs_action);
  const showActionBanner = Boolean(safeTailscaleUrl && (needsAction || tState === "connecting" || tState === "error"));

  if (actionBtn) {
    if (showActionBanner) {
      actionBtn.textContent = safeTailscaleUrl.includes("/download")
        ? "Download Tailscale"
        : "Aktifkan Funnel di Browser";
      actionBtn.hidden = false;
    } else {
      actionBtn.hidden = true;
    }
  }
  if (showActionBanner) {
    const isWarn = tState === "connecting" || needsAction;
    if (bannerTitle) {
      bannerTitle.textContent = isWarn
        ? "Perlu aktivasi 1-klik di Tailscale"
        : "Tunnel tidak aktif";
    }
    errBanner.dataset.tone = tState === "error" ? "err" : "warn";
    $("#tunnel-error-text").textContent =
      data.tunnel.error ||
      "Klik tombol di samping untuk mengaktifkan Funnel di browser (1x saja). Relay otomatis terhubung begitu Anda menyetujui.";
    errBanner.hidden = false;
  } else if (tState === "error" && data.tunnel.error) {
    if (bannerTitle) bannerTitle.textContent = "Tunnel tidak aktif";
    errBanner.dataset.tone = "err";
    $("#tunnel-error-text").textContent = data.tunnel.error;
    errBanner.hidden = false;
  } else if (tState === "dns_error") {
    if (bannerTitle) bannerTitle.textContent = "Tunnel tidak aktif";
    errBanner.dataset.tone = "err";
    $("#tunnel-error-text").textContent =
      data.tunnel.diagnostics?.recommended_action ||
      "Hostname Quick Tunnel belum terdaftar di DNS Cloudflare (NXDOMAIN). URL ini belum bisa diakses Gemini. Klik Restart Tunnel atau gunakan Named Tunnel.";
    errBanner.hidden = false;
  } else {
    errBanner.hidden = true;
    delete errBanner.dataset.tone;
  }

  // Band 3: Gemini focal panel
  const modeTag = $("#gemini-mode-tag");
  if (tState === "dns_pending") {
    modeTag.textContent = `${modeLabel} · Propagasi DNS`;
    modeTag.dataset.tone = "warn";
  } else if (tState === "dns_error") {
    modeTag.textContent = `${modeLabel} · DNS Belum Siap`;
    modeTag.dataset.tone = "err";
  } else {
    modeTag.textContent = modeLabel;
    modeTag.dataset.tone = tState === "connected" ? "ok" : tState === "error" ? "err" : "warn";
  }

  const fullUrl = data.endpoints.gemini_url_with_token;
  const skeleton = $("#gemini-url-skeleton");
  const urlBox = $("#gemini-url-box");
  const copyBtn = $("#btn-copy-gemini");
  const copyLbl = $("#btn-copy-gemini-label");
  const urlEl = $("#gemini-url-value");

  if (fullUrl) {
    skeleton.hidden = true;
    urlBox.hidden = false;
    urlEl.textContent = fullUrl;
    urlEl.title =
      tState === "dns_error"
        ? `${fullUrl} (DNS belum ada di Cloudflare / NXDOMAIN)`
        : tState === "dns_pending"
          ? `${fullUrl} (menunggu propagasi DNS)`
          : fullUrl;
    copyBtn.disabled = false;
    if (copyLbl) {
      copyLbl.textContent =
        tState === "dns_error"
          ? "Salin (DNS belum siap)"
          : tState === "dns_pending"
            ? "Salin (tunggu DNS)"
            : "Salin URL Gemini";
    }
  } else if (rawTunnelState === "connecting") {
    skeleton.hidden = false;
    urlBox.hidden = true;
    copyBtn.disabled = true;
    if (copyLbl) copyLbl.textContent = "Salin URL Gemini";
  } else {
    skeleton.hidden = true;
    urlBox.hidden = false;
    const msg =
      rawTunnelState === "error"
        ? "Tunnel gagal dimulai. Klik Restart Tunnel di kanan atas."
        : "Tunnel nonaktif. Mulai kembali di menu Log Koneksi atau klik Restart Tunnel.";
    urlEl.textContent = msg;
    urlEl.title = msg;
    copyBtn.disabled = true;
    if (copyLbl) copyLbl.textContent = "Salin URL Gemini";
  }

  $("#gemini-base-url").value = data.endpoints.gemini_base_url || "";
  $("#gemini-bearer-token").value = data.endpoints.bearer_token
    ? `Bearer ${data.endpoints.bearer_token}`
    : "";

  // Band 4: Antigravity panel
  $("#agy-url-value").textContent = data.endpoints.local_mcp_url;
  $("#agy-url-value").title = data.endpoints.local_mcp_url;
  const agyTag = $("#agy-install-tag");
  const installBtn = $("#btn-install-agy");
  const uninstallBtn = $("#btn-uninstall-agy");
  if (agyInstalled) {
    agyTag.textContent = "Terpasang";
    agyTag.dataset.tone = "ok";
    installBtn.textContent = "Perbarui Konfigurasi";
    uninstallBtn.hidden = false;
  } else {
    agyTag.textContent = "Belum terpasang";
    agyTag.dataset.tone = "warn";
    installBtn.textContent = "Pasang ke Antigravity";
    uninstallBtn.hidden = true;
  }

  // Auto-Dispatch Bridge row
  renderBridgeStatus(bridge);

  // Sidebar task count badge (non-done active tasks only)
  const activeCount =
    (data.tasks?.pending || 0) +
    (data.tasks?.in_progress || 0) +
    (data.tasks?.needs_review || 0) +
    (data.tasks?.changes_requested || 0);
  const badge = $("#tab-task-count");
  if (activeCount > 0) {
    badge.textContent = String(activeCount);
    badge.hidden = false;
  } else {
    badge.hidden = true;
  }

  // Sidebar skills count badge
  const skillsBadge = $("#tab-skills-count");
  const totalSkills = Number(data.skills_summary?.total_skills || 0);
  if (skillsBadge) {
    if (totalSkills > 0) {
      skillsBadge.textContent = String(totalSkills);
      skillsBadge.hidden = false;
    } else {
      skillsBadge.hidden = true;
    }
  }

  // Logs protocol badge
  const logProtoTag = $("#logs-protocol-tag");
  const logLabelMap = {
    connected: "Aktif",
    dns_pending: "Propagasi DNS",
    dns_error: "DNS NXDOMAIN",
    connecting: "Menghubungkan",
    error: "Error",
    stopped: "Nonaktif",
  };
  logProtoTag.textContent = `${protocolLabel} (${logLabelMap[tState] || tState})`;
  logProtoTag.dataset.tone = tState === "connected" ? "ok" : (tState === "error" || tState === "dns_error") ? "err" : "warn";

  // Settings: global executor, quota guard & model routing
  const execSel = $("#settings-executor");
  if (execSel && document.activeElement !== execSel) {
    execSel.value = data.app.default_executor || "auto";
  }
  const autoModelToggle = $("#toggle-auto-model");
  if (autoModelToggle) {
    autoModelToggle.checked = data.app.auto_model_routing !== false;
  }
  const thrIn = $("#input-agy-threshold");
  const quotaVal = typeof data.app.agy_quota_pct === "number" ? data.app.agy_quota_pct : 100;
  const thrVal = typeof data.app.agy_quota_threshold === "number" ? data.app.agy_quota_threshold : 10;
  if (thrIn && document.activeElement !== thrIn) thrIn.value = String(thrVal);
  const qChip = $("#quota-status-chip");
  const liveGuard = data.quota_guard_last || null;
  if (qChip) {
    const effPct = liveGuard && typeof liveGuard.quota_pct === "number" ? Math.round(liveGuard.quota_pct) : quotaVal;
    const effSrc = liveGuard?.source === "live" ? "Live" : (liveGuard?.source === "stale" ? "Stale" : "Manual");
    if (liveGuard ? liveGuard.critical : quotaVal < thrVal) {
      qChip.textContent = `Kritis (${effPct}% · ${effSrc}) -> Gemini`;
      qChip.dataset.tone = "warn";
    } else {
      qChip.textContent = `Kuota ${effPct}% · ${effSrc}`;
      qChip.dataset.tone = "ok";
    }
  }

  // Projects, AGY Capabilities & Sidebar widgets (v4.0)
  if (Array.isArray(data.projects_summary)) {
    state.projects = data.projects_summary;
    populateProjectSelects();
  }
  if (data.agy_capabilities) {
    state.agyCapabilities = data.agy_capabilities;
    populateModelSelects();
  }
  renderSidebarQuota(state.agyCapabilities, liveGuard, data);
  renderAgyCapabilitiesCard(state.agyCapabilities, liveGuard, data);
  renderSidebarProjectTree();

  const allowedWs = $("#input-allowed-workspaces");
  if (allowedWs && document.activeElement !== allowedWs) {
    const list = Array.isArray(data.app.allowed_workspaces) ? data.app.allowed_workspaces : [];
    allowedWs.value = list.join("\n");
  }
  const ocFallback = $("#input-opencode-fallback");
  if (ocFallback && document.activeElement !== ocFallback) {
    const fList = Array.isArray(data.app.opencode_fallback_models)
      ? data.app.opencode_fallback_models
      : [];
    ocFallback.value = fList.join(", ");
  }
  const ocAutoFallback = $("#toggle-opencode-auto-fallback");
  if (ocAutoFallback && document.activeElement !== ocAutoFallback) {
    ocAutoFallback.checked = data.app.opencode_auto_fallback_executor !== false;
  }
  const ocFreeOnly = $("#toggle-opencode-free-only");
  if (ocFreeOnly && document.activeElement !== ocFreeOnly) {
    ocFreeOnly.checked = data.app.opencode_free_only !== false;
  }
  if (data.gemini_quota) {
    state.geminiQuota = data.gemini_quota;
  }
  renderGeminiQuota(state.geminiQuota, state.agyCapabilities);
  if (data.update_status) {
    renderAppUpdateStatus(data.update_status);
  }
  if (data.dependencies) {
    state.dependencies = data.dependencies;
    renderDependenciesStatus(data.dependencies);
  }
  if (Array.isArray(data.swarms)) {
    state.swarmRuns = data.swarms;
    if (state.activeTab === "opencode") renderSwarmRuns(data.swarms);
  }
  if (data.app?.publisher && $("#app-publisher-text")) {
    $("#app-publisher-text").textContent = data.app.publisher;
  }
  if (data.app?.copyright && $("#app-copyright-text")) {
    $("#app-copyright-text").textContent = data.app.copyright;
  }

  // Settings & Logs
  $("#toggle-startup").checked = Boolean(data.app.startup_enabled);
  const cfChip = $("#settings-cloudflared-chip");
  if (data.tunnel.binary_found) {
    cfChip.textContent = "Tersedia";
    cfChip.dataset.tone = "ok";
    $("#cloudflared-path-text").textContent = data.tunnel.binary_path;
  } else {
    cfChip.textContent = "Tidak ditemukan";
    cfChip.dataset.tone = "err";
    $("#cloudflared-path-text").textContent =
      "Belum ditemukan (install: winget install Cloudflare.cloudflared)";
  }
  $("#data-dir-text").textContent = data.app.data_dir;

  const toggleTunnelBtn = $("#btn-toggle-tunnel");
  toggleTunnelBtn.textContent = tState === "stopped" ? "Mulai Tunnel" : "Hentikan Tunnel";

  const hostInput = $("#input-hostname");
  if (document.activeElement !== hostInput) {
    hostInput.value = data.tunnel.named_tunnel_hostname || "";
  }
  const tokenInput = $("#input-tunnel-token");
  if (document.activeElement !== tokenInput && data.tunnel.has_named_token && !tokenInput.value) {
    tokenInput.placeholder = "Token tersimpan (kosongkan jika tidak diubah)";
  }

  renderLogs(data.logs || []);
  renderCommLogs(data.comm_logs || []);
}

let activeLogTab = "mcp";

function renderCommLogs(items) {
  const box = $("#comm-log-box");
  if (!box) return;
  const rows = Array.isArray(items) ? items : [];
  const filtered = activeLogTab === "error"
    ? rows.filter((r) => r.status === "error" || r.status === "rejected")
    : rows;
  if (!filtered.length) {
    box.innerHTML = `<p class="log-empty">${activeLogTab === "error" ? "Belum ada error atau penolakan." : "Belum ada catatan komunikasi MCP."}</p>`;
    return;
  }
  box.innerHTML = "";
  for (const item of filtered) {
    const row = document.createElement("div");
    row.className = "log-line";
    row.dataset.level = item.status === "error" ? "error" : (item.status === "rejected" ? "warn" : "info");

    const t = document.createElement("span");
    t.className = "log-time";
    t.textContent = formatShortTime(item.created_at) || "";

    const badge = document.createElement("span");
    badge.className = "chip comm-src-chip";
    badge.dataset.tone = item.status === "error" ? "err" : (item.status === "rejected" ? "warn" : "accent");
    badge.textContent = `${String(item.source || "relay").toUpperCase()} · ${item.status === "rejected" ? "DITOLAK" : String(item.status || "ok").toUpperCase()}`;

    const msg = document.createElement("span");
    msg.className = "log-msg";
    const taskPart = item.task_id ? ` [Task #${item.task_id}]` : "";
    msg.textContent = `${item.action || ""}${taskPart}${item.detail ? " - " + item.detail : ""}`;

    row.append(t, badge, msg);
    box.appendChild(row);
  }
}

function updateLogTabView() {
  const commBox = $("#comm-log-box");
  const tunnelBox = $("#log-box");
  const showTunnel = activeLogTab === "tunnel";
  if (commBox) commBox.hidden = showTunnel;
  if (tunnelBox) tunnelBox.hidden = !showTunnel;
  $$(".log-tab-btn").forEach((b) => {
    const on = b.dataset.logTab === activeLogTab;
    b.classList.toggle("is-selected", on);
    b.setAttribute("aria-pressed", String(on));
  });
  renderCommLogs(state.data?.comm_logs || []);
}

function renderLogs(logs) {
  const box = $("#log-box");
  if (!logs.length) {
    box.innerHTML = '<p class="log-empty">Belum ada catatan log.</p>';
    return;
  }
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.innerHTML = "";
  for (const item of logs) {
    const row = document.createElement("div");
    row.className = "log-line";
    row.dataset.level = item.level || "info";

    const t = document.createElement("span");
    t.className = "log-time";
    t.textContent = item.time || "";

    const msg = document.createElement("span");
    msg.className = "log-msg";
    msg.textContent = item.message || "";

    row.append(t, msg);
    box.appendChild(row);
  }
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

async function refreshState() {
  try {
    const data = await apiFetch("/api/state");
    renderState(data);
  } catch {
    $("#header-dot").dataset.state = "error";
    $("#header-status-label").textContent = "Server tidak merespons";
  }
}

/* ---------------- Kanban & Boards ---------------- */

function normalizeColumnKey(task) {
  if (task.column_key && COLUMN_LABEL_MAP[task.column_key]) {
    return task.column_key;
  }
  if (task.column && COLUMN_LABEL_MAP[task.column]) {
    return task.column;
  }
  const map = {
    pending: "planned",
    in_progress: "in_progress",
    needs_review: "review",
    changes_requested: "in_progress",
    done: "done",
  };
  return map[task.status] || "planned";
}

function getFilteredTasks() {
  const prioRank = { critical: 0, high: 1, normal: 2, low: 3 };
  const list = state.tasks.filter((task) => {
    if (state.priorityFilter !== "all" && (task.priority || "normal") !== state.priorityFilter) {
      return false;
    }
    if (state.featureFilter && (task.feature_tag || "") !== state.featureFilter) {
      return false;
    }
    if (state.roleFilter && (task.assigned_agent || "") !== state.roleFilter) {
      return false;
    }
    if (state.searchFilter) {
      const q = state.searchFilter.toLowerCase();
      const hay = `#${task.id} ${task.ticket_key || ""} ${task.board_name || ""} ${task.board_phase || ""} ${task.title || ""} ${task.feature_tag || ""} ${task.assigned_agent || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  const mode = state.taskSort || "updated";
  return list.slice().sort((a, b) => {
    if (mode === "priority") {
      const pa = prioRank[(a.priority || "normal").toLowerCase()] ?? 9;
      const pb = prioRank[(b.priority || "normal").toLowerCase()] ?? 9;
      if (pa !== pb) return pa - pb;
    }
    if (mode === "id") return Number(b.id) - Number(a.id);
    const ta = a.updated_at ? new Date(a.updated_at).getTime() : 0;
    const tb = b.updated_at ? new Date(b.updated_at).getTime() : 0;
    if (tb !== ta) return tb - ta;
    return Number(b.id) - Number(a.id);
  });
}

async function loadBoardsAndTasks(preferBoardId = null) {
  const loadingEl = $("#tasks-loading");
  loadingEl.hidden = false;

  try {
    const bRes = await apiFetch("/api/boards");
    const boards = Array.isArray(bRes.boards) ? bRes.boards : [];
    state.boards = boards;
    if (bRes.default_board_id) state.defaultBoardId = Number(bRes.default_board_id);

    if (preferBoardId !== null && boards.some((b) => Number(b.id) === Number(preferBoardId))) {
      state.activeBoardId = Number(preferBoardId);
    } else if (boards.length && !boards.some((b) => Number(b.id) === Number(state.activeBoardId))) {
      const fallback = state.defaultBoardId || Number(boards.find(isBoardActive)?.id || boards[0].id);
      state.activeBoardId = Number(fallback);
    }
    try { localStorage.setItem("relayswitcher_board_id", String(state.activeBoardId)); } catch { /* ignore */ }

    state.activeBoard = boards.find((b) => Number(b.id) === Number(state.activeBoardId)) || boards[0] || null;
    renderBoardSelector();

    const qs = new URLSearchParams({ status: "all", limit: "200" });
    const scopeBanner = $("#project-scope-banner");
    const scopeText = $("#project-scope-text");
    if (state.activeProjectFilterId) {
      const pName = getProjectNameById(state.activeProjectFilterId);
      if (pName) {
        qs.set("project_id", String(state.activeProjectFilterId));
        if (scopeBanner) scopeBanner.hidden = false;
        if (scopeText) scopeText.textContent = `Project: ${pName} (menampilkan semua task lintas board)`;
      } else {
        state.activeProjectFilterId = null;
        if (scopeBanner) scopeBanner.hidden = true;
        if (state.activeBoard) qs.set("board_id", String(state.activeBoard.id));
      }
    } else {
      if (scopeBanner) scopeBanner.hidden = true;
      if (state.activeBoard) {
        qs.set("board_id", String(state.activeBoard.id));
      }
    }
    const tRes = await apiFetch(`/api/tasks?${qs.toString()}`);
    state.tasks = Array.isArray(tRes.tasks) ? tRes.tasks : [];

    loadingEl.hidden = true;
    renderFeatureOptions();
    renderGoalBar();
    renderRoleOwnershipStrip();
    renderBoardContent();

    if (state.inspectorTaskId !== null) {
      const stillThere = state.tasks.find((t) => Number(t.id) === Number(state.inspectorTaskId));
      if (stillThere) {
        await refreshInspectorTask(stillThere.id);
      }
    }
  } catch (err) {
    loadingEl.hidden = true;
    $("#kanban-view").hidden = true;
    $("#tasks-list").hidden = true;
    const emptyEl = $("#tasks-empty");
    emptyEl.hidden = false;
    $("#tasks-empty-title").textContent = "Gagal memuat Task Board";
    $("#tasks-empty-desc").textContent = err.message;
  }
}

function switchToBoard(boardId) {
  const nextId = Number(boardId) || state.defaultBoardId || 1;
  const wasScoped = Boolean(state.activeProjectFilterId);
  state.activeProjectFilterId = null;
  if (!wasScoped && Number(state.activeBoardId) === nextId) return;
  state.activeBoardId = nextId;
  try { localStorage.setItem("relayswitcher_board_id", String(nextId)); } catch { /* ignore */ }
  state.roleFilter = "";
  state.featureFilter = "";
  if ($("#filter-role")) $("#filter-role").value = "";
  if ($("#filter-feature")) $("#filter-feature").value = "";
  loadBoardsAndTasks(state.activeBoardId);
}

function getOrderedBoards(boards) {
  const active = boards.filter(isBoardActive);
  const completed = boards.filter(isBoardCompleted);
  const archived = boards.filter((b) => Boolean(b.archived));
  return {
    active,
    completed,
    pinned: boards.filter((b) => !b.archived && Boolean(b.pinned)),
    archived,
    all: boards,
  };
}

function pickQuickBoards(activeBoards, activeBoardId, maxCount = 4) {
  const picked = [];
  const seen = new Set();
  const add = (b) => {
    if (!b || seen.has(Number(b.id)) || picked.length >= maxCount) return;
    seen.add(Number(b.id));
    picked.push(b);
  };
  // 1. Pinned boards first
  for (const b of activeBoards) {
    if (b.pinned) add(b);
  }
  // 2. Ensure currently active board is always visible if it is not archived
  const current = activeBoards.find((b) => Number(b.id) === Number(activeBoardId));
  if (current) add(current);
  // 3. Fill remaining slots with most recent active boards
  for (const b of activeBoards) add(b);
  return picked;
}

function renderBoardSelector() {
  const select = $("#board-select");
  const tabsEl = $("#board-tabs");
  const pickerName = $("#board-picker-name");
  const pickerCount = $("#board-picker-count");
  select.innerHTML = "";
  if (tabsEl) tabsEl.innerHTML = "";

  const boards = state.boards.length
    ? state.boards
    : [{ id: 1, name: "Main Board", task_count: state.tasks.length, pinned: false, archived: false }];

  const { active, archived } = getOrderedBoards(boards);
  const currentBoard =
    boards.find((b) => Number(b.id) === Number(state.activeBoardId)) || active[0] || boards[0];

  if (pickerName) {
    const pName = getProjectNameById(currentBoard.project_id);
    const bTitle = currentBoard.name || `Board #${currentBoard.id}`;
    pickerName.textContent = pName ? `${pName} / ${bTitle}` : bTitle;
  }
  if (pickerCount) pickerCount.textContent = String(Number(currentBoard.task_count) || 0);

  for (const b of boards) {
    const isActive = Number(b.id) === Number(state.activeBoardId);
    const opt = document.createElement("option");
    opt.value = String(b.id);
    opt.textContent = b.name || `Board #${b.id}`;
    if (isActive) opt.selected = true;
    select.appendChild(opt);
  }

  if (tabsEl) {
    const quickBoards = pickQuickBoards(active, state.activeBoardId, 4);
    for (const b of quickBoards) {
      const isActive = Number(b.id) === Number(state.activeBoardId);
      const pill = document.createElement("button");
      pill.type = "button";
      pill.role = "tab";
      pill.className = `board-tab-pill${isActive ? " is-active" : ""}`;
      pill.setAttribute("aria-selected", String(isActive));
      pill.dataset.boardId = String(b.id);

      if (b.pinned) {
        const pinDot = document.createElement("span");
        pinDot.className = "board-pin-dot";
        pinDot.title = "Board dipin";
        pinDot.setAttribute("aria-hidden", "true");
        pill.appendChild(pinDot);
      }

      const label = document.createElement("span");
      label.textContent = b.name || `Board #${b.id}`;

      const cnt = document.createElement("span");
      cnt.className = "board-tab-count";
      cnt.textContent = String(Number(b.task_count) || 0);

      pill.append(label, cnt);
      pill.addEventListener("click", () => switchToBoard(b.id));
      tabsEl.appendChild(pill);
    }

    const overflowCount = Math.max(0, active.length - quickBoards.length);
    if (overflowCount > 0 || archived.length > 0) {
      const moreBtn = document.createElement("button");
      moreBtn.type = "button";
      moreBtn.id = "btn-boards-more";
      moreBtn.className = "board-tab-pill is-more";
      moreBtn.textContent = overflowCount > 0 ? `+${overflowCount} lainnya` : `Arsip (${archived.length})`;
      moreBtn.addEventListener("click", () => openBoardPicker(overflowCount > 0 ? "active" : "archived"));
      tabsEl.appendChild(moreBtn);
    }
  }

  if (state.boardPickerOpen) {
    renderBoardPickerList();
  }
  renderSidebarProjectTree();
}

function openBoardPicker(initialTab = null) {
  state.boardPickerOpen = true;
  state.boardPickerQuery = "";
  if (initialTab && ["active", "pinned", "archived"].includes(initialTab)) {
    state.boardPickerTab = initialTab;
  }
  const backdrop = $("#board-picker-backdrop");
  const dialog = $("#board-picker-dialog");
  const trigger = $("#btn-board-picker");
  const search = $("#board-picker-search");
  if (search) search.value = "";
  if (backdrop) backdrop.hidden = false;
  if (dialog) dialog.hidden = false;
  if (trigger) trigger.setAttribute("aria-expanded", "true");
  renderBoardPickerList();
  if (search) {
    setTimeout(() => search.focus(), 20);
  }
}

function closeBoardPicker() {
  state.boardPickerOpen = false;
  const backdrop = $("#board-picker-backdrop");
  const dialog = $("#board-picker-dialog");
  const trigger = $("#btn-board-picker");
  if (backdrop) backdrop.hidden = true;
  if (dialog) dialog.hidden = true;
  if (trigger) trigger.setAttribute("aria-expanded", "false");
}

function renderBoardPickerList() {
  const listEl = $("#board-picker-list");
  if (!listEl) return;

  const boards = state.boards || [];
  const { active, completed, pinned, archived, all } = getOrderedBoards(boards);

  const totalEl = $("#board-picker-total");
  if (totalEl) totalEl.textContent = `${boards.length} board`;
  if ($("#bp-count-active")) $("#bp-count-active").textContent = String(active.length);
  if ($("#bp-count-completed")) $("#bp-count-completed").textContent = String(completed.length);
  if ($("#bp-count-pinned")) $("#bp-count-pinned").textContent = String(pinned.length);
  if ($("#bp-count-archived")) $("#bp-count-archived").textContent = String(archived.length);
  if ($("#bp-count-all")) $("#bp-count-all").textContent = String(all.length);

  for (const tabBtn of $$(".bp-tab")) {
    const activeTab = tabBtn.dataset.bpTab === state.boardPickerTab;
    tabBtn.classList.toggle("is-active", activeTab);
    tabBtn.setAttribute("aria-selected", String(activeTab));
  }

  let pool = active;
  if (state.boardPickerTab === "completed") pool = completed;
  else if (state.boardPickerTab === "pinned") pool = pinned;
  else if (state.boardPickerTab === "archived") pool = archived;
  else if (state.boardPickerTab === "all") pool = all;

  const q = (state.boardPickerQuery || "").trim().toLowerCase();
  const filtered = q
    ? pool.filter((b) => {
        const pName = getProjectNameById(b.project_id).toLowerCase();
        return (
          String(b.name || "").toLowerCase().includes(q) ||
          String(b.goal || "").toLowerCase().includes(q) ||
          String(b.phase_label || "").toLowerCase().includes(q) ||
          pName.includes(q)
        );
      })
    : pool;

  listEl.innerHTML = "";
  if (!filtered.length) {
    const empty = document.createElement("p");
    empty.className = "bp-empty";
    empty.textContent = q
      ? `Tidak ada board yang cocok dengan "${state.boardPickerQuery}".`
      : state.boardPickerTab === "pinned"
      ? "Belum ada board yang dipin."
      : state.boardPickerTab === "archived"
      ? "Belum ada board yang diarsipkan."
      : "Belum ada board aktif.";
    listEl.appendChild(empty);
    return;
  }

  const buildPickerRow = (b, showPrefix) => {
    const isActive = Number(b.id) === Number(state.activeBoardId);
    const isMain = Number(b.id) === 1;
    const taskCount = Number(b.task_count) || 0;
    const spDone = Number(b.story_points_done) || 0;
    const spTotal = Number(b.story_points_total) || 0;
    const pName = getProjectNameById(b.project_id);

    const item = document.createElement("div");
    item.className = `bp-item${isActive ? " is-active" : ""}`;
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", String(isActive));

    const mainBtn = document.createElement("button");
    mainBtn.type = "button";
    mainBtn.className = "bp-item-main";
    mainBtn.addEventListener("click", () => {
      closeBoardPicker();
      if (state.activeTab !== "tasks") {
        state.activeBoardId = Number(b.id);
        switchTab("tasks");
      } else {
        switchToBoard(b.id);
      }
    });

    if (showPrefix && (pName || b.phase_label)) {
      const pref = document.createElement("span");
      pref.className = "bp-item-prefix";
      pref.textContent = [pName, b.phase_label].filter(Boolean).join(" · ");
      mainBtn.appendChild(pref);
    }

    const titleRow = document.createElement("div");
    titleRow.className = "bp-item-title-row";
    const nameEl = document.createElement("span");
    nameEl.className = "bp-item-name";
    nameEl.textContent = b.name || `Board #${b.id}`;
    titleRow.appendChild(nameEl);

    if (b.phase_label && !showPrefix) {
      const phChip = document.createElement("span");
      phChip.className = "chip";
      phChip.textContent = b.phase_label;
      titleRow.appendChild(phChip);
    }
    if (isActive) {
      const badge = document.createElement("span");
      badge.className = "chip";
      badge.dataset.tone = "accent";
      badge.textContent = "Aktif";
      titleRow.appendChild(badge);
    }
    if (b.pinned) {
      const pinChip = document.createElement("span");
      pinChip.className = "chip";
      pinChip.textContent = "Dipin";
      titleRow.appendChild(pinChip);
    }
    mainBtn.appendChild(titleRow);

    if (b.goal) {
      const goalEl = document.createElement("span");
      goalEl.className = "bp-item-goal";
      goalEl.textContent = b.goal;
      mainBtn.appendChild(goalEl);
    }

    const statsEl = document.createElement("span");
    statsEl.className = "bp-item-stats";
    statsEl.textContent = `${spDone}/${spTotal} SP · ${taskCount} task`;
    mainBtn.appendChild(statsEl);

    const actions = document.createElement("div");
    actions.className = "bp-item-actions";

    if (!b.archived) {
      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.className = `bp-action-btn${b.pinned ? " is-pinned" : ""}`;
      pinBtn.textContent = b.pinned ? "Unpin" : "Pin";
      pinBtn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        try {
          await apiFetch(`/api/boards/${b.id}`, {
            method: "PATCH",
            body: JSON.stringify({ pinned: !b.pinned }),
          });
          showToast(b.pinned ? `Pin dilepas dari "${b.name}".` : `Board "${b.name}" dipin.`);
          await loadBoardsAndTasks(state.activeBoardId);
        } catch (err) {
          showToast(err.message);
        }
      });
      actions.appendChild(pinBtn);
    }

    if (!isMain) {
      const archBtn = document.createElement("button");
      archBtn.type = "button";
      archBtn.className = "bp-action-btn";
      archBtn.textContent = b.archived ? "Pulihkan" : "Arsip";
      archBtn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        try {
          const nextArch = !b.archived;
          await apiFetch(`/api/boards/${b.id}`, {
            method: "PATCH",
            body: JSON.stringify({ archived: nextArch }),
          });
          showToast(nextArch ? `Board "${b.name}" diarsipkan.` : `Board "${b.name}" dipulihkan.`);
          const fallbackId = nextArch && isActive ? 1 : state.activeBoardId;
          await loadBoardsAndTasks(fallbackId);
        } catch (err) {
          showToast(err.message);
        }
      });
      actions.appendChild(archBtn);

      if (taskCount === 0) {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "bp-action-btn is-danger";
        delBtn.textContent = "Hapus";
        delBtn.addEventListener("click", async (ev) => {
          ev.stopPropagation();
          try {
            await apiFetch(`/api/boards/${b.id}`, { method: "DELETE" });
            showToast(`Board "${b.name}" dihapus.`);
            const fallbackId = isActive ? 1 : state.activeBoardId;
            await loadBoardsAndTasks(fallbackId);
          } catch (err) {
            showToast(err.message);
          }
        });
        actions.appendChild(delBtn);
      }
    }

    item.append(mainBtn, actions);
    return item;
  };

  if (state.boardPickerTab === "pinned") {
    for (const b of filtered) {
      listEl.appendChild(buildPickerRow(b, true));
    }
    return;
  }

  const projects = Array.isArray(state.projects) ? state.projects : [];
  const grouped = [];
  for (const p of projects) {
    const pBoards = filtered.filter((b) => Number(b.project_id) === Number(p.id));
    if (pBoards.length) grouped.push({ name: p.name, boards: pBoards });
  }
  const ungrouped = filtered.filter((b) => b.project_id === null || b.project_id === undefined || b.project_id === "");
  if (ungrouped.length) {
    grouped.push({ name: "Tanpa project", boards: ungrouped });
  }

  for (const grp of grouped) {
    const header = document.createElement("div");
    header.className = "bp-group-header";
    const hName = document.createElement("span");
    hName.textContent = grp.name;
    const hCount = document.createElement("span");
    hCount.className = "stree-count";
    hCount.textContent = String(grp.boards.length);
    header.append(hName, hCount);
    listEl.appendChild(header);
    for (const b of grp.boards) {
      listEl.appendChild(buildPickerRow(b, false));
    }
  }
}

function renderRoleOwnershipStrip() {
  const strip = $("#board-role-strip");
  if (!strip) return;
  if (!state.tasks.length) {
    strip.hidden = true;
    strip.innerHTML = "";
    return;
  }

  const byRole = new Map();
  for (const t of state.tasks) {
    const key = (t.assigned_agent || "").trim();
    const cur = byRole.get(key) || { role: key, total: 0, done: 0, running: 0 };
    cur.total += 1;
    const done = isTaskDone(t);
    if (done) cur.done += 1;
    if (!done && t.agy_run_state === "RUN_STATE_RUNNING") cur.running += 1;
    byRole.set(key, cur);
  }

  const entries = Array.from(byRole.values()).sort((a, b) => {
    if (b.total !== a.total) return b.total - a.total;
    if (!a.role && b.role) return 1;
    if (a.role && !b.role) return -1;
    return a.role.localeCompare(b.role);
  });

  strip.hidden = false;
  strip.innerHTML = "";

  const label = document.createElement("span");
  label.className = "role-strip-label";
  label.textContent = "Penanggung jawab:";
  strip.appendChild(label);

  for (const item of entries) {
    const chip = document.createElement("button");
    chip.type = "button";
    const isSelected = Boolean(item.role) && state.roleFilter === item.role;
    chip.className = `role-owner-chip${isSelected ? " is-selected" : ""}`;
    chip.setAttribute("aria-pressed", String(isSelected));

    const meta = getRoleMeta(item.role);
    const nameSpan = document.createElement("span");
    nameSpan.textContent = meta ? (meta.short_label || meta.label) : "Belum ditugaskan";

    const ratio = document.createElement("span");
    ratio.className = "role-owner-ratio";
    ratio.textContent = `${item.done}/${item.total}`;

    chip.append(nameSpan, ratio);
    if (item.running > 0) {
      const sp = document.createElement("span");
      sp.className = "relay-spinner";
      sp.style.width = "10px";
      sp.style.height = "10px";
      sp.setAttribute("aria-hidden", "true");
      chip.appendChild(sp);
    }

    if (item.role) {
      chip.addEventListener("click", () => {
        state.roleFilter = state.roleFilter === item.role ? "" : item.role;
        if ($("#filter-role")) $("#filter-role").value = state.roleFilter;
        renderRoleOwnershipStrip();
        renderBoardContent();
      });
    } else {
      chip.disabled = true;
      chip.title = "Task belum memiliki role spesialis.";
    }
    strip.appendChild(chip);
  }
}

function renderFeatureOptions() {
  const select = $("#filter-feature");
  const prev = state.featureFilter;
  const features = Array.from(
    new Set(state.tasks.map((t) => (t.feature_tag || "").trim()).filter(Boolean))
  ).sort((a, b) => a.localeCompare(b));

  select.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = "";
  allOpt.textContent = "Semua Feature";
  select.appendChild(allOpt);

  for (const f of features) {
    const opt = document.createElement("option");
    opt.value = f;
    opt.textContent = f;
    select.appendChild(opt);
  }
  if (features.includes(prev)) {
    select.value = prev;
  } else {
    state.featureFilter = "";
    select.value = "";
  }
}

function renderGoalBar() {
  const goalEl = $("#board-goal-text");
  const spEl = $("#board-sp-text");
  const countEl = $("#board-task-count");
  const trackEl = $("#board-sp-track");
  const fillEl = $("#board-sp-fill");

  const editBoardBtn = $("#btn-toggle-edit-board");
  if (state.activeProjectFilterId) {
    const proj = (state.projects || []).find((p) => Number(p.id) === Number(state.activeProjectFilterId));
    const goal = (proj?.description || `Seluruh task lintas board di project ${proj?.name || ""}`).trim();
    goalEl.textContent = goal;
    goalEl.title = goal;
    if (editBoardBtn) editBoardBtn.hidden = true;
  } else {
    const goal = (state.activeBoard?.goal || "").trim();
    goalEl.textContent = goal || "Belum ada goal untuk board ini.";
    goalEl.title = goal || "";
    if (editBoardBtn) editBoardBtn.hidden = false;
  }

  let totalSp = 0;
  let doneSp = 0;
  let doneCount = 0;

  for (const t of state.tasks) {
    const sp = Number(t.story_points) || 0;
    totalSp += sp;
    if (normalizeColumnKey(t) === "done") {
      doneSp += sp;
      doneCount += 1;
    }
  }

  spEl.textContent = `${doneSp} / ${totalSp} SP selesai`;
  countEl.textContent = `${doneCount}/${state.tasks.length} task`;

  const pct = totalSp > 0 ? Math.round((doneSp / totalSp) * 100) : 0;
  fillEl.style.width = `${pct}%`;
  fillEl.classList.toggle("is-complete", totalSp > 0 && doneSp === totalSp);
  trackEl.setAttribute("aria-valuenow", String(pct));
}

function renderBoardContent() {
  const emptyEl = $("#tasks-empty");
  const noMatchEl = $("#tasks-no-match");
  const kanbanWrap = $("#kanban-view");
  const rolesWrap = $("#roles-view");
  const listEl = $("#tasks-list");

  const densityBtn = $("#btn-toggle-density");
  if (densityBtn) densityBtn.hidden = state.taskViewMode === "list";

  const allCount = state.tasks.length;
  const filtered = getFilteredTasks();

  if (allCount === 0) {
    emptyEl.hidden = false;
    if (noMatchEl) noMatchEl.hidden = true;
    kanbanWrap.hidden = true;
    if (rolesWrap) rolesWrap.hidden = true;
    listEl.hidden = true;
    $("#tasks-empty-title").textContent = "Belum ada task di board ini";
    $("#tasks-empty-desc").textContent =
      "Buat task pertama langsung dari tombol di bawah atau kirim perintah dari Gemini lewat RelaySwitcher.";
    return;
  }

  if (filtered.length === 0) {
    emptyEl.hidden = true;
    if (noMatchEl) {
      noMatchEl.hidden = false;
      const parts = [];
      if (state.priorityFilter !== "all") parts.push(`Prioritas ${PRIORITY_LABELS[state.priorityFilter] || state.priorityFilter}`);
      if (state.featureFilter) parts.push(`Feature ${state.featureFilter}`);
      if (state.roleFilter) {
        const rm = getRoleMeta(state.roleFilter);
        parts.push(`Role ${rm ? rm.label : state.roleFilter}`);
      }
      if (state.searchFilter) parts.push(`Cari "${state.searchFilter}"`);
      const desc = $("#tasks-no-match-desc");
      if (desc) {
        desc.textContent = parts.length
          ? `Filter aktif: ${parts.join(" · ")}. Coba longgarkan filter atau reset.`
          : "Coba longgarkan filter atau reset untuk menampilkan semua task di board ini.";
      }
    }
    kanbanWrap.hidden = true;
    if (rolesWrap) rolesWrap.hidden = true;
    listEl.hidden = true;
    return;
  }

  emptyEl.hidden = true;
  if (noMatchEl) noMatchEl.hidden = true;
  if (state.taskViewMode === "kanban") {
    kanbanWrap.hidden = false;
    if (rolesWrap) rolesWrap.hidden = true;
    listEl.hidden = true;
    renderKanbanBoard(filtered);
  } else if (state.taskViewMode === "roles") {
    kanbanWrap.hidden = true;
    if (rolesWrap) rolesWrap.hidden = false;
    listEl.hidden = true;
    renderRolesView(filtered);
  } else {
    kanbanWrap.hidden = true;
    if (rolesWrap) rolesWrap.hidden = true;
    listEl.hidden = false;
    renderListView(filtered);
  }
}

function renderRolesView(tasks) {
  const wrap = $("#roles-view");
  if (!wrap) return;
  wrap.innerHTML = "";
  wrap.classList.toggle("is-compact", Boolean(state.compactMode));

  const groups = new Map();
  for (const t of tasks) {
    const key = (t.assigned_agent || "").trim();
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(t);
  }

  const orderedKeys = Array.from(groups.keys()).sort((a, b) => {
    const diff = groups.get(b).length - groups.get(a).length;
    if (diff !== 0) return diff;
    if (!a && b) return 1;
    if (a && !b) return -1;
    return a.localeCompare(b);
  });

  for (const roleKey of orderedKeys) {
    const roleTasks = groups.get(roleKey);
    const meta = getRoleMeta(roleKey);
    const doneCnt = roleTasks.filter((t) => normalizeColumnKey(t) === "done").length;
    const spTotal = roleTasks.reduce((s, t) => s + (Number(t.story_points) || 0), 0);
    const spDone = roleTasks
      .filter((t) => isTaskDone(t))
      .reduce((s, t) => s + (Number(t.story_points) || 0), 0);
    const runningCnt = roleTasks.filter((t) => !isTaskDone(t) && t.agy_run_state === "RUN_STATE_RUNNING").length;

    const card = document.createElement("section");
    card.className = "role-group-card";

    const head = document.createElement("header");
    head.className = "role-group-head";

    const ident = document.createElement("div");
    ident.className = "role-group-identity";

    const titleRow = document.createElement("div");
    titleRow.className = "role-group-title-row";

    const badge = document.createElement("span");
    badge.className = "role-badge";
    badge.dataset.tone = meta ? (meta.tone || "slate") : "slate";
    badge.textContent = meta ? meta.label : "Belum Ditugaskan";
    titleRow.appendChild(badge);

    if (runningCnt > 0) {
      const runTag = document.createElement("span");
      runTag.className = "deal-chip";
      runTag.dataset.deal = "executing";
      runTag.textContent = `${runningCnt} aktif`;
      titleRow.appendChild(runTag);
    }

    ident.appendChild(titleRow);

    if (meta && meta.focus) {
      const focus = document.createElement("p");
      focus.className = "role-group-focus";
      focus.textContent = meta.focus;
      ident.appendChild(focus);
    }

    const stats = document.createElement("div");
    stats.className = "role-group-stats";
    stats.textContent = `${doneCnt}/${roleTasks.length} task | ${spDone}/${spTotal} SP`;

    head.append(ident, stats);

    const grid = document.createElement("div");
    grid.className = "role-group-grid";
    for (const task of roleTasks) {
      grid.appendChild(createKanbanCard(task, { showColumnBadge: true }));
    }

    card.append(head, grid);
    wrap.appendChild(card);
  }
}

function createKanbanCard(task, options = {}) {
  const colKeyCard = normalizeColumnKey(task);
  const isDoneCard = colKeyCard === "done" || String(task.status || "").toLowerCase() === "done";
  const card = document.createElement("article");
  card.className = `kcard${isDoneCard ? " is-done" : ""}`;
  card.draggable = !options.showColumnBadge;
  card.tabIndex = 0;
  card.dataset.taskId = String(task.id);
  if (Number(state.inspectorTaskId) === Number(task.id)) {
    card.classList.add("is-selected");
  }

  // Top row: #ID + Priority + (optional Stage badge in Per Role view) + SP
  const top = document.createElement("div");
  top.className = "kcard-top";

  const idGroup = document.createElement("div");
  idGroup.className = "kcard-id-group";

  const idEl = document.createElement("span");
  idEl.className = "kcard-id";
  idEl.textContent = task.ticket_key || `#${task.id}`;
  if (task.ticket_key && task.ticket_key !== `#${task.id}`) {
    idEl.title = `ID global #${task.id}`;
  }

  const prio = (task.priority || "normal").toLowerCase();
  const prioEl = document.createElement("span");
  prioEl.className = "prio-tag";
  prioEl.dataset.priority = prio;
  prioEl.textContent = PRIORITY_LABELS[prio] || prio;

  idGroup.append(idEl, prioEl);
  if (options.showColumnBadge) {
    const colKey = normalizeColumnKey(task);
    const colChip = document.createElement("span");
    colChip.className = "chip";
    if (colKey === "done") colChip.dataset.tone = "ok";
    else if (colKey === "review" || colKey === "in_progress") colChip.dataset.tone = "warn";
    colChip.textContent = COLUMN_LABEL_MAP[colKey] || colKey;
    idGroup.appendChild(colChip);
  }
  top.appendChild(idGroup);

  const sp = Number(task.story_points) || 0;
  if (sp > 0) {
    const spEl = document.createElement("span");
    spEl.className = "sp-chip";
    spEl.textContent = `${sp} SP`;
    top.appendChild(spEl);
  }

  // Title
  const titleEl = document.createElement("h3");
  titleEl.className = "kcard-title";
  titleEl.textContent = task.title || `Task #${task.id}`;

  card.append(top, titleEl);

  // Tags row: Role badge, Board/Phase chip (in Project Scope), Deal status chip, Feature tag, Blocked dependency
  const tags = [];
  if (state.activeProjectFilterId && (task.board_phase || task.board_name)) {
    const bc = document.createElement("span");
    bc.className = "ktag ktag-board";
    bc.textContent = task.board_phase || task.board_name;
    bc.title = [task.board_name, task.board_phase].filter(Boolean).join(" - ");
    tags.push(bc);
  }
  const roleMeta = getRoleMeta(task.assigned_agent);
  if (roleMeta) {
    const rb = document.createElement("span");
    rb.className = "role-badge";
    rb.dataset.tone = roleMeta.tone || "slate";
    rb.textContent = roleMeta.short_label || roleMeta.label;
    rb.title = roleMeta.label;
    tags.push(rb);
  }
  const deal = String(task.deal_status || "open");
  const round = Number(task.review_round) || 0;
  if (deal === "revising" || deal === "awaiting_review" || deal === "final_deal") {
    const dc = document.createElement("span");
    dc.className = "deal-chip";
    dc.dataset.deal = deal;
    dc.textContent = deal === "revising" && round > 0 ? `Revisi R${round}` : (DEAL_LABELS[deal] || deal);
    tags.push(dc);
  }
  if (task.model_tier) {
    const mt = document.createElement("span");
    mt.className = "chip";
    mt.textContent = task.model_tier;
    mt.title = "Tier model yang dipilih otomatis";
    tags.push(mt);
  }
  if (task.feature_tag) {
    const ft = document.createElement("span");
    ft.className = "ktag ktag-feature";
    ft.textContent = task.feature_tag;
    tags.push(ft);
  }
  if (Array.isArray(task.blocked_by) && task.blocked_by.length) {
    const bIds = task.blocked_by.map((b) => `#${typeof b === "object" ? b.id : b}`).join(", ");
    const bl = document.createElement("span");
    bl.className = "ktag ktag-blocked";
    bl.textContent = `Tunggu ${bIds}`;
    tags.push(bl);
  }
  if (tags.length) {
    const tagsRow = document.createElement("div");
    tagsRow.className = "kcard-tags";
    tagsRow.append(...tags);
    card.appendChild(tagsRow);
  }

  // Live Active Execution Strip (REQ-UI-01: strictly NEVER rendered on done tasks)
  const isDone = isTaskDone(task);
  const subtasks = Array.isArray(task.subtasks) ? task.subtasks : [];
  const activeSub =
    task.active_subtask_title ||
    (subtasks.find((s) => s.status === "in_progress")?.title || "");
  const isRunning = !isDone && task.agy_run_state === "RUN_STATE_RUNNING";
  if (!isDone && (isRunning || activeSub)) {
    const strip = document.createElement("div");
    strip.className = "kcard-active-strip";
    const spinner = document.createElement("span");
    spinner.className = "relay-spinner";
    spinner.setAttribute("aria-hidden", "true");
    const stripText = document.createElement("span");
    stripText.className = "kcard-active-text";
    stripText.textContent = activeSub ? `Mengerjakan: ${activeSub}` : "Eksekutor sedang bekerja...";
    stripText.title = stripText.textContent;
    strip.append(spinner, stripText);
    card.appendChild(strip);
  }

  // Inline Subtask Progress + Expandable Dropdown (directly on card)
  const subTotal = Number(task.subtask_total) || subtasks.length;
  const subDone =
    Number(task.subtask_done) ||
    subtasks.filter((s) => Boolean(s.done)).length;
  if (subTotal > 0) {
    const isExpanded = state.expandedCardIds.has(Number(task.id));
    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "kcard-sub-toggle";
    toggleBtn.setAttribute("aria-expanded", String(isExpanded));
    toggleBtn.setAttribute("aria-label", `Tampilkan ${subTotal} subtask untuk task #${task.id}`);

    const track = document.createElement("div");
    track.className = "kcard-progress-track";
    track.style.flex = "1";

    const fill = document.createElement("div");
    fill.className = "kcard-progress-fill";
    if (subDone === subTotal) fill.classList.add("is-done");
    fill.style.width = `${Math.round((subDone / subTotal) * 100)}%`;
    track.appendChild(fill);

    const lbl = document.createElement("span");
    lbl.className = "kcard-progress-label";
    lbl.textContent = `${subDone}/${subTotal}`;

    const chev = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    chev.setAttribute("viewBox", "0 0 16 16");
    chev.setAttribute("fill", "none");
    chev.setAttribute("stroke", "currentColor");
    chev.setAttribute("stroke-width", "1.8");
    chev.setAttribute("aria-hidden", "true");
    chev.classList.add("kcard-sub-chevron");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M4 6l4 4 4-4");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    chev.appendChild(path);

    toggleBtn.append(track, lbl, chev);
    toggleBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const tid = Number(task.id);
      if (state.expandedCardIds.has(tid)) {
        state.expandedCardIds.delete(tid);
      } else {
        state.expandedCardIds.add(tid);
      }
      renderBoardContent();
    });
    card.appendChild(toggleBtn);

    if (isExpanded && subtasks.length) {
      const dd = document.createElement("div");
      dd.className = "kcard-sub-dropdown";
      dd.addEventListener("click", (ev) => ev.stopPropagation());
      for (const st of subtasks) {
        const stStatus = st.status || (st.done ? "done" : "pending");
        const rowBtn = document.createElement("button");
        rowBtn.type = "button";
        rowBtn.className = "kcard-sub-row";
        if (stStatus === "done") rowBtn.classList.add("is-done");
        if (stStatus === "in_progress") rowBtn.classList.add("is-active");

        if (stStatus === "in_progress") {
          const sp = document.createElement("span");
          sp.className = "relay-spinner sub-state-spinner";
          sp.setAttribute("aria-hidden", "true");
          rowBtn.appendChild(sp);
        } else {
          const dot = document.createElement("span");
          dot.className = `sub-state-dot${stStatus === "done" ? " is-done" : ""}`;
          dot.setAttribute("aria-hidden", "true");
          rowBtn.appendChild(dot);
        }

        const txt = document.createElement("span");
        txt.className = "kcard-sub-text";
        txt.textContent = st.title;
        txt.title = st.title || "";
        rowBtn.appendChild(txt);

        rowBtn.addEventListener("click", async (ev) => {
          ev.stopPropagation();
          const nextStatus = stStatus === "done" ? "pending" : "done";
          try {
            await apiFetch(`/api/subtasks/${st.id}`, {
              method: "PATCH",
              body: JSON.stringify({ status: nextStatus, done: nextStatus === "done" }),
            });
            await loadBoardsAndTasks(state.activeBoardId);
          } catch (err) {
            showToast(err.message);
          }
        });
        dd.appendChild(rowBtn);
      }
      card.appendChild(dd);
    }
  }

  // Recency footer on every card (scannable age & done marker)
  const relAge = formatRelativeTime(task.updated_at || task.created_at);
  if (relAge) {
    const foot = document.createElement("div");
    foot.className = "kcard-footer";
    const rec = document.createElement("span");
    rec.className = "kcard-recency";
    rec.textContent = isDoneCard ? `Selesai · ${relAge}` : `Diperbarui ${relAge}`;
    rec.title = String(task.updated_at || task.created_at || "");
    foot.appendChild(rec);
    card.appendChild(foot);
  }

  card.addEventListener("click", () => openInspector(task.id));
  card.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      openInspector(task.id);
    }
  });

  card.addEventListener("dragstart", (ev) => {
    state.draggedTaskId = task.id;
    card.classList.add("is-dragging");
    if (ev.dataTransfer) {
      ev.dataTransfer.setData("text/plain", String(task.id));
      ev.dataTransfer.effectAllowed = "move";
    }
  });

  card.addEventListener("dragend", () => {
    state.draggedTaskId = null;
    card.classList.remove("is-dragging");
    $$(".kanban-col.is-drag-over").forEach((c) => c.classList.remove("is-drag-over"));
  });

  return card;
}

function renderKanbanBoard(tasks) {
  const boardEl = $("#kanban-board");
  boardEl.innerHTML = "";
  boardEl.classList.toggle("is-compact", Boolean(state.compactMode));

  const grouped = Object.fromEntries(COLUMNS.map((c) => [c.key, []]));
  for (const t of tasks) {
    const colKey = normalizeColumnKey(t);
    grouped[colKey].push(t);
  }

  const wipInProgress = Number(state.activeBoard?.wip_in_progress) || 3;
  const wipReview = Number(state.activeBoard?.wip_review) || 3;

  for (const col of COLUMNS) {
    const colTasks = grouped[col.key] || [];
    const colSp = colTasks.reduce((sum, t) => sum + (Number(t.story_points) || 0), 0);

    const colEl = document.createElement("section");
    colEl.className = "kanban-col";
    colEl.dataset.column = col.key;
    colEl.setAttribute("aria-label", col.label);

    const head = document.createElement("header");
    head.className = "kanban-col-head";

    const titleRow = document.createElement("div");
    titleRow.className = "kanban-col-title-row";

    const h2 = document.createElement("h2");
    h2.className = "kanban-col-title";
    h2.textContent = col.label;

    const count = document.createElement("span");
    count.className = "kanban-col-count";
    count.textContent = String(colTasks.length);

    titleRow.append(h2, count);

    const meta = document.createElement("div");
    meta.className = "kanban-col-meta";

    if (colSp > 0) {
      const spSum = document.createElement("span");
      spSum.className = "kanban-col-sp";
      spSum.textContent = `${colSp} SP`;
      meta.appendChild(spSum);
    }

    if (!state.activeProjectFilterId && (col.key === "in_progress" || col.key === "review")) {
      const limit = col.key === "in_progress" ? wipInProgress : wipReview;
      const wip = document.createElement("span");
      wip.className = "wip-pill";
      wip.textContent = `${colTasks.length}/${limit} WIP`;
      if (colTasks.length > limit) {
        wip.dataset.wip = "err";
      } else if (colTasks.length === limit) {
        wip.dataset.wip = "warn";
      }
      meta.appendChild(wip);
    }

    head.append(titleRow, meta);

    const body = document.createElement("div");
    body.className = "kanban-col-body";

    if (!colTasks.length) {
      const empty = document.createElement("div");
      empty.className = "kanban-col-empty";
      empty.textContent = "Kosong";
      body.appendChild(empty);
    } else {
      for (const task of colTasks) {
        body.appendChild(createKanbanCard(task));
      }
    }

    colEl.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
      colEl.classList.add("is-drag-over");
    });

    colEl.addEventListener("dragleave", (ev) => {
      if (!colEl.contains(ev.relatedTarget)) {
        colEl.classList.remove("is-drag-over");
      }
    });

    colEl.addEventListener("drop", async (ev) => {
      ev.preventDefault();
      colEl.classList.remove("is-drag-over");
      const rawId = (ev.dataTransfer && ev.dataTransfer.getData("text/plain")) || state.draggedTaskId;
      const taskId = Number(rawId);
      if (!taskId) return;
      const task = state.tasks.find((t) => Number(t.id) === taskId);
      if (task && normalizeColumnKey(task) === col.key) return;
      await moveTaskToColumn(taskId, col.key);
    });

    colEl.append(head, body);
    boardEl.appendChild(colEl);
  }
}

function renderListView(tasks) {
  const listEl = $("#tasks-list");
  listEl.innerHTML = "";

  for (const task of tasks) {
    const row = document.createElement("article");
    row.className = "task-row";

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "task-summary-btn";

    const main = document.createElement("div");
    main.className = "task-main";

    const idSpan = document.createElement("span");
    idSpan.className = "task-id";
    idSpan.textContent = task.ticket_key || `#${task.id}`;
    if (task.ticket_key && task.ticket_key !== `#${task.id}`) {
      idSpan.title = `ID global #${task.id}`;
    }

    const titleSpan = document.createElement("span");
    titleSpan.className = "task-title";
    titleSpan.textContent = task.title;

    main.append(idSpan, titleSpan);

    if (state.activeProjectFilterId && (task.board_phase || task.board_name)) {
      const bc = document.createElement("span");
      bc.className = "ktag ktag-board";
      bc.textContent = task.board_phase || task.board_name;
      bc.title = [task.board_name, task.board_phase].filter(Boolean).join(" - ");
      main.appendChild(bc);
    }

    const listRole = getRoleMeta(task.assigned_agent);
    if (listRole) {
      const rb = document.createElement("span");
      rb.className = "role-badge";
      rb.dataset.tone = listRole.tone || "slate";
      rb.textContent = listRole.short_label || listRole.label;
      main.appendChild(rb);
    }

    const listSubTotal = Number(task.subtask_total) || (Array.isArray(task.subtasks) ? task.subtasks.length : 0);
    if (listSubTotal > 0) {
      const listSubDone = Number(task.subtask_done) || (Array.isArray(task.subtasks) ? task.subtasks.filter((s) => s.done).length : 0);
      const subChip = document.createElement("span");
      subChip.className = "chip";
      if (listSubDone === listSubTotal) subChip.dataset.tone = "ok";
      subChip.textContent = `${listSubDone}/${listSubTotal}`;
      main.appendChild(subChip);
    }

    if (task.model_resolved || task.model_tier) {
      const mt = document.createElement("span");
      mt.className = "chip";
      mt.textContent = task.model_resolved || task.model_tier;
      mt.title = "Model yang dipakai untuk task ini";
      main.appendChild(mt);
    }
    if (task.feature_tag) {
      const ft = document.createElement("span");
      ft.className = "ktag ktag-feature";
      ft.textContent = task.feature_tag;
      main.appendChild(ft);
    }

    if (Array.isArray(task.blocked_by) && task.blocked_by.length) {
      const bIds = task.blocked_by.map((b) => `#${typeof b === "object" ? b.id : b}`).join(", ");
      const bl = document.createElement("span");
      bl.className = "ktag ktag-blocked";
      bl.textContent = `Tunggu ${bIds}`;
      main.appendChild(bl);
    }

    const meta = document.createElement("div");
    meta.className = "task-meta";

    const sp = Number(task.story_points) || 0;
    if (sp > 0) {
      const spEl = document.createElement("span");
      spEl.className = "sp-chip";
      spEl.textContent = `${sp} SP`;
      meta.appendChild(spEl);
    }

    const prio = (task.priority || "normal").toLowerCase();
    const prioEl = document.createElement("span");
    prioEl.className = "prio-tag";
    prioEl.dataset.priority = prio;
    prioEl.textContent = PRIORITY_LABELS[prio] || prio;
    meta.appendChild(prioEl);

    const colKey = normalizeColumnKey(task);
    const colTag = document.createElement("span");
    colTag.className = "state-tag";
    colTag.dataset.tone = STATUS_TONES[task.status] || (colKey === "done" ? "ok" : "");
    colTag.textContent = COLUMN_LABEL_MAP[colKey] || STATUS_LABELS[task.status] || colKey;
    meta.appendChild(colTag);

    const timeSpan = document.createElement("span");
    timeSpan.className = "task-time";
    timeSpan.textContent = formatRelativeTime(task.updated_at) || formatShortTime(task.updated_at);
    timeSpan.title = String(task.updated_at || "");
    meta.appendChild(timeSpan);

    btn.append(main, meta);
    btn.addEventListener("click", () => openInspector(task.id));
    row.appendChild(btn);
    listEl.appendChild(row);
  }
}

async function moveTaskToColumn(taskId, columnKey) {
  try {
    await apiFetch(`/api/tasks/${taskId}/move`, {
      method: "POST",
      body: JSON.stringify({ column: columnKey }),
    });
    showToast(`Task #${taskId} dipindahkan ke ${COLUMN_LABEL_MAP[columnKey] || columnKey}.`);
    await loadBoardsAndTasks(state.activeBoardId);
    await refreshState();
  } catch (err) {
    showToast(err.message);
    if (state.inspectorTask && Number(state.inspectorTask.id) === Number(taskId)) {
      $("#inspector-column-select").value = normalizeColumnKey(state.inspectorTask);
    }
  }
}

/* ---------------- Obsidian-Style Safe Markdown Renderer ---------------- */

function renderInlineMarkdown(text) {
  let html = escapeHtml(text);
  // Inline code first (store tokens to avoid nested formatting)
  const codeTokens = [];
  html = html.replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  // Wikilinks [[#12]] or [[T-12]] or [[T-12-slug]]
  html = html.replace(/\[\[(?:#|T-)(\d+)([^\]]*)\]\]/g, (_, id, rest) => {
    const label = rest ? `T-${id}${rest}` : `#${id}`;
    return `<button type="button" class="wikilink-btn" data-task-jump="${id}">[[${label}]]</button>`;
  });
  // Bold & italic
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  // Restore code tokens
  html = html.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || "");
  return html;
}

function renderMarkdownSafe(md) {
  const raw = String(md || "").trim();
  if (!raw) {
    return '<p class="md-empty">Belum ada catatan Markdown. Mulai menulis di panel editor.</p>';
  }

  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inCode = false;
  let codeBuf = [];
  let inList = false;

  const closeList = () => {
    if (inList) {
      out.push("</ul>");
      inList = false;
    }
  };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      closeList();
      if (inCode) {
        out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
        codeBuf = [];
        inCode = false;
      } else {
        inCode = true;
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(line);
      continue;
    }

    const trimmed = line.trim();
    if (!trimmed) {
      closeList();
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      closeList();
      const level = headingMatch[1].length;
      out.push(`<h${level}>${renderInlineMarkdown(headingMatch[2])}</h${level}>`);
      continue;
    }

    const checkMatch = trimmed.match(/^-\s+\[([ xX])\]\s+(.+)$/);
    if (checkMatch) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      const checked = checkMatch[1].toLowerCase() === "x";
      out.push(
        `<li class="md-check${checked ? " is-checked" : ""}">` +
          `<span class="md-check-box" aria-hidden="true">${checked ? "v" : ""}</span>` +
          `<span class="md-check-text">${renderInlineMarkdown(checkMatch[2])}</span>` +
        `</li>`
      );
      continue;
    }

    const bulletMatch = trimmed.match(/^[-*]\s+(.+)$/);
    if (bulletMatch) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      out.push(`<li>${renderInlineMarkdown(bulletMatch[1])}</li>`);
      continue;
    }

    closeList();
    out.push(`<p>${renderInlineMarkdown(trimmed)}</p>`);
  }

  if (inCode) {
    out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
  }
  closeList();
  return out.join("\n");
}

function updateNotesPreview() {
  const preview = $("#inspector-notes-preview");
  preview.innerHTML = renderMarkdownSafe($("#inspector-notes-input").value);
  preview.querySelectorAll("[data-task-jump]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = Number(btn.dataset.taskJump);
      if (targetId) openInspector(targetId);
    });
  });
}

/* ---------------- Obsidian-Style Slide-Over Inspector ---------------- */

function switchInspectorTab(tabName) {
  state.inspectorTab = tabName;
  $$(".inspector-tab").forEach((btn) => {
    const active = btn.dataset.itab === tabName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  $("#itab-details").hidden = tabName !== "details";
  $("#itab-notes").hidden = tabName !== "notes";
  $("#itab-timeline").hidden = tabName !== "timeline";
  if (tabName === "notes") {
    updateNotesPreview();
  }
}

async function openInspector(taskId) {
  state.inspectorTaskId = Number(taskId);
  state.pendingDeleteId = null;

  $("#inspector-backdrop").hidden = false;
  $("#task-inspector").hidden = false;
  $$(".kcard.is-selected").forEach((el) => el.classList.remove("is-selected"));
  const cardEl = document.querySelector(`.kcard[data-task-id="${taskId}"]`);
  if (cardEl) cardEl.classList.add("is-selected");

  const cached = state.tasks.find((t) => Number(t.id) === Number(taskId));
  if (cached) {
    renderInspector(cached);
  }
  await refreshInspectorTask(taskId);
  $("#btn-close-inspector").focus();
}

function closeInspector() {
  state.inspectorTaskId = null;
  state.inspectorTask = null;
  state.pendingDeleteId = null;
  $("#inspector-backdrop").hidden = true;
  $("#task-inspector").hidden = true;
  $$(".kcard.is-selected").forEach((el) => el.classList.remove("is-selected"));
}

async function refreshInspectorTask(taskId) {
  try {
    const res = await apiFetch(`/api/tasks/${taskId}`);
    const task = res.task || res;
    if (task && task.id) {
      renderInspector(task);
    }
  } catch (err) {
    showToast(err.message);
  }
}

function renderInspector(task) {
  state.inspectorTask = task;
  $("#inspector-id").textContent = task.ticket_key || `#${task.id}`;
  $("#inspector-title").textContent = task.title || `Task #${task.id}`;
  $("#inspector-column-select").value = normalizeColumnKey(task);

  // Meta chips
  const chipsEl = $("#inspector-meta-chips");
  chipsEl.innerHTML = "";
  const prio = (task.priority || "normal").toLowerCase();
  const prioChip = document.createElement("span");
  prioChip.className = "prio-tag";
  prioChip.dataset.priority = prio;
  prioChip.textContent = PRIORITY_LABELS[prio] || prio;
  chipsEl.appendChild(prioChip);

  const sp = Number(task.story_points) || 0;
  if (sp > 0) {
    const spChip = document.createElement("span");
    spChip.className = "sp-chip";
    spChip.textContent = `${sp} SP`;
    chipsEl.appendChild(spChip);
  }
  if (task.model_tier) {
    const mt = document.createElement("span");
    mt.className = "chip";
    mt.textContent = task.model_tier;
    mt.title = "Tier model yang dipilih otomatis";
    chipsEl.appendChild(mt);
  }
  if (task.feature_tag) {
    const ft = document.createElement("span");
    ft.className = "ktag ktag-feature";
    ft.textContent = task.feature_tag;
    chipsEl.appendChild(ft);
  }
  const roleSelect = $("#inspector-role-select");
  if (roleSelect && document.activeElement !== roleSelect) {
    roleSelect.value = task.assigned_agent || "";
  }
  const execSelect = $("#inspector-executor-select");
  const execValue = task.executor || "auto";
  if (execSelect && document.activeElement !== execSelect) {
    execSelect.value = execValue;
  }
  const modelSelect = $("#inspector-model-select");
  if (modelSelect && document.activeElement !== modelSelect) {
    const mVal = task.model_requested || "";
    if (mVal && !Array.from(modelSelect.options).some((o) => o.value === mVal)) {
      const opt = document.createElement("option");
      opt.value = mVal;
      opt.textContent = mVal;
      modelSelect.appendChild(opt);
    }
    modelSelect.value = mVal;
  }
  const thinkSelect = $("#inspector-thinking-select");
  if (thinkSelect && document.activeElement !== thinkSelect) {
    thinkSelect.value = task.thinking_level || "";
  }
  const dispatchLbl = $("#btn-dispatch-label");
  if (dispatchLbl && !dispatchLbl.closest("button")?.disabled) {
    dispatchLbl.textContent = dispatchLabelFor(execValue);
  }
  const roleMeta = getRoleMeta(task.assigned_agent);
  if (roleMeta) {
    const ag = document.createElement("span");
    ag.className = "role-badge";
    ag.dataset.tone = roleMeta.tone || "slate";
    ag.textContent = roleMeta.label;
    chipsEl.appendChild(ag);
  }
  const deal = String(task.deal_status || "open");
  const round = Number(task.review_round) || 0;
  const dealChipHeader = $("#inspector-deal-chip");
  if (deal === "revising" || deal === "awaiting_review" || deal === "final_deal" || deal === "executing") {
    const dc = document.createElement("span");
    dc.className = "deal-chip";
    dc.dataset.deal = deal;
    const dLabel = deal === "revising" && round > 0 ? `Revisi R${round}` : (DEAL_LABELS[deal] || deal);
    dc.textContent = dLabel;
    chipsEl.appendChild(dc);
    if (dealChipHeader) {
      dealChipHeader.textContent = round > 0 ? `${dLabel} (R${round})` : dLabel;
      dealChipHeader.hidden = false;
    }
  } else if (dealChipHeader) {
    dealChipHeader.hidden = true;
  }

  // Dispatch status (REQ-UI-01: never show running chip on done task)
  const agyStatusEl = $("#inspector-agy-status");
  agyStatusEl.innerHTML = "";
  const taskDone = isTaskDone(task);
  if (task.agy_conversation_id) {
    const convChip = document.createElement("span");
    convChip.className = "chip";
    const shortId = String(task.agy_conversation_id).slice(0, 8);
    convChip.textContent = `Agy ${shortId}`;
    agyStatusEl.appendChild(convChip);
  }
  if (!taskDone && task.agy_run_state) {
    const runChip = document.createElement("span");
    runChip.className = "chip";
    runChip.dataset.tone = task.agy_run_state === "RUN_STATE_RUNNING" ? "ok" : "";
    const runLabelMap = {
      RUN_STATE_RUNNING: "Berjalan",
      RUN_STATE_IDLE: "Siaga",
    };
    runChip.textContent = runLabelMap[task.agy_run_state] || task.agy_run_state;
    agyStatusEl.appendChild(runChip);
  }

  // Tab 1: Details
  const detailsEl = $("#inspector-details-content");
  detailsEl.innerHTML = "";
  const addBlock = (container, heading, text, isPre = false) => {
    if (!text) return;
    const blk = document.createElement("div");
    blk.className = "detail-block";
    const h3 = document.createElement("h3");
    h3.textContent = heading;
    const content = document.createElement(isPre ? "pre" : "p");
    content.textContent = text;
    blk.append(h3, content);
    container.appendChild(blk);
  };

  addBlock(detailsEl, "Instruksi", task.instructions);
  addBlock(detailsEl, "Workspace", task.workspace_path);
  addBlock(detailsEl, "Kriteria Penerimaan", task.acceptance_criteria);

  // Dependencies
  const deps = Array.isArray(task.depends_on) ? task.depends_on : [];
  const blockedBySet = new Set(
    (Array.isArray(task.blocked_by) ? task.blocked_by : []).map((b) =>
      Number(typeof b === "object" ? b.id : b)
    )
  );
  if (deps.length || blockedBySet.size) {
    const allDepIds = Array.from(new Set([...deps.map(Number), ...blockedBySet]));
    const blk = document.createElement("div");
    blk.className = "detail-block";
    const h3 = document.createElement("h3");
    h3.textContent = blockedBySet.size ? "Dependencies (Menunggu task selesai)" : "Dependencies";
    const list = document.createElement("div");
    list.className = "dep-chip-list";
    for (const depId of allDepIds) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "dep-chip-btn";
      if (blockedBySet.has(depId)) btn.classList.add("is-blocking");
      btn.textContent = blockedBySet.has(depId) ? `Tunggu #${depId}` : `#${depId}`;
      btn.addEventListener("click", () => openInspector(depId));
      list.appendChild(btn);
    }
    blk.append(h3, list);
    detailsEl.appendChild(blk);
  }

  // Subtasks checklist
  const subtasks = Array.isArray(task.subtasks) ? task.subtasks : [];
  const doneCount = subtasks.filter((s) => Boolean(s.done)).length;
  $("#inspector-subtask-chip").textContent = `${doneCount}/${subtasks.length}`;
  const subListEl = $("#inspector-subtasks-list");
  subListEl.innerHTML = "";
  if (!subtasks.length) {
    const p = document.createElement("p");
    p.className = "md-empty";
    p.style.margin = "0";
    p.style.fontSize = "0.78rem";
    p.textContent = "Belum ada subtask.";
    subListEl.appendChild(p);
  } else {
    for (const st of subtasks) {
      const stStatus = st.status || (st.done ? "done" : "pending");
      const item = document.createElement("div");
      item.className = `subtask-item${st.done ? " is-done" : ""}${stStatus === "in_progress" ? " is-in-progress" : ""}`;

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = Boolean(st.done);
      cb.setAttribute("aria-label", st.title);
      cb.addEventListener("change", async () => {
        try {
          await apiFetch(`/api/subtasks/${st.id}`, {
            method: "PATCH",
            body: JSON.stringify({ status: cb.checked ? "done" : "pending", done: cb.checked }),
          });
          await loadBoardsAndTasks(state.activeBoardId);
        } catch (err) {
          cb.checked = !cb.checked;
          showToast(err.message);
        }
      });

      const title = document.createElement("span");
      title.className = "subtask-title";
      title.textContent = st.title;

      const activeBtn = document.createElement("button");
      activeBtn.type = "button";
      activeBtn.className = `subtask-status-btn${stStatus === "in_progress" ? " is-active" : ""}`;
      activeBtn.textContent = stStatus === "in_progress" ? "Aktif" : "Aktifkan";
      activeBtn.hidden = stStatus === "done";
      activeBtn.addEventListener("click", async () => {
        const nextStatus = stStatus === "in_progress" ? "pending" : "in_progress";
        try {
          await apiFetch(`/api/subtasks/${st.id}`, {
            method: "PATCH",
            body: JSON.stringify({ status: nextStatus, done: false }),
          });
          await loadBoardsAndTasks(state.activeBoardId);
        } catch (err) {
          showToast(err.message);
        }
      });

      const del = document.createElement("button");
      del.type = "button";
      del.className = "subtask-del-btn";
      del.textContent = "x";
      del.setAttribute("aria-label", `Hapus subtask ${st.title}`);
      del.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/subtasks/${st.id}`, { method: "DELETE" });
          await loadBoardsAndTasks(state.activeBoardId);
        } catch (err) {
          showToast(err.message);
        }
      });

      item.append(cb, title, activeBtn, del);
      subListEl.appendChild(item);
    }
  }

  // Satu Jiwa References
  const refs = Array.isArray(task.references) ? task.references : [];
  const refCntEl = $("#inspector-ref-count");
  if (refCntEl) refCntEl.textContent = String(refs.length);
  const refListEl = $("#inspector-references-list");
  if (refListEl) {
    refListEl.innerHTML = "";
    if (!refs.length) {
      const p = document.createElement("p");
      p.className = "md-empty";
      p.style.margin = "0";
      p.style.fontSize = "0.78rem";
      p.textContent = "Belum ada referensi. Tambahkan gambar, dokumen, atau URL agar semua eksekutor memakai konteks yang sama.";
      refListEl.appendChild(p);
    } else {
      for (const r of refs) {
        const row = document.createElement("div");
        row.className = "ref-item";
        if (r.kind === "image") {
          const img = document.createElement("img");
          img.className = "ref-thumb";
          img.src = `/api/references/${r.id}/thumbnail?size=128`;
          img.alt = r.name || "Thumbnail referensi";
          img.loading = "lazy";
          img.addEventListener("error", () => {
            img.hidden = true;
          });
          row.appendChild(img);
        }
        const body = document.createElement("div");
        body.className = "ref-body";
        const head = document.createElement("div");
        head.className = "ref-head";
        const kindChip = document.createElement("span");
        kindChip.className = "chip";
        kindChip.textContent = r.kind || "document";
        const nameSpan = document.createElement("span");
        nameSpan.className = "ref-name";
        nameSpan.textContent = r.name || "Referensi";
        head.append(kindChip, nameSpan);
        const locSpan = document.createElement("span");
        locSpan.className = "ref-loc";
        locSpan.textContent = r.location || "";
        locSpan.title = r.location || "";
        body.append(head, locSpan);
        if (r.description) {
          const descP = document.createElement("p");
          descP.className = "ref-desc";
          descP.textContent = r.description;
          body.appendChild(descP);
        }
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "subtask-del-btn";
        delBtn.textContent = "x";
        delBtn.setAttribute("aria-label", `Hapus referensi ${r.name || r.id}`);
        delBtn.addEventListener("click", async () => {
          try {
            await apiFetch(`/api/references/${r.id}`, { method: "DELETE" });
            showToast("Referensi dihapus.");
            await refreshInspectorTask(task.id);
          } catch (err) {
            showToast(err.message);
          }
        });
        row.append(body, delBtn);
        refListEl.appendChild(row);
      }
    }
  }

  // Output Artifacts
  const arts = Array.isArray(task.artifacts) ? task.artifacts : [];
  const artSec = $("#inspector-artifacts-section");
  const artCnt = $("#inspector-art-count");
  const artList = $("#inspector-artifacts-list");
  if (artSec && artList) {
    artSec.hidden = arts.length === 0;
    if (artCnt) artCnt.textContent = String(arts.length);
    artList.innerHTML = "";
    for (const a of arts) {
      const row = document.createElement("div");
      row.className = "ref-item";
      const body = document.createElement("div");
      body.className = "ref-body";
      const head = document.createElement("div");
      head.className = "ref-head";
      const kChip = document.createElement("span");
      kChip.className = "chip";
      kChip.textContent = a.kind || "document";
      const nm = document.createElement("span");
      nm.className = "ref-name";
      nm.textContent = a.name || "Artefak";
      head.append(kChip, nm);
      if (a.valid === false) {
        const inv = document.createElement("span");
        inv.className = "chip";
        inv.dataset.tone = "err";
        inv.textContent = "Tidak valid";
        head.appendChild(inv);
      }
      const loc = document.createElement("span");
      loc.className = "ref-loc";
      loc.textContent = a.location || "";
      loc.title = a.location || "";
      body.append(head, loc);
      if (a.description || a.validation_error) {
        const d = document.createElement("p");
        d.className = "ref-desc";
        d.textContent = a.validation_error || a.description;
        body.appendChild(d);
      }
      row.appendChild(body);
      artList.appendChild(row);
    }
  }

  // Executor Report
  const reportEl = $("#inspector-report-content");
  reportEl.innerHTML = "";
  const hasReport =
    task.summary ||
    task.self_check ||
    task.review_focus ||
    (Array.isArray(task.files_changed) && task.files_changed.length) ||
    task.verification_result ||
    task.diff_snippet ||
    task.review_feedback;
  if (hasReport) {
    const sec = document.createElement("div");
    sec.className = "inspector-section";
    const h3 = document.createElement("h3");
    h3.className = "inspector-section-title";
    h3.textContent = "Laporan Eksekutor";
    sec.appendChild(h3);
    addBlock(sec, "Ringkasan", task.summary);
    addBlock(sec, "Self-Audit Eksekutor", task.self_check);
    addBlock(sec, "Fokus Review Diminta", task.review_focus);
    if (Array.isArray(task.files_changed) && task.files_changed.length) {
      addBlock(sec, "File Diubah", task.files_changed.join("\n"), true);
    }
    addBlock(sec, "Hasil Verifikasi", task.verification_result);
    addBlock(sec, "Potongan Diff", task.diff_snippet, true);
    addBlock(sec, "Catatan Review Gemini", task.review_feedback);
    reportEl.appendChild(sec);
  }

  // Tab 2: Notes (only overwrite textarea if user isn't actively typing in it)
  const notesInput = $("#inspector-notes-input");
  if (document.activeElement !== notesInput) {
    notesInput.value = task.notes_md || "";
  }
  updateNotesPreview();

  // Tab 3: Timeline & Messages
  const msgEl = $("#inspector-messages-list");
  msgEl.innerHTML = "";
  const messages = Array.isArray(task.messages) ? task.messages : [];
  if (!messages.length) {
    const p = document.createElement("p");
    p.className = "md-empty";
    p.style.margin = "0";
    p.textContent = "Belum ada pesan di timeline task ini.";
    msgEl.appendChild(p);
  } else {
    for (const m of messages) {
      const box = document.createElement("div");
      box.className = "msg-item";

      const head = document.createElement("div");
      head.className = "msg-head";

      const sender = document.createElement("span");
      sender.className = "msg-sender";
      sender.dataset.sender = (m.sender || "user").toLowerCase();
      sender.textContent = m.sender || "user";

      const time = document.createElement("span");
      time.className = "msg-time";
      time.textContent = formatShortTime(m.created_at);

      head.append(sender, time);

      const content = document.createElement("p");
      content.className = "msg-content";
      content.textContent = m.content || "";

      box.append(head, content);
      msgEl.appendChild(box);
    }
  }

  // Delete button state
  const delBtn = $("#btn-delete-task");
  delBtn.textContent = state.pendingDeleteId === task.id ? "Konfirmasi Hapus Task" : "Hapus Task";
}

/* ---------------- Skill & Role Cluster Explorer ---------------- */

async function loadSkillsCatalog(forceRefresh = false) {
  try {
    const res = forceRefresh
      ? await apiFetch("/api/skills/refresh", { method: "POST", body: "{}" })
      : await apiFetch("/api/skills");
    state.skillsCatalog = res;
    if (Array.isArray(res.roles)) {
      state.roles = res.roles;
      state.rolesById = Object.fromEntries(state.roles.map((r) => [r.id, r]));
      populateRoleSelects();
    }
    renderSkillsCatalog();
  } catch (err) {
    showToast(err.message);
  }
}

function renderSkillsCatalog() {
  const cat = state.skillsCatalog;
  const grid = $("#skills-clusters-grid");
  if (!grid || !cat) return;

  if ($("#skills-metric-total")) $("#skills-metric-total").textContent = String(cat.total_skills || 0);
  if ($("#skills-metric-clusters")) $("#skills-metric-clusters").textContent = String(cat.total_clusters || 0);
  const provs = Array.isArray(cat.providers) ? cat.providers : [];
  if ($("#skills-metric-providers")) $("#skills-metric-providers").textContent = String(provs.length);
  if ($("#skills-metric-roles")) $("#skills-metric-roles").textContent = String((cat.roles || state.roles || []).length);

  const provSel = $("#skills-provider-filter");
  if (provSel && provSel.options.length <= 1 && provs.length) {
    for (const p of provs) {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.id} (${p.count})`;
      provSel.appendChild(opt);
    }
  }

  const q = (state.skillsQuery || "").trim().toLowerCase();
  const pFilter = (state.skillsProvider || "").trim().toLowerCase();
  const clusters = Array.isArray(cat.clusters) ? cat.clusters : [];

  grid.innerHTML = "";
  let renderedClusters = 0;
  for (const cl of clusters) {
    let skills = Array.isArray(cl.skills) ? cl.skills : [];
    if (pFilter) {
      skills = skills.filter((s) => String(s.provider || "").toLowerCase() === pFilter);
    }
    if (q) {
      skills = skills.filter(
        (s) =>
          String(s.id || "").toLowerCase().includes(q) ||
          String(s.name || "").toLowerCase().includes(q) ||
          String(s.description || "").toLowerCase().includes(q) ||
          String(s.provider || "").toLowerCase().includes(q) ||
          String(cl.label || "").toLowerCase().includes(q) ||
          String(cl.role_id || "").toLowerCase().includes(q)
      );
    }
    if (!skills.length) continue;
    renderedClusters += 1;

    const card = document.createElement("article");
    card.className = "skill-cluster-card";

    const head = document.createElement("div");
    head.className = "skill-cluster-head";
    const headLeft = document.createElement("div");
    const title = document.createElement("h2");
    title.className = "skill-cluster-title";
    title.textContent = cl.label;
    const badges = document.createElement("div");
    badges.className = "skill-cluster-badges";

    const roleChip = document.createElement("span");
    roleChip.className = "role-badge";
    roleChip.dataset.tone = cl.tone || "navy";
    roleChip.textContent = `Role: ${cl.role_id}`;
    badges.appendChild(roleChip);

    const cntChip = document.createElement("span");
    cntChip.className = "chip";
    cntChip.textContent = `${skills.length} skill`;
    badges.appendChild(cntChip);

    const clProvs = Array.from(new Set(skills.map((s) => s.provider).filter(Boolean)));
    if (clProvs.length > 1) {
      const mpChip = document.createElement("span");
      mpChip.className = "chip";
      mpChip.dataset.tone = "ok";
      mpChip.textContent = `${clProvs.length} penyedia`;
      badges.appendChild(mpChip);
    }
    headLeft.append(title, badges);
    head.appendChild(headLeft);

    const focus = document.createElement("p");
    focus.className = "skill-cluster-focus";
    focus.textContent = cl.focus || "";

    const provRow = document.createElement("div");
    provRow.className = "skill-provider-row";
    for (const pv of clProvs) {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = pv;
      provRow.appendChild(chip);
    }

    const list = document.createElement("div");
    list.className = "skill-items-list";
    for (const sk of skills) {
      const row = document.createElement("div");
      row.className = "skill-item-row";
      const top = document.createElement("div");
      top.className = "skill-item-top";
      const sid = document.createElement("span");
      sid.className = "skill-item-id";
      sid.textContent = sk.id;
      const pv = document.createElement("span");
      pv.className = "chip";
      pv.textContent = sk.provider;
      top.append(sid, pv);
      row.appendChild(top);
      if (sk.description) {
        const d = document.createElement("p");
        d.className = "skill-item-desc";
        d.textContent = sk.description;
        row.appendChild(d);
      }
      list.appendChild(row);
    }

    card.append(head, focus, provRow, list);
    grid.appendChild(card);
  }

  if (!renderedClusters) {
    const empty = document.createElement("div");
    empty.className = "card empty-card";
    empty.innerHTML =
      '<h2 class="empty-title">Tidak ada skill yang cocok</h2>' +
      '<p class="empty-desc">Coba ubah kata kunci pencarian atau pilih "Semua Penyedia".</p>';
    grid.appendChild(empty);
  }
}

/* ---------------- Tab Switching ---------------- */

function switchTab(tabName) {
  state.activeTab = tabName;
  try { localStorage.setItem("relayswitcher_active_tab", tabName); } catch { /* ignore */ }
  const navTabs = $$('.sidebar [role="tab"]');
  navTabs.forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
    if (active && btn.dataset.pageTitle) {
      $("#page-title").textContent = btn.dataset.pageTitle;
    }
  });
  // Context-aware topbar buttons
  $$("#header-actions [data-hdr-tabs]").forEach((el) => {
    const allowed = String(el.dataset.hdrTabs || "").split(",").map((s) => s.trim());
    el.hidden = !allowed.includes(tabName);
  });
  $$(".tab-panel").forEach((panel) => {
    panel.hidden = panel.id !== `panel-${tabName}`;
  });
  const isWide =
    tabName === "tasks" ||
    tabName === "skills" ||
    tabName === "projects" ||
    tabName === "opencode";
  $("#main-canvas").classList.toggle("is-wide", isWide);
  $(".workspace")?.classList.toggle("is-wide", isWide);
  if (tabName === "connect") {
    loadDependenciesStatus();
  } else if (tabName === "tasks") {
    loadBoardsAndTasks();
  } else if (tabName === "projects") {
    apiFetch("/api/boards")
      .then((res) => {
        if (Array.isArray(res?.boards)) state.boards = res.boards;
        renderSidebarProjectTree();
        renderProjectsDirectory();
      })
      .catch(() => renderProjectsDirectory());
  } else if (tabName === "opencode") {
    loadOpenCodeOverview();
    loadSwarmRuns();
  } else if (tabName === "skills") {
    loadSkillsCatalog(false);
  } else if (tabName === "settings") {
    loadGeminiQuota();
    checkAppUpdate(false);
  }
}

/* ---------------- Event Binding ---------------- */

function toggleInlineForm(formId, triggerId, show) {
  const form = $(formId);
  const trigger = $(triggerId);
  const next = typeof show === "boolean" ? show : form.hidden;
  form.hidden = !next;
  trigger.setAttribute("aria-expanded", String(next));
  if (next) {
    // Keep only one inline board/task form open at a time
    const allForms = [
      ["#form-new-board", "#btn-toggle-new-board"],
      ["#form-edit-board", "#btn-toggle-edit-board"],
      ["#form-new-task", "#btn-toggle-new-task"],
    ];
    for (const [fId, tId] of allForms) {
      if (fId === formId) continue;
      if ($(fId)) $(fId).hidden = true;
      if ($(tId)) $(tId).setAttribute("aria-expanded", "false");
    }
    const firstInput = form.querySelector("input, textarea, select");
    if (firstInput) firstInput.focus();
  }
}

function bindEvents() {
  const navTabs = $$('.sidebar [role="tab"]');
  navTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    btn.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown" || ev.key === "ArrowRight") {
        ev.preventDefault();
        const next = navTabs[(idx + 1) % navTabs.length];
        next.focus();
        switchTab(next.dataset.tab);
      } else if (ev.key === "ArrowUp" || ev.key === "ArrowLeft") {
        ev.preventDefault();
        const prev = navTabs[(idx - 1 + navTabs.length) % navTabs.length];
        prev.focus();
        switchTab(prev.dataset.tab);
      }
    });
  });

  document.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      if (state.boardPickerOpen) closeBoardPicker();
      else openBoardPicker();
      return;
    }
    if (ev.key === "Escape") {
      closeSidebarContextMenu();
      if ($("#sidebar-crud-dialog") && !$("#sidebar-crud-dialog").hidden) {
        closeCrudDialog();
        return;
      }
      if (state.boardPickerOpen) {
        closeBoardPicker();
        return;
      }
      if (!$("#task-inspector").hidden) {
        closeInspector();
        return;
      }
      if (!$("#form-new-task").hidden) {
        toggleInlineForm("#form-new-task", "#btn-toggle-new-task", false);
        return;
      }
      if (!$("#form-new-board").hidden) {
        toggleInlineForm("#form-new-board", "#btn-toggle-new-board", false);
        return;
      }
      const drawer = $("#bearer-drawer");
      if (!drawer.hidden) {
        drawer.hidden = true;
        $("#btn-toggle-bearer").setAttribute("aria-expanded", "false");
      }
    }
  });

  // Koneksi controls
  $("#btn-copy-gemini").addEventListener("click", async () => {
    const url = state.data?.endpoints?.gemini_url_with_token;
    if (await copyText(url, "URL Gemini disalin. Tempel di Konektor Kustom Gemini.")) {
      const lbl = $("#btn-copy-gemini-label");
      lbl.textContent = "Tersalin";
      setTimeout(() => {
        lbl.textContent = "Salin URL Gemini";
      }, 1800);
    }
  });

  $("#btn-toggle-bearer").addEventListener("click", () => {
    const drawer = $("#bearer-drawer");
    const open = drawer.hidden;
    drawer.hidden = !open;
    $("#btn-toggle-bearer").setAttribute("aria-expanded", String(open));
  });

  $("#btn-copy-base-url").addEventListener("click", () =>
    copyText($("#gemini-base-url").value, "URL dasar Gemini disalin.")
  );
  $("#btn-copy-bearer").addEventListener("click", () =>
    copyText($("#gemini-bearer-token").value, "Header Bearer Token disalin.")
  );

  $("#btn-copy-gem-prompt").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/gem-prompt");
      if (res.prompt) {
        await copyText(
          res.prompt,
          "Instruksi Gem disalin. Tempel di Gemini > Gems > Buat Gem baru agar selalu pakai Relay."
        );
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#btn-regen-token").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/token/regenerate", { method: "POST" });
      renderState(res.state);
      showToast("Token baru dibuat. Perbarui URL di Konektor Gemini Anda.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#btn-install-agy").addEventListener("click", async () => {
    const btn = $("#btn-install-agy");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/antigravity/install", { method: "POST" });
      renderState(res.state);
      showToast("Terpasang di mcp_config.json Antigravity.");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  $("#btn-copy-agy").addEventListener("click", () =>
    copyText(state.data?.endpoints?.local_mcp_url, "URL lokal Antigravity disalin.")
  );

  $("#btn-uninstall-agy").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/antigravity/uninstall", { method: "POST" });
      renderState(res.state);
      showToast("Konfigurasi gemini-agy-hub dilepas dari Antigravity.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#btn-install-bridge").addEventListener("click", async () => {
    const btn = $("#btn-install-bridge");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/antigravity/install-automation", { method: "POST" });
      if (res.state) {
        renderState(res.state);
      } else {
        await refreshState();
      }
      showToast("Hook Auto-Dispatch & skill relay-executor berhasil dipasang.");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  $("#btn-probe").addEventListener("click", async () => {
    const btn = $("#btn-probe");
    const valueEl = $("#metric-probe-value");
    const chipEl = $("#metric-probe-chip");
    const subEl = $("#metric-probe-sub");
    btn.disabled = true;
    valueEl.textContent = "Menguji...";
    chipEl.textContent = "Proses";
    chipEl.dataset.tone = "warn";
    subEl.textContent = "Memeriksa lokal dan HTTPS...";
    try {
      const res = await apiFetch("/api/probe", { method: "POST" });
      const normalized = {
        local: res.local,
        remote: res.remote,
        tested_at: res.tested_at || new Date().toISOString(),
      };
      state.localProbeResult = normalized;
      renderProbeTelemetry(normalized);
      if (res.local?.ok && res.remote?.ok) {
        showToast("Tes koneksi berhasil untuk Antigravity dan Gemini.");
      } else if (res.local?.ok) {
        showToast("Server lokal aktif, tetapi HTTPS tunnel belum merespons.");
      } else {
        showToast("Tes koneksi gagal.");
      }
    } catch (err) {
      valueEl.textContent = "Gagal";
      chipEl.textContent = "Error";
      chipEl.dataset.tone = "err";
      subEl.textContent = err.message;
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  const doRestart = async () => {
    try {
      const res = await apiFetch("/api/tunnel/restart", { method: "POST" });
      renderState(res.state);
      showToast("Memulai ulang Cloudflare Tunnel...");
    } catch (err) {
      showToast(err.message);
    }
  };
  $("#btn-restart-tunnel").addEventListener("click", doRestart);
  $("#btn-error-retry").addEventListener("click", doRestart);
  $("#btn-tunnel-action-link")?.addEventListener("click", async () => {
    try {
      await apiFetch("/api/tunnel/open-action", { method: "POST" });
      showToast("Membuka halaman aktivasi Tailscale di browser...");
    } catch (err) {
      showToast(err.message || "Gagal membuka halaman aktivasi Tailscale di browser.");
    }
  });

  $("#select-tunnel-provider")?.addEventListener("change", async (ev) => {
    const sel = ev.currentTarget;
    const provider = sel.value || "auto";
    sel.disabled = true;
    try {
      const res = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({ tunnel_provider: provider }),
      });
      if (res.state) renderState(res.state);
      showToast(`Penyedia tunnel diubah ke ${sel.options[sel.selectedIndex]?.text || provider}.`);
    } catch (err) {
      showToast(err.message);
      refreshState();
    } finally {
      sel.disabled = Boolean(state.data?.tunnel?.named_mode);
    }
  });

  $("#form-executor-settings")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const allowedRaw = $("#input-allowed-workspaces")?.value || "";
    const allowed_workspaces = allowedRaw
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    const fbRaw = $("#input-opencode-fallback")?.value || "";
    const opencode_fallback_models = fbRaw
      .split(/[\r\n,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const payload = {
      default_executor: $("#settings-executor")?.value || "auto",
      auto_model_routing: Boolean($("#toggle-auto-model")?.checked),
      agy_quota_threshold: Number($("#input-agy-threshold")?.value ?? 10),
      allowed_workspaces,
      opencode_fallback_models,
      opencode_auto_fallback_executor: Boolean($("#toggle-opencode-auto-fallback")?.checked),
      opencode_free_only: Boolean($("#toggle-opencode-free-only")?.checked),
    };
    try {
      const res = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (res.state) renderState(res.state);
      showToast("Kebijakan eksekutor & routing model disimpan.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $$(".log-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeLogTab = btn.dataset.logTab || "mcp";
      updateLogTabView();
    });
  });

  $("#btn-refresh-logs")?.addEventListener("click", () => refreshState());

  $("#btn-theme").addEventListener("click", async () => {
    const current = document.documentElement.getAttribute("data-theme") || "light";
    const next = current === "dark" ? "light" : "dark";
    applyTheme(next);
    try {
      await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({ theme: next }),
      });
    } catch {
      /* theme applied locally even if save fails */
    }
  });

  // Board selector, scalable palette & creator
  $("#board-select").addEventListener("change", (ev) => {
    switchToBoard(Number(ev.target.value) || 1);
  });

  $("#btn-board-picker").addEventListener("click", () => {
    if (state.boardPickerOpen) closeBoardPicker();
    else openBoardPicker();
  });
  $("#btn-close-board-picker").addEventListener("click", closeBoardPicker);
  $("#board-picker-backdrop").addEventListener("click", closeBoardPicker);
  $("#board-picker-search").addEventListener("input", (ev) => {
    state.boardPickerQuery = ev.target.value || "";
    renderBoardPickerList();
  });
  for (const tabBtn of $$(".bp-tab")) {
    tabBtn.addEventListener("click", () => {
      state.boardPickerTab = tabBtn.dataset.bpTab || "active";
      renderBoardPickerList();
    });
  }
  $("#btn-bp-new-board").addEventListener("click", () => {
    closeBoardPicker();
    if (state.activeTab !== "tasks") switchTab("tasks");
    populateProjectSelects();
    toggleInlineForm("#form-new-board", "#btn-toggle-new-board", true);
  });

  $("#btn-toggle-new-board").addEventListener("click", () => toggleInlineForm("#form-new-board", "#btn-toggle-new-board"));
  $("#btn-cancel-board").addEventListener("click", () => toggleInlineForm("#form-new-board", "#btn-toggle-new-board", false));
  $("#btn-cancel-board-2").addEventListener("click", () => toggleInlineForm("#form-new-board", "#btn-toggle-new-board", false));

  // Global click dismisses floating right-click context menu
  document.addEventListener("click", (ev) => {
    const menu = $("#sidebar-context-menu");
    if (menu && !menu.hidden && !menu.contains(ev.target)) {
      closeSidebarContextMenu();
    }
  });
  window.addEventListener("scroll", closeSidebarContextMenu, true);
  window.addEventListener("resize", closeSidebarContextMenu);

  // Sidebar v4.2 clean Board Aktif card opens active board in Task Board
  $("#sidebar-active-board-card")?.addEventListener("click", () => {
    state.activeProjectFilterId = null;
    switchTab("tasks");
  });
  // Context-aware topbar buttons
  $("#btn-hdr-new-project")?.addEventListener("click", () => {
    openCrudDialog({
      mode: "create_project",
      title: "Buat Project Baru",
      nameLabel: "Nama Project",
      namePlaceholder: "Contoh: ERP Apps",
      showDescription: true,
      confirmLabel: "Buat Project",
    });
  });
  $("#btn-hdr-new-board")?.addEventListener("click", () => {
    state.activeProjectFilterId = null;
    switchTab("tasks");
    populateProjectSelects();
    toggleInlineForm("#form-new-board", "#btn-toggle-new-board", true);
  });
  $("#btn-hdr-switch-board")?.addEventListener("click", () => {
    if (state.boardPickerOpen) closeBoardPicker();
    else openBoardPicker();
  });
  $("#btn-hdr-new-task")?.addEventListener("click", () => {
    toggleInlineForm("#form-new-task", "#btn-toggle-new-task", true);
  });
  $("#btn-hdr-oc-refresh")?.addEventListener("click", () => loadOpenCodeOverview(false));
  $("#btn-hdr-oc-sync")?.addEventListener("click", async () => {
    await loadOpenCodeOverview(true);
    showToast("Daftar model free-tier OpenCode disinkronkan.");
  });
  $("#btn-hdr-skills-refresh")?.addEventListener("click", () => $("#btn-refresh-skills")?.click());
  $("#btn-hdr-check-update")?.addEventListener("click", () => checkAppUpdate(true));
  $("#filter-sort")?.addEventListener("change", (ev) => {
    state.taskSort = ev.target.value || "updated";
    try { localStorage.setItem("relayswitcher_task_sort", state.taskSort); } catch { /* ignore */ }
    renderBoardContent();
  });
  $("#btn-sidebar-board-search")?.addEventListener("click", () => {
    if (state.boardPickerOpen) closeBoardPicker();
    else openBoardPicker();
  });
  $("#btn-projects-new-project")?.addEventListener("click", () => {
    openCrudDialog({
      mode: "create_project",
      title: "Buat Project Baru",
      nameLabel: "Nama Project",
      namePlaceholder: "Contoh: ERP Apps",
      showDescription: true,
      confirmLabel: "Buat Project",
    });
  });
  $("#btn-projects-new-board")?.addEventListener("click", () => {
    state.activeProjectFilterId = null;
    switchTab("tasks");
    populateProjectSelects();
    toggleInlineForm("#form-new-board", "#btn-toggle-new-board", true);
  });
  $("#projects-search")?.addEventListener("input", (ev) => {
    state.projectsSearch = ev.target.value || "";
    renderProjectsDirectory();
  });
  $$(".proj-filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.projectsFilter = btn.dataset.projFilter || "active";
      $$(".proj-filter-btn").forEach((b) => {
        const sel = b === btn;
        b.classList.toggle("is-selected", sel);
        b.setAttribute("aria-pressed", String(sel));
      });
      renderProjectsDirectory();
    });
  });
  $("#btn-oc-refresh")?.addEventListener("click", () => loadOpenCodeOverview(false));
  $("#btn-oc-sync-free")?.addEventListener("click", async () => {
    await loadOpenCodeOverview(true);
    showToast("Daftar model free-tier OpenCode disinkronkan.");
  });
  $("#btn-oc-models-refresh")?.addEventListener("click", () => loadOpenCodeOverview(true));

  // Gemini Web/Desktop 2-Window Quota Tracker (honest manual/429 tracker, no cookie scraping)
  $("#form-gemini-quota")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const rawCurPct = ($("#gem-input-current-pct")?.value || "").trim();
    const rawCurReset = ($("#gem-input-current-reset")?.value || "").trim();
    const rawWkPct = ($("#gem-input-weekly-pct")?.value || "").trim();
    const rawWkReset = ($("#gem-input-weekly-reset")?.value || "").trim();
    const body = {
      plan_tier: $("#gem-input-tier")?.value || "ai_pro",
      current_used_pct: rawCurPct === "" ? 0 : Number(rawCurPct),
      current_reset_at: rawCurReset ? new Date(rawCurReset).toISOString() : null,
      weekly_used_pct: rawWkPct === "" ? 0 : Number(rawWkPct),
      weekly_reset_at: rawWkReset ? new Date(rawWkReset).toISOString() : null,
      note: ($("#gem-input-note")?.value || "").trim(),
    };
    try {
      const res = await apiFetch("/api/gemini/quota", {
        method: "POST",
        body: JSON.stringify(body),
      });
      state.geminiQuota = res?.gemini_quota || res?.quota || res;
      renderGeminiQuota(state.geminiQuota, state.agyCapabilities);
      showToast("Batas penggunaan Gemini disimpan.");
    } catch (err) {
      showToast(err.message);
    }
  });
  $("#btn-gem-mark-429")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/gemini/quota", {
        method: "POST",
        body: JSON.stringify({ action: "record_429", scope: "current", note: "HTTP 429 / Limit tercatat manual" }),
      });
      state.geminiQuota = res?.gemini_quota || res?.quota || res;
      renderGeminiQuota(state.geminiQuota, state.agyCapabilities);
      showToast("Event limit 429 Gemini dicatat.");
    } catch (err) {
      showToast(err.message);
    }
  });
  $("#btn-gem-reset-current")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/gemini/quota", {
        method: "POST",
        body: JSON.stringify({ action: "mark_reset", scope: "current" }),
      });
      state.geminiQuota = res?.gemini_quota || res?.quota || res;
      renderGeminiQuota(state.geminiQuota, state.agyCapabilities);
      showToast("Penggunaan saat ini direset ke 0%.");
    } catch (err) {
      showToast(err.message);
    }
  });
  $("#btn-gem-reset-weekly")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/gemini/quota", {
        method: "POST",
        body: JSON.stringify({ action: "mark_reset", scope: "weekly" }),
      });
      state.geminiQuota = res?.gemini_quota || res?.quota || res;
      renderGeminiQuota(state.geminiQuota, state.agyCapabilities);
      showToast("Batas mingguan direset ke 0%.");
    } catch (err) {
      showToast(err.message);
    }
  });
  $("#btn-check-update")?.addEventListener("click", () => checkAppUpdate(true));
  $("#btn-update-banner-dismiss")?.addEventListener("click", () => {
    try {
      if (state.latestUpdateVersion) {
        sessionStorage.setItem("relayswitcher_dismissed_update", state.latestUpdateVersion);
      }
    } catch {
      /* ignore storage errors */
    }
    if ($("#update-banner")) $("#update-banner").hidden = true;
  });

  // Auto-recheck updates when browser regains internet connectivity (debounced 2s)
  let onlineUpdateTimer = null;
  window.addEventListener("online", () => {
    if (onlineUpdateTimer) clearTimeout(onlineUpdateTimer);
    onlineUpdateTimer = setTimeout(() => {
      apiFetch("/api/update/check?trigger=online")
        .then((res) => renderAppUpdateStatus(res))
        .catch(() => {});
    }, 2000);
  });
  $("#btn-deps-refresh")?.addEventListener("click", () => loadDependenciesStatus(true));
  $("#btn-dep-install-cf")?.addEventListener("click", () => installCloudflaredOneClick());
  $("#btn-dep-config-oc")?.addEventListener("click", () => configureOpenCodeMcp());
  $("#btn-swarm-refresh")?.addEventListener("click", () => loadSwarmRuns());
  $$(".oc-filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.opencodeFilter = btn.dataset.ocFilter || "all";
      $$(".oc-filter-btn").forEach((b) => {
        const sel = b === btn;
        b.classList.toggle("is-selected", sel);
        b.setAttribute("aria-pressed", String(sel));
      });
      renderOpenCodeSessions();
    });
  });
  $("#btn-oc-log-refresh")?.addEventListener("click", () => {
    if (state.opencodeLogTaskId !== null) openOpenCodeLog(state.opencodeLogTaskId);
  });
  $("#btn-oc-log-copy")?.addEventListener("click", () => {
    copyText(state.opencodeLogText || "", "Log sesi OpenCode disalin.");
  });
  $("#btn-oc-log-close")?.addEventListener("click", () => {
    state.opencodeLogTaskId = null;
    if ($("#oc-log-card")) $("#oc-log-card").hidden = true;
  });
  $("#btn-diagnose-tunnel")?.addEventListener("click", () => runTunnelDiagnose());
  $("#btn-close-crud-dialog")?.addEventListener("click", closeCrudDialog);
  $("#btn-cancel-crud-dialog")?.addEventListener("click", closeCrudDialog);
  $("#sidebar-crud-backdrop")?.addEventListener("click", closeCrudDialog);
  $("#form-sidebar-crud")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const ctx = state.crudDialogContext;
    if (!ctx) return;
    const name = ($("#crud-input-name")?.value || "").trim();
    const desc = ($("#crud-input-desc")?.value || "").trim();
    try {
      if (ctx.mode === "create_project") {
        if (!name) return;
        await apiFetch("/api/projects", { method: "POST", body: JSON.stringify({ name, description: desc }) });
        showToast(`Project "${name}" dibuat.`);
      } else if (ctx.mode === "rename_project") {
        if (!name) return;
        await apiFetch(`/api/projects/${ctx.projectId}`, {
          method: "PATCH",
          body: JSON.stringify({ name, description: desc }),
        });
        showToast(`Project diperbarui menjadi "${name}".`);
      } else if (ctx.mode === "delete_project") {
        const qs = ctx.forceDelete ? "?force=true" : "";
        await apiFetch(`/api/projects/${ctx.projectId}${qs}`, { method: "DELETE" });
        if (Number(state.activeProjectFilterId) === Number(ctx.projectId)) {
          state.activeProjectFilterId = null;
        }
        showToast(`Project "${ctx.projectName}" dihapus.`);
      } else if (ctx.mode === "delete_board") {
        const qs = ctx.forceDelete ? "?force=true" : "";
        await apiFetch(`/api/boards/${ctx.boardId}${qs}`, { method: "DELETE" });
        if (Number(state.activeBoardId) === Number(ctx.boardId)) {
          state.activeBoardId = 1;
        }
        showToast(`Board "${ctx.boardName}" dihapus.`);
      }
      closeCrudDialog();
      await refreshState();
      await loadBoardsAndTasks(state.activeBoardId);
    } catch (err) {
      showToast(err.message);
    }
  });
  $("#btn-exit-project-scope")?.addEventListener("click", () => {
    state.activeProjectFilterId = null;
    loadBoardsAndTasks(state.activeBoardId);
  });
  $("#skills-search")?.addEventListener("input", (ev) => {
    state.skillsQuery = ev.target.value || "";
    renderSkillsCatalog();
  });
  $("#skills-provider-filter")?.addEventListener("change", (ev) => {
    state.skillsProvider = ev.target.value || "";
    renderSkillsCatalog();
  });
  $("#btn-refresh-skills")?.addEventListener("click", async () => {
    await loadSkillsCatalog(true);
    await refreshState();
    showToast("Katalog skill lokal berhasil dipindai ulang.");
  });
  $("#btn-sidebar-quota-refresh")?.addEventListener("click", () => triggerAgyRefresh());
  $("#btn-refresh-agy-cap")?.addEventListener("click", () => triggerAgyRefresh());
  $("#cap-model-search")?.addEventListener("input", (ev) => {
    state.modelSearchQuery = ev.target.value || "";
    renderAgyCapabilitiesCard(state.agyCapabilities, state.data?.quota_guard_last || null, state.data);
  });
  $("#btn-reset-filters")?.addEventListener("click", () => {
    state.priorityFilter = "all";
    state.featureFilter = "";
    state.roleFilter = "";
    state.searchFilter = "";
    $$(".filter-btn").forEach((b) => b.classList.toggle("is-selected", b.dataset.priority === "all"));
    if ($("#filter-feature")) $("#filter-feature").value = "";
    if ($("#filter-role")) $("#filter-role").value = "";
    if ($("#filter-search")) $("#filter-search").value = "";
    renderRoleOwnershipStrip();
    renderBoardContent();
    $("#filter-search")?.focus();
  });

  // Project dropdowns reveal new project name input
  const wireProjectToggle = (selId, wrapId, inputId) => {
    $(selId)?.addEventListener("change", (ev) => {
      const isNew = ev.target.value === "__new__";
      const wrap = $(wrapId);
      if (wrap) wrap.hidden = !isNew;
      if (isNew) $(inputId)?.focus();
    });
  };
  wireProjectToggle("#new-board-project", "#new-board-new-project-wrap", "#new-board-new-project");
  wireProjectToggle("#edit-board-project", "#edit-board-new-project-wrap", "#edit-board-new-project");

  // Edit active board (rename, project, phase, goal, default executor)
  const openEditBoard = (show) => {
    const form = $("#form-edit-board");
    const trigger = $("#btn-toggle-edit-board");
    if (!form || !trigger) return;
    const next = typeof show === "boolean" ? show : form.hidden;
    form.hidden = !next;
    trigger.setAttribute("aria-expanded", String(next));
    if (next) {
      $("#form-new-board").hidden = true;
      $("#btn-toggle-new-board").setAttribute("aria-expanded", "false");
      $("#form-new-task").hidden = true;
      $("#btn-toggle-new-task").setAttribute("aria-expanded", "false");
      const b = state.activeBoard || state.boards.find((x) => Number(x.id) === Number(state.activeBoardId));
      $("#edit-board-name").value = b?.name || "";
      $("#edit-board-goal").value = b?.goal || "";
      $("#edit-board-executor").value = b?.default_executor || "auto";
      if ($("#edit-board-workspace")) $("#edit-board-workspace").value = b?.workspace_path || "";
      if ($("#edit-board-phase")) $("#edit-board-phase").value = b?.phase_label || "";
      populateProjectSelects();
      if ($("#edit-board-project")) {
        $("#edit-board-project").value = b?.project_id ? String(b.project_id) : "";
      }
      if ($("#edit-board-new-project-wrap")) $("#edit-board-new-project-wrap").hidden = true;
      if ($("#edit-board-new-project")) $("#edit-board-new-project").value = "";
      const projSel = $("#edit-board-agy-project");
      if (projSel) {
        const curPid = b?.agy_project_id || "";
        projSel.innerHTML = '<option value="">Default (Conversations)</option>';
        if (curPid) {
          const curOpt = document.createElement("option");
          curOpt.value = curPid;
          curOpt.textContent = `Project ${curPid.slice(0, 8)}...`;
          curOpt.selected = true;
          projSel.appendChild(curOpt);
        }
        apiFetch("/api/antigravity/projects")
          .then((res) => {
            if (!res || !Array.isArray(res.projects)) return;
            projSel.innerHTML = '<option value="">Default (Conversations)</option>';
            for (const p of res.projects) {
              const opt = document.createElement("option");
              opt.value = p.id;
              const sample = (p.sample_titles && p.sample_titles[0]) ? ` (${p.sample_titles[0].slice(0, 28)})` : "";
              opt.textContent = `${p.id.slice(0, 8)}${sample}`;
              if (p.id === curPid) opt.selected = true;
              projSel.appendChild(opt);
            }
            if (curPid && !Array.from(projSel.options).some((o) => o.value === curPid)) {
              const opt = document.createElement("option");
              opt.value = curPid;
              opt.textContent = curPid;
              opt.selected = true;
              projSel.appendChild(opt);
            }
          })
          .catch(() => {});
      }
      $("#edit-board-name").focus();
    }
  };
  $("#btn-toggle-edit-board")?.addEventListener("click", () => openEditBoard());
  $("#btn-cancel-edit-board")?.addEventListener("click", () => openEditBoard(false));
  $("#btn-cancel-edit-board-2")?.addEventListener("click", () => openEditBoard(false));
  $("#form-edit-board")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const boardId = state.activeBoardId || 1;
    const name = $("#edit-board-name").value.trim();
    if (!name) return;
    const goal = $("#edit-board-goal").value.trim();
    const default_executor = $("#edit-board-executor").value || "auto";
    const agy_project_id = $("#edit-board-agy-project")?.value || "";
    const workspace_path = $("#edit-board-workspace")?.value.trim() ?? "";
    const phase_label = $("#edit-board-phase")?.value.trim() ?? "";
    let projectVal = $("#edit-board-project")?.value || "";
    try {
      let project_id = null;
      if (projectVal === "__new__") {
        const newProjName = ($("#edit-board-new-project")?.value || "").trim();
        if (!newProjName) {
          showToast("Masukkan nama project baru.");
          return;
        }
        const pRes = await apiFetch("/api/projects", {
          method: "POST",
          body: JSON.stringify({ name: newProjName }),
        });
        project_id = pRes.id || pRes.project?.id || null;
      } else if (projectVal) {
        project_id = Number(projectVal);
      }
      await apiFetch(`/api/boards/${boardId}`, {
        method: "PATCH",
        body: JSON.stringify({ name, goal, default_executor, agy_project_id, workspace_path, project_id, phase_label }),
      });
      openEditBoard(false);
      showToast(`Board diperbarui menjadi "${name}".`);
      await refreshState();
      await loadBoardsAndTasks(boardId);
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#form-new-board").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const name = $("#new-board-name").value.trim();
    if (!name) return;
    const goal = $("#new-board-goal").value.trim();
    const wip = Number($("#new-board-wip").value) || 3;
    const phase_label = $("#new-board-phase")?.value.trim() || "";
    const projectVal = $("#new-board-project")?.value || "";
    try {
      let project_id = null;
      if (projectVal === "__new__") {
        const newProjName = ($("#new-board-new-project")?.value || "").trim();
        if (!newProjName) {
          showToast("Masukkan nama project baru.");
          return;
        }
        const pRes = await apiFetch("/api/projects", {
          method: "POST",
          body: JSON.stringify({ name: newProjName }),
        });
        project_id = pRes.id || pRes.project?.id || null;
      } else if (projectVal) {
        project_id = Number(projectVal);
      }
      const res = await apiFetch("/api/boards", {
        method: "POST",
        body: JSON.stringify({ name, goal, wip_in_progress: wip, project_id, phase_label }),
      });
      $("#form-new-board").reset();
      $("#new-board-wip").value = "3";
      if ($("#new-board-new-project-wrap")) $("#new-board-new-project-wrap").hidden = true;
      toggleInlineForm("#form-new-board", "#btn-toggle-new-board", false);
      const createdId = res.board?.id || res.id || null;
      showToast(`Board "${name}" dibuat.`);
      await refreshState();
      await loadBoardsAndTasks(createdId);
    } catch (err) {
      showToast(err.message);
    }
  });

  // Task creator
  $("#btn-toggle-new-task").addEventListener("click", () => toggleInlineForm("#form-new-task", "#btn-toggle-new-task"));
  $("#btn-empty-create-task").addEventListener("click", () => toggleInlineForm("#form-new-task", "#btn-toggle-new-task", true));
  $("#btn-cancel-task").addEventListener("click", () => toggleInlineForm("#form-new-task", "#btn-toggle-new-task", false));
  $("#btn-cancel-task-2").addEventListener("click", () => toggleInlineForm("#form-new-task", "#btn-toggle-new-task", false));

  $("#form-new-task").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const title = $("#new-task-title").value.trim();
    if (!title) return;
    const subtasksRaw = $("#new-task-subtasks").value || "";
    const subtasks = subtasksRaw
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);

    const payload = {
      title,
      board_id: state.activeBoardId || 1,
      column: $("#new-task-column").value || "planned",
      feature_tag: $("#new-task-feature").value.trim(),
      story_points: Number($("#new-task-sp").value) || 0,
      priority: $("#new-task-priority").value || "normal",
      assigned_agent: $("#new-task-agent").value.trim(),
      executor: $("#new-task-executor")?.value || "auto",
      model: $("#new-task-model")?.value || "",
      thinking_level: $("#new-task-thinking")?.value || "",
      instructions: $("#new-task-instructions").value.trim(),
      subtasks,
      auto_dispatch: Boolean($("#new-task-autodispatch").checked),
    };

    try {
      const res = await apiFetch("/api/tasks", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      $("#form-new-task").reset();
      $("#new-task-sp").value = "1";
      $("#new-task-priority").value = "normal";
      $("#new-task-column").value = "planned";
      toggleInlineForm("#form-new-task", "#btn-toggle-new-task", false);
      const tid = res.task?.id || res.id;
      showToast(tid ? `Task #${tid} dibuat.` : "Task baru dibuat.");
      await loadBoardsAndTasks(state.activeBoardId);
      await refreshState();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Export Obsidian (.md)
  $("#btn-export-obsidian").addEventListener("click", async () => {
    const boardId = state.activeBoardId || 1;
    const btn = $("#btn-export-obsidian");
    btn.disabled = true;
    try {
      const res = await apiFetch(`/api/boards/${boardId}/export-obsidian`, { method: "POST" });
      const targetPath = res.export_dir || res.path || res.vault_dir || "obsidian_vault";
      const count = typeof res.count === "number" ? ` (${res.count} file)` : "";
      showToast(`Obsidian export selesai${count}: ${targetPath}`);
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  $("#btn-refresh-tasks").addEventListener("click", () => loadBoardsAndTasks(state.activeBoardId));
  $("#btn-copy-sample-prompt").addEventListener("click", () =>
    copyText($("#sample-prompt-text").textContent, "Contoh prompt disalin.")
  );

  // Filters & view toggle
  $$(".filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.priorityFilter = btn.dataset.priority || "all";
      $$(".filter-btn").forEach((b) => b.classList.toggle("is-selected", b === btn));
      renderBoardContent();
    });
  });

  $("#filter-feature").addEventListener("change", (ev) => {
    state.featureFilter = ev.target.value || "";
    renderBoardContent();
  });

  $("#filter-role").addEventListener("change", (ev) => {
    state.roleFilter = ev.target.value || "";
    renderRoleOwnershipStrip();
    renderBoardContent();
  });

  $("#filter-search")?.addEventListener("input", (ev) => {
    state.searchFilter = (ev.target.value || "").trim();
    renderBoardContent();
  });

  $("#btn-toggle-density")?.addEventListener("click", () => {
    state.compactMode = !state.compactMode;
    try { localStorage.setItem("relayswitcher_compact", state.compactMode ? "1" : "0"); } catch { /* ignore */ }
    const btn = $("#btn-toggle-density");
    if (btn) {
      btn.classList.toggle("is-active", state.compactMode);
      btn.setAttribute("aria-pressed", String(state.compactMode));
    }
    renderBoardContent();
  });

  $("#inspector-executor-select")?.addEventListener("change", async (ev) => {
    if (!state.inspectorTaskId) return;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}`, {
        method: "PATCH",
        body: JSON.stringify({ executor: ev.target.value || "auto" }),
      });
      await loadBoardsAndTasks(state.activeBoardId);
      const lbl = $("#btn-dispatch-label");
      if (lbl) lbl.textContent = dispatchLabelFor(ev.target.value || "auto");
      showToast("Eksekutor task diperbarui.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#inspector-role-select").addEventListener("change", async (ev) => {
    if (!state.inspectorTaskId) return;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}`, {
        method: "PATCH",
        body: JSON.stringify({ assigned_agent: ev.target.value || "" }),
      });
      await loadBoardsAndTasks(state.activeBoardId);
      showToast("Role spesialis diperbarui.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $$(".view-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.taskViewMode = btn.dataset.view || "kanban";
      $$(".view-btn").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("is-selected", active);
        b.setAttribute("aria-pressed", String(active));
      });
      renderBoardContent();
    });
  });

  // Inspector controls
  $("#btn-close-inspector").addEventListener("click", closeInspector);
  $("#inspector-backdrop").addEventListener("click", closeInspector);

  $("#inspector-column-select").addEventListener("change", async (ev) => {
    if (!state.inspectorTaskId) return;
    await moveTaskToColumn(state.inspectorTaskId, ev.target.value);
  });

  const saveInspectorModel = async () => {
    if (!state.inspectorTaskId) return;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}`, {
        method: "PATCH",
        body: JSON.stringify({
          model: $("#inspector-model-select")?.value || "",
          thinking_level: $("#inspector-thinking-select")?.value || "",
        }),
      });
      await loadBoardsAndTasks(state.activeBoardId);
      showToast("Model dan thinking level task diperbarui.");
    } catch (err) {
      showToast(err.message);
      if (state.inspectorTask) renderInspector(state.inspectorTask);
    }
  };
  $("#inspector-model-select")?.addEventListener("change", saveInspectorModel);
  $("#inspector-thinking-select")?.addEventListener("change", saveInspectorModel);

  $("#form-add-reference")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!state.inspectorTaskId) return;
    const payload = {
      kind: $("#input-ref-kind")?.value || "document",
      name: ($("#input-ref-name")?.value || "").trim(),
      location: ($("#input-ref-location")?.value || "").trim(),
      description: ($("#input-ref-desc")?.value || "").trim(),
    };
    if (!payload.name || !payload.location) return;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}/references`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      $("#form-add-reference").reset();
      showToast("Referensi ditambahkan.");
      await refreshInspectorTask(state.inspectorTaskId);
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#btn-dispatch-task").addEventListener("click", async () => {
    if (!state.inspectorTaskId) return;
    const btn = $("#btn-dispatch-task");
    const lbl = $("#btn-dispatch-label");
    btn.disabled = true;
    lbl.textContent = "Mengirim...";
    try {
      const res = await apiFetch(`/api/tasks/${state.inspectorTaskId}/dispatch`, {
        method: "POST",
        body: JSON.stringify({
          model: $("#inspector-model-select")?.value || "auto",
          thinking_level: $("#inspector-thinking-select")?.value || "",
          role: $("#inspector-role-select")?.value || "",
          use_swarm: Boolean($("#inspector-use-swarm")?.checked),
        }),
      });
      const convId = res.conversation_id ? ` (${String(res.conversation_id).slice(0, 8)})` : "";
      const execTarget =
        res.executor === "opencode"
          ? `OpenCode (${res.agent || "agent"})`
          : res.executor === "gemini"
            ? "Gemini (work order)"
            : "Antigravity Desktop";
      showToast(`Task #${state.inspectorTaskId} dikirim ke ${execTarget}${convId}.`);
      await loadBoardsAndTasks(state.activeBoardId);
      await refreshState();
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      lbl.textContent = dispatchLabelFor($("#inspector-executor-select")?.value || "auto");
    }
  });

  $$(".inspector-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchInspectorTab(btn.dataset.itab));
  });

  $("#form-add-subtask").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!state.inspectorTaskId) return;
    const input = $("#input-new-subtask");
    const title = input.value.trim();
    if (!title) return;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}/subtasks`, {
        method: "POST",
        body: JSON.stringify({ title }),
      });
      input.value = "";
      await loadBoardsAndTasks(state.activeBoardId);
    } catch (err) {
      showToast(err.message);
    }
  });

  const doReview = async (verdict) => {
    if (!state.inspectorTaskId) return;
    const feedback = $("#input-review-feedback").value.trim();
    const revRaw = ($("#input-revision-subtasks")?.value || "").trim();
    const revision_subtasks = revRaw
      ? revRaw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
      : [];
    const auto_redispatch = Boolean($("#input-auto-redispatch")?.checked);
    try {
      const res = await apiFetch(`/api/tasks/${state.inspectorTaskId}/review`, {
        method: "POST",
        body: JSON.stringify({
          verdict,
          feedback,
          revision_subtasks: verdict === "changes_requested" ? revision_subtasks : undefined,
          auto_redispatch: verdict === "changes_requested" ? auto_redispatch : false,
        }),
      });
      $("#input-review-feedback").value = "";
      if ($("#input-revision-subtasks")) $("#input-revision-subtasks").value = "";
      if (verdict === "approved") {
        showToast("Final Deal disetujui. Task dipindah ke Done.");
      } else if (res.redispatch?.ok) {
        showToast("Revisi dibuat & otomatis dikirim ulang ke Antigravity.");
      } else {
        showToast("Permintaan revisi dikirim.");
      }
      await loadBoardsAndTasks(state.activeBoardId);
      await refreshState();
    } catch (err) {
      showToast(err.message);
    }
  };
  $("#btn-review-approve").addEventListener("click", () => doReview("approved"));
  $("#btn-review-revise").addEventListener("click", () => doReview("changes_requested"));

  // Notes (Obsidian)
  $$(".notes-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.notesMode = btn.dataset.notesMode || "split";
      $("#notes-workspace").dataset.mode = state.notesMode;
      $$(".notes-mode-btn").forEach((b) => b.classList.toggle("is-selected", b === btn));
    });
  });

  $("#inspector-notes-input").addEventListener("input", updateNotesPreview);

  $("#btn-save-notes").addEventListener("click", async () => {
    if (!state.inspectorTaskId) return;
    const notesMd = $("#inspector-notes-input").value;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}`, {
        method: "PATCH",
        body: JSON.stringify({ notes_md: notesMd }),
      });
      showToast("Catatan Markdown disimpan.");
      await loadBoardsAndTasks(state.activeBoardId);
    } catch (err) {
      showToast(err.message);
    }
  });

  // Messages
  $("#form-add-message").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!state.inspectorTaskId) return;
    const ta = $("#input-new-message");
    const content = ta.value.trim();
    if (!content) return;
    try {
      await apiFetch(`/api/tasks/${state.inspectorTaskId}/messages`, {
        method: "POST",
        body: JSON.stringify({ sender: "user", content }),
      });
      ta.value = "";
      await refreshInspectorTask(state.inspectorTaskId);
      showToast("Pesan ditambahkan.");
    } catch (err) {
      showToast(err.message);
    }
  });

  // Delete task (two-step confirmation)
  $("#btn-delete-task").addEventListener("click", async () => {
    if (!state.inspectorTaskId) return;
    if (state.pendingDeleteId !== state.inspectorTaskId) {
      state.pendingDeleteId = state.inspectorTaskId;
      $("#btn-delete-task").textContent = "Konfirmasi Hapus Task";
      return;
    }
    const idToDelete = state.inspectorTaskId;
    try {
      await apiFetch(`/api/tasks/${idToDelete}`, { method: "DELETE" });
      closeInspector();
      showToast(`Task #${idToDelete} dihapus.`);
      await loadBoardsAndTasks(state.activeBoardId);
      await refreshState();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Settings & Logs
  $("#toggle-startup").addEventListener("change", async (ev) => {
    const checked = ev.target.checked;
    try {
      const res = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({ startup_enabled: checked }),
      });
      renderState(res.state);
      showToast(checked ? "Relay akan berjalan saat Windows dimulai." : "Startup otomatis dimatikan.");
    } catch (err) {
      ev.target.checked = !checked;
      showToast(err.message);
    }
  });

  $("#btn-toggle-tunnel").addEventListener("click", async () => {
    const stopped = state.data?.tunnel?.state === "stopped";
    try {
      const endpoint = stopped ? "/api/tunnel/restart" : "/api/tunnel/stop";
      const res = await apiFetch(endpoint, { method: "POST" });
      renderState(res.state);
      showToast(stopped ? "Memulai Cloudflare Tunnel..." : "Tunnel dihentikan.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#btn-open-folder").addEventListener("click", async () => {
    try {
      await apiFetch("/api/open-folder", { method: "POST" });
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#form-named-tunnel").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const errEl = $("#named-tunnel-error");
    errEl.hidden = true;
    const host = $("#input-hostname").value.trim();
    const token = $("#input-tunnel-token").value.trim();
    const hasExisting = Boolean(state.data?.tunnel?.has_named_token);

    if (host && !token && !hasExisting) {
      errEl.textContent = "Masukkan Cloudflare Tunnel Token untuk hostname tersebut.";
      errEl.hidden = false;
      return;
    }
    if (!host && token) {
      errEl.textContent = "Masukkan Hostname Domain HTTPS (contoh: mcp.domainanda.com).";
      errEl.hidden = false;
      return;
    }

    try {
      const res = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          named_tunnel_hostname: host,
          named_tunnel_token: token ? token : hasExisting && host ? "__KEEP__" : "",
        }),
      });
      $("#input-tunnel-token").value = "";
      renderState(res.state);
      showToast("Pengaturan tunnel disimpan dan diterapkan.");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.hidden = false;
    }
  });

  $("#btn-clear-named").addEventListener("click", async () => {
    $("#named-tunnel-error").hidden = true;
    $("#input-hostname").value = "";
    $("#input-tunnel-token").value = "";
    try {
      const res = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({ named_tunnel_hostname: "", named_tunnel_token: "" }),
      });
      renderState(res.state);
      showToast("Kembali ke mode Quick Tunnel otomatis.");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("#btn-copy-logs").addEventListener("click", () => {
    const lines = (state.data?.logs || []).map((l) => `${l.time} [${l.level}] ${l.message}`).join("\n");
    copyText(lines, "Log koneksi disalin.");
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  // Hydrate persisted toolbar/view preferences
  if ($("#filter-sort")) $("#filter-sort").value = state.taskSort || "updated";
  const densBtn = $("#btn-toggle-density");
  if (densBtn) {
    densBtn.classList.toggle("is-active", Boolean(state.compactMode));
    densBtn.setAttribute("aria-pressed", String(Boolean(state.compactMode)));
  }
  $$(".view-btn").forEach((b) => {
    const isSel = b.dataset.view === state.taskViewMode;
    b.classList.toggle("is-selected", isSel);
    b.setAttribute("aria-pressed", String(isSel));
  });
  const savedTab = (() => {
    try { return localStorage.getItem("relayswitcher_active_tab") || ""; } catch { return ""; }
  })();
  const validTabs = ["connect", "projects", "tasks", "opencode", "logs", "skills", "settings"];
  const initialTab = validTabs.includes(savedTab) ? savedTab : "connect";
  switchTab(initialTab);

  loadRoles();
  refreshState();
  loadDependenciesStatus();
  apiFetch("/api/boards")
    .then((res) => {
      if (Array.isArray(res?.boards)) {
        state.boards = res.boards;
        if (res.default_board_id) state.defaultBoardId = Number(res.default_board_id);
        if (!state.activeBoardId || !state.boards.some((b) => Number(b.id) === Number(state.activeBoardId))) {
          state.activeBoardId = state.defaultBoardId || Number(state.boards.find(isBoardActive)?.id || state.boards[0]?.id || 1);
        }
        renderSidebarProjectTree();
      }
    })
    .catch(() => {});
  connectBoardWebSocket();
  setInterval(refreshState, 4000);
});
