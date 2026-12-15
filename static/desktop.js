/* Desktop mode changes layout only; trading and market data use the same APIs. */
if (new URLSearchParams(location.search).get("desktop") === "1") {
  document.documentElement.dataset.desktop = "true";
}
