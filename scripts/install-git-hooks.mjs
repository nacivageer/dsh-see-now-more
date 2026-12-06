#!/usr/bin/env node
/** 安装本仓的 git 钩子：pre-push 跑公开面检查。重复运行会覆盖。 */
import { writeFileSync, chmodSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'

const root = execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim()
const target = join(root, '.git', 'hooks', 'pre-push')
writeFileSync(
  target,
  '#!/bin/sh\nnode "$(git rev-parse --show-toplevel)/scripts/check-public-surface.mjs"\n',
  'utf8',
)
try {
  chmodSync(target, 0o755)
} catch {
  // Windows 上无意义，git 仍会执行
}
console.log(`installed ${target}`)
