// Waits for the receipt to be read, then shows the result.

const url = document.querySelector("[data-reading]").dataset.reading;
const started = Date.now();

async function look() {
  try {
    const response = await fetch(url, { headers: { accept: "application/json" } });
    if (response.redirected || (response.ok && (await response.json()).state !== "reading")) {
      location.reload();
      return;
    }
  } catch {
    // No connection for a moment; keep trying.
  }
  setTimeout(look, Date.now() - started < 30_000 ? 1500 : 5000);
}
setTimeout(look, 1500);
