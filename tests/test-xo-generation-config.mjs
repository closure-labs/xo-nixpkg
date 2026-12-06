import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

const { getGenerationConfigFile, loadGenerationConfig, requireStorePath } = await import(
  pathToFileURL(process.env.XO_GENERATION_CONFIG_MODULE)
)
const { default: Config } = await import(pathToFileURL(process.env.XO_GENERATION_MIXIN_MODULE))

test('generation option is explicit and rejects an ambiguous or relative filename', () => {
  assert.equal(getGenerationConfigFile(['--safe-mode']), undefined)
  assert.equal(getGenerationConfigFile(['--nix-generation-config=/nix/store/config']), '/nix/store/config')
  assert.throws(() => getGenerationConfigFile(['--nix-generation-config=relative.json']), /Expected one/)
  assert.throws(() => getGenerationConfigFile(['--nix-generation-config']), /Expected one/)
  assert.throws(() => getGenerationConfigFile(['--nix-generation-config=/one', '--nix-generation-config=/two']), /Expected one/)
})

test('generation config uses the vendor settings and explicit store inputs', async t => {
  const root = await mkdtemp(join(tmpdir(), 'xo-generation-test-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const storeDir = join(root, 'store')
  const appDir = join(storeDir, 'package', 'xo-server')
  const localConfigFile = join(root, 'config.z-auto.json')
  const configFile = join(storeDir, 'generation.json')
  await mkdir(appDir, { recursive: true })
  await writeFile(join(appDir, 'config.toml'), `
[http]
redirectToHttps = false
[[http.listen]]
port = 80
[[http.listen]]
port = 443
[plugins]
lookupPaths = ['/usr/local/lib/node_modules']
`)
  const generation = { version: 1, config: { http: { listen: [{ port: 8443 }] }, redis: { socket: '/run/redis.sock' } } }
  const writeGeneration = () => writeFile(configFile, JSON.stringify(generation))
  const load = () => loadGenerationConfig({ appDir, appName: 'xo-server', configFile, localConfigFile, storeDir })
  await writeGeneration()

  const beforeGeneration = await load()
  assert.equal(beforeGeneration.http.sessionSecret, undefined)
  assert.equal(beforeGeneration.http.redirectToHttps, false)
  assert.deepEqual(beforeGeneration.http.listen, [{ port: 8443 }])
  assert.deepEqual(beforeGeneration.plugins.lookupPaths, [join(appDir, 'node_modules'), dirname(appDir)])
  assert.equal(beforeGeneration.redis.socket, '/run/redis.sock')

  const token = Buffer.alloc(32, 0x61).toString('base64url')
  await writeFile(localConfigFile, JSON.stringify({ http: { sessionSecret: token, redirectToHttps: true }, redis: { socket: '/tmp/ignored' } }))
  const generated = await load()
  assert.equal(generated.http.sessionSecret, token)
  assert.equal(generated.http.redirectToHttps, false)
  assert.equal(generated.redis.socket, '/run/redis.sock')

  generation.sessionSecretFile = join(root, 'session-secret')
  await writeFile(generation.sessionSecretFile, 'managed\n', { mode: 0o600 })
  await writeGeneration()
  assert.equal((await load()).http.sessionSecret, 'managed')

  generation.config.plugins = { lookupPaths: [root] }
  await writeGeneration()
  await assert.rejects(load, /cannot set a session secret value or plugin lookup paths/)
  delete generation.config.plugins

  const outsideStore = join(root, 'outside-store.mjs')
  await writeFile(outsideStore, '')
  const escapedPlugin = join(appDir, 'escaped.mjs')
  await symlink(outsideStore, escapedPlugin)
  await assert.rejects(requireStorePath(escapedPlugin, 'XO plugin', storeDir), /must resolve to the Nix store/)
  await assert.rejects(requireStorePath(outsideStore, 'XO plugin', storeDir), /must resolve to the Nix store/)
  assert.equal(await requireStorePath(configFile, 'XO generation config', storeDir), configFile)

  const secretInStore = join(storeDir, 'secret')
  await writeFile(secretInStore, 'unsafe')
  const secretSymlink = join(root, 'secret-link')
  await symlink(secretInStore, secretSymlink)
  generation.sessionSecretFile = secretSymlink
  await writeGeneration()
  await assert.rejects(load, /must resolve outside the Nix store/)

  delete generation.sessionSecretFile
  await writeGeneration()
  await writeFile(localConfigFile, JSON.stringify({ http: { sessionSecret: `${token}=` } }))
  await assert.rejects(load, /Invalid session secret in generated XO state/)
  await writeFile(localConfigFile, '[]')
  await assert.rejects(load, /Invalid generated XO state/)
  await writeFile(localConfigFile, 'invalid runtime state')
  await assert.rejects(load, /^Error: Invalid JSON in generated XO state$/)
})

test('built-in plugin entry points resolve from the packaged search roots', async () => {
  const appDir = process.env.XO_GENERATION_APP_DIR
  const storeDir = resolve(appDir, '../../../../..')
  const resolvePlugin = createRequire(`${appDir}/dist/index.mjs`).resolve
  for (const plugin of ['xo-server-backup-reports', 'xo-server-openmetrics']) {
    const pluginDir = await requireStorePath(join(dirname(appDir), plugin), 'XO plugin package', storeDir)
    await requireStorePath(resolvePlugin(pluginDir), 'XO plugin', storeDir)
  }
})

test('immutable startup config initializes consumers without registering file watching', () => {
  const events = []
  const app = { hooks: { on: event => events.push(event) } }
  const config = { redis: { socket: '/run/redis.sock' } }
  const immutable = new Config(app, { config, watchConfig: false })
  const values = []
  const unwatch = immutable.watch('redis.socket', socket => values.push(socket))
  assert.deepEqual(values, [config.redis.socket])
  assert.deepEqual(events, [])
  unwatch()

  const legacy = new Config(app, { config })
  assert.equal(legacy.get('redis.socket'), config.redis.socket)
  assert.deepEqual(events, ['start'])
})
