import { z } from 'zod'

export const LX10_PACKAGE_ID = 'lx10-satellite'
export const LX10_MCP_SERVER_ID = 'raven-mcp-lx10-satellite'
export const LEGACY_LX10_MCP_SERVER_ID = 'satellite-gnb-oam-debug'
export const MAX_MCP_BUNDLE_BYTES = 256 * 1024 * 1024
export const mcpPackageId = z.string().regex(/^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/)
export const mcpManifestSchema = z.object({
  format: z.literal(1),
  id: mcpPackageId,
  target: z.enum(['darwin-arm64', 'darwin-x64', 'win32-arm64', 'win32-x64', 'linux-arm64', 'linux-x64']),
  version: z.string().regex(/^(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})$/),
  name: z.string().trim().min(1).max(100),
  description: z.string().max(2000).default(''),
  release_notes: z.string().max(4000).default('')
})

export const mcpReleaseSchema = mcpManifestSchema.extend({
  sha256: z.string().regex(/^[0-9a-f]{64}$/),
  size: z.number().int().positive().max(MAX_MCP_BUNDLE_BYTES),
  published_at: z.string(),
  signature: z.string().nullish()
})

export type McpCatalogRelease = z.infer<typeof mcpReleaseSchema>
export type McpCatalogError = 'service' | 'signature' | 'archive' | 'startup' | 'unavailable' | 'ticket'

export interface McpCatalogSnapshot {
  releases: McpCatalogRelease[]
  installed: McpCatalogRelease[]
  errors: Record<string, McpCatalogError>
  error?: McpCatalogError
  requestedId?: string
}

export const managedMcpServerId = (packageId: string) => `raven-mcp-${packageId}`

export function compareMcpVersions(left: string, right: string) {
  const leftParts = left.split('.').map(Number)
  const rightParts = right.split('.').map(Number)
  for (let index = 0; index < leftParts.length; index++) {
    if (leftParts[index] !== rightParts[index]) return leftParts[index] - rightParts[index]
  }
  return 0
}
