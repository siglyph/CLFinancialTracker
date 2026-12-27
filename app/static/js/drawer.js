// The drawer count: what should be there, and adding up bills and coins.
import { format, parse, plain } from "./money.js";

const form = document.querySelector("[data-drawer]");

if (form) {
  const field = (name) => form.elements[name];
  const expected = form.querySelector("[data-expected]");
  const faces = [...form.querySelectorAll("[data-face]")];

  const update = () => {
    const opening = field("opening").value.trim() ? parse(field("opening").value) : 0;
    const taken = field("taken_out").value.trim() ? parse(field("taken_out").value) : 0;
    expected.hidden = opening === null || taken === null;
    if (expected.hidden) return;
    const total = opening + Number(form.dataset.cashIn) - Number(form.dataset.cashOut) - taken;
    expected.querySelector("strong").textContent = format(total);
  };

  form.addEventListener("input", (event) => {
    if (event.target.dataset.face) {
      const sum = faces.reduce((all, face) => all + Number(face.dataset.face) * Math.max(0, Math.trunc(Number(face.value))), 0);
      field("counted").value = plain(sum);
    }
    update();
  });
  update();
}
