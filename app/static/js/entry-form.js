// The entry form: add and remove items, running total, and the photo.
import { format, parse } from "./money.js";

const form = document.querySelector("[data-entry-form]");

if (form) {
  const lines = form.querySelector("[data-lines]");
  const template = form.querySelector("[data-line-template]");
  const printed = form.querySelector("[data-printed]");
  const result = form.querySelector("[data-paper-result]");
  const accept = form.querySelector("[data-accept]");

  const update = () => {
    let total = 0;
    for (const input of lines.querySelectorAll("[data-amount]")) {
      const value = input.value.trim() ? parse(input.value) : 0;
      if (value === null) {
        if (input !== document.activeElement) input.setAttribute("aria-invalid", "true");
      } else {
        input.removeAttribute("aria-invalid");
        total += value;
      }
    }
    form.querySelector("[data-total]").textContent = format(total);

    if (!printed) return;
    const paper = printed.value.trim() ? parse(printed.value) : null;
    const gap = paper === null ? 0 : total - paper;
    result.classList.toggle("off", gap !== 0);
    result.classList.toggle("right", paper !== null && gap === 0);
    if (paper === null) result.textContent = "";
    else if (gap === 0) result.textContent = "The items add up to this.";
    else result.textContent = `The items come to ${format(total)}, which is ${format(Math.abs(gap))} ${gap > 0 ? "more" : "less"}.`;
    accept.hidden = gap === 0;
    if (gap === 0) accept.querySelector("input").checked = false;
  };

  form.addEventListener("input", update);
  form.addEventListener("focusout", update);
  form.addEventListener("change", (event) => {
    if (event.target.matches("[data-category]")) {
      const line = event.target.closest("[data-line]");
      const unsure = line.querySelector('[name="uncertain"]').value === "1";
      if (!unsure) line.classList.toggle("line-marked", !event.target.value && line.dataset.marked === "1");
    }
  });
  for (const line of lines.querySelectorAll(".line-marked")) line.dataset.marked = "1";

  form.querySelector("[data-add-line]")?.addEventListener("click", () => {
    lines.append(template.content.cloneNode(true));
    lines.lastElementChild.querySelector("input").focus();
    update();
  });
  lines.addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove]");
    if (!button) return;
    const line = button.closest("[data-line]");
    const next = line.nextElementSibling ?? line.previousElementSibling;
    if (!next) return;
    line.remove();
    next.querySelector("input").focus();
    update();
  });
  // Enter moves on instead of saving a half-finished entry.
  form.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.matches("input:not([type=radio], [type=checkbox])")) {
      event.preventDefault();
      const fields = [...form.querySelectorAll("input:not([type=hidden]), select, textarea, button")].filter((item) => item.offsetParent);
      fields[fields.indexOf(event.target) + 1]?.focus();
    }
  });
  update();
}

for (const link of document.querySelectorAll("[data-zoom]")) {
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    const box = link.getBoundingClientRect();
    const x = (event.clientX - box.left + link.scrollLeft) / link.scrollWidth;
    const y = (event.clientY - box.top + link.scrollTop) / link.scrollHeight;
    link.classList.toggle("zoomed");
    link.scrollTo(x * link.scrollWidth - box.width / 2, y * link.scrollHeight - box.height / 2);
  });
}
