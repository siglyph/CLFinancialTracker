// Shows a day's amounts when a bar is pointed at or focused.

const chart = document.querySelector("[data-chart]");

if (chart) {
  const tip = chart.querySelector("[data-tip]");

  const row = (kind, amount, label) => {
    const line = document.createElement("div");
    const key = document.createElement("i");
    key.className = `tip-${kind}`;
    const value = document.createElement("strong");
    value.textContent = amount;
    line.append(key, value, label);
    return line;
  };

  const show = (event) => {
    const day = event.target.closest(".chart-day");
    if (!day) return;
    tip.replaceChildren(day.dataset.day, row("in", day.dataset.in, "in"), row("out", day.dataset.out, "out"));
    tip.hidden = false;
    const frame = chart.getBoundingClientRect();
    const box = day.getBoundingClientRect();
    const right = box.right - frame.left + 8;
    const fits = right + tip.offsetWidth < frame.width;
    tip.style.left = `${fits ? right : box.left - frame.left - tip.offsetWidth - 8}px`;
  };
  const hide = () => (tip.hidden = true);

  chart.addEventListener("pointerover", show);
  chart.addEventListener("focusin", show);
  chart.addEventListener("pointerleave", hide);
  chart.addEventListener("focusout", hide);
}
