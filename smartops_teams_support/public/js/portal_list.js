// Extra columns on the requester's ticket list (/helpdesk/my-tickets): Priority, Type, First response, Resolution,
// Assigned to. Helpdesk's list is pre-built; this adds cells to its rows. Server side: helpdesk_list.py.
(() => {
  const COLS = [
    ["Priority", 52, (d) => d.priority],
    ["Type", 160, (d) => d.ticket_type],
    ["First response", 132, (d) => when(d.first_responded_on, d.response_by)],
    ["Resolution", 132, (d) => when(d.resolution_date, d.resolution_by)],
    ["Assigned to", 120, (d) => d.assigned],
  ];
  const cache = {};
  const asked = new Set();

  function stamp(v) {
    return new Date(v).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }
  function when(done, due) {
    if (done) return { text: stamp(done) };
    if (!due) return { text: "" };
    return { text: "due " + stamp(due), late: new Date(due) < new Date() };
  }
  function cell(width, value) {
    const v = typeof value === "object" && value ? value : { text: value || "" };
    const outer = document.createElement("div");
    outer.dataset.smartopsCol = "1";
    outer.className = v.text ? (v.late ? "text-red-600" : "text-gray-800") : "text-gray-300";
    const inner = document.createElement("div");
    inner.style.width = width + "px";
    inner.innerHTML = '<div class="w-max max-w-full truncate"></div>';
    inner.firstChild.textContent = v.text || "⸺";
    inner.firstChild.title = v.text || "";
    outer.appendChild(inner);
    return outer;
  }
  function onList() {
    return /^\/helpdesk\/my-tickets\/?$/.test(location.pathname);
  }
  function rows() {
    return [...document.querySelectorAll('#app a[href^="/helpdesk/my-tickets/"]')].filter((a) =>
      /\/my-tickets\/\d+$/.test(a.getAttribute("href"))
    );
  }
  function header() {
    const h = document.querySelector("#app div.mx-5.rounded.bg-gray-100 > div.flex");
    if (h && !h.querySelector("[data-smartops-col]")) {
      for (const [label, width] of COLS) {
        const c = cell(width, label);
        c.className = "";
        h.appendChild(c);
      }
    }
  }
  // Helpdesk's page is at most 1280px wide; on the list page let it use more of a wide screen for the extra columns
  const style = document.createElement("style");
  style.textContent =
    "body.smartops-wide-list div.container.mx-auto.h-screen { max-width: 1600px; }" +
    "body.smartops-wide-list #app .w-96 { width: 17rem; } body.smartops-wide-list #app .w-32 { width: 7rem; }";
  document.head.appendChild(style);

  // Helpdesk shows an answered request as "Awaiting reply", which reads as if the person is still waiting
  function answered() {
    if (!location.pathname.startsWith("/helpdesk/my-tickets")) return;
    for (const e of document.querySelectorAll("#app span, #app div")) {
      if (!e.childElementCount && e.textContent.trim() === "Awaiting reply") e.textContent = "Answered";
    }
  }

  function paint() {
    answered();
    document.body.classList.toggle("smartops-wide-list", onList());
    if (!onList()) return;
    const links = rows();
    if (!links.length) return;
    header();
    const missing = [];
    for (const a of links) {
      const name = a.getAttribute("href").split("/").pop();
      if (a.dataset.smartopsTicket === name && a.querySelector("[data-smartops-col]")) continue;
      if (!cache[name]) {
        if (!asked.has(name)) missing.push(name);
        continue;
      }
      a.querySelectorAll("[data-smartops-col]").forEach((c) => c.remove());
      for (const [, width, get] of COLS) a.appendChild(cell(width, get(cache[name])));
      a.dataset.smartopsTicket = name;
    }
    if (missing.length) fetchDetails(missing);
  }
  function fetchDetails(names) {
    names.forEach((n) => asked.add(n));
    const body = new URLSearchParams({ names: JSON.stringify(names) });
    fetch("/api/method/smartops_teams_support.helpdesk_list.my_ticket_details", {
      method: "POST",
      headers: { "X-Frappe-CSRF-Token": window.csrf_token || "", "Content-Type": "application/x-www-form-urlencoded" },
      body,
    })
      .then((r) => (r.ok ? r.json() : { message: {} }))
      .then((r) => {
        Object.assign(cache, r.message || {});
        names.forEach((n) => cache[n] || (cache[n] = {}));
        paint();
      })
      .catch(() => {});
  }
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      paint();
    });
  }).observe(document.documentElement, { childList: true, subtree: true });
})();
