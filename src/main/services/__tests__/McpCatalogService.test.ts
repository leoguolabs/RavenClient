import { LX10_PACKAGE_ID } from '@shared/mcpCatalog'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { McpCatalogService } from '../McpCatalogService'

const release = {
  format: 1,
  id: LX10_PACKAGE_ID,
  target: `${process.platform}-${process.arch}`,
  version: '1.0.4',
  name: 'LX10 Satellite OAM',
  size: 100,
  sha256: 'a'.repeat(64),
  published_at: '2026-12-24T00:00:00Z'
}
const ticket = 'b'.repeat(64)
const request = vi.fn()
let installed: (typeof release)[]

vi.mock('electron', () => ({
  app: { isPackaged: false, getPath: () => '/profile', getAppPath: () => '/client' }
}))
vi.mock('node:os', () => ({
  networkInterfaces: () => ({ en0: [{ address: '192.0.2.5' }] })
}))
vi.mock('../ConfigManager', () => ({
  configManager: {
    getRavenAIServiceBaseUrl: () => 'http://10.60.11.3:8085',
    getRavenAIServiceAuthToken: () => 'operator'
  }
}))
vi.mock('node:fs/promises', () => ({
  readFile: async (file: string) => JSON.stringify(file.endsWith('installed.json') ? installed : release),
  access: async () => undefined
}))

describe('explicit LX10 store installs', () => {
  beforeEach(() => {
    installed = []
    vi.stubEnv('RAVEN_MCP_CATALOG_PUBLIC_KEY_FILE', '')
    vi.stubGlobal('fetch', request)
    request.mockImplementation(async (url: string) =>
      Response.json(url.endsWith('/install/claim') ? release : [release])
    )
  })

  afterEach(() => {
    request.mockReset()
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  it('keeps the bundled copy during auto-sync but requires a signed web release even at the same version', async () => {
    const catalog = new McpCatalogService()
    expect((await catalog.sync()).errors).toEqual({})
    expect((await catalog.sync(undefined, ticket)).errors).toEqual({ [LX10_PACKAGE_ID]: 'signature' })
    expect(request).toHaveBeenCalledTimes(3)
  })

  it('does not download a matching managed install again or silently replace it with different bytes', async () => {
    const catalog = new McpCatalogService()
    installed = [release]
    expect((await catalog.sync(undefined, ticket)).errors).toEqual({})
    installed = [{ ...release, sha256: 'c'.repeat(64) }]
    expect((await catalog.sync(undefined, ticket)).errors).toEqual({ [LX10_PACKAGE_ID]: 'archive' })
    expect(request).toHaveBeenCalledTimes(4)
  })

  it('does not report success for a request that would downgrade the installed version', async () => {
    installed = [{ ...release, version: '1.0.5' }]
    const result = await new McpCatalogService().sync(undefined, ticket)
    expect(result.errors).toEqual({ [LX10_PACKAGE_ID]: 'unavailable' })
    expect(result.installed[0].version).toBe('1.0.5')
  })

  it('maintains one listener and accepts only a valid ticket addressed to a local interface', async () => {
    const catalog = new McpCatalogService()
    const receive = vi.fn()
    request
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(Response.json({ ticket, address: '192.0.2.6' }))
      .mockResolvedValueOnce(Response.json({ ticket: 'invalid', address: '192.0.2.5' }))
      .mockResolvedValueOnce(Response.json({ ticket, address: '192.0.2.5' }))
      .mockResolvedValue(new Response(null, { status: 503 }))
    try {
      catalog.listenForInstalls(receive)
      catalog.listenForInstalls(receive)
      await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(5))
      expect(receive).toHaveBeenCalledExactlyOnceWith(ticket)
      expect(request).toHaveBeenCalledWith(
        `http://10.60.11.3:8085/api/v1/mcp-catalog/install/wait?target=${release.target}`,
        expect.objectContaining({ method: 'POST', redirect: 'error', headers: { Authorization: 'Bearer operator' } })
      )
    } finally {
      catalog.stopListening()
    }
  })

  it('aborts the active request on logout and discards a late response', async () => {
    const catalog = new McpCatalogService()
    const receive = vi.fn()
    request.mockResolvedValueOnce(Response.json({ ticket, address: '192.0.2.5' }))
    catalog.listenForInstalls(receive)
    const signal = request.mock.calls[0][1].signal
    catalog.stopListening()
    expect(signal.aborted).toBe(true)
    await new Promise((resolve) => setImmediate(resolve))
    expect(receive).not.toHaveBeenCalled()
  })
})
