// SPDX-License-Identifier: Apache-2.0
// yarnConfigHook uses --ignore-platform. Give tar the literal paths of
// optional packages that cannot execute on this builder, leaving Yarn's
// lock validation, offline mirror, workspace links and .bin links intact.
import { existsSync, globSync, lstatSync, readFileSync, readdirSync } from 'node:fs'

const optional = new Set()
const required = new Set()
const incompatible = []

function supports(values, target) {
  if (values === undefined) return true
  if (typeof values === 'string') values = [values]
  return !values.includes('!' + target) &&
    (values.includes(target) || values.every(value => value.startsWith('!')))
}

function manifest(file, workspace = false) {
  const pkg = JSON.parse(readFileSync(file, 'utf8'))
  for (const name of Object.keys(pkg.optionalDependencies ?? {})) optional.add(name)
  for (const deps of [pkg.dependencies, pkg.peerDependencies, workspace && pkg.devDependencies]) {
    for (const name of Object.keys(deps ?? {})) required.add(name)
  }
  return pkg
}

function scan(directory) {
  if (!lstatSync(directory, { throwIfNoEntry: false })?.isDirectory()) return
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    if (!entry.isDirectory() || entry.name.startsWith('.')) continue
    const path = directory + '/' + entry.name
    if (entry.name.startsWith('@')) {
      scan(path)
      continue
    }
    if (!existsSync(path + '/package.json')) continue
    const pkg = manifest(path + '/package.json')
    if (!pkg.bin && (!supports(pkg.os, process.platform) || !supports(pkg.cpu, process.arch) ||
        !supports(pkg.libc, process.argv[2]))) {
      incompatible.push([path, pkg.name])
    }
    scan(path + '/node_modules')
  }
}

const root = manifest('package.json', true)
for (const pattern of root.workspaces ?? []) {
  for (const file of globSync(pattern + '/package.json')) manifest(file, true)
}
for (const directory of process.argv.slice(3)) scan(directory)
for (const [path, name] of incompatible) {
  // Keep every copy if any consumer requires this name, even if hoisted.
  if (optional.has(name) && !required.has(name)) {
    if (/[\r\n]/.test(path)) throw new Error('Invalid tar exclusion path')
    console.log(path)
  }
}
