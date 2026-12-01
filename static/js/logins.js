(() => {
  const { el, toast, api, refreshTokenPill } = window.AdHelper;
  let page = 1;
  const pageSize = 50;
  let total = 0;

  function esc(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function query() {
    const qs = new URLSearchParams({
      username: el("log-user").value.trim(),
      source: el("log-source").value,
      days: el("log-days").value,
      page: String(page),
      page_size: String(pageSize),
    });
    el("log-tbody").innerHTML = '<tr><td colspan="6" class="empty">正在读取…</td></tr>';
    return api(`/api/login-logs?${qs.toString()}`)
      .then((data) => {
        total = data.total || 0;
        el("log-total").textContent = `共 ${total} 条`;
        el("log-page-label").textContent = `第 ${data.page || 1} / ${Math.max(1, Math.ceil(total / pageSize))} 页`;
        const rows = data.logs || [];
        if (!rows.length) {
          el("log-tbody").innerHTML = '<tr><td colspan="6" class="empty">没有登录记录</td></tr>';
          return;
        }
        el("log-tbody").innerHTML = rows
          .map((item) => {
            const ok = Number(item.success) === 1;
            const ua = String(item.user_agent || "-");
            const shortUa = ua.length > 60 ? `${ua.slice(0, 60)}…` : ua;
            return `<tr>
              <td class="mono">${esc(item.login_at)}</td>
              <td><b>${esc(item.username)}</b></td>
              <td class="mono">${esc(item.ip || "-")}</td>
              <td>${item.source === "plugin" ? "插件" : "网页"}</td>
              <td><span class="${ok ? "tag-ok" : "tag-view"}">${ok ? "成功" : "失败"}</span></td>
              <td title="${esc(ua)}">${esc(shortUa)}</td>
            </tr>`;
          })
          .join("");
      })
      .catch((err) => {
        el("log-tbody").innerHTML = `<tr><td colspan="6" class="empty">${esc(err.message)}</td></tr>`;
        toast(err.message, "error");
      });
  }

  el("btn-log-query").addEventListener("click", () => {
    page = 1;
    query();
  });
  el("btn-log-prev").addEventListener("click", () => {
    if (page <= 1) return;
    page -= 1;
    query();
  });
  el("btn-log-next").addEventListener("click", () => {
    if (page >= Math.ceil(total / pageSize)) return;
    page += 1;
    query();
  });
  el("log-user").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      page = 1;
      query();
    }
  });

  (async () => {
    await refreshTokenPill();
    await query();
  })().catch((err) => toast(err.message, "error"));
})();
