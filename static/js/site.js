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
