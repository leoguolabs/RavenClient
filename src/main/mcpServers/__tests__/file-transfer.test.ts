import { mkdtemp, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'

import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { CallToolResultSchema } from '@modelcontextprotocol/sdk/types.js'
import { app, net } from 'electron'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import FileTransferServer from '../file-transfer'

vi.unmock('node:fs')
vi.unmock('node:path')
vi.unmock('node:os')
vi.mock('electron', () => ({ app: { getPath: vi.fn() }, net: { fetch: vi.fn() } }))

describe('LX10 firmware staging', () => {
  let root: string
  let client: Client
  let lx10: Client | undefined

  beforeEach(async () => {
    root = await mkdtemp(path.join(tmpdir(), 'lx10-transfer-'))
    vi.mocked(app.getPath).mockReturnValue(root)
    lx10 = new Client({ name: 'lx10', version: '1' })
    vi.spyOn(lx10, 'callTool').mockResolvedValue({
      content: [],
      structuredContent: { ftp_server: { running: true, host: '127.0.0.1', port: 39001, ftp_directory: root } }
    })
    client = new Client({ name: 'operator', version: '1' })
    const [local, remote] = InMemoryTransport.createLinkedPair()
    await new FileTransferServer(() => lx10).server.connect(remote)
    await client.connect(local)
  })

  afterEach(async () => {
    await client.close()
    await rm(root, { recursive: true, force: true })
  })

  async function call(name: string, args: Record<string, string>) {
    const result = CallToolResultSchema.parse(await client.callTool({ name, arguments: args }))
    const content = result.content[0]
    if (content.type !== 'text') throw new Error('Expected text result')
    return JSON.parse(content.text)
  }

  it('uses the live workstation root and never falls back to a test host', async () => {
    const localFilePath = path.join(root, 'test.bin')
    await writeFile(localFilePath, Buffer.from([0, 255, 0]))
    const result = await call('ftp_upload_file', { localFilePath })
    expect(result).toMatchObject({
      remotePath: '/firmware/test.bin',
      fileSize: 3,
      ftpPort: 39001,
      ftpHost: '127.0.0.1'
    })
    expect(await readFile(path.join(root, 'firmware/test.bin'))).toEqual(await readFile(localFilePath))
    lx10 = undefined
    await expect(call('ftp_upload_file', { localFilePath })).rejects.toThrow('LX10')
  })

  it('stages HTTP downloads atomically and rejects names outside the downloads directory', async () => {
    const url = 'https://example.invalid/update.bin'
    vi.mocked(net.fetch).mockImplementation(async () => new Response('package'))
    const result = await call('download_and_upload_file', { url })
    expect(result.upload).toMatchObject({ remotePath: '/firmware/update.bin', fileSize: 7 })
    expect(await readFile(path.join(root, 'firmware/update.bin'), 'utf8')).toBe('package')
    expect(await readdir(path.join(root, 'firmware'))).toEqual(['update.bin'])
    await expect(call('http_download_file', { url, fileName: '../outside.bin' })).rejects.toThrow('文件名')
    await expect(call('http_download_file', { url, fileName: '..\\outside.bin' })).rejects.toThrow('文件名')
  })
})
