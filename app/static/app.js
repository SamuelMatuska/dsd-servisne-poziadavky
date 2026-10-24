// Každé 3 s načíta HTML fragment zo servera a vymení ním obsah prvku s atribútom data-refresh.
// Bez JavaScriptu stránka funguje ďalej, len sa neobnovuje sama (formuláre sú obyčajné HTML formuláre).
(function () {
  var INTERVAL_MS = 3000;
  document.querySelectorAll("[data-refresh]").forEach(function (el) {
    var busy = false;
    setInterval(function () {
      if (document.hidden || busy) return;
      busy = true;
      fetch(el.dataset.refresh, { headers: { "X-Requested-With": "fetch" } })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
        .then(function (html) { el.innerHTML = html; el.classList.remove("stale"); })
        .catch(function () { el.classList.add("stale"); }) // tento uzol je nedostupný: ukážeme staré dáta stlmené
        .finally(function () { busy = false; });
    }, INTERVAL_MS);
  });
})();
