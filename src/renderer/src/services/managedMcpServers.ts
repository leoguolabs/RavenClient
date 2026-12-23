import type { MCPServer } from '@renderer/types'
import {
  LEGACY_LX10_MCP_SERVER_ID,
  LX10_MCP_SERVER_ID,
  LX10_PACKAGE_ID,
  managedMcpServerId,
  type McpCatalogRelease
} from '@shared/mcpCatalog'

export const fileTransferMcpReference: MCPServer = {
  id: 'raven-file-transfer',
  name: '@raven/file-transfer',
  type: 'inMemory',
  description: '文件传输服务：支持通过 HTTP GET 下载文件到本地，以及将升级包放入本机 LX10 FTP 目录。',
  isActive: true,
  provider: 'GalaxySpace'
}

export const lx10McpReference: MCPServer = {
  id: LX10_MCP_SERVER_ID,
  managedPackageId: LX10_PACKAGE_ID,
  name: 'LX10 Satellite OAM',
  type: 'stdio',
  isActive: true,
  provider: 'RavenAIService'
}

export function isLegacyLx10(server: MCPServer) {
  return (
    server.id === LEGACY_LX10_MCP_SERVER_ID ||
    (server.name === 'Satellite gNB OAM MCP Server(Debug)' && !!server.baseUrl)
  )
}

export function migrateLx10Servers(servers: MCPServer[], keepFileHost: boolean): MCPServer[] {
  const current = servers.find((server) => server.id === LX10_MCP_SERVER_ID)
  const legacy = servers.find(isLegacyLx10)
  if (!legacy) return servers
  const retained = servers.filter((server) => !isLegacyLx10(server))
  if (current) return retained
  let fileHost: string | undefined
  if (keepFileHost && legacy.baseUrl) {
    try {
      fileHost = new URL(legacy.baseUrl).hostname
    } catch {
      // The legacy endpoint was invalid.
    }
  }
  return [
    ...retained,
    {
      ...lx10McpReference,
      isActive: legacy.isActive,
      disabledTools: legacy.disabledTools,
      disabledAutoApproveTools: legacy.disabledAutoApproveTools,
      timeout: legacy.timeout,
      env: fileHost ? { RAVEN_LX10_FILE_HOST: fileHost } : undefined
    }
  ]
}

export function catalogServer(release: McpCatalogRelease): MCPServer {
  return {
    id: managedMcpServerId(release.id),
    managedPackageId: release.id,
    type: 'stdio',
    provider: 'RavenAIService',
    name: release.id === LX10_PACKAGE_ID ? lx10McpReference.name : release.name,
    description: release.description,
    isActive: true
  }
}
