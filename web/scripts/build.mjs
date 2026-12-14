import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.resolve(__dirname, "..");
const distDir = path.join(webRoot, "dist");
const assetsDir = path.join(distDir, "assets");

fs.rmSync(distDir, { recursive: true, force: true });
fs.mkdirSync(assetsDir, { recursive: true });

const esbuildBin = process.env.ESBUILD_BINARY_PATH || "esbuild";

const args = [
  path.join(webRoot, "src/main.ts"),
  "--bundle",
  "--format=esm",
  "--target=es2022",
  "--minify",
  "--outfile=" + path.join(assetsDir, "app.js"),
  "--loader:.svg=dataurl",
  "--loader:.png=dataurl",
  "--loader:.woff=dataurl",
  "--loader:.woff2=dataurl",
  "--loader:.ttf=dataurl",
];
if (process.env.OFFSHAPE_SOURCEMAP === "1") {
  args.push("--sourcemap");
}

// Bundle TypeScript + ESM dependencies (three-cad-viewer, three, konva) and CSS via nixpkgs esbuild
execFileSync(esbuildBin, args, { cwd: webRoot, stdio: "inherit" });

// Inject content hashes into dist/index.html so Nix store's 1970 mtime never triggers stale browser caching
function fileHash(p) {
  return crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex").slice(0, 10);
}
const jsHash = fileHash(path.join(assetsDir, "app.js"));
const cssHash = fileHash(path.join(assetsDir, "app.css"));
let html = fs.readFileSync(path.join(webRoot, "index.html"), "utf-8");
html = html
  .replace("./assets/app.css", `./assets/app.css?v=${cssHash}`)
  .replace("./assets/app.js", `./assets/app.js?v=${jsHash}`);
fs.writeFileSync(path.join(distDir, "index.html"), html, "utf-8");
console.log(`Built offshape static web bundle into ${distDir} (js=${jsHash}, css=${cssHash})`);
