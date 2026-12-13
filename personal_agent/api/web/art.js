const paths = {
  settings: "M9.5 3l.5-1h4l.8 2.5 2 .9 2.5-.8 2 3.5-1.8 2v3.8l1.8 2-2 3.5-2.5-.8-2 .9L14 22h-4l-.8-2.5-2-.9-2.5.8-2-3.5 1.8-2v-3.8l-1.8-2 2-3.5 2.5.8 2-.9z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
  left: "M19 12H5m6-6-6 6 6 6",
  fold: "M6 3l6 6 6-6M6 21l6-6 6 6",
  unfold: "M6 9l6-6 6 6M6 15l6 6 6-6",
  spark: "M10 3Q10 12 2 13Q10 14 10 22Q11 14 19 13Q11 12 10 3ZM19 2v6m-3-3h6",

  panel: "M4 4h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V5q0-1 1-1M9 4v16",
  compose:
    "M12 4H6a3 3 0 0 0-3 3v11a3 3 0 0 0 3 3h11a3 3 0 0 0 3-3v-6M16 5l3 3m-9 9-4 1 1-4L18 3a2.12 2.12 0 0 1 3 3Z",
  search: "M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0Zm-2 5 5 5",
  target: "M21 12a9 9 0 1 1-9-9m5 9a5 5 0 1 1-5-5m0 5 9-9m-4 0v4h4",
  tasks:
    "M9 5h12M9 12h12M9 19h12M2 5l1.5 1.5L6 3.5M2 12l1.5 1.5L6 10.5M2 19l1.5 1.5L6 17.5",
  calendar:
    "M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2M3 10h18M8 3v4m8-4v4m-9 8h2m4 0h2",
  shield:
    "M12 2c3 2 6 3 8 3v6c0 5-3 8-8 11-5-3-8-6-8-11V5c2 0 5-1 8-3Zm-4 10 3 3 5-6",
  bell: "M5 10a7 7 0 0 1 14 0c0 6 2 5 2 7H3c0-2 2-1 2-7M10 20q2 3 4 0",
  moon: "M20.5 14A9 9 0 0 1 10 3.5a9 9 0 1 0 10.5 10.5Z",
  sun: "M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5",
  plus: "M5 12h14M12 5v14",
  down: "M6 9l6 6 6-6",
  up: "M12 20V4m-7 7 7-7 7 7",
  stop: "M6 6h12v12H6Z",
  x: "M6 6l12 12M6 18 18 6",
  book: "M3 4q5-1 9 2 4-3 9-2v15q-5-1-9 2-4-3-9-2Zm9 2v15",
  layers: "M12 2 2 7l10 5 10-5Zm-10 10 10 5 10-5M2 17l10 5 10-5",
  chat: "M12 3c5 0 9 3.5 9 8.5S17 20 12 20q-2 0-4-1l-5 2 1.5-5Q3 14 3 11.5C3 6.5 7 3 12 3Z",
  inbox: "M3 14l3-10h12l3 10v6H3Zm0 0h6l1 2h4l1-2h6",
  copy: "M9 9h12v12H9ZM5 15H3V3h12v2",
};
export const icon = (name) =>
  `<svg aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.65" fill="${name === "stop" ? "currentColor" : "none"}" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
// Fine contours from two overlapping ridgelines.
export function draw() {
  document
    .querySelectorAll("[data-icon]")
    .forEach((el) =>
      el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)),
    );
  if (!document.getElementById("art")) return;
  let lines = "";
  for (let i = 0; i < 38; i++) {
    const t = i / 37;
    const path = `M0 72 C 78 ${72 + t * 24}, 96 ${-14 + 100 * t}, 178 ${53 + 19 * t} S 270 ${-51 + 156 * t}, 341 ${35 + 34 * t} S 410 ${56 + 30 * t},480 72`;
    lines += `<path d="${path}" stroke="url(#ink)" opacity="${0.85 - 0.55 * t}"/>`;
  }
  document.querySelector("#art").innerHTML =
    `<defs><linearGradient id="ink"><stop stop-color="#988ae7" stop-opacity="0"/><stop offset=".28" stop-color="#9483eb"/><stop offset=".57" stop-color="#6041cf"/><stop offset=".78" stop-color="#9992f6"/><stop offset="1" stop-color="#b5adf3" stop-opacity="0"/></linearGradient></defs><g fill="none" stroke-width=".8">${lines}</g>`;
}
