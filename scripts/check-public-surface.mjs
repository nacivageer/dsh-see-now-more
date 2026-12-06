#!/usr/bin/env node
/**
 * check-public-surface.mjs — 推送前的公开面检查（pre-push）。
 *
 * 查三样：这次要推的提交信息、被推 ref 的树（文本文件）、树里的 docs/tasks 路径。
 * 只读本地 git，不碰网络。命中就 exit 1，push 被 git 拦下。
 * 行内写 `public-surface: allow` 可跳过该行（只用于字表这类误报，别拿它藏东西）。
 */
import { execFileSync } from 'node:child_process'
import { PATTERNS, EXEMPT } from './public-surface-patterns.mjs'

const root = execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim()
const git = (args) =>
  execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 128 * 1024 * 1024 })
const ZERO = /^0+$/
// git grep 的 ERE 不支持 lookahead：先用字面前缀抓候选，再用 JS 正则复核。
const CANDIDATE = '格|她|用户|交接文|handoff|docs/tasks|任务书|私人称呼|私下决策|公开文档守卫'
const EXCLUDE = EXEMPT.map((path) => `:(exclude)${path}`)

function readStdin() {
  return new Promise((resolve) => {
    if (process.stdin.isTTY) return resolve('')
    let data = ''
    process.stdin.setEncoding('utf8')
    process.stdin.on('data', (chunk) => (data += chunk))
    process.stdin.on('end', () => resolve(data))
    process.stdin.resume()
  })
}

function reason(text) {
  for (const { re, why } of PATTERNS) if (re.test(text)) return why
  return null
}

function scanText(text, where, hits) {
  text.split(/\r?\n/).forEach((line, index) => {
    const why = reason(line)
    if (why) hits.push(`${where}:${index + 1}: ${why} — ${line.trim().slice(0, 120)}`)
  })
}

function commitHits(localSha, remoteSha) {
  const hits = []
  let log = ''
  try {
    log = remoteSha && !ZERO.test(remoteSha)
      ? git(['log', `${remoteSha}..${localSha}`, '--format=@@%h%n%B'])
      : git(['log', localSha, '--not', '--remotes', '--format=@@%h%n%B'])
  } catch {
    log = ''
  }
  for (const block of log.split('@@').filter(Boolean)) {
    const newline = block.indexOf('\n')
    const sha = (newline < 0 ? block : block.slice(0, newline)).trim()
    const body = newline < 0 ? '' : block.slice(newline + 1)
    scanText(body, `commit ${sha}`, hits)
  }
  return hits
}

function treeHits(localSha) {
  const hits = []
  try {
    const found = git(['grep', '-n', '-I', '--no-color', '-E', CANDIDATE, localSha, '--', '.', ...EXCLUDE])
    for (const line of found.split(/\r?\n/).filter(Boolean)) {
      const match = line.match(/^[0-9a-f]{7,40}:(.*):(\d+):(.*)$/)
      if (!match) continue
      const [, path, lineNo, text] = match
      if (text.includes('public-surface: allow')) continue
      const why = reason(text)
      if (why) hits.push(`${path}:${lineNo}: ${why} — ${text.trim().slice(0, 120)}`)
    }
  } catch {
    // git grep 无命中时 exit 1
  }
  try {
    const paths = git(['ls-tree', '-r', '--name-only', localSha, '--', 'docs/tasks'])
    for (const path of paths.split(/\r?\n/).filter(Boolean)) {
      hits.unshift(`${path}: 内部记录目录不应入库`)
    }
  } catch {
    // 没有该目录
  }
  return hits
}

async function main() {
  const input = await readStdin()
  const refs = []
  if (input.trim()) {
    for (const line of input.trim().split(/\r?\n/)) {
      const [, localSha, , remoteSha] = line.trim().split(/\s+/)
      if (!localSha || ZERO.test(localSha)) continue
      refs.push({ localSha, remoteSha })
    }
  } else {
    refs.push({ localSha: git(['rev-parse', 'HEAD']).trim(), remoteSha: null })
  }

  const hits = []
  const seen = new Set()
  for (const { localSha, remoteSha } of refs) {
    if (seen.has(localSha)) continue
    seen.add(localSha)
    hits.push(...commitHits(localSha, remoteSha), ...treeHits(localSha))
  }

  if (hits.length) {
    console.error(`[公开面检查] ${hits.length} 处不该进公开面：`)
    for (const hit of hits.slice(0, 40)) console.error(`  ${hit}`)
    if (hits.length > 40) console.error(`  …还有 ${hits.length - 40} 处`)
    console.error('改掉再推；提交信息也算公开面。')
    process.exit(1)
  }
  console.log('[公开面检查] 通过')
}

await main()
