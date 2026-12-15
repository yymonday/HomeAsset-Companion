// Bundle the real cards with synthetic data only. No server, HA URL, API key or package install.
const fs = require("node:fs");
const path = require("node:path");
const root = path.join(__dirname,"..");
const read = name => fs.readFileSync(path.join(__dirname,"fixtures",name),"utf8");
const card = name => fs.readFileSync(path.join(root,"custom_components/device_companion/frontend",
  "device-companion-" + name + ".js"),"utf8").replace(/^import .*;\s*$/gm,"").replace(/^export /gm,"");
const code = [card("images"), ...["maintenance","card","compact-card","summary"].map(name =>
  ";(() => {\n" + card(name) + "\n})();")].join("\n");
const fixture = read("restore-scenarios.json");
const preview = read("restore-preview.template.html")
  .replace("/* BUNDLED_CARDS */",()=>code.replace(/<\/script/gi,"<\\/script"))
  .replace("/* TASK_REPORTS */",()=>fixture.replaceAll("<","\\u003c"));
const out = path.join(root,".impeccable/review/b16/HomeAsset-b16.html");
fs.mkdirSync(path.dirname(out),{recursive:true});
fs.writeFileSync(out,preview);
console.log(out);
