// Builds web/src into one self-contained web/dist/index.html: Stimulus and the controllers bundled and
// minified, the CSS minified, the logo inlined. Moonraker serves that file at /server/mooncord, so a
// printer needs no Node, and the page loads nothing from the internet.
//
//   npm run build     once
//   npm run watch     again on every change in src (scripts/launch-dev.sh web runs this)

import * as esbuild from "esbuild"
import { mkdir, readFile, writeFile } from "node:fs/promises"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const root = dirname(fileURLToPath(import.meta.url))
const src = join(root, "src")
const output = join(root, "dist", "index.html")
const watching = process.argv.includes("--watch")

async function bundle(entry, loader = {}) {
  const result = await esbuild.build({
    entryPoints: [join(src, entry)],
    bundle: true,
    minify: true,
    write: false,
    format: entry.endsWith(".js") ? "iife" : undefined,
    target: ["es2020", "chrome90", "firefox90", "safari14"],
    legalComments: "none",
    loader,
  })
  return result.outputFiles[0].text.trim()
}

async function build() {
  const started = performance.now()
  const [template, script, style, logo] = await Promise.all([
    readFile(join(src, "index.html"), "utf8"),
    bundle("main.js"),
    bundle("style.css"),
    readFile(join(src, "logo.webp")),
  ])
  // A function as the replacement, so `$` in the bundle is not read as a replacement pattern.
  const html = template
    .replaceAll("{{logo}}", () => `data:image/webp;base64,${logo.toString("base64")}`)
    .replace("{{style}}", () => style)
    .replace("{{script}}", () => script.replaceAll("</script", "<\\/script"))
  await mkdir(dirname(output), { recursive: true })
  await writeFile(output, html)
  const size = (Buffer.byteLength(html) / 1024).toFixed(1)
  console.log(`built dist/index.html (${size} KB) in ${Math.round(performance.now() - started)} ms`)
}

await build()

if (watching) {
  const { watch } = await import("node:fs")
  let timer
  watch(src, { recursive: true }, () => {
    clearTimeout(timer)
    timer = setTimeout(() => build().catch((error) => console.error(error.message)), 80)
  })
  console.log("watching src for changes…")
}
