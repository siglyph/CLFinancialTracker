// On every page: lock forms while they send, ask before removing, show problems.

const dialog = document.createElement("dialog");

function ask(question, action) {
  dialog.replaceChildren();
  const text = document.createElement("p");
  text.textContent = question;
  const row = document.createElement("div");
  row.className = "actions";
  const no = document.createElement("button");
  no.className = "button";
  no.textContent = "Go back";
  no.autofocus = true;
  const yes = document.createElement("button");
  yes.className = "button button-danger";
  yes.textContent = action;
  row.append(no, yes);
  dialog.append(text, row);
  if (!dialog.isConnected) document.body.append(dialog);
  dialog.showModal();
  return new Promise((resolve) => {
    no.onclick = () => dialog.close();
    yes.onclick = () => dialog.close("yes");
    dialog.onclose = () => {
      resolve(dialog.returnValue === "yes");
      dialog.returnValue = "";
    };
  });
}

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (event.defaultPrevented || form.method !== "post") return;
  if (form.dataset.sent) {
    event.preventDefault(); // a second tap while the first is on its way
    return;
  }
  if (form.dataset.confirm && !form.dataset.confirmed) {
    event.preventDefault();
    const button = event.submitter ?? form.querySelector("button");
    if (await ask(form.dataset.confirm, button.textContent.trim())) {
      form.dataset.confirmed = "1";
      form.requestSubmit(button);
    }
    return;
  }
  if ("noLock" in form.dataset) return;
  form.dataset.sent = "1";
  // After this event, so the pressed button's own value is still sent.
  setTimeout(() => {
    for (const button of form.querySelectorAll("button")) button.disabled = true;
  });
});

// Coming back with the Back button must not leave a page locked.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  for (const form of document.querySelectorAll("form[data-sent]")) {
    delete form.dataset.sent;
    delete form.dataset.confirmed;
    for (const button of form.querySelectorAll("button")) button.disabled = false;
  }
});

document.querySelector("[data-focus]")?.focus();

// Open the category that was just changed.
if (location.hash.startsWith("#c")) {
  const target = document.getElementById(location.hash.slice(1));
  if (target instanceof HTMLDetailsElement) target.scrollIntoView({ block: "center" });
}
