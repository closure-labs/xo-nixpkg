import appConf from 'app-conf'
import mergeWith from 'lodash/mergeWith.js'
import { constants } from 'node:fs'
import { open, realpath } from 'node:fs/promises'
import { dirname, isAbsolute, join } from 'node:path'

const CONFIG_OPTION = '--nix-generation-config'

export function getGenerationConfigFile(args) {
  const options = args.filter(arg => arg === CONFIG_OPTION || arg.startsWith(`${CONFIG_OPTION}=`))
  if (options.length === 0) return undefined

  const file = options[0].slice(CONFIG_OPTION.length + 1)
  if (options.length !== 1 || !isAbsolute(file)) {
    throw new Error(`Expected one ${CONFIG_OPTION}=ABSOLUTE_FILE argument`)
  }
  return file
}

function isStorePath(path, storeDir) {
  return isAbsolute(path) && path.startsWith(`${storeDir}/`)
}

export async function requireStorePath(path, description, storeDir = '/nix/store') {
  if (!isStorePath(path, storeDir)) throw new Error(`${description} must resolve to the Nix store`)
  const resolved = await realpath(path)
  if (!isStorePath(resolved, storeDir)) {
    throw new Error(`${description} must resolve to the Nix store`)
  }
  return resolved
}

async function readRegularFile(path, description, { noFollow = false } = {}) {
  const flags = constants.O_RDONLY | constants.O_NONBLOCK | (noFollow ? constants.O_NOFOLLOW : 0)
  const file = await open(path, flags)
  try {
    if (!(await file.stat()).isFile()) {
      throw new Error(`${description} must be a regular file`)
    }
    return await file.readFile('utf8')
  } finally {
    await file.close()
  }
}

function parseJson(value, description) {
  try {
    return JSON.parse(value)
  } catch {
    throw new Error(`Invalid JSON in ${description}`)
  }
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

async function readSessionSecret({ sessionSecretFile, localConfigFile, storeDir }) {
  if (sessionSecretFile !== undefined) {
    if (typeof sessionSecretFile !== 'string' || !isAbsolute(sessionSecretFile) || isStorePath(sessionSecretFile, storeDir)) {
      throw new Error('The XO session secret file must be an absolute path outside the Nix store')
    }
    const resolved = await realpath(sessionSecretFile)
    if (isStorePath(resolved, storeDir)) {
      throw new Error('The XO session secret file must resolve outside the Nix store')
    }
    const contents = await readRegularFile(resolved, 'XO session secret file')
    const secret = contents.replace(/\r?\n$/, '')
    if (secret === '') throw new Error('The XO session secret file is empty')
    return secret
  }

  let contents
  try {
    contents = await readRegularFile(localConfigFile, 'generated XO state', { noFollow: true })
  } catch (error) {
    if (error.code === 'ENOENT') return undefined
    throw error
  }
  const state = parseJson(contents, 'generated XO state')
  if (!isObject(state) || (state.http !== undefined && !isObject(state.http))) {
    throw new Error('Invalid generated XO state')
  }
  const secret = state.http?.sessionSecret
  if (secret === undefined) return undefined

  if (typeof secret !== 'string' || secret.length !== 43 || Buffer.from(secret, 'base64url').toString('base64url') !== secret) {
    throw new Error('Invalid session secret in generated XO state')
  }
  return secret
}

export async function loadGenerationConfig({ appDir, appName, configFile, localConfigFile, storeDir = '/nix/store' }) {
  appDir = await requireStorePath(appDir, 'XO package', storeDir)
  const path = await requireStorePath(configFile, 'XO generation config', storeDir)
  const generation = parseJson(await readRegularFile(path, 'XO generation config'), 'XO generation config')
  if (generation?.version !== 1 || !isObject(generation.config)) {
    throw new Error('Unsupported XO generation config')
  }
  if (generation.config.http?.sessionSecret !== undefined || generation.config.plugins?.lookupPaths !== undefined) {
    throw new Error('XO generation config cannot set a session secret value or plugin lookup paths')
  }

  const vendor = await appConf.load(appName, { appDir, entries: ['vendor'], ignoreUnknownFormats: true })
  const config = mergeWith(vendor, generation.config, (_, value) => (Array.isArray(value) ? value : undefined))
  // Use the packaged equivalents of the upstream ./node_modules and ../ defaults.
  config.plugins.lookupPaths = [join(appDir, 'node_modules'), dirname(appDir)]

  const sessionSecret = await readSessionSecret({ sessionSecretFile: generation.sessionSecretFile, localConfigFile, storeDir })
  if (sessionSecret !== undefined) config.http.sessionSecret = sessionSecret
  return config
}
