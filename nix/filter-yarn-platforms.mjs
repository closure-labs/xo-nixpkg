// SPDX-License-Identifier: Apache-2.0
// yarnConfigHook uses --ignore-platform. Give tar the literal paths of
// optional packages that cannot execute on this builder, leaving Yarn's
// lock validation, offline mirror, workspace links and .bin links intact.
import { existsSync, globSync, linkSync, lstatSync, readFileSync, readdirSync, renameSync } from 'node:fs'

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

// GNU tar can store repeated, read-only compiler inputs as hard links.
// Never link executables, package metadata, patch targets or module trees.
// Yarn has already selected the version at every workspace and .bin link.
const copies = new Map()
function shareCompilerFiles(directory, pkg, prefix = '') {
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = directory + '/' + entry.name
    const relative = prefix + entry.name
    if (entry.isDirectory() && entry.name !== 'node_modules') {
      shareCompilerFiles(path, pkg, relative + '/')
      continue
    }
    if (!entry.isFile()) continue
    const compiler = pkg.name === 'typescript' && /^lib\/.*\.(?:js|json)$/.test(relative)
    if (!compiler && !/\.d\.[cm]?ts(?:\.map)?$/.test(relative)) continue
    const { mode, size, nlink } = lstatSync(path)
    if (nlink !== 1 || (mode & 0o111)) continue
    const key = JSON.stringify([pkg.name, pkg.version, relative, mode, size])
    const first = copies.get(key)
    if (first === undefined) copies.set(key, path)
    else if (readFileSync(first).equals(readFileSync(path))) {
      linkSync(first, path + '.xo-link')
      renameSync(path + '.xo-link', path)
    }
  }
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
    if (root.workspaces?.length && typeof pkg.version === 'string' &&
        (pkg.name === 'typescript' || pkg.name?.startsWith('@types/'))) {
      shareCompilerFiles(path, pkg)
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
