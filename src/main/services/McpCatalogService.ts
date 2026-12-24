import { createHash, verify } from 'node:crypto'
import { createReadStream, createWriteStream } from 'node:fs'
import { access, chmod, mkdir, mkdtemp, readFile, rename, rm, stat, writeFile } from 'node:fs/promises'
import { networkInterfaces } from 'node:os'
import path from 'node:path'
import { Readable, Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { setTimeout as delay } from 'node:timers/promises'

import { loggerService } from '@logger'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import {
  compareMcpVersions,
  LX10_PACKAGE_ID,
  MAX_MCP_BUNDLE_BYTES,
  type McpCatalogError,
  type McpCatalogRelease,
  type McpCatalogSnapshot,
  mcpManifestSchema,
  mcpPackageId,
  mcpReleaseSchema
} from '@shared/mcpCatalog'
import { app } from 'electron'
import StreamZip from 'node-stream-zip'
import { z } from 'zod'

import { configManager } from './ConfigManager'

const logger = loggerService.withContext('McpCatalogService')
const currentTarget = `${process.platform}-${process.arch}`
const releasesSchema = z.array(mcpReleaseSchema).max(4096)
const MANIFEST_LIMIT = 32 * 1024
// Pin only the default nr-test catalog. Its signing key stays on the service.
const NR_TEST_CATALOG_KEY = `-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAwPfXCWnakrRxKjvMu+s1p6/5FwdQQvokQCUe4dq1Flc=
-----END PUBLIC KEY-----`

class CatalogError extends Error {
  constructor(readonly code: McpCatalogError) {
    super(code)
  }
}

function executableName(release: McpCatalogRelease) {
  return release.target.startsWith('win32-') ? 'server.exe' : 'server'
}

type LocalPackage = { release: McpCatalogRelease; command: string; bundled?: boolean }

export class McpCatalogService {
  private queue: Promise<unknown> = Promise.resolve()
  private listener?: AbortController

  private getConnection() {
    const baseUrl = new URL(configManager.getRavenAIServiceBaseUrl())
    if (
      !['http:', 'https:'].includes(baseUrl.protocol) ||
      baseUrl.username ||
      baseUrl.password ||
      baseUrl.search ||
      baseUrl.hash
    ) {
      throw new CatalogError('service')
    }
    const identity = createHash('sha256').update(baseUrl.href).digest('hex')
    return {
      baseUrl,
      token: configManager.getRavenAIServiceAuthToken(),
      root: path.join(app.getPath('userData'), 'mcp-catalog', identity)
    }
  }

  private async readInstalled(root: string): Promise<McpCatalogRelease[]> {
    try {
      return releasesSchema.parse(JSON.parse(await readFile(path.join(root, 'installed.json'), 'utf-8')))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []
      throw error
    }
  }

  private packageDirectory(root: string, release: McpCatalogRelease) {
    return path.join(root, 'releases', release.id, release.version, release.sha256)
  }

  private async activateDirectory(unpacked: string, destination: string, release: McpCatalogRelease) {
    const command = path.join(destination, executableName(release))
    await mkdir(path.dirname(destination), { recursive: true })
    try {
      await rename(unpacked, destination)
    } catch (error) {
      if (!['EEXIST', 'ENOTEMPTY'].includes((error as NodeJS.ErrnoException).code || '')) throw error
      await access(command)
    }
    return command
  }

  private async bundledCommand(root: string, bundled: string, release: McpCatalogRelease) {
    // A store install must activate the executable it just downloaded and probed.
    const destination = this.packageDirectory(path.join(root, 'bundled'), release)
    const command = path.join(destination, executableName(release))
    try {
      await access(command)
      return command
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    }

    // Keep the native ZIP intact in app resources so macOS signing preserves its embedded Python libraries.
    const archive = path.join(bundled, 'bundle.zip')
    if ((await stat(archive)).size !== release.size) throw new CatalogError('archive')
    const digest = createHash('sha256')
    for await (const chunk of createReadStream(archive)) digest.update(chunk)
    if (digest.digest('hex') !== release.sha256) throw new CatalogError('archive')

    await mkdir(root, { recursive: true })
    const staging = await mkdtemp(path.join(root, '.bundled-'))
    try {
      await this.extract(archive, staging, release)
      return await this.activateDirectory(staging, destination, release)
    } finally {
      await rm(staging, { recursive: true, force: true })
    }
  }

  private async localPackages(root: string) {
    const packages = new Map<string, LocalPackage>()
    for (const release of await this.readInstalled(root)) {
      if (release.target !== currentTarget) continue
      const command = path.join(this.packageDirectory(root, release), executableName(release))
      try {
        await access(command)
        packages.set(release.id, { release, command })
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      }
    }

    const bundled = app.isPackaged
      ? path.join(process.resourcesPath, 'lx10')
      : path.join(app.getAppPath(), 'local', 'lx10', currentTarget)
    try {
      const release = mcpReleaseSchema.parse(JSON.parse(await readFile(path.join(bundled, 'release.json'), 'utf-8')))
      if (release.id !== LX10_PACKAGE_ID || release.target !== currentTarget)
        throw new Error('Invalid bundled LX10 release')
      const installed = packages.get(LX10_PACKAGE_ID)
      if (!installed || compareMcpVersions(release.version, installed.release.version) > 0) {
        const command = await this.bundledCommand(root, bundled, release)
        packages.set(release.id, { release, command, bundled: true })
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    }
    return packages
  }

  async resolve(packageId: string) {
    mcpPackageId.parse(packageId)
    const { root } = this.getConnection()
    const local = (await this.localPackages(root)).get(packageId)
    if (!local) throw new Error('The managed MCP package has not been installed')
    const dataDirectory = path.join(root, 'data', packageId)
    await mkdir(dataDirectory, { recursive: true })
    return { command: local.command, dataDirectory, version: local.release.version }
  }

  sync(packageId?: string, ticket?: string): Promise<McpCatalogSnapshot> {
    const operation = this.queue.then(() => this.syncCatalog(packageId, ticket))
    this.queue = operation.catch(() => undefined)
    return operation
  }

  stopListening() {
    this.listener?.abort()
    this.listener = undefined
  }

  listenForInstalls(onTicket: (ticket: string) => void) {
    if (this.listener || !configManager.getRavenAIServiceAuthToken()) return
    const controller = new AbortController()
    this.listener = controller
    void this.waitForInstalls(controller.signal, onTicket).finally(() => {
      if (this.listener === controller) this.listener = undefined
    })
  }

  private async waitForInstalls(signal: AbortSignal, onTicket: (ticket: string) => void) {
    while (!signal.aborted) {
      try {
        const { baseUrl, token } = this.getConnection()
        if (!token) return
        const endpoint = `${baseUrl.href.replace(/\/+$/, '')}/api/v1/mcp-catalog/install/wait?target=${currentTarget}`
        const response = await fetch(endpoint, {
          method: 'POST',
          headers: { Authorization: `Bearer ${token}` },
          redirect: 'error',
          signal: AbortSignal.any([signal, AbortSignal.timeout(60_000)])
        })
        if (response.status === 204) continue
        if (!response.ok) throw new Error('MCP install notifications unavailable')
        const { ticket, address } = await response.json()
        // Behind a shared proxy or NAT, leave selection to the local URL handler.
        const local = Object.values(networkInterfaces())
          .flat()
          .some((entry) => entry?.address === address)
        if (
          local &&
          typeof ticket === 'string' &&
          /^[a-f0-9]{64}$/.test(ticket) &&
          !signal.aborted &&
          token === configManager.getRavenAIServiceAuthToken() &&
          baseUrl.href === this.getConnection().baseUrl.href
        ) {
          onTicket(ticket)
        }
      } catch {
        // Older services still support URL handoff. Avoid retrying in a tight loop.
        await delay(30_000, undefined, { signal }).catch(() => undefined)
      }
    }
  }

  private async syncCatalog(packageId?: string, ticket?: string): Promise<McpCatalogSnapshot> {
    if (packageId !== undefined) mcpPackageId.parse(packageId)
    const connection = this.getConnection()
    const installedById = await this.localPackages(connection.root)
    const installed = [...installedById.values()].map(({ release }) => release)
    const snapshot: McpCatalogSnapshot = { releases: [], installed, errors: {} }
    if (!connection.token) return ticket ? { ...snapshot, error: 'ticket' } : snapshot

    const endpoint = `${connection.baseUrl.href.replace(/\/+$/, '')}/api/v1/mcp-catalog`
    const headers = { Authorization: `Bearer ${connection.token}` }
    let requested: McpCatalogRelease | undefined
    try {
      if (ticket !== undefined) {
        if (!/^[a-f0-9]{64}$/.test(ticket)) return { ...snapshot, error: 'ticket' }
        const claim = await fetch(`${endpoint}/install/claim`, {
          method: 'POST',
          headers: { ...headers, 'Content-Type': 'application/json' },
          body: JSON.stringify({ ticket }),
          redirect: 'error',
          signal: AbortSignal.timeout(15_000)
        })
        if (!claim.ok) return { ...snapshot, error: claim.status >= 500 ? 'service' : 'ticket' }
        requested = mcpReleaseSchema.parse(await claim.json())
        if (requested.target !== currentTarget) return { ...snapshot, error: 'unavailable' }
        packageId = requested.id
        snapshot.requestedId = requested.id
      }
      const response = await fetch(`${endpoint}?target=${currentTarget}`, {
        headers,
        redirect: 'error',
        cache: 'no-store',
        signal: AbortSignal.timeout(15_000)
      })
      if (!response.ok) throw new CatalogError('service')
      snapshot.releases = releasesSchema.parse(await response.json()).filter((entry) => entry.target === currentTarget)
    } catch (error) {
      logger.warn('MCP catalog request failed', error as Error)
      return { ...snapshot, error: 'service' }
    }

    let candidates = snapshot.releases
    if (requested) {
      const release = snapshot.releases.find((entry) => entry.id === requested.id)
      if (!release || release.version !== requested.version || release.sha256 !== requested.sha256) {
        return { ...snapshot, error: 'ticket' }
      }
      // The web request must not install any other package, even during a catalog update.
      candidates = [release]
    }

    if (packageId && !installedById.has(packageId) && !snapshot.releases.some((entry) => entry.id === packageId))
      snapshot.errors[packageId] = 'unavailable'

    for (const release of candidates) {
      const current = installedById.get(release.id)
      if (!current && release.id !== LX10_PACKAGE_ID && release.id !== packageId) continue
      if (current) {
        const order = compareMcpVersions(release.version, current.release.version)
        if (order < 0) {
          if (requested) snapshot.errors[release.id] = 'unavailable'
          continue
        }
        // Background sync keeps the built-in version. A web install explicitly selects the signed store copy.
        if (order === 0 && !(requested && current.bundled)) {
          if (requested && current.release.sha256 !== release.sha256) snapshot.errors[release.id] = 'archive'
          continue
        }
      }
      try {
        await this.verifyPublication(connection.baseUrl, release)
        await this.install(connection, release, endpoint, headers, installedById)
      } catch (error) {
        snapshot.errors[release.id] = error instanceof CatalogError ? error.code : 'archive'
        logger.warn(`MCP package ${release.id} ${release.version} could not be installed`, error as Error)
      }
    }
    snapshot.installed = [...installedById.values()].map(({ release }) => release)
    return snapshot
  }

  private async verifyPublication(baseUrl: URL, release: McpCatalogRelease) {
    const keyFile = process.env.RAVEN_MCP_CATALOG_PUBLIC_KEY_FILE
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(baseUrl.hostname)
    if (!keyFile && (baseUrl.protocol === 'https:' || local)) return
    if (!release.signature) throw new CatalogError('signature')
    const payload = [release.id, release.target, release.version, release.sha256, release.size].join('\n')
    if (!keyFile && baseUrl.href !== 'http://10.60.11.3:8085/') throw new CatalogError('signature')
    try {
      const key = keyFile ? await readFile(keyFile) : NR_TEST_CATALOG_KEY
      if (verify(null, Buffer.from(payload), key, Buffer.from(release.signature, 'base64'))) return
    } catch {
      // Treat malformed signatures and keys the same as an unknown publisher.
    }
    throw new CatalogError('signature')
  }

  private async install(
    connection: ReturnType<McpCatalogService['getConnection']>,
    release: McpCatalogRelease,
    endpoint: string,
    headers: Record<string, string>,
    installed: Map<string, LocalPackage>
  ) {
    await mkdir(connection.root, { recursive: true })
    const staging = await mkdtemp(path.join(connection.root, '.staging-'))
    try {
      const archive = path.join(staging, 'bundle.zip')
      await this.download(
        `${endpoint}/${release.id}/${release.target}/${release.version}/download`,
        headers,
        archive,
        release
      )
      const unpacked = path.join(staging, 'package')
      await mkdir(unpacked)
      const command = await this.extract(archive, unpacked, release)
      await this.probe(command, staging, release.version)
      if (
        connection.token !== configManager.getRavenAIServiceAuthToken() ||
        connection.root !== this.getConnection().root
      ) {
        throw new CatalogError('service')
      }

      const executable = await this.activateDirectory(
        unpacked,
        this.packageDirectory(connection.root, release),
        release
      )

      const next = (await this.readInstalled(connection.root)).filter((entry) => entry.id !== release.id)
      const state = path.join(staging, 'installed.json')
      await writeFile(state, JSON.stringify([...next, release]), { mode: 0o600 })
      await rename(state, path.join(connection.root, 'installed.json'))
      installed.set(release.id, { release, command: executable })
    } finally {
      await rm(staging, { recursive: true, force: true }).catch((error) =>
        logger.warn('MCP staging cleanup failed', error)
      )
    }
  }

  private async download(
    url: string,
    headers: Record<string, string>,
    destination: string,
    release: McpCatalogRelease
  ) {
    const response = await fetch(url, { headers, redirect: 'error', signal: AbortSignal.timeout(180_000) })
    if (!response.ok || !response.body) throw new CatalogError('service')
    const digest = createHash('sha256')
    let size = 0
    const meter = new Transform({
      transform(chunk: Buffer, _encoding, callback) {
        size += chunk.length
        if (size > release.size) return callback(new CatalogError('archive'))
        digest.update(chunk)
        callback(null, chunk)
      }
    })
    await pipeline(response.body, meter, createWriteStream(destination, { flags: 'wx', mode: 0o600 }))
    if (size !== release.size || digest.digest('hex') !== release.sha256) throw new CatalogError('archive')
  }

  private async extract(archive: string, directory: string, release: McpCatalogRelease) {
    const zip = new StreamZip.async({ file: archive })
    const executable = executableName(release)
    try {
      const entries = await zip.entries()
      const manifestEntry = entries['manifest.json']
      const executableEntry = entries[executable]
      if (
        Object.keys(entries).length !== 2 ||
        !manifestEntry?.isFile ||
        !executableEntry?.isFile ||
        manifestEntry.size > MANIFEST_LIMIT ||
        executableEntry.size <= 0 ||
        executableEntry.size > MAX_MCP_BUNDLE_BYTES
      ) {
        throw new CatalogError('archive')
      }
      const manifest = mcpManifestSchema.parse(JSON.parse((await zip.entryData(manifestEntry)).toString('utf-8')))
      const expected = mcpManifestSchema.parse(release)
      if (JSON.stringify(manifest) !== JSON.stringify(expected)) throw new CatalogError('archive')
      const command = path.join(directory, executable)
      const contents = Readable.from(await zip.stream(executableEntry))
      await pipeline(contents, createWriteStream(command, { flags: 'wx', mode: 0o700 }))
      await chmod(command, 0o700)
      return command
    } finally {
      await zip.close()
    }
  }

  private async probe(command: string, staging: string, version: string) {
    const client = new Client({ name: 'RavenClient MCP Catalog', version: app.getVersion() })
    const transport = new StdioClientTransport({
      command,
      cwd: staging,
      stderr: 'ignore',
      env: { RAVEN_MCP_PROBE: '1', RAVEN_MCP_DATA_DIR: path.join(staging, 'data'), RAVEN_MCP_VERSION: version }
    })
    try {
      // Use the same SDK deadline as MCPService. A native bundle may unpack on its first launch.
      await client.connect(transport)
      if (client.getServerCapabilities()?.tools) await client.listTools(undefined, { timeout: 15_000 })
    } catch {
      throw new CatalogError('startup')
    } finally {
      await client.close().catch(() => undefined)
    }
  }
}

export const mcpCatalogService = new McpCatalogService()
