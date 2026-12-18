// "SmartOps Home" link on the Helpdesk screens (/helpdesk), back to the desk (/app). Helpdesk 0.10 has no such link:
// the agent's sidebar menu and the requester's top bar only offer Helpdesk pages and Log out. Helpdesk's screens are
// pre-built, so the link is added to them here and put back whenever Helpdesk redraws. Served by helpdesk_list.py,
// only to people who can use the desk.
(() => {
  const ICON =
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0"><path d="M3 10.5 12 3l9 7.5"/>' +
    '<path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/></svg>';

  function link(cls) {
    const a = document.createElement("a");
    a.href = "/app";
    a.dataset.smartopsHome = "1";
    a.className = cls;
    a.title = "Back to SmartOps";
    a.innerHTML = ICON + '<span data-label="1">SmartOps Home</span>';
    return a;
  }

  function place() {
    // agent screens: left sidebar, right under the name menu
    const side = document.querySelector("#app div.select-none.flex-col.border-r");
    if (side && !side.querySelector("[data-smartops-home]")) {
      // overflow-hidden: when the sidebar is collapsed only the house icon shows
      const a = link("mb-2 flex h-7 items-center gap-2 overflow-hidden whitespace-nowrap rounded px-2 text-base text-gray-800 hover:bg-gray-100");
      side.insertBefore(a, side.children[1] || null);
    }
    // requester screens: top bar, left of the Helpdesk logo
    const bar = document.querySelector("#app div.rounded-b.bg-white.px-5");
    if (bar && !bar.querySelector("[data-smartops-home]")) {
      const b = link("ml-auto mr-3 flex items-center gap-1.5 whitespace-nowrap rounded px-2 py-1 text-base text-gray-800 hover:bg-gray-100");
      b.dataset.smartopsHome = "bar";
      bar.insertBefore(b, bar.lastElementChild);
    }
  }

  // phones: the top bar has no room for the words, the house icon stays
  const style = document.createElement("style");
  style.textContent = '@media (max-width: 480px) { [data-smartops-home="bar"] [data-label] { display: none; } }';
  document.head.appendChild(style);

  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      place();
    });
  }).observe(document.documentElement, { childList: true, subtree: true });
})();
