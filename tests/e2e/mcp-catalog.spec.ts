import { execFileSync } from 'node:child_process'
import { createSocket } from 'node:dgram'
import fs from 'node:fs/promises'
import { type AddressInfo, createServer } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { Readable } from 'node:stream'

import { _electron as electron, type ElectronApplication, expect, request, test } from '@playwright/test'
import { Client as FtpClient } from 'basic-ftp'

const serviceUrl = process.env.RAVEN_MCP_E2E_SERVICE_URL
const sourceBundle = process.env.RAVEN_MCP_E2E_BUNDLE
const target = `${process.platform}-${process.arch}`
const legacyId = 'satellite-gnb-oam-debug'
const serverId = 'raven-mcp-lx10-satellite'
const packageId = 'lx10-satellite'
const storeLabel = /MCP Store|MCP 商店|MCP ストア|Магазин MCP/

function fixtureBundle(source: string, destination: string, id: string, version: string, invalid = false) {
  execFileSync(process.env.RAVEN_MCP_E2E_PYTHON || 'python3', [
    '-c',
    `
import json, sys, zipfile
source, destination, package, version, invalid = sys.argv[1:]
with zipfile.ZipFile(source) as original, zipfile.ZipFile(destination, "w") as bundle:
    manifest = json.loads(original.read("manifest.json"))
    manifest.update(id=package, version=version)
    if package != "lx10-satellite":
        manifest["name"] = "Catalog test package"
    bundle.writestr("manifest.json", json.dumps(manifest))
    executable = "server.exe" if manifest["target"].startswith("win32-") else "server"
    bundle.writestr(executable, b"unlaunchable test fixture" if invalid == "true" else original.read(executable))
`,
    source,
    destination,
    id,
    version,
    String(invalid)
  ])
}

test('RavenAIService publishes LX10 stdio, RavenClient migrates the default and syncs updates', async () => {
  test.skip(!serviceUrl || !sourceBundle, 'Run against a dedicated RavenAIService and a native LX10 release bundle')
  test.setTimeout(160_000)
  const url = new URL(serviceUrl!)
  expect(['localhost', '127.0.0.1', '[::1]']).toContain(url.hostname)
  const profile = await fs.mkdtemp(path.join(os.tmpdir(), 'raven-managed-mcp-e2e-'))
  const api = await request.newContext({ baseURL: serviceUrl })
  const udp = createSocket('udp4')
  let app: ElectronApplication | undefined

  try {
    const loginName = process.env.RAVEN_MCP_E2E_ADMIN_USERNAME || 'catalog-admin'
    const loginPassword = process.env.RAVEN_MCP_E2E_ADMIN_PASSWORD || 'catalog-test-account'
    const operator = `catalog-operator-${Date.now()}`
    const operatorPassword = 'catalog-test-operator'
    const registered = await api.post('/api/v1/users/auth/register', {
      data: {
        username: operator,
        password: operatorPassword,
        display_name: operator,
        email: `${operator}@example.test`
      }
    })
    expect(registered.status(), await registered.text()).toBe(201)
    const login = await api.post('/admin/auth/login', { data: { username: loginName, password: loginPassword } })
    expect(login.status(), await login.text()).toBe(200)
    const admin = (await login.json()).data.token as string
    const headers = { Authorization: `Bearer ${admin}` }

    async function publish(id: string, version: string, invalid = false) {
      const archive = path.join(profile, `${id}-${version}.zip`)
      fixtureBundle(sourceBundle!, archive, id, version, invalid)
      const result = await api.post('/admin/mcp-catalog/releases', {
        headers,
        multipart: {
          file: { name: path.basename(archive), mimeType: 'application/zip', buffer: await fs.readFile(archive) }
        }
      })
      expect(result.status(), await result.text()).toBe(201)
      expect(await result.json()).toMatchObject({ id, version, target })
    }

    await publish(packageId, '1.0.9')
    await publish('catalog-extra-test', '1.0.0')
    await publish('catalog-web-test', '1.0.0')
    await new Promise<void>((resolve) => udp.bind(0, '127.0.0.1', resolve))
    const port = (udp.address() as AddressInfo).port
    const ftpPort = await new Promise<number>((resolve, reject) => {
      const listener = createServer().once('error', reject)
      listener.listen(0, '127.0.0.1', () => {
        const availablePort = (listener.address() as AddressInfo).port
        listener.close((error) => (error ? reject(error) : resolve(availablePort)))
      })
    })
    const executablePath = process.env.RAVEN_MCP_E2E_CLIENT_EXECUTABLE
    app = await electron.launch({
      executablePath,
      args: [...(executablePath ? [] : [process.env.RAVEN_MCP_E2E_APP_DIR || '.']), `--user-data-dir=${profile}`],
      env: { ...process.env, RAVEN_AI_SERVICE_BASE_URL: serviceUrl! }
    })
    const raven = await app.firstWindow()
    const username = raven.locator('input[autocomplete="username"]')
    await username.waitFor()
    // A fresh workstation must be able to start LX10 before its first authenticated catalog sync.
    const baseline = await raven.evaluate(
      async ({ id, packageId }) => {
        const settings = {
          id,
          managedPackageId: packageId,
          name: 'LX10 Satellite OAM',
          type: 'stdio' as const,
          isActive: true
        }
        const snapshot = await window.api.mcpCatalog.sync()
        const tools = await window.api.mcp.listTools(settings)
        const version = await window.api.mcp.getServerVersion(settings)
        await window.api.mcp.stopServer(settings)
        return {
          remote: snapshot.releases.length,
          tools: tools.length,
          version,
          local: snapshot.installed.find((p) => p.id === packageId)?.version
        }
      },
      { id: serverId, packageId }
    )
    expect(baseline.remote).toBe(0)
    expect(baseline.tools).toBe(40)
    expect(baseline.local).toBeTruthy()
    expect(baseline.version).toBe(baseline.local)
    await raven.evaluate((oldId) => {
      const key = 'persist:cherry-studio'
      const state = JSON.parse(localStorage.getItem(key) || '{}')
      const legacy = {
        id: oldId,
        name: 'Satellite gNB OAM MCP Server(Debug)',
        type: 'streamableHttp',
        baseUrl: 'http://192.0.2.1:8090/mcp',
        isActive: true
      }
      state._persist = JSON.stringify({ version: 136, rehydrated: true })
      state.mcp = JSON.stringify({ isUvInstalled: true, isBunInstalled: true, servers: [legacy] })
      const assistants = JSON.parse(state.assistants || '{}')
      assistants.defaultAssistant = { ...assistants.defaultAssistant, mcpServers: [legacy] }
      state.assistants = JSON.stringify(assistants)
      localStorage.setItem(key, JSON.stringify(state))
    }, legacyId)
    await raven.reload()
    await username.fill(operator)
    await raven.locator('input[autocomplete="current-password"]').fill(operatorPassword)
    await raven.locator('input[autocomplete="current-password"]').press('Enter')
    const accountMenu = raven.getByTestId('raven-account-menu')
    await expect(accountMenu).toBeVisible({ timeout: 30_000 })
    await raven.evaluate(() => {
      window.location.hash = '/settings/mcp'
    })
    await raven.getByRole('button', { name: storeLabel }).click()
    await expect(raven.getByRole('heading', { name: storeLabel })).toBeVisible()
    const lx10 = raven.locator(`[data-package-id="${packageId}"]`)
    await expect(lx10.locator('code')).toHaveText(['1.0.9', '1.0.9'], { timeout: 45_000 })
    await expect
      .poll(() =>
        raven.evaluate(
          ({ oldId, localId }) => {
            const state = JSON.parse(localStorage.getItem('persist:cherry-studio') || '{}')
            const config = JSON.parse(state.mcp || '{}')
            const assistants = JSON.parse(state.assistants || '{}')
            const servers = config.servers || []
            const migrated = servers.find((entry: { id: string }) => entry.id === localId)
            return {
              legacyPresent: servers.some((entry: { id: string }) => entry.id === oldId),
              type: migrated?.type,
              fileHost: migrated?.env?.RAVEN_LX10_FILE_HOST,
              assistantServer: assistants.defaultAssistant?.mcpServers?.[0]?.id
            }
          },
          { oldId: legacyId, localId: serverId }
        )
      )
      .toEqual({
        legacyPresent: false,
        type: 'stdio',
        fileHost: '192.0.2.1',
        assistantServer: serverId
      })

    const extra = raven.locator('[data-package-id="catalog-extra-test"]')
    await extra.getByRole('button', { name: /Install|安装|安裝|インストール|Установить/ }).click()
    await expect(extra.locator('code')).toHaveText(['1.0.0', '1.0.0'], { timeout: 45_000 })
    // Use a distinct web token for the same operator and the real install/claim endpoints.
    const webPackage = raven.locator('[data-package-id="catalog-web-test"]')
    await expect(webPackage.locator('code')).toHaveCount(1)
    const userHeaders = { Authorization: `Bearer ${(await registered.json()).data.token}` }
    const handoff = await api.post(`/api/v1/mcp-catalog/catalog-web-test/${target}/1.0.0/install`, {
      headers: userHeaders
    })
    expect(handoff.status()).toBe(200)
    const { ticket } = await handoff.json()
    await raven.evaluate(() => {
      window.location.hash = '/settings/mcp'
    })
    await expect(webPackage).toHaveCount(0)
    await app.evaluate(({ app }, url) => {
      app.emit('open-url', { preventDefault: () => undefined } as Electron.Event, url)
    }, `raven://mcp-store/install?ticket=${ticket}`)
    await expect(webPackage.locator('code')).toHaveText(['1.0.0', '1.0.0'], { timeout: 45_000 })
    const replay = await api.post('/api/v1/mcp-catalog/install/claim', {
      headers: userHeaders,
      data: { ticket }
    })
    expect(replay.status()).toBe(404)

    await lx10.getByRole('button').click()
    const fields = raven.locator('textarea#env')
    const env = {
      RAVEN_LX10_DEVICE_IP: '127.0.0.1',
      RAVEN_LX10_SOURCE_IP: '127.0.0.1',
      RAVEN_LX10_SMU_PORT: String(port),
      RAVEN_LX10_FTP_BIND_IP: '127.0.0.1',
      RAVEN_LX10_FTP_PORT: String(ftpPort),
      RAVEN_LX10_FTP_USERNAME: 'catalog-test-ftp',
      RAVEN_LX10_FTP_PASSWORD: 'catalog-test-ftp-password'
    }
    await fields.fill(
      Object.entries(env)
        .map(([key, value]) => `${key}=${value}`)
        .join('\n')
    )
    await raven.getByRole('button', { name: /^(Save|保存|儲存|保存する|Сохранить)$/i }).click()

    const readServer = () =>
      raven.evaluate((id) => {
        type Server = Parameters<typeof window.api.mcp.getServerVersion>[0]
        const state = JSON.parse(localStorage.getItem('persist:cherry-studio') || '{}')
        const servers: Server[] = JSON.parse(state.mcp || '{}').servers || []
        return servers.find((entry) => entry.id === id)
      }, serverId)
    await expect
      .poll(readServer, { timeout: 45_000 })
      .toMatchObject({ env, type: 'stdio', isActive: true, managedPackageId: packageId })
    const server = (await readServer())!
    await expect
      .poll(() => raven.evaluate((settings) => window.api.mcp.getServerVersion(settings), server), {
        timeout: 45_000
      })
      .toBe('1.0.9')
    const packet = new Promise<Buffer>((resolve) => udp.once('message', resolve))
    const result = await raven.evaluate(
      (settings) =>
        window.api.mcp.callTool({
          server: settings,
          name: 'send_satellite_quaternion',
          args: {}
        }),
      server
    )
    expect(result.content[0].text).toContain('success')
    expect((await packet).subarray(0, 2).toString('hex')).toBe('eb90')
    const ftp = {
      host: env.RAVEN_LX10_FTP_BIND_IP,
      port: ftpPort,
      username: env.RAVEN_LX10_FTP_USERNAME,
      password: env.RAVEN_LX10_FTP_PASSWORD,
      remotePath: '/firmware'
    }
    const boardFtp = new FtpClient(5_000)
    try {
      await boardFtp.access({ host: ftp.host, port: ftp.port, user: ftp.username, password: ftp.password })
      await boardFtp.uploadFrom(Readable.from([Buffer.from('LX10 FTP test file')]), '/firmware/fixture.txt')
    } finally {
      boardFtp.close()
    }
    expect(await raven.evaluate((config) => window.api.ftp.listFiles(config), ftp)).toEqual(
      expect.arrayContaining([expect.objectContaining({ name: 'fixture.txt' })])
    )

    await raven.evaluate(() => {
      window.location.hash = '/settings/mcp'
    })
    await expect(raven.getByText('Satellite gNB OAM MCP Server(Debug)', { exact: true })).toHaveCount(0)
    await expect(raven.getByText(/更多\s*MCP|Find more MCP/i)).toHaveCount(0)
    await raven.getByRole('button', { name: storeLabel }).click()

    await publish(packageId, '1.1.0')
    await expect(lx10.locator('code')).toHaveText(['1.1.0', '1.1.0'], { timeout: 85_000 })
    // A live stdio session may finish using its existing version.
    expect(await raven.evaluate((settings) => window.api.mcp.getServerVersion(settings), server)).toBe('1.0.9')
    await raven.evaluate((settings) => window.api.mcp.restartServer(settings), server)
    expect(await raven.evaluate((settings) => window.api.mcp.getServerVersion(settings), server)).toBe('1.1.0')

    await publish(packageId, '1.2.0', true)
    await raven.getByRole('button', { name: /^(Sync|同步|同期|Синхронизировать)$/ }).click()
    await expect(lx10.getByRole('alert')).toBeVisible({ timeout: 45_000 })
    await expect(lx10.locator('code')).toHaveText(['1.2.0', '1.1.0'])
    expect(await raven.evaluate((settings) => window.api.mcp.getServerVersion(settings), server)).toBe('1.1.0')
    if (process.env.RAVEN_MCP_E2E_SCREENSHOT) await raven.screenshot({ path: process.env.RAVEN_MCP_E2E_SCREENSHOT })
  } finally {
    await app?.close()
    udp.close()
    await api.dispose()
    await fs.rm(profile, { recursive: true, force: true })
  }
})
