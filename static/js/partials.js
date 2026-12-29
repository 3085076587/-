/** 注入统一侧栏，避免每个页面复制一整段导航 HTML。 */
(() => {
  const mount = document.getElementById("sidebar-mount");
  if (!mount) return;

  const active = mount.dataset.active || "";
  const items = [
    {
      key: "overview",
      href: "/overview",
      label: "数据总览",
      icon: '<path d="M3 3v18h18"/><path d="M7 13l3-3 3 2 4-5"/>',
    },
    {
      key: "plans",
      href: "/plans",
      label: "计划与 ROI",
      icon: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    },
    {
      key: "logins",
      href: "/logins",
      label: "登录记录",
      id: "nav-logins",
      hidden: true,
      icon: '<path d="M12 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z"/><path d="M5 21a7 7 0 0 1 14 0"/>',
    },
    {
      key: "team",
      href: "/team",
      label: "团队管理",
      id: "nav-team",
      hidden: true,
      icon: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    },
    {
      key: "auth",
      href: "/",
      label: "授权账号信息",
      icon: '<path d="M4 19V5M4 19h16M8 17V9M12 17V7M16 17v-4"/>',
    },
  ];

  mount.innerHTML = `
    <div class="logo">
      <img class="logo-img" src="/static/img/logo.png" alt="千川方舟">
      <div class="logo-title">千川方舟 ERP</div>
      <div class="logo-sub">投放数据 · ROI 调整</div>
    </div>
    <nav class="nav">
      <div class="nav-group-title">工作台</div>
      ${items
        .map(
          (item) => `
        <a class="nav-item ${item.key === active ? "active" : ""} ${item.hidden ? "hidden" : ""}" ${item.id ? `id="${item.id}"` : ""} href="${item.href}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">${item.icon}</svg>
          <span>${item.label}</span>
        </a>`
        )
        .join("")}
    </nav>
    <div class="sidebar-footer">
      <button type="button" class="nav-item logout-btn" id="btn-logout">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>
          <polyline points="16 17 21 12 16 7"/>
          <line x1="21" y1="12" x2="9" y2="12"/>
        </svg>
        <span>退出登录</span>
      </button>
    </div>
  `;

  // 手机端抽屉导航：顶栏汉堡按钮开关侧栏，遮罩点击/选中导航后收起
  const layoutEl = document.querySelector(".layout");
  const topbarEl = document.querySelector(".topbar");
  if (layoutEl && topbarEl && !document.getElementById("nav-toggle")) {
    const toggle = document.createElement("button");
    toggle.id = "nav-toggle";
    toggle.type = "button";
    toggle.className = "nav-toggle";
    toggle.setAttribute("aria-label", "打开导航菜单");
    toggle.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">' +
      '<line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>';
    topbarEl.insertBefore(toggle, topbarEl.firstChild);

    const backdrop = document.createElement("div");
    backdrop.className = "sidebar-backdrop";
    document.body.appendChild(backdrop);

    const closeDrawer = () => document.body.classList.remove("sidebar-open");
    toggle.addEventListener("click", () =>
      document.body.classList.toggle("sidebar-open")
    );
    backdrop.addEventListener("click", closeDrawer);
    mount.querySelectorAll(".nav-item").forEach((el) => {
      el.addEventListener("click", closeDrawer);
    });
  }

  const topbarRight = document.querySelector(".topbar-right");
  if (topbarRight && !document.getElementById("topbar-user-wrap")) {
    const wrap = document.createElement("div");
    wrap.id = "topbar-user-wrap";
    wrap.className = "topbar-user-wrap hidden";
    wrap.setAttribute("aria-label", "当前登录账号");
    wrap.innerHTML =
      '<span class="topbar-user-avatar" id="topbar-user-avatar"></span>' +
      '<span class="topbar-user-name" id="topbar-user"></span>';
    topbarRight.insertBefore(wrap, topbarRight.firstChild);
  }
  if (topbarRight && !document.getElementById("topbar-account")) {
    const account = document.createElement("select");
    account.id = "topbar-account";
    account.className = "topbar-account hidden";
    account.setAttribute("aria-label", "授权账号");
    const pill = document.getElementById("token-pill");
    topbarRight.insertBefore(account, pill || null);
    account.addEventListener("change", onAccountChange);
  }
  async function loadTopbarUser() {
    let me = null;
    if (window.AdHelper && typeof window.AdHelper.refreshTopbarUser === "function") {
      me = await window.AdHelper.refreshTopbarUser();
    } else {
      try {
        const resp = await fetch("/api/auth/me");
        const body = await resp.json();
        if (body.code === 0 && body.data) me = body.data;
      } catch (_) {
        me = null;
      }
    }
    const team = document.getElementById("nav-team");
    if (team && me && me.username === "admin") team.classList.remove("hidden");
    const logins = document.getElementById("nav-logins");
    if (logins && me && me.username === "admin") logins.classList.remove("hidden");
    return me;
  }
  function accountLabel(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/"/g, "&quot;");
  }
  // 账号选择在数据总览和计划页之间共享：存到 localStorage，两个页面都读它。
  const ACCOUNT_PICK_KEY = "ad_helper_account_pick";

  function saveAccountPick(id) {
    try {
      localStorage.setItem(ACCOUNT_PICK_KEY, String(id));
    } catch (_) {}
  }

  function readAccountPick() {
    try {
      const raw = localStorage.getItem(ACCOUNT_PICK_KEY);
      return raw == null ? null : String(raw);
    } catch (_) {
      return null;
    }
  }

  async function onAccountChange() {
    const node = document.getElementById("topbar-account");
    if (!node) return;
    const id = node.value;
    const path = location.pathname;
    const withAll = path === "/overview" || path === "/plans";
    if (withAll) saveAccountPick(id);
    if (path === "/overview") {
      document.dispatchEvent(new CustomEvent("overview-account-change"));
      return;
    }
    if (path === "/plans") {
      if (!id) {
        document.dispatchEvent(new CustomEvent("plans-account-change"));
        return;
      }
      try {
        await fetch("/api/oauth/select", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ agent_id: Number(id) }),
        });
      } catch (_) {}
      location.reload();
      return;
    }
    if (!id) return;
    try {
      await fetch("/api/oauth/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agent_id: Number(id) }),
      });
    } catch (_) {}
    location.reload();
  }
  async function loadCurrentAccount() {
    const node = document.getElementById("topbar-account");
    if (!node) return;
    try {
      const resp = await fetch("/api/oauth/accounts");
      const body = await resp.json();
      const accounts = body && body.code === 0 && body.data ? body.data.accounts || [] : [];
      if (!accounts.length) {
        node.classList.add("hidden");
        node.innerHTML = "";
        return;
      }
      const path = location.pathname;
      const withAll = path === "/overview" || path === "/plans";
      const current = accounts.find((item) => item.selected) || accounts[0];
      const pick = readAccountPick();
      const pickValid =
        pick != null && (pick === "" || accounts.some((item) => String(item.agent_id) === String(pick)));
      node.innerHTML =
        (withAll ? '<option value="">全部账号</option>' : "") +
        accounts
          .map((item) => {
            const id = accountLabel(item.agent_id);
            const name = accountLabel(item.agent_name || item.agent_id);
            return `<option value="${id}">${name}</option>`;
          })
          .join("");
      const defaultId = withAll
        ? ""
        : String((current && current.agent_id) || "");
      node.value = withAll && pickValid ? String(pick) : defaultId;
      node.classList.remove("hidden");
      node.title = withAll ? "全部账号显示两个授权账号的数据" : "当前授权账号";
      // 从别的页面带过来的选择和本页默认不一致时，让本页按选中的账号重新取数。
      const differs = withAll && pickValid && String(pick) !== String(defaultId);
      if (differs) {
        document.dispatchEvent(
          new CustomEvent(path === "/overview" ? "overview-account-change" : "plans-account-change")
        );
      }
    } catch (_) {
      node.classList.add("hidden");
    }
  }
  loadTopbarUser().catch(() => {});
  loadCurrentAccount().catch(() => {});

  const logoutBtn = document.getElementById("btn-logout");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async () => {
      try {
        await fetch("/api/auth/logout", { method: "POST" });
      } catch (_) {}
      location.href = "/login";
    });
  }
})();
