import { createHash, verify } from 'node:crypto'
import { createWriteStream } from 'node:fs'
import { access, chmod, mkdir, mkdtemp, readFile, rename, rm, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { Readable, Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'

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

class CatalogError extends Error {
  constructor(readonly code: McpCatalogError) {
    super(code)
  }
}

function executableName(release: McpCatalogRelease) {
  return release.target.startsWith('win32-') ? 'server.exe' : 'server'
}

export class McpCatalogService {
  private queue: Promise<unknown> = Promise.resolve()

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

  async resolve(packageId: string) {
    mcpPackageId.parse(packageId)
    const { root } = this.getConnection()
    const release = (await this.readInstalled(root)).find(
      (entry) => entry.id === packageId && entry.target === currentTarget
    )
    if (!release) throw new Error('The managed MCP package has not been installed')
    const command = path.join(this.packageDirectory(root, release), executableName(release))
    const dataDirectory = path.join(root, 'data', packageId)
    await access(command)
    await mkdir(dataDirectory, { recursive: true })
    return { command, dataDirectory, version: release.version }
  }

  sync(packageId?: string): Promise<McpCatalogSnapshot> {
    const operation = this.queue.then(() => this.syncCatalog(packageId))
    this.queue = operation.catch(() => undefined)
    return operation
  }

  private async syncCatalog(packageId?: string): Promise<McpCatalogSnapshot> {
    if (packageId !== undefined) mcpPackageId.parse(packageId)
    const connection = this.getConnection()
    const installed = await this.readInstalled(connection.root)
    const snapshot: McpCatalogSnapshot = { releases: [], installed, errors: {} }
    if (!connection.token) return snapshot

    const endpoint = `${connection.baseUrl.href.replace(/\/+$/, '')}/api/v1/mcp-catalog`
    const headers = { Authorization: `Bearer ${connection.token}` }
    try {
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

    const installedById = new Map(installed.map((release) => [release.id, release]))
    if (packageId && !snapshot.releases.some((entry) => entry.id === packageId))
      snapshot.errors[packageId] = 'unavailable'

    for (const release of snapshot.releases) {
      const current = installedById.get(release.id)
      if (!current && release.id !== LX10_PACKAGE_ID && release.id !== packageId) continue
      if (current && compareMcpVersions(release.version, current.version) <= 0) continue
      try {
        await this.verifyPublication(connection.baseUrl, release)
        await this.install(connection, release, endpoint, headers, installedById)
      } catch (error) {
        snapshot.errors[release.id] = error instanceof CatalogError ? error.code : 'archive'
        logger.warn(`MCP package ${release.id} ${release.version} could not be installed`, error as Error)
      }
    }
    snapshot.installed = [...installedById.values()]
    return snapshot
  }

  private async verifyPublication(baseUrl: URL, release: McpCatalogRelease) {
    const keyFile = process.env.RAVEN_MCP_CATALOG_PUBLIC_KEY_FILE
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(baseUrl.hostname)
    if (!keyFile && (baseUrl.protocol === 'https:' || local)) return
    if (!keyFile || !release.signature) throw new CatalogError('signature')
    const payload = [release.id, release.target, release.version, release.sha256, release.size].join('\n')
    const key = await readFile(keyFile).catch(() => {
      throw new CatalogError('signature')
    })
    try {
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
    installed: Map<string, McpCatalogRelease>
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

      const destination = this.packageDirectory(connection.root, release)
      await mkdir(path.dirname(destination), { recursive: true })
      try {
        await rename(unpacked, destination)
      } catch (error) {
        if (!['EEXIST', 'ENOTEMPTY'].includes((error as NodeJS.ErrnoException).code || '')) throw error
        await access(path.join(destination, executableName(release)))
      }

      const next = [...installed.values()].filter((entry) => entry.id !== release.id)
      const state = path.join(staging, 'installed.json')
      await writeFile(state, JSON.stringify([...next, release]), { mode: 0o600 })
      await rename(state, path.join(connection.root, 'installed.json'))
      installed.set(release.id, release)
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
      await client.connect(transport, { timeout: 25_000 })
      if (client.getServerCapabilities()?.tools) await client.listTools(undefined, { timeout: 15_000 })
    } catch {
      throw new CatalogError('startup')
    } finally {
      await client.close().catch(() => undefined)
    }
  }
}

export const mcpCatalogService = new McpCatalogService()
