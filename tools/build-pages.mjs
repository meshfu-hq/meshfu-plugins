// Builds each plugin's page part: <id>/page-src/main.(js|ts) -> <id>/page/index.js, one self-contained ES module
// with its own copy of Svelte (so a plugin never depends on MeshFu's page internals).
//   node tools/build-pages.mjs [id ...]
import { build } from 'vite'
import { svelte } from '@sveltejs/vite-plugin-svelte'
import { existsSync, readdirSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const want = process.argv.slice(2)
for (const id of readdirSync(root).sort()) {
  if (want.length && !want.includes(id)) continue
  const entry = ['main.ts', 'main.js'].map((f) => join(root, id, 'page-src', f)).find(existsSync)
  if (!entry) continue
  await build({
    configFile: false, logLevel: 'warn', root: join(root, id),
    plugins: [svelte({ compilerOptions: { css: 'injected' } })],
    build: { outDir: join(root, id, 'page'), emptyOutDir: false, target: 'es2020', minify: true, sourcemap: false,
             lib: { entry, formats: ['es'], fileName: () => 'index.js' }, rollupOptions: { output: { inlineDynamicImports: true } } },
  })
  console.log('built', id)
}
