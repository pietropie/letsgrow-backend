/**
 * Cadastra em lote as fotos das strains: cada <slug>.webp (ou .png, .jpg) vai para a ficha de mesmo slug.
 *
 *   node scripts/upload_strain_images.mjs            só confere, não envia nada
 *   node scripts/upload_strain_images.mjs --enviar   envia as que faltam
 *
 * Opções: --pasta <caminho> (padrão: "../Buds Foto Leves") e --api-url <url>.
 *
 * Ficha que já tem foto é pulada, nunca substituída; nenhuma ficha é criada ou apagada.
 * Pode ser repetido: só envia o que ainda falta.
 *
 * O ADMIN_TOKEN é lido de LETSGROW_ADMIN_TOKEN ou pedido num campo oculto. Nunca o passe
 * como argumento (fica no histórico do terminal).
 */
import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'

const TYPES = { '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp' }
const PAGE = 200
const here = path.dirname(fileURLToPath(import.meta.url))

const { values: opt } = parseArgs({
  options: {
    enviar: { type: 'boolean', default: false },
    pasta: { type: 'string', default: path.join(here, '..', '..', 'Buds Foto Leves') },
    'api-url': { type: 'string', default: 'https://api.letsgrowapp.com.br/api/v1' },
  },
})

const api = opt['api-url'].replace(/\/+$/, '')
const { protocol, hostname } = new URL(api)
if (protocol !== 'https:' && !['localhost', '127.0.0.1'].includes(hostname)) fail('Use um endereço https: o token vai no cabeçalho.')

function fail(message) {
  console.error(`[ERRO] ${message}`)
  process.exit(1)
}

function askHidden(label) {
  if (!process.stdin.isTTY) fail('Rode num terminal interativo ou defina LETSGROW_ADMIN_TOKEN.')
  return new Promise((resolve) => {
    let typed = ''
    process.stdout.write(label)
    process.stdin.setRawMode(true).setEncoding('utf8').resume()
    process.stdin.on('data', (chunk) => {
      for (const char of chunk) {
        if (char === '\u0003') { process.stdout.write('\n'); process.exit(130) }
        if (char === '\r' || char === '\n') {
          process.stdin.setRawMode(false).pause()
          process.stdin.removeAllListeners('data')
          process.stdout.write('\n')
          return resolve(typed.trim())
        }
        typed = char === '\u007f' || char === '\b' ? typed.slice(0, -1) : typed + char
      }
    })
  })
}

async function call(token, route, init = {}) {
  const res = await fetch(api + route, { ...init, headers: { 'X-Admin-Token': token }, signal: AbortSignal.timeout(60_000) })
  if (res.status === 401 || res.status === 403) fail('Token de admin recusado.')
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${(await res.text()).slice(0, 200)}`)
  return res.json()
}

async function listStrains(token) {
  const all = []
  for (;;) {
    const page = await call(token, `/admin/strains?limit=${PAGE}&offset=${all.length}`)
    all.push(...page.items)
    if (!page.items.length || all.length >= page.total) return all
  }
}

const show = (label, items) => { if (items.length) console.log(`\n${label} (${items.length}):\n  ${items.join('\n  ')}`) }

const photos = new Map((await readdir(opt.pasta))
  .filter((file) => TYPES[path.extname(file).toLowerCase()])
  .map((file) => [path.parse(file).name, file]))
if (!photos.size) fail(`Nenhuma imagem em ${opt.pasta}`)

const token = process.env.LETSGROW_ADMIN_TOKEN?.trim() || await askHidden('Cole o ADMIN_TOKEN (não aparece na tela) e tecle Enter: ')
if (!token) fail('Token vazio.')

const strains = await listStrains(token).catch((error) => fail(`Não consegui listar as strains. ${error.message}`))
const slugs = new Set(strains.map((s) => s.slug))
const missing = strains.filter((s) => !s.image_url)
const queue = missing.filter((s) => photos.has(s.slug))

console.log(`\nStrains cadastradas: ${strains.length}`)
console.log(`Já têm foto (não mexo): ${strains.length - missing.length}`)
console.log(`Prontas para receber foto: ${queue.length}`)
show('Sem foto e sem arquivo na pasta', missing.filter((s) => !photos.has(s.slug)).map((s) => `${s.name} [${s.slug}]`))
show('Arquivos sem ficha com o mesmo nome', [...photos].filter(([slug]) => !slugs.has(slug)).map(([, file]) => file))

if (!opt.enviar) {
  console.log('\nFoi só a conferência: nada foi enviado. Para enviar, rode de novo com --enviar')
} else {
  const failed = []
  for (const [index, strain] of queue.entries()) {
    const file = photos.get(strain.slug)
    try {
      const form = new FormData()
      form.append('file', new Blob([await readFile(path.join(opt.pasta, file))], { type: TYPES[path.extname(file).toLowerCase()] }), file)
      const saved = await call(token, `/admin/strains/${strain.id}/image`, { method: 'POST', body: form })
      if (!saved.image_url) throw new Error('a ficha voltou sem a foto')
      console.log(`[${index + 1}/${queue.length}] ${strain.name}`)
    } catch (error) {
      failed.push(`${strain.name}: ${error.message}`)
      console.log(`[${index + 1}/${queue.length}] ${strain.name} FALHOU`)
    }
  }
  console.log(`\nEnviadas: ${queue.length - failed.length} de ${queue.length}`)
  show('Falharam (rode de novo para tentar só estas)', failed)
  if (failed.length) process.exitCode = 1
}
