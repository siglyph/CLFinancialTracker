// Whole centavos, like the server. The server checks everything again.

export function parse(text) {
  const clean = text.trim().replace("\u2212", "-").replace(/^(-?)\s*(?:₱|php|p(?=[\s\d.-]))\s*/i, "$1");
  const match = /^(-?)(\d{1,3}(?:,\d{3})+|\d+)?(?:\.(\d{0,2}))?$/.exec(clean);
  if (!match || (match[2] === undefined && !match[3])) return null;
  const pesos = Number((match[2] ?? "0").replaceAll(",", ""));
  const centavos = pesos * 100 + Number((match[3] ?? "").padEnd(2, "0"));
  return match[1] ? -centavos : centavos;
}

export function format(centavos) {
  const whole = Math.floor(Math.abs(centavos) / 100).toLocaleString("en-US");
  const rest = Math.abs(centavos) % 100;
  const tail = rest ? `.${String(rest).padStart(2, "0")}` : "";
  return `${centavos < 0 ? "\u2212" : ""}₱${whole}${tail}`;
}

export function plain(centavos) {
  const whole = Math.floor(Math.abs(centavos) / 100).toLocaleString("en-US");
  return `${centavos < 0 ? "-" : ""}${whole}.${String(Math.abs(centavos) % 100).padStart(2, "0")}`;
}
