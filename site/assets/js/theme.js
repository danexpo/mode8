/* Mode 8 - theme bootstrap. Loaded in <head> so the right theme is set before first paint.
   Shared by the website and the manual. Preferences live in localStorage when it is available. */
(function () {
  "use strict";
  var root = document.documentElement;

  function read(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }
  function write(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* private mode: keep it for this page only */ }
  }
  function systemTheme() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }

  var stored = read("mode8-theme");
  root.setAttribute("data-theme", stored === "light" || stored === "dark" ? stored : systemTheme());
  if (read("mode8-crt") === "on") root.classList.add("crt");

  if (window.matchMedia) {
    var query = window.matchMedia("(prefers-color-scheme: light)");
    var follow = function () { if (!read("mode8-theme")) root.setAttribute("data-theme", systemTheme()); };
    if (query.addEventListener) query.addEventListener("change", follow);
  }

  window.M8Theme = {
    read: read,
    write: write,
    toggle: function () {
      var next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
      root.setAttribute("data-theme", next);
      write("mode8-theme", next);
      return next;
    },
    toggleCrt: function () {
      var on = root.classList.toggle("crt");
      write("mode8-crt", on ? "on" : "off");
      return on;
    }
  };

  document.addEventListener("DOMContentLoaded", function () {
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    function label() {
      var light = root.getAttribute("data-theme") === "light";
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].setAttribute("aria-label", light ? "Switch to dark theme" : "Switch to light theme");
        buttons[i].setAttribute("title", light ? "Dark theme" : "Light theme");
      }
    }
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].addEventListener("click", function () { window.M8Theme.toggle(); label(); });
    }
    label();

    var crt = document.querySelectorAll("[data-crt-toggle]");
    function crtLabel() {
      var on = root.classList.contains("crt");
      for (var i = 0; i < crt.length; i++) {
        crt[i].setAttribute("aria-pressed", on ? "true" : "false");
        var state = crt[i].querySelector("b");
        if (state) state.textContent = on ? "on" : "off";
      }
    }
    for (var j = 0; j < crt.length; j++) {
      crt[j].addEventListener("click", function () { window.M8Theme.toggleCrt(); crtLabel(); });
    }
    crtLabel();
  });
})();
