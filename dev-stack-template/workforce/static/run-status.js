const statusPanel = document.querySelector("[data-live-status]");

if (statusPanel) {
  let lastMarkup = statusPanel.innerHTML;

  function tick() {
    for (const time of statusPanel.querySelectorAll("time[data-elapsed]")) {
      const seconds = Math.max(0, Math.floor((Date.now() - Date.parse(time.dateTime)) / 1000));
      const minutes = Math.floor(seconds / 60);
      time.textContent = minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
    }
  }

  async function refresh() {
    try {
      if (document.hidden || statusPanel.contains(document.activeElement)) {
        return;
      }
      const response = await fetch(location.href, { signal: AbortSignal.timeout(5000) });
      if (!response.ok) {
        return;
      }
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const updated = page.querySelector("[data-live-status]");
      if (!updated || updated.innerHTML === lastMarkup || statusPanel.contains(document.activeElement)) {
        return;
      }

      const openReports = new Set([...statusPanel.querySelectorAll("details[open]")].map(report => report.id));
      lastMarkup = updated.innerHTML;
      statusPanel.replaceChildren(...updated.childNodes);
      for (const report of statusPanel.querySelectorAll("details")) {
        report.open = openReports.has(report.id);
      }
      tick();
    } catch {
      // Keep the last visible status while the local board is reconnecting.
    } finally {
      setTimeout(refresh, 3000);
    }
  }

  tick();
  setInterval(tick, 1000);
  setTimeout(refresh, 3000);
}
