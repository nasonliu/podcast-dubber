// 一次性核对脚本：app.js 里 $("...") / $(`...`) 引用的静态 id 必须存在于 index.html
const fs = require("fs");
const path = require("path");
const root = path.join(__dirname, "..");
const js = fs.readFileSync(path.join(root, "src/podcast_dubber/web/app.js"), "utf8");
const html = fs.readFileSync(path.join(root, "src/podcast_dubber/web/index.html"), "utf8");

const htmlIds = new Set([...html.matchAll(/id="([^"]+)"/g)].map((m) => m[1]));

const used = new Set();
// $("literal")
for (const m of js.matchAll(/\$\(\s*"([^"]+)"\s*\)/g)) used.add(m[1]);
// $(`template`) 动态模板：展开已知前缀
for (const m of js.matchAll(/\$\(\s*`([^`]+)`\s*\)/g)) {
  const tpl = m[1];
  if (tpl === "${id}-value") {
    ["voice-volume","background-volume","limiter","voice-target-lufs","voice-true-peak-db","tts-speech-rate","original-ducking-level","duck-fade-seconds"]
      .forEach((id) => used.add(`${id}-value`));
  } else if (tpl === "${provider}-key-status" || tpl === "${provider}-key" || tpl === "test-${provider}" || tpl === "${provider}-test-result") {
    for (const p of ["qwen", "deepseek"]) used.add(tpl.replace("${provider}", p));
  } else if (!tpl.includes("${")) {
    used.add(tpl);
  } else {
    console.log("未覆盖的动态模板:", tpl);
  }
}

let fail = 0;
for (const id of used) {
  if (!htmlIds.has(id)) { console.log("缺失 id:", id); fail = 1; }
}
console.log(`共核对 ${used.size} 个静态 id，HTML 中定义 ${htmlIds.size} 个 id`);
process.exit(fail);
