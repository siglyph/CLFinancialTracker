// Choosing receipt photos. They are made smaller on the phone first, so a
// 5 MB photo does not have to travel over slow mobile data.

const form = document.querySelector("[data-scan]");
const shots = form.querySelector("[data-shots]");
const send = form.querySelector("[data-send]");
const problem = form.querySelector("[data-scan-problem]");
const inputs = [form.querySelector("[data-camera]"), form.querySelector("[data-gallery]")];
const LONG_EDGE = 2200;
const MOST = 6;
let photos = [];

async function shrink(file) {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, LONG_EDGE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.85));
    return blob && blob.size < file.size ? blob : file;
  } catch {
    return file; // the server can open more kinds of photo than the browser can
  }
}

function say(text) {
  problem.textContent = text;
  problem.hidden = !text;
  if (text) problem.scrollIntoView({ block: "center" });
}

function draw() {
  shots.replaceChildren(
    ...photos.map((photo, index) => {
      const item = document.createElement("li");
      const image = document.createElement("img");
      image.src = photo.preview;
      image.alt = `Photo ${index + 1}`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "✕";
      remove.setAttribute("aria-label", `Remove photo ${index + 1}`);
      remove.onclick = () => {
        URL.revokeObjectURL(photo.preview);
        photos = photos.filter((other) => other !== photo);
        draw();
      };
      item.append(image, remove);
      return item;
    }),
  );
  shots.hidden = !photos.length;
  send.hidden = !photos.length;
  form.querySelector("[data-camera-label]").textContent = photos.length ? "Take another photo of this receipt" : "Take a photo";
  form.querySelector("[data-camera]").closest("label").classList.toggle("button-main", !photos.length);
}

for (const input of inputs) {
  input.addEventListener("change", async () => {
    say("");
    const files = [...input.files];
    input.value = "";
    if (photos.length + files.length > MOST) say(`Use ${MOST} photos or fewer for one receipt.`);
    for (const file of files.slice(0, MOST - photos.length)) {
      const blob = await shrink(file);
      photos.push({ blob, name: file.name || "receipt.jpg", preview: URL.createObjectURL(blob) });
      draw();
    }
  });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (send.disabled) return;
  const label = send.textContent;
  send.disabled = true;
  send.textContent = "Sending the photo…";
  say("");
  const body = new FormData();
  for (const photo of photos) body.append("photos", photo.blob, photo.name);
  try {
    const response = await fetch("/scan", { method: "POST", body, headers: { accept: "application/json" } });
    if (response.redirected) {
      location.assign("/login?next=/scan");
      return;
    }
    const answer = await response.json();
    if (answer.go) {
      location.assign(answer.go);
      return;
    }
    say(answer.problem ?? "The photo could not be saved. Try again.");
  } catch {
    say("The photo was not sent. Check the internet, then tap the button again. Your photo is still here.");
  }
  send.disabled = false;
  send.textContent = label;
});

window.addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});
draw();
