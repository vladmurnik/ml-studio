(function () {
  try {
    var saved = localStorage.getItem("mlstudio-theme");
    var allowed = { dark: 1, light: 1, warm: 1, cold: 1 };
    document.documentElement.dataset.theme = allowed[saved] ? saved : "dark";
  } catch (e) {
    document.documentElement.dataset.theme = "dark";
  }
})();
