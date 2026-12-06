document.documentElement.classList.add("js");
// Small progressive enhancements. Every page works without JavaScript.
document.addEventListener("click", function (e) {
  // "Use my location" on search forms (F-08)
  var loc = e.target.closest("[data-locate]");
  if (loc && navigator.geolocation) {
    e.preventDefault();
    var form = loc.closest("form");
    loc.textContent = "Finding you…";
    navigator.geolocation.getCurrentPosition(function (pos) {
      form.querySelector("[name=lat]").value = pos.coords.latitude.toFixed(4);
      form.querySelector("[name=lng]").value = pos.coords.longitude.toFixed(4);
      var q = form.querySelector("[name=q]"); if (q) q.value = "";
      form.submit();
    }, function () { loc.textContent = "Location unavailable. Type a ZIP code instead."; }, { timeout: 8000 });
  }
  // Clickable table rows in the owner area
  var row = e.target.closest("tr[data-href]");
  if (row && !e.target.closest("a,button,input,select,label")) { window.location = row.dataset.href; }
  // Confirm destructive actions
  var c = e.target.closest("[data-confirm]");
  if (c && !window.confirm(c.dataset.confirm)) { e.preventDefault(); }
});
// Live character count for limited text fields
document.querySelectorAll("textarea[maxlength]").forEach(function (t) {
  var note = document.createElement("div"); note.className = "help";
  var update = function () { note.textContent = t.value.length + " / " + t.maxLength + " characters"; };
  t.insertAdjacentElement("afterend", note); t.addEventListener("input", update); update();
});
// Show/hide dependent fields: <div data-show-when="name=value">
function syncDependents() {
  document.querySelectorAll("[data-show-when]").forEach(function (el) {
    var parts = el.dataset.showWhen.split("="), name = parts[0], want = parts[1];
    var checked = document.querySelector("[name='" + name + "']:checked") || document.querySelector("select[name='" + name + "']");
    var show = checked && (want === "*" ? checked.value !== "" : checked.value === want || (want.endsWith("*") && checked.value.indexOf(want.slice(0, -1)) === 0));
    el.hidden = !show;
  });
}
document.addEventListener("change", syncDependents);
syncDependents();

// Search filters: a collapsible panel on phones, always open on wide screens.
(function () {
  var wide = window.matchMedia("(min-width: 960px)");
  function sync() { document.querySelectorAll("details.filter-toggle").forEach(function (d) { if (wide.matches) d.open = true; }); }
  sync();
  if (wide.addEventListener) wide.addEventListener("change", sync);
})();


// Gentle reveal-on-scroll for the mentorship and Our Story pages.
(function () {
  var items = document.querySelectorAll(".reveal, .reveal-stagger");
  if (!items.length) return;
  if (!("IntersectionObserver" in window) || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    items.forEach(function (el) { el.classList.add("is-in"); });
    return;
  }
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("is-in"); io.unobserve(e.target); } });
  }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
  items.forEach(function (el) { io.observe(el); });
})();

// Highlight the current section in an in-page section menu.
(function () {
  var nav = document.querySelector("[data-section-nav]");
  if (!nav || !("IntersectionObserver" in window)) return;
  var links = {};
  nav.querySelectorAll("a[href^='#']").forEach(function (a) { links[a.getAttribute("href").slice(1)] = a; });
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting && links[e.target.id]) {
        Object.values(links).forEach(function (a) { a.classList.remove("is-current"); });
        links[e.target.id].classList.add("is-current");
        var bar = nav.querySelector(".container");
        if (bar) {  // scroll the menu only when the current link is out of view
          var r = links[e.target.id].getBoundingClientRect(), br = bar.getBoundingClientRect();
          if (r.left < br.left || r.right > br.right) bar.scrollLeft += r.left - br.left - 24;
        }
      }
    });
  }, { rootMargin: "-40% 0px -55% 0px" });
  Object.keys(links).forEach(function (id) { var el = document.getElementById(id); if (el) io.observe(el); });
})();

// Time zone pickers submit themselves.
document.querySelectorAll("select[data-autosubmit]").forEach(function (s) { s.addEventListener("change", function () { s.form.submit(); }); });

// Live "what you earn" preview on the mentor package form. The server recalculates everything; this is only a preview.
(function () {
  var cfg = document.querySelector("[data-earn-from]");
  if (!cfg) return;
  var input = document.querySelector(cfg.getAttribute("data-earn-from"));
  var pct = parseFloat(cfg.getAttribute("data-earn-pct")) || 0;
  var fmt = function (c) { return "$" + (c / 100).toFixed(2); };
  function update() {
    var cents = Math.round(parseFloat((input && input.value) || "0") * 100);
    var ok = cents > 0;
    var fee = Math.floor(cents * pct / 100 + 0.5);
    document.querySelector("[data-earn-price]").textContent = ok ? fmt(cents) : "—";
    document.querySelector("[data-earn-fee]").textContent = ok ? fmt(fee) : "—";
    document.querySelector("[data-earn-net]").textContent = ok ? fmt(cents - fee) : "—";
  }
  if (input) { input.addEventListener("input", update); update(); }
})();
