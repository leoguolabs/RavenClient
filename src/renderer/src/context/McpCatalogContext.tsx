import { loggerService } from '@logger'
import { useAppDispatch, useAppSelector } from '@renderer/store'
import { registerCatalogServers } from '@renderer/store/mcp'
import { LX10_MCP_SERVER_ID, LX10_PACKAGE_ID, type McpCatalogSnapshot } from '@shared/mcpCatalog'
import { createContext, type PropsWithChildren, use, useCallback, useEffect, useMemo, useState } from 'react'

const logger = loggerService.withContext('McpCatalog')
const initialSnapshot: McpCatalogSnapshot = { releases: [], installed: [], errors: {} }
const syncInterval = 60_000

interface CatalogContext {
  snapshot: McpCatalogSnapshot
  syncing: boolean
  sync: (packageId?: string, ticket?: string) => Promise<void>
  installing: boolean
}

const Context = createContext<CatalogContext | null>(null)

export function McpCatalogProvider({ children }: PropsWithChildren) {
  const [snapshot, setSnapshot] = useState(initialSnapshot)
  const [webInstalls, setWebInstalls] = useState(0)
  const [pending, setPending] = useState(0)
  const dispatch = useAppDispatch()
  const lx10 = useAppSelector((state) => state.mcp.servers.find((server) => server.id === LX10_MCP_SERVER_ID))
  const lx10Installed = snapshot.installed.some((release) => release.id === LX10_PACKAGE_ID)

  const sync = useCallback(
    async (packageId?: string, ticket?: string) => {
      if (ticket) setWebInstalls((count) => count + 1)
      setPending((count) => count + 1)
      try {
        const next = await window.api.mcpCatalog.sync(packageId, ticket)
        dispatch(registerCatalogServers(next.installed))
        setSnapshot((previous) => (next.error ? { ...next, releases: previous.releases } : next))
      } catch (error) {
        logger.warn('MCP catalog sync failed', error as Error)
        setSnapshot((previous) => ({ ...previous, error: 'service' }))
      } finally {
        if (ticket) setWebInstalls((count) => count - 1)
        setPending((count) => count - 1)
      }
    },
    [dispatch]
  )

  useEffect(() => {
    void sync()
    const timer = window.setInterval(() => void sync(), syncInterval)
    return () => window.clearInterval(timer)
  }, [sync])

  useEffect(() => {
    if (lx10Installed && lx10?.isActive && lx10.env?.RAVEN_LX10_FTP_BIND_IP) {
      void window.api.mcp
        .checkMcpConnectivity(lx10)
        .catch((error) => logger.warn('Could not start the LX10 MCP', error))
    }
  }, [lx10, lx10Installed])

  const context = useMemo(
    () => ({ snapshot, syncing: pending > 0, installing: webInstalls > 0, sync }),
    [snapshot, pending, webInstalls, sync]
  )
  return <Context value={context}>{children}</Context>
}

export function useMcpCatalog() {
  const context = use(Context)
  if (!context) throw new Error('useMcpCatalog requires McpCatalogProvider')
  return context
}
