/* ============================================================
   NEXUS INTERNAL DASHBOARD — app.js
   ============================================================ */

// ============================================================
// 1. THEME TOGGLE
// ============================================================

const THEME_KEY = "nexus-theme";

function getTheme() {
  return localStorage.getItem(THEME_KEY) || "light";
}

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem(THEME_KEY, theme);
  const btn = document.getElementById("themeToggle");
  if (btn) btn.textContent = theme === "dark" ? "☀️" : "🌙";
}

// Apply on load (also done inline in base.html to prevent flash)
document.addEventListener("DOMContentLoaded", () => {
  setTheme(getTheme());

  const toggleBtn = document.getElementById("themeToggle");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      setTheme(getTheme() === "dark" ? "light" : "dark");
    });
  }

  // ============================================================
  // 2. ACTIVE NAV HIGHLIGHTING & EXPANDABLE SUBMENUS
  // ============================================================
  const currentPath = window.location.pathname;
  const matchesNavPath = (el) => {
    const linkPath = el.getAttribute("data-path");
    const aliases = (el.getAttribute("data-aliases") || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const candidates = [linkPath, ...aliases];
    return candidates.some((candidate) =>
      candidate === "/"
        ? currentPath === "/"
        : currentPath === candidate || currentPath.startsWith(candidate + "/")
    );
  };

  document.querySelectorAll(".nav-item[data-path], .nav-subitem[data-path]").forEach((link) => {
    if (matchesNavPath(link)) {
      link.classList.add("active");
      const parentGroup = link.closest(".nav-group");
      if (parentGroup) {
        parentGroup.classList.add("open", "has-active");
        const toggle = parentGroup.querySelector(".nav-group-toggle");
        if (toggle) toggle.setAttribute("aria-expanded", "true");
      }
    }
  });

  document.querySelectorAll(".nav-group-toggle").forEach((toggle) => {
    toggle.addEventListener("click", () => {
      const group = toggle.closest(".nav-group");
      if (!group) return;
      const isOpen = group.classList.toggle("open");
      toggle.setAttribute("aria-expanded", isOpen ? "true" : "false");
    });
  });

  // ============================================================
  // 3. HAMBURGER / SIDEBAR TOGGLE (mobile)
  // ============================================================
  const hamburger = document.getElementById("hamburger");
  const sidebar   = document.getElementById("sidebar");

  if (hamburger && sidebar) {
    hamburger.addEventListener("click", () => {
      sidebar.classList.toggle("open");
    });

    // Close sidebar when clicking overlay area
    document.addEventListener("click", (e) => {
      if (
        sidebar.classList.contains("open") &&
        !sidebar.contains(e.target) &&
        e.target !== hamburger
      ) {
        sidebar.classList.remove("open");
      }
    });
  }

  // ============================================================
  // 4. PAGE-SPECIFIC INITIALISATION
  // ============================================================
  const path = window.location.pathname;

  if (path === "/" || path === "") {
    initDashboard();
  } else if (path === "/team") {
    initTeam();
  } else if (path === "/projects") {
    initProjects();
  }
});

// ============================================================
// UTILITY — Fetch JSON with error handling
// ============================================================
async function fetchJSON(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status} from ${url}`);
  return res.json();
}

// ============================================================
// UTILITY — Generate a pleasing deterministic color from a string
// ============================================================
const AVATAR_COLORS = [
  "#3b82f6","#8b5cf6","#ec4899","#10b981",
  "#f59e0b","#06b6d4","#f97316","#ef4444",
  "#a855f7","#14b8a6","#d946ef","#0ea5e9",
  "#84cc16","#fb923c",
];

function avatarColor(str) {
  let hash = 0;
  for (let i = 0; i < str.length; i++) {
    hash = str.charCodeAt(i) + ((hash << 5) - hash);
  }
  return AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length];
}

function initials(name) {
  return name
    .split(" ")
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("");
}

// ============================================================
// PROGRESS COLOR based on percentage
// ============================================================
function progressColor(pct) {
  if (pct >= 80) return "#10b981";
  if (pct >= 50) return "#3b82f6";
  if (pct >= 25) return "#f59e0b";
  return "#ef4444";
}

// ============================================================
// 5. DASHBOARD INIT
// ============================================================
async function initDashboard() {
  try {
    const [stats, activity, projects, weekly] = await Promise.all([
      fetchJSON("/api/stats"),
      fetchJSON("/api/activity"),
      fetchJSON("/api/projects"),
      fetchJSON("/api/weekly-activity"),
    ]);

    renderStats(stats);
    renderActivityFeed(activity);
    renderProjectProgress(projects);
    renderBarChart(weekly);
  } catch (err) {
    console.error("Dashboard load error:", err);
  }
}

// ---- Stat Cards ----
function renderStats(stats) {
  const grid = document.getElementById("statsGrid");
  if (!grid) return;

  const cards = [
    {
      icon: "👥",
      label: "Total Users",
      value: stats.total_users.toLocaleString(),
      change: `▲ ${stats.total_users_change}%`,
      dir: "up",
      cls: "stat-users",
    },
    {
      icon: "📂",
      label: "Active Projects",
      value: stats.active_projects,
      change: `▲ ${stats.active_projects_new} new`,
      dir: "up",
      cls: "stat-projects",
    },
    {
      icon: "🎫",
      label: "Open Tickets",
      value: stats.open_tickets,
      change: `▼ ${Math.abs(stats.open_tickets_change)}%`,
      dir: "down",
      cls: "stat-tickets",
    },
    {
      icon: "✅",
      label: "Uptime",
      value: `${stats.uptime_pct}%`,
      change: "Last 30 days",
      dir: "neutral",
      cls: "stat-uptime",
    },
  ];

  grid.innerHTML = cards
    .map(
      (c) => `
    <div class="stat-card ${c.cls}">
      <div class="stat-icon">${c.icon}</div>
      <div class="stat-label">${c.label}</div>
      <div class="stat-value">${c.value}</div>
      <div class="stat-change ${c.dir}">${c.change}</div>
    </div>`
    )
    .join("");
}

// ---- Activity Feed ----
function renderActivityFeed(items) {
  const feed = document.getElementById("activityFeed");
  if (!feed) return;

  feed.innerHTML = items
    .map(
      (item) => `
    <div class="activity-item">
      <div class="activity-dot-wrap">
        <span class="activity-icon">${item.icon}</span>
      </div>
      <div class="activity-body">
        <div class="activity-text">${item.text}</div>
        <div class="activity-meta">${item.user} · ${item.time}</div>
      </div>
    </div>`
    )
    .join("");
}

// ---- Project Progress ----
function renderProjectProgress(projects) {
  const list = document.getElementById("progressList");
  if (!list) return;

  // Show only in-progress projects, top 4
  const active = projects
    .filter((p) => p.status === "in_progress")
    .slice(0, 4);

  list.innerHTML = active
    .map(
      (p) => `
    <div class="progress-item">
      <div class="progress-row">
        <span class="progress-name">${p.name}</span>
        <span class="progress-pct">${p.progress}%</span>
      </div>
      <div class="progress-track">
        <div class="progress-fill" style="width:${p.progress}%; background:${progressColor(p.progress)};"></div>
      </div>
    </div>`
    )
    .join("");
}

// ---- Bar Chart ----
function renderBarChart(weekData) {
  const chart = document.getElementById("barChart");
  if (!chart) return;

  const max = Math.max(...weekData.map((d) => d.value));
  const today = new Date().toLocaleDateString("en-US", { weekday: "short" }); // e.g. "Mon"

  chart.innerHTML = weekData
    .map((d) => {
      const heightPct = max > 0 ? (d.value / max) * 100 : 0;
      const isToday = d.day.toLowerCase() === today.toLowerCase();
      return `
      <div class="bar-wrap${isToday ? " today" : ""}">
        <div class="bar-value-label">${d.value}</div>
        <div class="bar-container">
          <div class="bar" style="height:${heightPct}%;"></div>
        </div>
        <div class="bar-label">${d.day}</div>
      </div>`;
    })
    .join("");
}

// ============================================================
// 6. TEAM PAGE INIT
// ============================================================
let allTeamMembers = [];

async function initTeam() {
  try {
    allTeamMembers = await fetchJSON("/api/team");
    renderTeamCards(allTeamMembers);
    setupTeamFilters();
  } catch (err) {
    console.error("Team load error:", err);
  }
}

function renderTeamCards(members) {
  const grid      = document.getElementById("teamGrid");
  const noResults = document.getElementById("noResults");
  const countEl   = document.getElementById("filterCount");

  if (!grid) return;

  if (members.length === 0) {
    grid.innerHTML = "";
    if (noResults) noResults.classList.remove("hidden");
    if (countEl) countEl.textContent = "0 members";
    return;
  }

  if (noResults) noResults.classList.add("hidden");
  if (countEl) countEl.textContent = `${members.length} member${members.length !== 1 ? "s" : ""}`;

  grid.innerHTML = members
    .map((m) => {
      const color = m.color || avatarColor(m.name);
      return `
      <div class="team-card"
           data-name="${m.name.toLowerCase()}"
           data-role="${m.role.toLowerCase()}"
           data-dept="${m.department}"
           data-status="${m.status}">
        <div class="team-avatar" style="background:${color};">
          ${m.initials || initials(m.name)}
          <span class="status-dot ${m.status}" title="${m.status}"></span>
        </div>
        <div class="team-name">${m.name}</div>
        <div class="team-role">${m.role}</div>
        <span class="dept-badge dept-${m.department}">${m.department}</span>
        <a class="team-email" href="mailto:${m.email}">${m.email}</a>
        <button class="team-edit-btn" onclick="openEditModal(${m.id})">✏️ Edit Member</button>
      </div>`;
    })
    .join("");
}

function openEditModal(userId) {
  const member = allTeamMembers.find((m) => m.id === userId);
  if (!member) return;

  document.getElementById("editUserId").value = member.id;
  document.getElementById("editName").value = member.name;
  document.getElementById("editRole").value = member.role;
  document.getElementById("editDept").value = member.department;
  document.getElementById("editEmail").value = member.email;
  document.getElementById("editStatus").value = member.status;

  const modal = document.getElementById("editMemberModal");
  if (modal) modal.classList.remove("hidden");
}

function closeEditModal() {
  const modal = document.getElementById("editMemberModal");
  if (modal) modal.classList.add("hidden");
}

async function saveTeamMember(event) {
  event.preventDefault();
  const userId = parseInt(document.getElementById("editUserId").value);
  const updatedData = {
    name: document.getElementById("editName").value.trim(),
    role: document.getElementById("editRole").value.trim(),
    department: document.getElementById("editDept").value,
    email: document.getElementById("editEmail").value.trim(),
    status: document.getElementById("editStatus").value
  };

  try {
    const res = await fetch(`/api/team/${userId}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updatedData)
    });
    const result = await res.json();

    if (result.success) {
      // Update local array
      const idx = allTeamMembers.findIndex((m) => m.id === userId);
      if (idx !== -1) {
        allTeamMembers[idx] = { ...allTeamMembers[idx], ...result.user };
      }
      closeEditModal();
      // Re-render
      const searchEl = document.getElementById("teamSearch");
      const deptEl   = document.getElementById("deptFilter");
      const statusEl = document.getElementById("statusFilter");
      const q      = (searchEl?.value || "").toLowerCase().trim();
      const dept   = deptEl?.value   || "";
      const status = statusEl?.value || "";
      const filtered = allTeamMembers.filter((m) => {
        const matchQ = !q || m.name.toLowerCase().includes(q) || m.role.toLowerCase().includes(q);
        const matchD = !dept || m.department === dept;
        const matchS = !status || m.status === status;
        return matchQ && matchD && matchS;
      });
      renderTeamCards(filtered);
    } else {
      alert("Error saving team member: " + (result.error || "Unknown error"));
    }
  } catch (err) {
    alert("Network error: " + err.message);
  }
}

async function deleteTeamMember() {
  const userId = parseInt(document.getElementById("editUserId").value);
  const memberName = document.getElementById("editName").value;

  if (!confirm(`Are you sure you want to remove ${memberName} from the team directory?`)) {
    return;
  }

  try {
    const res = await fetch(`/api/team/${userId}`, {
      method: "DELETE"
    });
    const result = await res.json();

    if (result.success) {
      allTeamMembers = allTeamMembers.filter((m) => m.id !== userId);
      closeEditModal();

      // Refresh filter view
      const searchEl = document.getElementById("teamSearch");
      const deptEl   = document.getElementById("deptFilter");
      const statusEl = document.getElementById("statusFilter");
      const q      = (searchEl?.value || "").toLowerCase().trim();
      const dept   = deptEl?.value   || "";
      const status = statusEl?.value || "";
      const filtered = allTeamMembers.filter((m) => {
        const matchQ = !q || m.name.toLowerCase().includes(q) || m.role.toLowerCase().includes(q);
        const matchD = !dept || m.department === dept;
        const matchS = !status || m.status === status;
        return matchQ && matchD && matchS;
      });
      renderTeamCards(filtered);
    } else {
      alert("Error deleting member: " + (result.error || "Unknown error"));
    }
  } catch (err) {
    alert("Network error: " + err.message);
  }
}



function setupTeamFilters() {
  const searchEl = document.getElementById("teamSearch");
  const deptEl   = document.getElementById("deptFilter");
  const statusEl = document.getElementById("statusFilter");

  function applyFilters() {
    const q      = (searchEl?.value || "").toLowerCase().trim();
    const dept   = deptEl?.value   || "";
    const status = statusEl?.value || "";

    const filtered = allTeamMembers.filter((m) => {
      const matchQ      = !q      || m.name.toLowerCase().includes(q) || m.role.toLowerCase().includes(q);
      const matchDept   = !dept   || m.department === dept;
      const matchStatus = !status || m.status === status;
      return matchQ && matchDept && matchStatus;
    });

    renderTeamCards(filtered);
  }

  [searchEl, deptEl, statusEl].forEach((el) => {
    if (el) el.addEventListener("input", applyFilters);
  });

  // Initial count
  applyFilters();
}

// ============================================================
// 7. PROJECTS / KANBAN INIT
// ============================================================
let kanbanProjects = [];
let draggedCard    = null;
let draggedId      = null;

async function initProjects() {
  try {
    kanbanProjects = await fetchJSON("/api/projects");
    renderKanban();
  } catch (err) {
    console.error("Projects load error:", err);
  }
}

function renderKanban() {
  const columns = ["backlog", "in_progress", "review", "done"];

  columns.forEach((col) => {
    const container = document.getElementById(`cards-${col}`);
    const countEl   = document.getElementById(`count-${col}`);
    if (!container) return;

    const cards = kanbanProjects.filter((p) => p.status === col);
    if (countEl) countEl.textContent = cards.length;

    container.innerHTML = cards.map(buildKanbanCard).join("");

    // Attach drag events to each card
    container.querySelectorAll(".kanban-card").forEach(attachDragEvents);
  });
}

function buildKanbanCard(p) {
  const color   = avatarColor(p.owner);
  const initl   = initials(p.owner);
  const fillClr = progressColor(p.progress);
  const dueDate = p.due ? new Date(p.due).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "No due date";

  return `
  <div class="kanban-card"
       draggable="true"
       data-id="${p.id}"
       data-status="${p.status}">
    <div class="kcard-header">
      <span class="kcard-title">${p.name}</span>
      <span class="priority-badge priority-${p.priority}">${p.priority}</span>
    </div>
    <div class="kcard-desc">${p.description}</div>
    <div class="kcard-footer">
      <div class="kcard-assignee">
        <div class="mini-avatar" style="background:${color};">${initl}</div>
        <span class="kcard-assignee-name">${p.owner.split(" ")[0]}</span>
      </div>
      <span class="kcard-due">📅 ${dueDate}</span>
    </div>
    <div class="kcard-progress">
      <div class="kcard-progress-label">
        <span>Progress</span>
        <span>${p.progress}%</span>
      </div>
      <div class="kcard-track">
        <div class="kcard-fill" style="width:${p.progress}%; background:${fillClr};"></div>
      </div>
    </div>
  </div>`;
}

function attachDragEvents(card) {
  let isDragging = false;

  card.addEventListener("dragstart", (e) => {
    isDragging = true;
    draggedId   = card.getAttribute("data-id");
    draggedCard = card;
    card.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", draggedId);
  });

  card.addEventListener("dragend", () => {
    setTimeout(() => { isDragging = false; }, 100);
    card.classList.remove("dragging");
    draggedCard = null;
    draggedId   = null;
    document.querySelectorAll(".kanban-cards").forEach((c) =>
      c.classList.remove("drag-over")
    );
  });

  // Click to open detail overlay
  card.addEventListener("click", () => {
    if (isDragging) return;
    const id = card.getAttribute("data-id");
    if (typeof openQuestDetailsModal === "function") {
      openQuestDetailsModal(id);
    }
  });
}

// Called from inline ondragover / ondrop on column containers
function handleDrop(e, newStatus) {
  e.preventDefault();
  const id = e.dataTransfer.getData("text/plain") || draggedId;
  if (!id) return;

  const project = kanbanProjects.find((p) => String(p.id) === String(id));
  if (!project || project.status === newStatus) return;

  project.status = newStatus;
  renderKanban();

  // Persist status change to SQLite
  fetch(`/api/projects/${id}/status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status: newStatus })
  }).catch((err) => console.error("Failed to update status in DB:", err));
}

// Drag-over highlight
document.addEventListener(
  "dragover",
  (e) => {
    const col = e.target.closest(".kanban-cards");
    if (col) {
      document.querySelectorAll(".kanban-cards").forEach((c) =>
        c.classList.remove("drag-over")
      );
      col.classList.add("drag-over");
    }
  },
  true
);
